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
from stagegate.profiles import CHECKLIST, LAB_SCALE, PROJECT_QUERY, PROJECT_TRACKER, SOURCING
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


def test_baseline_dry_run_of_20_projects_makes_3_calls(world):
    fake = twenty(world)
    code, out, _ = run(fake, live=False)
    assert code == EXIT_OK and len(fake.calls) == 3 and fake.writes() == []
    assert {b["appId"] for b in reads(fake)} == {PROJECT_TRACKER, CHECKLIST, PROJECT_QUERY}   # V5: + dev_fam
    assert "  G2: 15 project(s), 255 item(s) to create" in out
    assert "  G3: 5 project(s), 55 item(s) to create" in out                                     # V5: G3 template


def test_baseline_live_of_20_projects_reads_each_app_once_per_pass(world):
    fake = twenty(world)
    code, out, _ = run(fake)
    assert code == EXIT_OK and len(fake.creates(CHECKLIST)) == 310 and len(fake.edits(PROJECT_TRACKER)) == 20
    # 3 plan reads + 255 G2 + 55 G3 creates + 1 Checklist read-back + 20 edits + 1 Project Tracker read-back
    assert len(fake.calls) == 3 + 310 + 1 + 20 + 1 == 335
    n = len(fake.calls)
    code, out, _ = run(fake)                                     # re-run, nothing changed: 3 reads, 0 writes
    assert code == EXIT_OK and len(fake.calls) - n == 3 and len(fake.writes()) == 330


def test_baseline_with_role_fills_rereads_project_tracker_once(world):
    fake = world(*[project(pc, "Lab Sample", roles=False) for pc in CODES[:3]])
    code, out, _ = run(fake)
    assert code == EXIT_OK and len(reads(fake, PROJECT_TRACKER)) == 3          # plan, create-only check, read-back
    assert len(reads(fake, CHECKLIST)) == 2                                     # plan, read-back


def test_lagging_index_costs_one_read_per_pass_not_per_project(world):
    fake = twenty(world)
    code, out, waits = run(fake, transport=Lagging(fake, 1))
    assert code == EXIT_OK and waits == [2, 2] and len(reads(fake)) == 3 + 2 + 2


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


def test_status_all_reads_each_app_once_and_matches_status_project(world):
    a, b = baselined(world, CODES[:5]), baselined(world, CODES[:5])
    n = len(a.calls)
    code, out = status_all(a)
    calls = a.calls[n:]
    gets = [bd["appId"] for p, bd in calls if p.endswith("getSubmissions")]
    assert code == EXIT_OK and gets.count(LAB_SCALE) == 1 and gets.count(PROJECT_QUERY) == 1
    assert gets.count(SOURCING) == 1                                         # V5: Sourcing Readiness
    assert gets.count(PROJECT_TRACKER) == 2 and gets.count(CHECKLIST) == 1   # read + the one read-back
    assert len(calls) == 5 + 5 + 1 and "summary: ok=5, refused=0, error=0" in out
    for pc in CODES[:5]:
        tc.call(crams.run_status, b, pc)
    skip = {"last_engine_run"}
    for pc in CODES[:5]:
        assert {k: v for k, v in pt(a, pc).items() if k not in skip} == {k: v for k, v in pt(b, pc).items()
                                                                          if k not in skip}
    n = len(a.calls)
    code, out = status_all(a)                                   # nothing changed: 5 reads, no write
    assert code == EXIT_OK and len(a.calls) - n == 5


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


def test_status_project_makes_five_reads_at_g2(world):
    """PT, Checklist, Lab Scale, Project Query + V5 Sourcing Readiness (R&D Update only at G1, Process Design and
    4. Pilot only at G3)."""
    fake = baselined(world, ["P1"])
    tc.call(crams.run_status, fake, "P1")
    n = len(fake.calls)
    tc.call(crams.run_status, fake, "P1")
    assert len(fake.calls) - n == 5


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


# ---------------------------------------------------------------- V4.1: G3 and missing linked records are info
def mixed(world):
    """P01, P02 at G2 (17 items each), P03 at G3 (Campaign start: G3 passed, no G3 items); no Lab Scale or Project Query records."""
    fake = world(project("P01", "Lab Sample"), project("P02", "Lab Sample"), project("P03", "Campaign"))
    run(fake)
    for pc in ("P01", "P02", "P03"):
        enabled(fake, pc)
    return fake


def test_g3_without_g3_items_is_info_not_error(world):
    fake = mixed(world)
    n = len(fake.writes())
    code, out = tc.call(crams.run_status, fake, "P03")
    assert code == EXIT_OK and len(fake.writes()) == n
    assert "info         Project Tracker PT-P03  -- G3: baselined, no G3 items yet; nothing written" in out
    assert "error=0, info=1" in out


def test_g3_not_baselined_says_so(world):
    fake = mixed(world)
    fake.rec(PROJECT_TRACKER, "PT-P03")["submissionFieldValues"]["sg_blockers"] = ["Approved: G2"]
    code, out = tc.call(crams.run_status, fake, "P03")
    assert code == EXIT_OK and "-- G3: no G3 items yet; nothing written" in out


def test_g3_still_needs_sg_enabled(world):
    fake = mixed(world)
    fake.rec(PROJECT_TRACKER, "PT-P03")["submissionFieldValues"]["sg_enabled"] = ["No"]
    code, out = tc.call(crams.run_status, fake, "P03")
    assert code == 2 and "does not have sg_enabled = Yes" in out


def test_project_query_is_never_written_and_missing_records_are_info(world):
    fake = mixed(world)
    code, out = tc.call(crams.run_status, fake, "P01")          # no records: info, exit 0
    assert code == EXIT_OK and fake.edits(LAB_SCALE) == fake.edits(PROJECT_QUERY) == []
    assert "info         Lab Scale  -- no Lab Scale record with project_fo P01; not written" in out
    assert "info         Project Query  -- not written (workflow guard); record(s) with project_co P01: none" in out
    assert "error=0, info=3" in out                                # + Sourcing Readiness (V5)


def test_lab_scale_is_written_project_query_is_listed_only(world):
    """V5 ticket #1: Lab Scale is written again (changed values only, safety rule); Project Query stays guarded."""
    fake = mixed(world)
    for sid in ("PQ-A", "PQ-B"):
        fake.seed(PROJECT_QUERY, {"project_co": "P01", "current_st_2": "Lab Sample"}, sid)
    fake.seed(LAB_SCALE, {"project_fo": "P01", "sg_enabled": "No"}, "LS-P01")
    code, out = tc.call(crams.run_status, fake, "P01")
    assert code == EXIT_OK and fake.edits(PROJECT_QUERY) == []
    [e] = fake.edits(LAB_SCALE)                 # checkpoint_status / sg_l8_ok are v1: missing from the record = empty
    assert e["data"]["sg_enabled"] == ["Yes"] and set(e["data"]) == {"sg_enabled", "checkpoint_status", "sg_l8_ok"}
    assert "record(s) with project_co P01: PQ-A, PQ-B" in out and "note: Lab Scale" not in out


def table(out):
    lines = out.split("\nproject   gate light ")[1].split("\n\n")[0].splitlines()[1:]
    return {ln.split()[0]: ln for ln in lines}


def test_status_all_dry_run_table_g3_and_missing_records_exit_0(world):
    fake = mixed(world)
    fake.seed(LAB_SCALE, {"project_fo": "P02", "sg_enabled": "Yes", "ownership_accepted": None}, "LS-P02")
    n, w = len(fake.calls), len(fake.writes())
    code, out = status_all(fake, dry_run=True)
    assert code == EXIT_OK and len(fake.writes()) == w and len(fake.calls) - n == 5   # 5 reads, nothing else
    t = table(out)
    for pc in ("P01", "P02"):
        assert t[pc].split()[1:3] == ["G2", "Red"] and t[pc].startswith(f"{pc}       G2   Red    would update (")
        assert "info: workflow guard" in t[pc] and "info: no record" in t[pc] and t[pc].endswith("ok")
    assert t["P01"].count("info: no record") == 2                    # no Lab Scale, no Sourcing Readiness record
    assert t["P02"].count("would update (2 field(s))") == 1          # LS-P02: sg_enabled already Yes
    assert t["P03"].split()[1:3] == ["G3", "-"] and "info: no G3 items yet" in t["P03"] and t["P03"].endswith("ok")
    assert "summary: ok=3, refused=0, error=0" in out


def test_status_all_table_notes_refused_projects(world):
    fake = mixed(world)
    fake.rec(PROJECT_TRACKER, "PT-P02")["submissionFieldValues"]["sg_enabled"] = ["No"]
    code, out = status_all(fake, dry_run=True)
    assert code == EXIT_OK and "refused  Project Tracker PT-P02 (P02) does not have sg_enabled = Yes" in table(out)["P02"]


def test_table_counts_fields_not_commas():
    d = ("traffic_light=Red, open_critical=5, sg_blockers=G1: baselined 16 Dec | Critical: C0-1, GATE-1, L-1 | "
         "Notes: C0-0, C0-2, checkpoint_status=No — open: C0-1, C0-2, last_engine_run=2026-12-22T13:02:26Z")
    assert crams.app_cell([("would update", "Project Tracker DWI1", d)], "Project Tracker") == "would update (5 field(s))"
