"""V4.1 API quota: page size, OR filters, bulk reads (bulk.Snapshot) for baseline and status --all, one read-back
per app. Offline: LiveFake (test_crams) + the conftest network block."""
import io

import pytest

import test_crams as tc
from stagegate import clappia, crams
from stagegate.bulk import OR_MAX, Snapshot
from stagegate.clappia import FALLBACK_PAGE_SIZE, PAGE_SIZE, ClappiaClient, ClappiaError, Config
from stagegate.cli import main as cli_main
from stagegate.inject import EXIT_ERRORS, EXIT_OK
from stagegate.profiles import CHECKLIST, LAB_SCALE, PROJECT_QUERY, PROJECT_TRACKER
from test_baseline_v4 import enabled, project, pt, run, world  # noqa: F401  (world is a fixture)
from test_readback_v33 import Lagging

CFG = Config(api_key="k", user_email="u@x")


def reads(fake, app=None):
    return [b for p, b in fake.calls if p.endswith("getSubmissions") and app in (None, b["appId"])]


# ---------------------------------------------------------------- client: page size and OR filters
class Server:
    """getSubmissions over `n` records with a server-side cap (`cap`) and an optional pageSize ceiling that is
    REJECTED (`reject_above`). Records carry project_code P<i % 3>."""
    def __init__(self, n, cap=None, reject_above=None):
        self.n, self.cap, self.reject_above, self.bodies = n, cap, reject_above, []

    def __call__(self, url, headers, body, timeout):
        self.bodies.append(body)
        if self.reject_above and body["pageSize"] > self.reject_above:
            raise ClappiaError(f'HTTP 400: {{"error":"pageSize must be at most {self.reject_above}"}}')
        start = int(body.get("lastSubmissionId") or 0)
        k = min(body["pageSize"], self.cap or body["pageSize"], self.n - start)
        page = [{"submissionId": str(start + i + 1), "submissionFieldValues": {"project_code": f"P{(start + i) % 3}"}}
                for i in range(k)]
        return {"submissions": page, "lastSubmissionId": page[-1]["submissionId"] if page else None}


def test_largest_page_size_is_asked_for():
    s = Server(30)
    assert len(ClappiaClient(CFG, transport=s).get_submissions("A")) == 30
    assert PAGE_SIZE == 1000 and [b["pageSize"] for b in s.bodies] == [1000]


def test_rejected_page_size_falls_back_once_per_client():
    s = Server(250, reject_above=100)
    c = ClappiaClient(CFG, transport=s)
    assert len(c.get_submissions("A")) == 250
    # rejected once, then 100 + 100 + 50 + an empty page (a short page of a round length may be a cap)
    assert [b["pageSize"] for b in s.bodies] == [1000, 100, 100, 100, 100]
    s.bodies.clear()
    c.get_submissions("A")
    assert [b["pageSize"] for b in s.bodies] == [FALLBACK_PAGE_SIZE] * 4   # remembered: no second rejection


def test_other_errors_are_not_retried():
    def boom(*a):
        raise ClappiaError("HTTP 500: internal")
    c = ClappiaClient(CFG, transport=boom)
    with pytest.raises(ClappiaError, match="500"):
        c.get_submissions("A")
    assert c.calls == 1


@pytest.mark.parametrize("n,cap,calls", [(230, 100, 3), (250, 100, 4), (200, 100, 3), (30, None, 1), (0, None, 1)])
def test_a_silent_cap_below_the_page_size_never_loses_records(n, cap, calls):
    s = Server(n, cap=cap)
    got = ClappiaClient(CFG, transport=s).get_submissions("A")
    assert len(got) == len({r["submissionId"] for r in got}) == n and len(s.bodies) == calls


def test_or_filter_shape_and_client_side_recheck():
    s = Server(9)
    c = ClappiaClient(CFG, transport=s)
    got = c.get_submissions("A", equals={"gate": "G2"}, any_of=[("project_code", "P1"), ("project_code", "P2")])
    assert got == []          # the fake server ignores filters; the client re-check drops every record (no gate)
    s.bodies.clear()
    got = c.get_submissions("A", any_of=[("project_code", "P1"), ("project_code", "P2")])
    assert sorted({r["submissionFieldValues"]["project_code"] for r in got}) == ["P1", "P2"] and len(got) == 6
    assert s.bodies[0]["filters"] == {"queries": [{"queries": [], "operator": "OR", "conditions": [
        {"operator": "EQ", "filterKeyType": "CUSTOM", "key": "project_code", "value": "P1"},
        {"operator": "EQ", "filterKeyType": "CUSTOM", "key": "project_code", "value": "P2"}]}],
        "conditions": [], "operator": "AND"}


def test_equals_only_body_is_unchanged():
    s = Server(1)
    ClappiaClient(CFG, transport=s).get_submissions("A", {"project_code": "P0"})
    assert s.bodies[0]["filters"] == {"queries": [{"queries": [], "operator": "AND", "conditions": [
        {"operator": "EQ", "filterKeyType": "CUSTOM", "key": "project_code", "value": "P0"}]}],
        "conditions": [], "operator": "AND"}


# ---------------------------------------------------------------- Snapshot
def test_snapshot_reads_each_app_once_with_an_or_filter():
    fake = tc.LiveFake()
    for pc in ("A1", "A2", "Z9"):
        fake.seed(PROJECT_TRACKER, {"code_proj": pc, "project_co": pc}, f"PT-{pc}")
    snap = Snapshot(ClappiaClient(CFG, transport=fake), ["A1", "A2"])
    assert [r["submissionId"] for r in snap.get_submissions(PROJECT_TRACKER, {"code_proj": "A1"})] == ["PT-A1"]
    assert snap.get_submissions(PROJECT_TRACKER, {"code_proj": "Z9"}) == []        # not a code of the run
    snap.get_submissions(PROJECT_TRACKER, {"project_co": "A2"})
    (body,) = reads(fake)
    q = body["filters"]["queries"][0]
    assert q["operator"] == "OR" and [(c["key"], c["value"]) for c in q["conditions"]] == [
        ("code_proj", "A1"), ("code_proj", "A2"), ("project_co", "A1"), ("project_co", "A2")]


def test_snapshot_without_codes_makes_no_call_and_too_many_codes_read_unfiltered():
    fake = tc.LiveFake()
    assert Snapshot(ClappiaClient(CFG, transport=fake), []).get_submissions(CHECKLIST) == [] and fake.calls == []
    Snapshot(ClappiaClient(CFG, transport=fake), [f"C{i}" for i in range(OR_MAX + 1)]).load(CHECKLIST)
    assert "filters" not in reads(fake)[0]


# ---------------------------------------------------------------- baseline: one read per app
CODES = [f"P{n:02d}" for n in range(1, 21)]


def twenty(world):
    """20 projects as on 22 Dec: 15 G2 (17 items each) and 5 G3; roles filled, so no create-only re-read."""
    return world(*[project(pc, "Lab Sample" if n < 15 else "Pilot Batch") for n, pc in enumerate(CODES)])


def test_baseline_dry_run_of_20_projects_makes_2_calls(world):
    fake = twenty(world)
    code, out, _ = run(fake, live=False)
    assert code == EXIT_OK and len(fake.calls) == 2 and fake.writes() == []
    assert {b["appId"] for b in reads(fake)} == {PROJECT_TRACKER, CHECKLIST}
    assert "  G2: 15 project(s), 255 item(s) to create" in out


def test_baseline_live_of_20_projects_reads_each_app_once_per_pass(world):
    fake = twenty(world)
    code, out, _ = run(fake)
    assert code == EXIT_OK and len(fake.creates(CHECKLIST)) == 255 and len(fake.edits(PROJECT_TRACKER)) == 20
    # 2 plan reads + 255 creates + 1 Checklist read-back + 20 edits + 1 Project Tracker read-back
    assert len(fake.calls) == 2 + 255 + 1 + 20 + 1 == 279
    n = len(fake.calls)
    code, out, _ = run(fake)                                     # re-run, nothing changed: 2 reads, 0 writes
    assert code == EXIT_OK and len(fake.calls) - n == 2 and len(fake.writes()) == 275


def test_baseline_with_role_fills_rereads_project_tracker_once(world):
    fake = world(*[project(pc, "Lab Sample", roles=False) for pc in CODES[:3]])
    code, out, _ = run(fake)
    assert code == EXIT_OK and len(reads(fake, PROJECT_TRACKER)) == 3          # plan, create-only check, read-back
    assert len(reads(fake, CHECKLIST)) == 2                                     # plan, read-back


def test_lagging_index_costs_one_read_per_pass_not_per_project(world):
    fake = twenty(world)
    code, out, waits = run(fake, transport=Lagging(fake, 1))
    assert code == EXIT_OK and waits == [2, 2] and len(reads(fake)) == 2 + 2 + 2


def test_records_the_server_returns_outside_the_run_are_never_written(world):
    fake = world(project("P1", "Lab Sample"), project("P2", "Lab Sample"), allow=["P1"])

    def no_filter(url, headers, body, timeout):           # a server that ignores the OR filter
        return fake(url, headers, {k: v for k, v in body.items() if k != "filters"}, timeout)
    code, out, _ = run(fake, transport=no_filter)
    assert code == EXIT_OK and {c["data"]["project_code"] for c in fake.creates()} == {"P1"}
    assert {e["submissionId"] for e in fake.edits()} == {"PT-P1"} and "P2" not in out


def test_an_unseen_item_fails_only_its_own_project(world):
    fake = world(project("P1", "Lab Sample"), project("P2", "Lab Sample"))

    def hide_p2_items(url, headers, body, timeout):
        res = fake(url, headers, body, timeout)
        if url.endswith("getSubmissions") and body["appId"] == CHECKLIST and fake.edits() == [] and fake.creates():
            res = {"submissions": [s for s in res["submissions"]
                                   if s["submissionFieldValues"]["project_code"] != ["P2"]]}
        return res
    code, out, waits = run(fake, transport=hide_p2_items)
    assert code == EXIT_ERRORS and len(waits) == 4                                # one read-back, all tries
    assert pt(fake, "P1")["sg_current_gate"] == "G2 Sample"
    assert pt(fake, "P2")["sg_current_gate"] == "" and "17 of 17 written record(s) not visible" in out
    p2 = [ln for ln in out.splitlines() if ln.startswith("  P2 ")]
    assert any("gate fields not set" in ln for ln in p2) and not any("Read-back" in ln for ln in out.splitlines()
                                                                     if ln.startswith("  P1 "))


def test_failed_bulk_read_writes_nothing(world):
    fake = twenty(world)
    fake.fail[("/submissions/getSubmissions", CHECKLIST)] = "HTTP 503"
    code, out, _ = run(fake)
    assert code == EXIT_ERRORS and fake.writes() == [] and out.count("read failed, nothing written: HTTP 503") == 2 * 20   # plan + table
    assert len(reads(fake)) == 2 and len(fake.calls) == 2


# ---------------------------------------------------------------- status --all
def baselined(world, codes, enable=True):
    fake = world(*[project(pc, "Lab Sample") for pc in codes])
    run(fake)
    for pc in codes:
        if enable:
            enabled(fake, pc)
    return fake


def status_all(fake, transport=None, dry_run=False):
    out = io.StringIO()
    code = crams.run_status_all(dry_run=dry_run, env=dict(tc.ENV), out=out, sleep=lambda s: None,
                                client_factory=lambda cfg: ClappiaClient(cfg, transport=transport or fake))
    return code, out.getvalue()


def test_status_all_reads_the_four_apps_once_and_matches_status_project(world):
    a, b = baselined(world, CODES[:5]), baselined(world, CODES[:5])
    n = len(a.calls)
    code, out = status_all(a)
    calls = a.calls[n:]
    gets = [bd["appId"] for p, bd in calls if p.endswith("getSubmissions")]
    assert code == EXIT_OK and gets.count(LAB_SCALE) == 1 and gets.count(PROJECT_QUERY) == 1
    assert gets.count(PROJECT_TRACKER) == 2 and gets.count(CHECKLIST) == 1   # read + the one read-back
    assert len(calls) == 4 + 5 + 1 and "summary: ok=5, refused=0, error=0" in out
    for pc in CODES[:5]:
        tc.call(crams.run_status, b, pc)
    skip = {"last_engine_run"}
    for pc in CODES[:5]:
        assert {k: v for k, v in pt(a, pc).items() if k not in skip} == {k: v for k, v in pt(b, pc).items()
                                                                          if k not in skip}
    n = len(a.calls)
    code, out = status_all(a)                                   # nothing changed: 4 reads, no write
    assert code == EXIT_OK and len(a.calls) - n == 4


def test_status_all_keeps_the_sg_enabled_check(world):
    fake = baselined(world, CODES[:3])
    fake.rec(PROJECT_TRACKER, "PT-P02")["submissionFieldValues"]["sg_enabled"] = ["No"]
    code, out = status_all(fake)
    assert code == EXIT_OK and "refused=1 (P02)" in out and "does not have sg_enabled = Yes" in out
    assert not any(e["submissionId"] == "PT-P02" for e in fake.edits() if "traffic_light" in e["data"])


def test_status_all_dry_run_writes_nothing(world):
    fake = baselined(world, CODES[:3])
    n = len(fake.writes())
    code, out = status_all(fake, dry_run=True)
    assert code == EXIT_OK and len(fake.writes()) == n and "would update" in out


def test_status_all_unseen_write_is_an_error(world):
    fake = baselined(world, CODES[:2])
    code, out = status_all(fake, transport=Lagging(fake, 10 ** 6, {PROJECT_TRACKER}))
    assert code == EXIT_ERRORS and "read-back failed" in out and "P01 Project Tracker PT-P01" in out


def test_status_project_still_makes_four_reads(world):
    fake = baselined(world, ["P1"])
    tc.call(crams.run_status, fake, "P1")
    n = len(fake.calls)
    tc.call(crams.run_status, fake, "P1")
    assert len(fake.calls) - n == 4


@pytest.mark.parametrize("argv", [["status", "--all"], ["status", "--profile", "crams", "--all", "--project", "X"],
                                  ["status", "--profile", "crams", "--all", "--gate", "G2"]])
def test_cli_all_errors(argv, capsys):
    with pytest.raises(SystemExit):
        cli_main(argv)
    assert "--all is for the crams profile only" in capsys.readouterr().err


def test_cli_all_dispatches(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(crams, "run_status_all", lambda **kw: seen.update(kw) or 0)
    assert cli_main(["status", "--profile", "crams", "--all", "--dry-run"]) == 0
    assert seen == {"dry_run": True} and "Clappia API calls this run: 0" in capsys.readouterr().out
