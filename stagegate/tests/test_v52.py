"""V5.2 (24 Dec, field facts read in the Clappia designer): evidence_url holds only the source record's link, L-7 is
never ticked, Process Design / Sourcing Readiness / 4. Pilot v2 field IDs and options, the Project Tracker values,
and multi-file backfill keys (inner strings joined with "||", confirmed on ZCC64374687 24 Dec). Offline: LiveFake + the conftest block."""
import io
from types import SimpleNamespace

import pytest

import test_crams as tc
from stagegate import crams, evidence
from stagegate.backfill import key_for, plan_record
from stagegate.inject import EXIT_OK
from stagegate.profiles import (CHECKLIST, DEV_TYPES, PD_FIELDS, PILOT, PROCESS_DESIGN, PROJECT_QUERY,
                                PROJECT_TRACKER, RD_UPDATE, SELECT_FIELDS, SOURCING, SR_STAGES, GuardedWriter,
                                WriteRefused, record_url, write_problems)
from stagegate.inject import to_payload
from stagegate.review_log import Counts
from test_baseline_v4 import pt, world  # noqa: F401  (world is a fixture)
from test_v5 import REF1, REF2, OLD1, bf, g3, pd_rec, raw, rd_world, rule, status, switches

REF3 = "COV908887-PRO965413-1798015097903-6def0000000000000000/third.pdf"
LINK = "https://covvalent.clappia.com/app/"


# ---------------------------------------------------------------- 1. evidence_url: a link only
def test_record_url_is_the_clappia_submission_link():
    assert record_url(PROCESS_DESIGN, "PD1") == "https://covvalent.clappia.com/app/QPG427984/submissions/PD1"
    assert record_url(PROCESS_DESIGN, "") == ""


@pytest.mark.parametrize("val", ["pfd_ack_sign signed", "", "http://x/y", "www.clappia.com", ["text"]])
def test_evidence_url_refuses_anything_but_an_https_link(val):
    probs = write_problems("engine", "edit", CHECKLIST, {"evidence_url": val})
    assert any("evidence_url takes only a link" in p for p in probs)
    with pytest.raises(WriteRefused):
        GuardedWriter(tc.LiveFake(), "engine").check("edit", CHECKLIST, {"evidence_url": val})


def test_evidence_url_accepts_the_record_link():
    assert write_problems("engine", "edit", CHECKLIST, {"evidence_url": record_url(PILOT, "PL1")}) == []


def full_pd(**over):
    vals = dict(pdr_status="Approved", pdr_approved_date="2026-12-20", pdr_rd_sign="a.png", pdr_pe_sign="b.png",
                pfd_ack_sign="c.png", pfd_ack_date="2026-12-21", close_pe_sign="d.png", close_rd_sign="e.png",
                **{f: REF1 for f in ("pd_opt_report", "pd_stability", "pd_dsc_rc", "pd_mass_balance", "pd_solvent_rec",
                                     "tech_trans_1", "closure_re")})
    return pd_rec(**{**vals, **over})


def pilot_rec(sid, y, r, c, pc="P1"):
    return {"submissionId": sid, "submissionFieldValues": {"project_co": [pc], "batch_yield": y,
                                                           "batch_recovery": r, "batch_coa": c}}


def test_every_closure_link_points_at_its_source_record():
    pd_ = [{**full_pd(), "submissionId": "PD1"}]
    sr = [{"submissionId": "SR1", "submissionFieldValues": {"rm_stage": ["Pilot"], "rm_coa_status": ["Pass"],
                                                            "rm_qc_sign": ["q"]}}]
    pilot = [pilot_rec("PL0", [None], [None], [None]), pilot_rec("PL1", ["80", "81", "82"], ["90"] * 3, ["c"] * 3)]
    ptr = raw(sid="PT1", budget_pilot_file="b.pdf", pm_sign_pilot="s.png", pm_sign_pilot_date=None)
    r = evidence.g3_evidence(ptr, pd_, sr, pilot, io.StringIO())
    for item in ("P-2", "P-4", "P-6", "GATE-2"):
        assert r[item].url == LINK + "QPG427984/submissions/PD1"
    assert r["P-7"].url == LINK + "PRO634792/submissions/PT1"
    assert r["P-8"].url == LINK + "CVB534684/submissions/SR1"
    assert r["P-9"].url == LINK + "LAB467963/submissions/PL1"          # the first record WITH batch rows
    assert all(c.url.startswith("https://") for c in r.values() if c.url)


def test_g1_09_links_the_approved_rd_update_record():
    ptr = raw(budget_sample_file="b.pdf", pm_sign_sample="s.png", pm_sign_sample_date=None)
    rd = [raw(sid="RD0", norms_status="Pending"), raw(sid="RD1", norms_status="Approved", norms_sign_date=None)]
    c = evidence.g1_09(ptr, rd, io.StringIO())
    assert c.closed is True and c.url == LINK + "PRO965413/submissions/RD1"
    assert evidence.g1_09(ptr, rd[:1], io.StringIO()).url == ""


def g3_full(world):
    fake = g3(world)
    fake.seed(PROCESS_DESIGN, full_pd()["submissionFieldValues"], "PD1")
    fake.seed(PILOT, pilot_rec("x", ["80", "81", "82"], ["90", "91", "92"], ["c1", "c2", "c3"])["submissionFieldValues"],
              "PL1")
    return fake


def test_status_writes_only_https_links_to_evidence_url(world, monkeypatch):
    switches(monkeypatch, CHECKLIST_EDITS_LIVE=True)
    fake = g3_full(world)
    code, out = status(fake, "P1")
    urls = [e["data"]["evidence_url"] for e in fake.edits(CHECKLIST) if "evidence_url" in e["data"]]
    assert code == EXIT_OK and len(urls) >= 5                            # P-2, P-4, P-6, GATE-2, P-9
    assert all(u.startswith("https://") for u in urls)
    assert set(urls) == {LINK + "QPG427984/submissions/PD1", LINK + "LAB467963/submissions/PL1"}
    assert "evidence P-9: manual; 3 batch(es), yield 80-82 (spread 2), recovery 90-92, CoA 3/3 present; link " \
           + LINK + "LAB467963/submissions/PL1" in out                    # the text stays in the status output


def test_no_link_no_evidence_edit():
    rec = {"base_item_id": "P-6", "item_id": "P-6", "gate": "G3", "source": "Core template", "item_class": "Standard",
           "idempotency_key": "K", "evidence_url": "", "ticked": ""}
    st = SimpleNamespace(records=[rec], sids={"K": "C1"})
    assert crams.checklist_edits(st, "G3", {"P-6": evidence.Closure(True, "pfd_ack_sign signed")}) == []


# ---------------------------------------------------------------- 2. L-7 is never ticked
def l7(**over):
    rec = {"base_item_id": "L-7", "item_id": "L-7", "gate": "G2", "source": "Core template", "item_class": "Standard",
           "idempotency_key": "K7", "evidence_url": "", "ticked": "", **over}
    return SimpleNamespace(records=[rec], sids={"K7": "C7"})


def test_l7_gets_its_link_but_is_never_ticked():
    c = evidence.Closure(True, "costing done", url=record_url(RD_UPDATE, "RD1"))
    [(iid, _, edit)] = crams.checklist_edits(l7(), "G2", {"L-7": c})
    assert iid == "L-7" and edit == {"evidence_url": record_url(RD_UPDATE, "RD1")}
    assert crams.checklist_edits(l7(evidence_url=record_url(RD_UPDATE, "RD1")), "G2", {"L-7": c}) == []


def test_the_writer_refuses_ticking_l7():
    probs = write_problems("engine", "create", CHECKLIST, {"item_id": "L-7", "ticked": ["Yes"]})
    assert any("L-7 is never ticked" in p for p in probs)


def test_checklist_edits_switch_stays_off():
    assert crams._library().settings["CHECKLIST_EDITS_LIVE"] is False


# ---------------------------------------------------------------- 3. Process Design v2
def test_pd_field_map_v52():
    assert PD_FIELDS["norms_result"] == "eln_norms_"                     # V6: P-3 reads the ELN norms check (B8)
    for f in ("pdr_open_comments", "pdr_review_rounds", "close_pe_sign", "close_rd_sign"):
        assert PD_FIELDS[f] == f
    assert not {"open_review_entries", "tt_sign_pd", "tt_sign_rd", "tt_sign_em"} & set(PD_FIELDS)


def test_p5_is_manual_without_the_review_log_and_shows_the_review_fields():
    """V6: P-5 is decided by the ELN review log; without it, manual, with the PDR review fields after."""
    r = evidence.g3_evidence(raw(), [full_pd(pdr_review_rounds="2", pdr_open_comments="Check\nDSC  again")], [], [],
                             io.StringIO())
    assert r["P-5"].manual and not r["P-5"].ready
    assert r["P-5"].evidence == ("ELN review log unreachable; pdr_review_rounds 2; "
                                 "pdr_open_comments 'Check DSC again'")
    assert r["P-3"].manual and r["P-3"].evidence == evidence.NOT_AVAILABLE   # V6: eln_norms_ is a v2 field


@pytest.mark.parametrize("st,ready", [("Draft", False), ("In review", False), ("Approved", True), (None, False)])
def test_p4_ready_only_when_approved(st, ready):
    r = evidence.g3_evidence(raw(), [full_pd(pdr_status=st)], [], [], io.StringIO(), review=Counts())
    assert r["P-4"].manual and r["P-4"].ready is ready                   # V6: no PDR query open (none at all)
    assert "pdr_rd_sign signed; pdr_pe_sign signed" in r["P-4"].evidence


@pytest.mark.parametrize("empty", ["tech_trans_1", "closure_re", "close_pe_sign", "close_rd_sign"])
def test_gate2_needs_both_reports_and_both_close_signatures(empty):
    r = evidence.g3_evidence(raw(), [full_pd(**{empty: None})], [], [], io.StringIO())
    assert r["GATE-2"].manual and not r["GATE-2"].ready
    assert r["GATE-2"].evidence.endswith("; EM sign-off not captured in Clappia")


def test_gate2_ready_with_all_four():
    r = evidence.g3_evidence(raw(), [full_pd()], [], [], io.StringIO())
    assert r["GATE-2"].manual and r["GATE-2"].ready
    assert r["GATE-2"].evidence == ("tech_trans_1 (Tech transfer report) filled; closure_re (Closure Report) filled; "
                                    "close_pe_sign (PE sign-off) signed; close_rd_sign (R&D sign-off) signed; "
                                    "EM sign-off not captured in Clappia")


# ---------------------------------------------------------------- 4. Sourcing Readiness options
def test_sr_stage_options_are_exact():
    assert [s for s, _, _ in SR_STAGES] == ["Lab sample", "Pilot", "Commercial"]
    rec = raw(rm_stage=["Lab sample", "Commercial", "Lab", "lab sample", "Pilot"],
              rm_coa_status=["Pass", "Pass", "Pass", "Pass", "Pending"], rm_qc_sign=["q"] * 5)
    s = evidence.sourcing(rec)
    assert s.summary == "Lab 1/1 · Pilot 0/1 · Comm 1/1 · unknown stage 2"
    assert s.ready == {"sr_ready_lab": "Yes", "sr_ready_pilot": "No", "sr_ready_comm": "Yes"}


def test_sr_coa_fail_and_missing_qc_do_not_pass():
    rec = raw(rm_stage=["Pilot", "Pilot"], rm_coa_status=["Fail", "Pass"], rm_qc_sign=["q", None])
    assert evidence.sourcing(rec).summary == "Pilot 0/2"


def test_sr_ready_values_are_the_dropdown_options():
    assert set(SELECT_FIELDS[SOURCING]) == {"sr_ready_lab", "sr_ready_pilot", "sr_ready_comm"}
    s = evidence.sourcing(raw(rm_stage=["Pilot"], rm_coa_status=["Pass"], rm_qc_sign=["q"]))
    p = to_payload(s.wanted(), SELECT_FIELDS[SOURCING])
    assert p["sr_ready_pilot"] == ["Yes"] and p["sr_ready_lab"] == ["No"] and isinstance(p["sr_lines_pass"], str)


# ---------------------------------------------------------------- 5. P-9 from the 4. Pilot batch rows
def test_p9_counts_batches_across_records():
    pilot = [pilot_rec("PL1", ["80", None], ["90", "88"], ["c", None]),
             pilot_rec("PL2", ["85"], [None], [None])]
    c = evidence.g3_evidence(raw(), [], [], pilot, io.StringIO())["P-9"]
    assert c.evidence == "3 batch(es), yield 80-85 (spread 5), recovery 88-90, CoA 1/3 present"
    assert c.ready and c.manual and c.url == LINK + "LAB467963/submissions/PL1"


def test_p9_fewer_than_three_and_none():
    c = evidence.g3_evidence(raw(), [], [], [pilot_rec("PL1", ["80"], ["90"], ["c"])], io.StringIO())["P-9"]
    assert not c.ready and c.evidence.endswith("CoA 1/1 present; FEWER THAN 3 BATCHES")
    c = evidence.g3_evidence(raw(), [], [], [], io.StringIO())["P-9"]
    assert c.evidence == "no pilot batches recorded (no Pilot record); FEWER THAN 3 BATCHES" and c.url == ""


def test_p9_until_the_pilot_fields_exist_is_manual():
    c = evidence.g3_evidence(raw(), [], [], [raw(batch_yield=["80"])], io.StringIO())["P-9"]
    assert c.evidence == evidence.NOT_BUILT


# ---------------------------------------------------------------- 6. Project Tracker values
def test_pt_values_written_are_the_dropdown_options(world):
    assert DEV_TYPES == ("Development", "Familiarization")
    fake = g3(world, sg_g3_ready=None, dev_type=None, sg_chemist_baseline=None)
    fake.seed(PROJECT_QUERY, {"project_co": "P1", "dev_fam": "Familiarization"}, "PQ1")
    code, out = status(fake, "P1")
    data = {}
    for e in fake.edits(PROJECT_TRACKER):
        data.update(e["data"])
    assert code == EXIT_OK
    assert data["dev_type"] == ["Familiarization"] and data["sg_g3_ready"] == ["No"]
    assert data["sg_chemist_baseline"] == tc.A                           # text, not a list
    assert pt(fake, "P1")["sg_g3_ready"] == "No"


@pytest.mark.parametrize("fam", ["Development", "Familiarization"])
def test_dev_type_is_copied_exactly(world, fam):
    fake = g3(world, dev_type=None)
    fake.seed(PROJECT_QUERY, {"project_co": "P1", "dev_fam": fam}, "PQ1")
    status(fake, "P1")
    assert pt(fake, "P1")["dev_type"] == fam


def test_dev_type_not_sure_is_left_alone(world):
    fake = g3(world, dev_type=None)
    fake.seed(PROJECT_QUERY, {"project_co": "P1", "dev_fam": "Not sure"}, "PQ1")
    status(fake, "P1")
    assert not pt(fake, "P1").get("dev_type")


# ---------------------------------------------------------------- 7. multi-file backfill keys ("||", confirmed)
# ZCC64374687 (O459E7), R&D v2, 24 Dec: the flag the workflow wrote for a norms field with two files (Clappia UI).
ZCC_TWO = ("COV908887-PRO965413-1798015097901-464mda8dn5hi00000000/TEST_O459E7_RM_norms_v1.txt",
           "COV908887-PRO965413-omicig1475ne0000000/NoteGPT_Transcript_NextGen_2026_Advancements_in_Advanced_Materials,"
           "_Battery_&_Semiconductor_Chemistries.txt")
ZCC_TWO_FLAG = ("vCOV908887-PRO965413-1798015097901-464mda8dn5hi00000000/TEST_O459E7_RM_norms_v1.txt||COV908887-"
                "PRO965413-omicig1475ne0000000/NoteGPT_Transcript_NextGen_2026_Advancements_in_Advanced_Materials,"
                "_Battery_&_Semiconductor_Chemistries.txt")


def test_two_file_key_matches_the_flag_the_v2_workflow_wrote_on_zcc64374687():
    r = rule(RD_UPDATE, "sg_norms_email_sent")
    key, why, shape = key_for(r, raw(rm_norms_f=[list(ZCC_TWO)]))
    assert (key, why, shape) == (ZCC_TWO_FLAG, "", "multi")
    assert ",_Battery_&_" in key                                          # "," and "&" in the name kept as they are


def test_two_files_join_with_double_bar():
    r = rule(RD_UPDATE, "sg_norms_email_sent")
    assert key_for(r, raw(rm_norms_f=[[REF1, REF2]])) == ("v" + REF1 + "||" + REF2, "", "multi")
    assert key_for(r, raw(rm_norms_f=[[REF1], [REF2]]))[0] == "v" + REF1 + "||" + REF2


def test_three_files_join_with_double_bars():
    r = rule(RD_UPDATE, "sg_norms_email_sent")
    assert key_for(r, raw(rm_norms_f=[[REF1, REF2, REF3]])) == ("v" + "||".join((REF1, REF2, REF3)), "", "multi")


def test_multi_file_with_old_shape_items_is_still_multi():
    r = rule(RD_UPDATE, "sg_norms_email_sent")
    assert key_for(r, raw(rm_norms_f=[[OLD1, REF1]])) == ("v" + OLD1 + "||" + REF1, "", "multi")


def test_two_part_key_with_a_multi_file_part():
    r = rule(RD_UPDATE, "sg_goahead_sent")
    assert key_for(r, raw(give_goahe="Yes", paper_cost=[[REF1, REF2]], final_cost_2=[[REF3]])) == \
        ("v" + REF1 + "||" + REF2 + REF3, "", "multi")                   # parts still concatenate with nothing between


@pytest.mark.parametrize("files", [[[REF1, "COV908887-PRO965413-1-ab/x%20y.pdf"]],
                                   [["COV908887-PRO965413-1-ab/x%20y.pdf", REF1, REF2]]])
def test_a_percent_anywhere_still_skips(files):
    key, why, _ = key_for(rule(RD_UPDATE, "sg_norms_email_sent"), raw(rm_norms_f=files))
    assert key is None and why.startswith("rm_norms_f has a percent-encoded name")


def test_an_unmatched_item_among_several_skips():
    key, why, _ = key_for(rule(RD_UPDATE, "sg_norms_email_sent"), raw(rm_norms_f=[[REF1, "report.pdf"]]))
    assert key is None and why.startswith("rm_norms_f does not match the reference shape")


def test_plan_record_counts_the_files():
    rec = rd_world(("R1", {"project_co": "P1", "rm_norms_f": [[REF1, REF2, REF3]]})).rec(RD_UPDATE, "R1")
    p = plan_record(RD_UPDATE, rec)
    assert p.multi and p.shapes == {"sg_norms_email_sent": "multi"} and p.files == {"sg_norms_email_sent": 3}


def test_summary_column_list_and_multi_file_candidate(allowlist):
    fake = rd_world(("R1", {"project_co": "P1", "rm_norms_f": [[REF1, REF2]], "$st": "RMC Approved"}),
                    ("R2", {"project_co": "P2", "rm_norms_f": [[REF2, REF1, REF3]]}),
                    ("R3", {"project_co": "P3", "rm_norms_f": [[OLD1]]}),
                    ("R4", {"project_co": "P4", "rm_norms_f": [[REF1]]}))
    code, out = bf(fake, allowlist, app="rd")
    assert code == EXIT_OK and len(fake.calls) == 1
    assert "  flags (all records)      new-shape  old-shape  multi-file  other" in out
    assert "    sg_norms_email_sent            1          1           2      0" in out
    assert '  multi-file keys: 2 flag(s), inner strings joined with "||"' in out
    assert "    sg_norms_email_sent    P1        R1            2" in out
    assert "    sg_norms_email_sent    P2        R2            3" in out
    assert "multi-file key: sg_norms_email_sent (2 files)" in out       # the record row
    assert "  candidate: P3        R3            old-shape key: sg_norms_email_sent" in out
    # R1 runs approval_1 (RMC Approved): R2 is the first multi-file record with no side-effect branch
    assert "  multi-file candidate: P2        R2            multi-file key: sg_norms_email_sent " \
           "(3 files)" in out


def test_multi_file_candidate_none_is_said(allowlist):
    fake = rd_world(("R1", {"project_co": "P1", "rm_norms_f": [[REF1, REF2]], "$st": "RMC Approved"}))
    code, out = bf(fake, allowlist, app="rd")
    assert "First live step: backfill-flags --app rd --record" in out
    assert "  multi-file candidate: none (every multi-file record runs a side-effect branch)" in out
    assert "  candidate: " not in out                                    # no old-shape key at all


def test_old_shape_candidates_skip_records_with_a_multi_file_key(allowlist):
    fake = rd_world(("R1", {"project_co": "P1", "rm_norms_f": [[OLD1]], "paper_cost": [[REF1, REF2]],
                            "give_goahe": "Yes", "final_cost_2": None, "sg_goahead_sent": None}))
    code, out = bf(fake, allowlist, app="rd")
    assert "  candidate: none (no old-shape record without a multi-file key" in out
    assert "  multi-file candidate: P1        R1" in out
