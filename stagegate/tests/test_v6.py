"""V6: the ELN review log (B7) as stage-gate evidence. P-3 from the Process Design v2 ELN norms check, P-4 / P-5 from
the review-log counts, the counts written to Process Design (B4, switched, safety rule), one RV Note per open
"R&D change needed" entry (B5), the review-summary command (B6, no Clappia calls) and the ELN call counter.
Offline: LiveFake for Clappia, a fake eln.http_get_json for the ELN API (conftest blocks the network)."""
import io
import urllib.error
import urllib.parse

import pytest

import test_crams as tc
from conftest import zero_review_row
from stagegate import cli, crams, eln, evidence, review_log
from stagegate.inject import EXIT_OK
from stagegate.profiles import CHECKLIST, PD_FIELDS, PD_WRITES, PROCESS_DESIGN, V2_FIELDS, write_problems
from stagegate.review_log import (DASHBOARD_URL, OLD_API_TEXT, UNREACHABLE_TEXT, Counts, ReviewLog, ReviewRun,
                                  ReviewUnreachable)
from stagegate.signoff import review_change_item
from test_baseline_v4 import world  # noqa: F401  (world is a fixture)
from test_bulk_v41 import status_all
from test_v5 import g3, pd_rec, raw, status, switches
from test_v52 import full_pd

PD_LINK = f"https://covvalent.clappia.com/app/{PROCESS_DESIGN}/submissions/S1"
ELN_LINE = "ELN API calls this run: "
CLAPPIA_ZERO = "Clappia API calls this run: 0 (reads 0, writes 0)"


def eln_log(monkeypatch, rows=None, entries=None, fail=None, old=False, calls=None):
    """Replace the ELN API: summary rows per code (missing keys = 0), entries per code; fail = an exception to raise;
    old = an ELN API from before V6 (no per-source keys)."""
    rows, entries = rows or {}, entries or {}

    def get(url, timeout):
        if calls is not None:
            calls.append(url)
        if fail is not None:
            raise fail
        parts = urllib.parse.urlparse(url)
        if parts.path.endswith("/api/review/summary"):
            codes = urllib.parse.parse_qs(parts.query)["codes"][0].split(",")
            out = []
            for c in codes:
                r = {**zero_review_row(c), **rows.get(c, {})}
                if old:
                    for k in review_log.SOURCE_KEYS:
                        r.pop(k)
                out.append(r)
            return {"projects": out}
        if "/api/review/" in parts.path:
            return {"entries": entries.get(urllib.parse.unquote(parts.path.rsplit("/", 1)[-1]), [])}
        if parts.path.endswith(("/api/sg/dev-check/summary", "/api/sg/norms/summary")):   # V7: no ELN checks
            return {"projects": [{"project_code": c} for c in urllib.parse.parse_qs(parts.query)["codes"][0].split(",")]}
        return []
    monkeypatch.setattr(eln, "http_get_json", get)


def counts(**kw):
    kw.setdefault("open", kw.get("open_pdr", 0) + kw.get("open_demo", 0))
    kw.setdefault("closed", kw.get("closed_pdr", 0) + kw.get("closed_demo", 0))
    return Counts(**kw)


def entry(rid, source="Demo batch", step=2, status_="Open", change=True, text="Exotherm at addition",
          response="Slow the addition to 2 h"):
    return {"review_id": rid, "project_code": "P1", "source": source, "step_no": step, "entry": text,
            "status": status_, "rd_change_needed": change, "rd_response": response}


# ---------------------------------------------------------------- B2. field map
def test_pd_field_map_v6():
    assert PD_FIELDS["norms_result"] == "eln_norms_" and PD_FIELDS["norms_detail"] == "eln_norms__1"
    assert PD_FIELDS["review_open"] == "open_revie" and PD_FIELDS["review_closed"] == "closed_rev"
    assert {"eln_norms_", "eln_norms__1", "open_revie", "closed_rev"} <= V2_FIELDS["Process Design"]
    assert PD_WRITES == {"open_revie", "closed_rev", "eln_norms_", "eln_norms__1"}   # V7: + the norms result


def test_the_writer_allows_only_the_counts_and_the_norms_result_on_process_design():
    assert write_problems("engine", "edit", PROCESS_DESIGN, {"open_revie": "1", "closed_rev": "2"}) == []
    assert write_problems("engine", "edit", PROCESS_DESIGN, {"eln_norms_": "Pass", "eln_norms__1": "x"}) == []  # V7
    for f in ("pdr_status", "send_final", "equipment_"):
        assert write_problems("engine", "edit", PROCESS_DESIGN, {f: "x"})
    assert write_problems("baseline", "edit", PROCESS_DESIGN, {"open_revie": "1"})
    assert write_problems("engine", "create", PROCESS_DESIGN, {"open_revie": "1"})


# ---------------------------------------------------------------- B3. P-3
def p3(**pd):
    return evidence.g3_evidence(raw(), [full_pd(**pd)], [], [], io.StringIO(), review=Counts())["P-3"]


def test_p3_pass_closes_it_with_the_process_design_link():
    c = p3(eln_norms_="Pass", eln_norms__1=None)
    assert c.closed is True and c.evidence == "ELN norms check Pass" and c.url == PD_LINK


def test_p3_fail_is_open_with_the_first_200_characters_of_the_detail():
    c = p3(eln_norms_="Fail", eln_norms__1="RM-1 over by 14%.\n" + "x" * 300)
    assert c.closed is False and c.evidence.startswith("ELN norms check Fail: RM-1 over by 14%. xxx")
    assert len(c.evidence) == len("ELN norms check Fail: ") + 200


def test_p3_empty_is_open_not_run_yet():
    c = p3(eln_norms_=None, eln_norms__1=None)
    assert c.closed is False and c.evidence == "ELN norms check not run yet (B8)"


def test_p3_before_process_design_v2_is_not_available_yet():
    c = p3()                                            # the record does not carry the v2 fields
    assert c.manual and c.evidence == "not available yet" == evidence.NOT_AVAILABLE


def test_p3_with_process_design_v2_live_reads_an_old_record_as_empty():
    from stagegate import fields
    fields.reset_not_available(["Process Design"])
    try:
        assert p3().evidence == "ELN norms check not run yet (B8)"
    finally:
        fields.reset_not_available()


# ---------------------------------------------------------------- B3. P-4 (Critical, evidence only)
def p4(review, **pd):
    return evidence.g3_evidence(raw(), [full_pd(**pd)], [], [], io.StringIO(), review=review)["P-4"]


def test_p4_ready_only_when_approved_and_no_pdr_query_open():
    c = p4(counts(open_pdr=0, closed_pdr=2))
    assert c.manual and c.ready and c.evidence.endswith("; PDR queries (ELN): 0 open, 2 closed")
    assert not p4(counts(open_pdr=1, closed_pdr=2)).ready
    assert "PDR queries (ELN): 1 open, 2 closed" in p4(counts(open_pdr=1, closed_pdr=2)).evidence
    assert not p4(counts(), pdr_status="In review").ready


def test_p4_without_the_review_log_is_never_ready():
    c = p4(None)
    assert c.manual and not c.ready and c.evidence.endswith(f"; PDR queries (ELN): {UNREACHABLE_TEXT}")


def test_p4_with_an_older_eln_api_is_never_ready():
    c = p4(Counts(open=0, closed=3, per_source=False))
    assert c.manual and not c.ready and c.evidence.endswith(f"; PDR queries (ELN): {OLD_API_TEXT}")


# ---------------------------------------------------------------- B3. P-5 (Standard)
def p5(review, pd=()):
    """P-5 from the review counts; no Process Design record unless given (P-5 needs none)."""
    return evidence.g3_evidence(raw(), list(pd), [], [], io.StringIO(), review=review)["P-5"]


def test_p5_no_demo_batch_entries_is_open():
    c = p5(Counts())
    assert c.closed is False and c.evidence == "no demo-batch entries in the ELN review log"


def test_p5_with_only_pdr_entries_is_open():
    assert p5(counts(open_pdr=1, closed_pdr=3)).evidence == "no demo-batch entries in the ELN review log"


def test_p5_an_open_step_keeps_it_open():
    c = p5(counts(open_demo=1, closed_demo=2))
    assert c.closed is False and c.evidence == "Demo batch log (ELN): 2 closed, 1 open"


def test_p5_closes_when_every_step_is_closed_with_the_dashboard_link():
    c = p5(counts(open_demo=0, closed_demo=3))
    assert c.closed is True and c.evidence == "Demo batch log (ELN): 3 closed, 0 open" and c.url == DASHBOARD_URL
    assert c.url.startswith("https://")


def test_p5_adds_the_pdr_review_fields_when_the_record_carries_them():
    c = p5(counts(closed_demo=1), pd=[full_pd(pdr_review_rounds="2", pdr_open_comments="none")])
    assert c.evidence == "Demo batch log (ELN): 1 closed, 0 open; pdr_review_rounds 2; pdr_open_comments 'none'"


def test_p5_works_before_process_design_v2_and_without_a_record():
    assert p5(counts(closed_demo=2), pd=[]).closed is True


@pytest.mark.parametrize("review,text", [(None, UNREACHABLE_TEXT), (Counts(closed=2, per_source=False), OLD_API_TEXT)])
def test_p5_is_manual_without_per_source_counts(review, text):
    c = p5(review, pd=[])
    assert c.manual and c.evidence == text


# ---------------------------------------------------------------- B1. reader
def test_summary_splits_more_than_100_codes(monkeypatch):
    calls = []
    eln_log(monkeypatch, rows={"C0150": {"open": 1, "open_pdr": 1}}, calls=calls)
    codes = [f"C{i:04d}" for i in range(250)]
    got = ReviewLog("https://eln.example").summary(codes)
    assert len(calls) == 3
    sizes = [len(urllib.parse.parse_qs(urllib.parse.urlparse(u).query)["codes"][0].split(",")) for u in calls]
    assert sizes == [100, 100, 50]
    assert len(got) == 250 and got["C0150"].open_pdr == 1 and not got["C0001"].any


@pytest.mark.parametrize("fail", [urllib.error.URLError("down"), OSError("reset"), ValueError("not JSON"),
                                  urllib.error.HTTPError("u", 500, "Server Error", {}, None)])
def test_reader_errors_become_unreachable(monkeypatch, fail):
    eln_log(monkeypatch, fail=fail)
    with pytest.raises(ReviewUnreachable):
        ReviewLog("https://eln.example").summary(["P1"])
    with pytest.raises(ReviewUnreachable):
        ReviewLog("https://eln.example").entries("P1")


@pytest.mark.parametrize("data", [[], {"detail": "x"}, {"projects": "x"}])
def test_unexpected_summary_shape_is_unreachable(data):
    with pytest.raises(ReviewUnreachable):
        ReviewLog("https://eln.example", get=lambda u, t: data).summary(["P1"])


def test_run_warns_once_and_answers_none_when_unreachable(monkeypatch):
    eln_log(monkeypatch, fail=urllib.error.URLError("down"))
    run, out = ReviewRun(), io.StringIO()
    assert run.counts("P1", out) is None and run.counts("P1", out) is None and run.counts("P2", out) is None
    assert out.getvalue().count("warning: ELN review log unreachable") == 1


def test_older_eln_api_is_read_and_warned_once(monkeypatch):
    eln_log(monkeypatch, rows={"P1": {"open": 1, "closed": 2}}, old=True)
    run, out = ReviewRun(), io.StringIO()
    c = run.counts("P1", out)
    run.counts("P2", out)
    assert c.per_source is False and (c.open, c.closed) == (1, 2)
    assert out.getvalue().count(OLD_API_TEXT) == 1


# ---------------------------------------------------------------- B7. status output and B3 in status
def test_status_prints_the_review_log_line(world, monkeypatch):
    eln_log(monkeypatch, rows={"P1": {"open_pdr": 1, "closed_pdr": 1, "open_demo": 2, "closed_demo": 1,
                                      "open": 3, "closed": 2}})
    code, out = status(g3(world), "P1")
    assert code == EXIT_OK and "  review log: PDR 1/1, demo 2/1, R&D change open 0" in out
    assert "evidence P-5: open; Demo batch log (ELN): 1 closed, 2 open" in out


def test_status_with_no_entries_and_unreachable(world, monkeypatch):
    code, out = status(g3(world), "P1")
    assert code == EXIT_OK and "  review log: no entries" in out
    eln_log(monkeypatch, fail=urllib.error.URLError("down"))
    code, out = status(g3(world), "P1")
    assert code == EXIT_OK and "  review log: unreachable" in out              # never stops the run
    assert f"evidence P-5: manual; {UNREACHABLE_TEXT}" in out


def test_status_with_an_older_eln_api_keeps_p4_and_p5_manual(world, monkeypatch):
    eln_log(monkeypatch, rows={"P1": {"open": 0, "closed": 5}}, old=True)
    fake = g3(world)
    fake.seed(PROCESS_DESIGN, full_pd()["submissionFieldValues"], "PD1")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and f"warning: {OLD_API_TEXT}" in out
    assert f"evidence P-5: manual; {OLD_API_TEXT}" in out and f"PDR queries (ELN): {OLD_API_TEXT}" in out


def test_status_closes_p5_from_the_eln_log(world, monkeypatch):
    switches(monkeypatch, CHECKLIST_EDITS_LIVE=True)
    eln_log(monkeypatch, rows={"P1": {"closed_demo": 3, "closed": 3}})
    fake = g3(world)
    status(fake, "P1")
    [e] = [e for e in fake.edits(CHECKLIST) if e["data"].get("evidence_url") == DASHBOARD_URL]
    assert e["data"] == {"evidence_url": DASHBOARD_URL, "ticked": ["Yes"]}


def test_status_all_makes_one_summary_call(world, monkeypatch):
    calls = []
    eln_log(monkeypatch, calls=calls)
    fake = world(*[__import__("test_baseline_v4").project(c, "Pilot Batch") for c in ("P1", "P2", "P3")])
    status_all(fake, dry_run=True)
    # one review summary; V7 adds the two ELN check summaries (also one call each for every project)
    assert len([u for u in calls if "/api/review/summary" in u]) == 1 and len(calls) == 3


# ---------------------------------------------------------------- B4. Process Design counts
PD_COUNTS = {"P1": {"open_pdr": 1, "closed_pdr": 1, "open_demo": 2, "closed_demo": 1, "open": 3, "closed": 2}}


def pd_world(world, monkeypatch, rows=PD_COUNTS, **pd):
    eln_log(monkeypatch, rows=rows)
    fake = g3(world)
    fake.seed(PROCESS_DESIGN, pd_rec(open_revie=None, closed_rev=None, **pd)["submissionFieldValues"], "PD1")
    return fake


def test_pd_counts_are_listed_while_process_design_v2_is_not_live(world, monkeypatch):
    switches(monkeypatch, PD_REVIEW_WRITES_LIVE=True)
    fake = pd_world(world, monkeypatch)
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(PROCESS_DESIGN) == []
    assert "would update Process Design PD1" in out and "open_revie=3, closed_rev=2" in out
    assert "(Process Design not in V2_LIVE_APPS: not written)" in out


def test_pd_counts_are_listed_while_the_switch_is_off(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"])
    fake = pd_world(world, monkeypatch)
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(PROCESS_DESIGN) == []
    assert "open_revie=3, closed_rev=2 (PD_REVIEW_WRITES_LIVE off: not written)" in out


def test_pd_counts_written_once_with_both_on(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)
    fake = pd_world(world, monkeypatch)
    code, out = status(fake, "P1")
    [e] = fake.edits(PROCESS_DESIGN)
    assert code == EXIT_OK and e["submissionId"] == "PD1" and e["data"] == {"open_revie": "3", "closed_rev": "2"}
    status(fake, "P1")
    assert len(fake.edits(PROCESS_DESIGN)) == 1                       # unchanged values: no second edit


def test_pd_counts_unchanged_values_are_not_written(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)
    eln_log(monkeypatch, rows=PD_COUNTS)
    fake = g3(world)
    fake.seed(PROCESS_DESIGN, pd_rec(open_revie="3", closed_rev="2")["submissionFieldValues"], "PD1")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(PROCESS_DESIGN) == []


@pytest.mark.parametrize("field,val", [("equipment_", "Yes"), ("send_final", "Yes"), ("send_mappi", "Yes"),
                                       ("send_mappi_1", "Yes"), ("send_to_bd", "Yes"), ("overheads__2", "Yes"),
                                       ("project_ca", "Solvent Recovery")])
def test_pd_safety_rule_skips_the_record_whatever_the_switches(world, monkeypatch, field, val):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)
    fake = pd_world(world, monkeypatch, **{field: val})
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(PROCESS_DESIGN) == []
    assert f"Process Design workflow would re-fire ({field} = {val!r}); not written" in out


def test_pd_safety_rule_ignores_other_values(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)
    fake = pd_world(world, monkeypatch, send_final="No", project_ca="Process Development")
    status(fake, "P1")
    assert len(fake.edits(PROCESS_DESIGN)) == 1


def test_pd_no_entries_no_zero_write(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)
    fake = pd_world(world, monkeypatch, rows={})
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(PROCESS_DESIGN) == [] and "no review-log entries; review counts not written" in out


def test_pd_no_entries_but_a_stored_value_is_set_back_to_zero(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)
    eln_log(monkeypatch)
    fake = g3(world)
    fake.seed(PROCESS_DESIGN, pd_rec(open_revie="2", closed_rev="1")["submissionFieldValues"], "PD1")
    status(fake, "P1")
    [e] = fake.edits(PROCESS_DESIGN)
    assert e["data"] == {"open_revie": "0", "closed_rev": "0"}


def test_pd_not_written_when_the_review_log_is_unreachable(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Process Design"], PD_REVIEW_WRITES_LIVE=True)
    fake = pd_world(world, monkeypatch)
    eln_log(monkeypatch, fail=urllib.error.URLError("down"))
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(PROCESS_DESIGN) == [] and f"{UNREACHABLE_TEXT}; review counts not written" in out


def test_shipped_settings_keep_the_pd_switch_off():
    lib = crams._library()
    assert lib.settings.get("PD_REVIEW_WRITES_LIVE") is False
    assert "Process Design" not in (lib.settings.get("V2_LIVE_APPS") or [])


# ---------------------------------------------------------------- B5. RV Notes
def rv_creates(fake):
    return [c["data"] for c in fake.creates(CHECKLIST) if c["data"]["item_id"].startswith("RV-")]


def test_one_note_per_open_rd_change_entry_created_once(world, monkeypatch):
    eln_log(monkeypatch, rows={"P1": {"rd_change_open": 1, "open": 2, "closed": 1, "open_demo": 2, "closed_demo": 1}},
            entries={"P1": [entry(7), entry(8, change=False), entry(9, status_="Closed")]})
    fake = g3(world)
    code, out = status(fake, "P1")
    [n] = rv_creates(fake)
    assert code == EXIT_OK and n["item_id"] == "RV-7" and n["idempotency_key"] == "P1-RV-7"
    assert n["item_class"] == ["Note"] and n["gate"] == ["G3"]
    assert n["approver_email"] == tc.A                                    # the R&D lead's signer, as C0-0b
    assert n["item_title"] == "R&D change needed: Demo batch step 2: Exotherm at addition"
    assert n["acceptance_criterion"] == ("R&D response: Slow the addition to 2 h. Close entry #7 in the ELN dashboard "
                                         "review log once the change is made.")
    status(fake, "P1")
    assert len(rv_creates(fake)) == 1                                      # created once


def test_rv_note_text_is_cut_and_a_missing_step_shows_a_dash():
    it = review_change_item("P1", "G3", entry(5, source="PDR", step=None, text="E" * 300, response="R" * 300))
    assert it.item_title == "R&D change needed: PDR step —: " + "E" * 120
    assert it.acceptance_criterion == ("R&D response: " + "R" * 200 + ". Close entry #5 in the ELN dashboard review "
                                       "log once the change is made.")
    assert it.idempotency_key == "P1-RV-5" and it.item_class == "Note"


def test_rv_key_does_not_depend_on_the_gate():
    assert review_change_item("P1", "G2", entry(5)).idempotency_key == review_change_item("P1", "G3",
                                                                                          entry(5)).idempotency_key


def test_entries_are_read_only_when_an_rd_change_is_open(world, monkeypatch):
    calls = []
    eln_log(monkeypatch, rows={"P1": {"open_demo": 1, "open": 1}}, calls=calls)
    status(g3(world), "P1")
    assert not any(u.endswith("/api/review/P1") for u in calls)


def test_rv_notes_dry_run_creates_nothing(world, monkeypatch):
    eln_log(monkeypatch, rows={"P1": {"rd_change_open": 1, "open": 1, "open_demo": 1}}, entries={"P1": [entry(7)]})
    fake = g3(world)
    code, out = status(fake, "P1", dry_run=True)
    assert rv_creates(fake) == [] and "would create Checklist item P1-RV-7" in out


def test_rv_notes_count_as_unacknowledged_notes(world, monkeypatch):
    eln_log(monkeypatch, rows={"P1": {"rd_change_open": 1, "open": 1, "open_demo": 1}}, entries={"P1": [entry(7)]})
    code, out = status(g3(world), "P1", dry_run=True)
    before = int(out.split("unacked_notes=")[1].split()[0])
    eln_log(monkeypatch)
    code, out = status(g3(world), "P1", dry_run=True)
    assert before == int(out.split("unacked_notes=")[1].split()[0]) + 1


# ---------------------------------------------------------------- B6. review-summary
def test_review_summary_makes_zero_clappia_calls(monkeypatch, capsys):
    def no_clappia(*a, **k):
        raise AssertionError("review-summary built a Clappia client")
    monkeypatch.setattr(crams, "ClappiaClient", no_clappia)
    eln_log(monkeypatch, rows={"O459E7": {"open_pdr": 0, "closed_pdr": 2, "open_demo": 0, "closed_demo": 3,
                                          "open": 0, "closed": 5}})
    code = cli.main(["review-summary", "--profile", "crams", "--project", "O459E7"])
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[1].split() == ["O459E7", "0", "2", "0", "3", "0", "(not", "allow-listed)"]
    assert lines[-2:] == [ELN_LINE + "3", CLAPPIA_ZERO]   # V7: + the two ELN check summaries


def test_review_summary_codes_file(monkeypatch, capsys, tmp_path, allowlist):
    f = tmp_path / "codes.txt"
    f.write_text("O459E6\n# comment\nX1X1\n", encoding="utf-8")
    eln_log(monkeypatch)
    assert cli.main(["review-summary", "--profile", "crams", "--codes", str(f)]) == 0
    out = capsys.readouterr().out
    assert "O459E6" in out and "X1X1" in out and out.count("no entries") == 2
    assert "O459E6" in [ln.split()[0] for ln in out.splitlines() if "(not allow-listed)" not in ln and ln.strip()]


def test_review_summary_refuses_bad_codes_and_the_test_profile(monkeypatch, capsys, tmp_path):
    f = tmp_path / "codes.txt"
    f.write_text("o459e7\n", encoding="utf-8")
    assert cli.main(["review-summary", "--profile", "crams", "--codes", str(f)]) == 2
    assert "invalid project code" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["review-summary", "--project", "O459E7"])


def test_review_summary_unreachable_exits_1(monkeypatch, capsys):
    eln_log(monkeypatch, fail=urllib.error.URLError("down"))
    assert cli.main(["review-summary", "--profile", "crams", "--project", "O459E7"]) == 1
    assert UNREACHABLE_TEXT in capsys.readouterr().out


def test_review_summary_with_an_older_eln_api(monkeypatch, capsys):
    eln_log(monkeypatch, rows={"O459E7": {"open": 1, "closed": 4}}, old=True)
    assert cli.main(["review-summary", "--profile", "crams", "--project", "O459E7"]) == 0
    out = capsys.readouterr().out
    assert OLD_API_TEXT in out and out.splitlines()[1].split()[:5] == ["O459E7", "-", "-", "-", "-"]


# ---------------------------------------------------------------- ELN call counter
def test_eln_calls_are_counted_apart_and_printed_before_the_clappia_line(monkeypatch, capsys):
    eln_log(monkeypatch)
    cli.main(["review-summary", "--profile", "crams", "--project", "O459E7"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2] == ELN_LINE + "3" and lines[-1].startswith("Clappia API calls this run: ")   # V7: + 2


def test_status_counts_the_eln_calls_for_one_project(world, monkeypatch):
    eln.reset_eln_count()
    status(g3(world), "P1")
    assert eln.eln_count() == 3   # the review summary; V7: + the dev-check and norms summaries
