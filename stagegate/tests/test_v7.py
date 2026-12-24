"""V7: the stage-gate script reads the B8 ELN checks (development check, norms check). Fakes only."""
import io
import urllib.error
import urllib.parse

import pytest

import test_crams as tc
from conftest import zero_review_row
from stagegate import eln, eln_checks, evidence, review_log
from stagegate.eln_checks import (OLD_API_TEXT, UNREACHABLE_TEXT, Checks, ChecksRun, DevCheck, ElnChecks,
                                  NormsResult)
from stagegate.inject import EXIT_OK
from stagegate.profiles import CHECKLIST, LAB_SCALE, PROCESS_DESIGN, PROJECT_QUERY, PROJECT_TRACKER
from test_baseline_v4 import enabled, project, pt, run, world  # noqa: F401  (world is a fixture)
from test_bulk_v41 import status_all
from test_v5 import g3, pd_rec, raw, status, switches
from test_v6 import PD_COUNTS

DATE = "2026-12-24T10:15:00"
PASS_DETAIL = "2 lines within ±10%; max deviation -0.4% (DCM)"


def eln_fake(monkeypatch, dev=None, norms=None, review=None, fail=None, check_fail=None, calls=None):
    """Replace the ELN API. dev / norms: {code: row fields}; review: {code: summary fields};
    fail: raised on every call; check_fail: raised only on the two V7 check routes."""
    dev, norms, review = dev or {}, norms or {}, review or {}

    def get(url, timeout):
        if calls is not None:
            calls.append(url)
        if fail is not None:
            raise fail
        parts = urllib.parse.urlparse(url)
        codes = urllib.parse.parse_qs(parts.query).get("codes", [""])[0].split(",")
        if parts.path.endswith(eln_checks.DEV_ROUTE):
            if check_fail is not None:
                raise check_fail
            return {"projects": [{"project_code": c, **dev.get(c, {})} for c in codes]}
        if parts.path.endswith(eln_checks.NORMS_ROUTE):
            if check_fail is not None:
                raise check_fail
            return {"projects": [{"project_code": c, **norms.get(c, {})} for c in codes]}
        if parts.path.endswith("/api/review/summary"):
            return {"projects": [{**zero_review_row(c), **review.get(c, {})} for c in codes]}
        if "/api/review/" in parts.path:
            return {"entries": []}
        return []
    monkeypatch.setattr(eln, "http_get_json", get)


def http404(url="u"):
    return urllib.error.HTTPError(url, 404, "Not Found", None, None)


DEV_FAM = {"confirmed_type": "Familiarization", "confirmed_by": "devendar.vanga@covvalent.com",
           "confirmed_at": DATE, "check_id": 7}
NORMS_PASS = {"result": "Pass", "finalised_at": DATE, "detail": PASS_DETAIL, "check_id": 12}
NORMS_FAIL = {"result": "Fail", "finalised_at": DATE, "detail": "DCM +18.0% (norm 100, ELN 118)", "check_id": 13}


# ---------------------------------------------------------------- module
def test_day_format():
    assert eln_checks.day(DATE) == "24 Dec 2026" and eln_checks.day("2027-01-05") == "5 Jan 2027"
    assert eln_checks.day(None) == "" and eln_checks.day("soon") == "soon"


def test_summary_batches_over_100_codes():
    calls = []

    def get(url, timeout):
        calls.append(url)
        codes = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["codes"][0].split(",")
        assert len(codes) <= 100
        return {"projects": [{"project_code": c} for c in codes]}
    codes = [f"C{i:04d}" for i in range(250)]
    got = ElnChecks("https://eln", get=get).summary(codes)
    assert len(calls) == 6                                             # 3 chunks x 2 routes
    assert sum(eln_checks.DEV_ROUTE in u for u in calls) == 3 and sum(eln_checks.NORMS_ROUTE in u for u in calls) == 3
    assert set(got) == set(codes) and got["C0001"] == Checks()


def test_summary_reads_the_rows():
    def get(url, timeout):
        if eln_checks.DEV_ROUTE in url:
            return {"projects": [{"project_code": "P1", **DEV_FAM}, {"project_code": "P2", "confirmed_type": None}]}
        return {"projects": [{"project_code": "P1", **NORMS_PASS}]}      # P2 left out: no check
    got = ElnChecks("https://eln", get=get).summary(["P1", "P2"])
    assert got["P1"].line() == f"dev check Familiarization (confirmed 24 Dec 2026); norms Pass"
    assert got["P2"].line() == "no confirmed dev check; no final norms check"
    assert got["P1"].norms.final and not got["P2"].norms.final


@pytest.mark.parametrize("fail", [urllib.error.URLError("down"), OSError("reset"), ValueError("bad json")])
def test_unreachable_is_warned_once_and_gives_none(fail):
    def get(url, timeout):
        raise fail
    run_ = ChecksRun(ElnChecks("https://eln", get=get))
    out = io.StringIO()
    assert run_.checks("P1", out) is None and run_.checks("P2", out) is None and run_.checks("P1", out) is None
    text = out.getvalue()
    assert text.count("warning:") == 1 and UNREACHABLE_TEXT in text
    assert "dev_type from Project Query, P-3 from Process Design, norms not written" in text


def test_404_is_the_old_api_warned_once_and_gives_none():
    def get(url, timeout):
        raise http404(url)
    run_ = ChecksRun(ElnChecks("https://eln", get=get))
    out = io.StringIO()
    assert run_.checks("P1", out) is None and run_.checks("P2", out) is None
    assert out.getvalue().count("warning:") == 1 and OLD_API_TEXT in out.getvalue()


def test_other_http_errors_are_unreachable():
    def get(url, timeout):
        raise urllib.error.HTTPError(url, 500, "Server Error", None, None)
    with pytest.raises(eln_checks.ChecksUnavailable) as ex:
        ElnChecks("https://eln", get=get).summary(["P1"])
    assert not ex.value.old and UNREACHABLE_TEXT in str(ex.value)


@pytest.mark.parametrize("data", [[], {"x": 1}, {"projects": "no"}])
def test_unexpected_shape_is_unreachable(data):
    with pytest.raises(eln_checks.ChecksUnavailable):
        ElnChecks("https://eln", get=lambda u, t: data).summary(["P1"])


def test_prefetch_once_then_no_more_calls():
    calls = []

    def get(url, timeout):
        calls.append(url)
        codes = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["codes"][0].split(",")
        return {"projects": [{"project_code": c} for c in codes]}
    run_ = ChecksRun(ElnChecks("https://eln", get=get)).prefetch(["P1", "P2", "P3"], io.StringIO())
    for c in ("P1", "P2", "P3"):
        assert run_.checks(c, io.StringIO()) == Checks()
    assert len(calls) == 2


# ---------------------------------------------------------------- dev_type
def dev_world(world, fam=None, **pt_changes):
    fake = g3(world, dev_type=None, **pt_changes)
    if fam is not None:
        fake.seed(PROJECT_QUERY, {"project_co": "P1", "dev_fam": fam}, "PQ1")
    return fake


def test_dev_type_from_the_eln_only(world, monkeypatch):
    eln_fake(monkeypatch, dev={"P1": DEV_FAM})
    fake = dev_world(world)
    code, out = status(fake, "P1")
    assert code == EXIT_OK and pt(fake, "P1")["dev_type"] == "Familiarization"


def test_dev_type_from_project_query_only(world, monkeypatch):
    eln_fake(monkeypatch)
    fake = dev_world(world, "Development")
    status(fake, "P1")
    assert pt(fake, "P1")["dev_type"] == "Development"


def test_dev_type_both_agree_no_note(world, monkeypatch):
    eln_fake(monkeypatch, dev={"P1": DEV_FAM})
    fake = dev_world(world, "Familiarization")
    code, out = status(fake, "P1")
    assert pt(fake, "P1")["dev_type"] == "Familiarization" and "ELN check confirmed" not in out


def test_dev_type_both_differ_the_eln_wins_with_an_info_row(world, monkeypatch):
    eln_fake(monkeypatch, dev={"P1": DEV_FAM})
    fake = dev_world(world, "Development")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and pt(fake, "P1")["dev_type"] == "Familiarization"
    assert ("dev_type: ELN check confirmed Familiarization (devendar.vanga@covvalent.com, 24 Dec 2026); "
            "Project Query dev_fam says Development") in out


def test_dev_type_eln_unreachable_uses_project_query(world, monkeypatch):
    eln_fake(monkeypatch, check_fail=urllib.error.URLError("down"))
    fake = dev_world(world, "Development")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and pt(fake, "P1")["dev_type"] == "Development"
    assert f"eln checks: {UNREACHABLE_TEXT}" in out and out.count(UNREACHABLE_TEXT + ":") == 1


def test_dev_type_not_sure_and_no_eln_is_left_alone(world, monkeypatch):
    eln_fake(monkeypatch)
    fake = dev_world(world, "Not sure")
    status(fake, "P1")
    assert not pt(fake, "P1").get("dev_type")


def test_dev_type_eln_with_no_project_query_record_is_still_written(world, monkeypatch):
    eln_fake(monkeypatch, dev={"P1": {**DEV_FAM, "confirmed_type": "Development"}})
    fake = dev_world(world)
    status(fake, "P1")
    assert pt(fake, "P1")["dev_type"] == "Development"


def test_dev_type_eln_404_uses_project_query(world, monkeypatch):
    eln_fake(monkeypatch, check_fail=http404())
    fake = dev_world(world, "Development")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and pt(fake, "P1")["dev_type"] == "Development" and OLD_API_TEXT in out


# ---------------------------------------------------------------- Process Design (norms part)
LIVE = dict(V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)


def norms_world(world, monkeypatch, norms=None, review=PD_COUNTS, check_fail=None, **pd):
    eln_fake(monkeypatch, norms={"P1": norms} if norms else None, review=review, check_fail=check_fail)
    fake = g3(world)
    base = {"open_revie": None, "closed_rev": None, "eln_norms_": None, "eln_norms__1": None}
    fake.seed(PROCESS_DESIGN, pd_rec(**{**base, **pd})["submissionFieldValues"], "PD1")
    return fake


def test_pd_norms_pass_is_written_with_the_counts(world, monkeypatch):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, NORMS_PASS)
    code, out = status(fake, "P1")
    [e] = fake.edits(PROCESS_DESIGN)
    assert code == EXIT_OK and e["data"] == {"open_revie": "3", "closed_rev": "2", "eln_norms_": "Pass",
                                             "eln_norms__1": PASS_DETAIL}


def test_pd_norms_fail_detail_is_cut_at_1000(world, monkeypatch):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, {**NORMS_FAIL, "detail": "x" * 1500}, review={})
    status(fake, "P1")
    [e] = fake.edits(PROCESS_DESIGN)
    assert e["data"] == {"eln_norms_": "Fail", "eln_norms__1": "x" * 1000}


def test_pd_norms_cleared_after_reopen(world, monkeypatch):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, None, review={}, eln_norms_="Pass", eln_norms__1=PASS_DETAIL)
    code, out = status(fake, "P1")
    [e] = fake.edits(PROCESS_DESIGN)
    assert e["data"] == {"eln_norms_": "", "eln_norms__1": ""} and "ELN norms check not final; cleared" in out


def test_pd_norms_unchanged_is_not_written(world, monkeypatch):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, NORMS_PASS, review={}, eln_norms_="Pass", eln_norms__1=PASS_DETAIL)
    status(fake, "P1")
    assert fake.edits(PROCESS_DESIGN) == []


def test_pd_norms_without_a_check_and_nothing_stored_writes_nothing(world, monkeypatch):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, None, review={})
    code, out = status(fake, "P1")
    assert fake.edits(PROCESS_DESIGN) == [] and "not final; cleared" not in out


def test_pd_norms_written_with_no_review_entries(world, monkeypatch):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, NORMS_PASS, review={})
    code, out = status(fake, "P1")
    [e] = fake.edits(PROCESS_DESIGN)
    assert e["data"] == {"eln_norms_": "Pass", "eln_norms__1": PASS_DETAIL}
    assert "no review-log entries; review counts not written" in out


def test_pd_norms_safety_rule_skips_the_record(world, monkeypatch):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, NORMS_PASS, send_final="Yes")
    code, out = status(fake, "P1")
    assert fake.edits(PROCESS_DESIGN) == [] and "Process Design workflow would re-fire (send_final = 'Yes')" in out


def test_pd_norms_switch_off_is_would_update(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"])
    fake = norms_world(world, monkeypatch, NORMS_PASS, review={})
    code, out = status(fake, "P1")
    assert fake.edits(PROCESS_DESIGN) == [] and "would update Process Design PD1" in out
    assert "eln_norms_=Pass" in out and "(PD_REVIEW_WRITES_LIVE off: not written)" in out


def test_pd_norms_held_while_process_design_v2_is_not_live(world, monkeypatch):
    switches(monkeypatch, PD_REVIEW_WRITES_LIVE=True)
    fake = norms_world(world, monkeypatch, NORMS_PASS, review={})
    code, out = status(fake, "P1")
    assert fake.edits(PROCESS_DESIGN) == [] and "(Process Design not in V2_LIVE_APPS: not written)" in out


@pytest.mark.parametrize("fail", [urllib.error.URLError("down"), http404()])
def test_pd_checks_unreachable_writes_the_review_part_only(world, monkeypatch, fail):
    switches(monkeypatch, **LIVE)
    fake = norms_world(world, monkeypatch, None, check_fail=fail, eln_norms_="Pass", eln_norms__1=PASS_DETAIL)
    code, out = status(fake, "P1")
    [e] = fake.edits(PROCESS_DESIGN)
    assert code == EXIT_OK and e["data"] == {"open_revie": "3", "closed_rev": "2"}     # norms never cleared
    assert f"{UNREACHABLE_TEXT}; norms not written" in out


# ---------------------------------------------------------------- P-3
def p3(checks, **pd):
    return evidence.g3_evidence(raw(), [pd_rec(**pd)], [], [], io.StringIO(), review=None, checks=checks)["P-3"]


def test_p3_eln_pass_closes_it():
    c = p3(Checks(norms=NormsResult(**NORMS_PASS)))
    assert c.closed is True and c.url == review_log.DASHBOARD_URL
    assert c.evidence == f"ELN norms check Pass (check 12, finalised 24 Dec 2026): {PASS_DETAIL}"


def test_p3_eln_fail_is_open_with_the_detail():
    c = p3(Checks(norms=NormsResult(**{**NORMS_FAIL, "detail": "y" * 300})))
    assert c.closed is False and c.evidence == "ELN norms check Fail: " + "y" * 200


def test_p3_no_final_check_is_open():
    c = p3(Checks(), eln_norms_="Pass")                 # a stale Process Design value does not close it
    assert c.closed is False and c.evidence == evidence.NO_FINAL_NORMS


def test_p3_unreachable_falls_back_to_the_process_design_field():
    old = evidence.g3_evidence(raw(), [pd_rec(eln_norms_="Pass")], [], [], io.StringIO(), review=None)["P-3"]
    assert p3(None, eln_norms_="Pass") == old


def test_status_p3_from_the_eln(world, monkeypatch):
    eln_fake(monkeypatch, norms={"P1": NORMS_PASS})
    code, out = status(g3(world), "P1", dry_run=True)
    assert code == EXIT_OK and "evidence P-3: closed by source; ELN norms check Pass (check 12" in out


def test_status_p3_draft_is_open(world, monkeypatch):
    eln_fake(monkeypatch)
    code, out = status(g3(world), "P1", dry_run=True)
    assert f"evidence P-3: open; {evidence.NO_FINAL_NORMS}" in out


# ---------------------------------------------------------------- output and call counts
def test_status_prints_the_eln_checks_line(world, monkeypatch):
    eln_fake(monkeypatch, dev={"P1": DEV_FAM}, norms={"P1": NORMS_PASS})
    code, out = status(g3(world), "P1", dry_run=True)
    assert "  eln checks: dev check Familiarization (confirmed 24 Dec 2026); norms Pass" in out


def test_status_one_project_counts_the_two_summaries(world, monkeypatch):
    calls = []
    eln_fake(monkeypatch, calls=calls)
    fake = g3(world)
    calls.clear()                                       # baseline's own ELN call (chemist) is not counted here
    eln.reset_eln_count()
    code, out = status(fake, "P1", dry_run=True)
    assert eln.eln_count() == 3
    assert sum(eln_checks.DEV_ROUTE in u for u in calls) == 1 and sum(eln_checks.NORMS_ROUTE in u for u in calls) == 1
    assert len(calls) == 3                              # the review summary + the two check summaries


def test_status_all_one_prefetch_for_every_project(world, monkeypatch):
    calls = []
    eln_fake(monkeypatch, calls=calls)
    fake = world(*[project(c, "Pilot Batch") for c in ("P1", "P2", "P3")])
    status_all(fake, dry_run=True)
    assert sum(eln_checks.DEV_ROUTE in u for u in calls) == 1 and sum(eln_checks.NORMS_ROUTE in u for u in calls) == 1


def test_status_all_warns_once_when_unreachable(world, monkeypatch):
    eln_fake(monkeypatch, check_fail=urllib.error.URLError("down"))
    fake = world(*[project(c, "Pilot Batch") for c in ("P1", "P2")])
    code, out = status_all(fake, dry_run=True)
    assert out.count(f"warning: {UNREACHABLE_TEXT}") == 1


def test_review_summary_prints_the_two_check_lines(monkeypatch):
    eln_fake(monkeypatch, dev={"O459E7": DEV_FAM}, norms={"O459E7": NORMS_PASS})
    out = io.StringIO()
    code = review_log.run_review_summary(project="O459E7", out=out)
    text = out.getvalue()
    assert code == 0
    assert "  dev check Familiarization (confirmed 24 Dec 2026)\n  norms Pass\n" in text


def test_review_summary_checks_unreachable_still_prints(monkeypatch):
    eln_fake(monkeypatch, check_fail=urllib.error.URLError("down"))
    out = io.StringIO()
    code = review_log.run_review_summary(project="O459E7", out=out)
    text = out.getvalue()
    assert code == 0 and f"warning: {UNREACHABLE_TEXT}" in text and "  dev check: -\n  norms: -" in text


# ---------------------------------------------------------------- --gate G3 on a project at G1 (After merge)
def test_gate_g3_on_a_g1_project_evaluates_the_evidence_and_writes_nothing(world, monkeypatch):
    eln_fake(monkeypatch, dev={"P1": DEV_FAM}, norms={"P1": NORMS_PASS},
             review={"P1": {"closed_pdr": 2, "closed_demo": 3, "closed": 5}})
    fake = world(project("P1", "Proposal", dev_type=None))
    run(fake)
    enabled(fake, "P1")
    before = len(fake.edits(PROJECT_TRACKER))
    code, out = status(fake, "P1", gate="G3", dry_run=True)
    assert "evidence P-3: closed by source; ELN norms check Pass" in out
    assert "evidence P-5: closed by source;" in out
    assert "evidence P-4: open;" in out or "evidence P-4: manual;" in out
    assert "not written (evaluated G3; current gate is G1)" in out
    for app in (PROJECT_TRACKER, CHECKLIST, LAB_SCALE, PROCESS_DESIGN):
        assert len(fake.edits(app)) == (before if app == PROJECT_TRACKER else 0)
    assert fake.creates(CHECKLIST)[-1:] and len(fake.creates(CHECKLIST)) == 13         # baseline only


def test_g1_dry_run_shows_dev_type_and_no_g3_evidence(world, monkeypatch):
    eln_fake(monkeypatch, dev={"P1": DEV_FAM}, norms={"P1": NORMS_PASS})
    fake = world(project("P1", "Proposal", dev_type=None))
    run(fake)
    enabled(fake, "P1")
    code, out = status(fake, "P1", dry_run=True)
    assert "  eln checks: dev check Familiarization (confirmed 24 Dec 2026); norms Pass" in out
    assert "dev_type" in out and "Familiarization" in out
    assert "evidence P-3" not in out and fake.edits(PROCESS_DESIGN) == []
