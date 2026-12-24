"""Ticket V5 (+ addendum A-E): Lab Scale write, G1-09 rule, familiarization variant, chemist-change Note, G3 template,
auto-evidence, Sourcing Readiness, pilot start guard, backfill-flags, dates and v2 "not available yet".
Offline: LiveFake (test_crams) + the conftest network block."""
import dataclasses
import io
from datetime import date

import pytest
import yaml

import test_crams as tc
from stagegate.review_log import Counts
from stagegate import backfill, crams, evidence, fields
from stagegate.backfill import BROKEN_KEY, RULES, key_for, plan_record, run_backfill
from stagegate.clappia import ClappiaClient, ClappiaError
from stagegate.crams import missing_option
from stagegate.engine import Item
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED
from stagegate.engine import DATA_DIR
from stagegate.profiles import (CHECKLIST, LAB_SCALE, PILOT, PROCESS_DESIGN, PROJECT_QUERY, PROJECT_TRACKER,
                                RD_UPDATE, SOURCING, GuardedWriter, WriteRefused, next_cleared)
from test_baseline_v4 import enabled, project, pt, run, world  # noqa: F401  (world is a fixture)

REF1 = "COV908887-PRO965413-1798015097901-464mda8dn5hi00000000/report.pdf"
REF2 = "COV908887-PRO965413-1798015097902-5abc0000000000000000/cost.xlsx"
OTHER = "someone.else@covvalent.com"


def raw(**vals):
    return {"submissionId": vals.pop("sid", "S1"),
            "submissionFieldValues": {k: (v if isinstance(v, list) else [v]) for k, v in vals.items()}}


def rd_raw(status_, **vals):
    """An R&D Update record shaped like the API's: the submission status ({$status}) outside submissionFieldValues."""
    rec = raw(**vals)
    if status_ is not None:
        rec["status"] = status_
    return rec


def status(fake, pc, **kw):
    return tc.call(crams.run_status, fake, pc, **kw)


def switches(monkeypatch, **on):
    """Turn settings.yaml switches on for one test (crams._library is read at the start of every command)."""
    orig = crams._library

    def lib():
        lb = orig()
        return dataclasses.replace(lb, settings={**lb.settings, **on})
    monkeypatch.setattr(crams, "_library", lib)


# ---------------------------------------------------------------- dates (E1) and v2 fields
@pytest.mark.parametrize("s,d", [("2026-12-24", date(2026, 12, 24)), ("24-12-2026", date(2026, 12, 24)),
                                 ("2026-12-24 10:30", date(2026, 12, 24)), ("24-12-2026T10:30", date(2026, 12, 24)),
                                 ("", None), (None, None), ("31-02-2026", None), ("2026-12-245", None), ("x", None)])
def test_dates_read_both_formats(s, d):
    assert fields.parse_date(s) == d


def test_dates_are_written_iso_only():
    assert fields.iso_date(fields.parse_date("05-01-2027")) == "2027-01-05"


def test_not_available_is_logged_once_per_app_and_field():
    fields.reset_not_available()
    out, na = io.StringIO(), fields.NotAvailable()
    rec = raw(dev_type=None)
    want = {"dev_type": 1, "sg_g3_ready": 2, "traffic_light": 3}     # traffic_light: v1, missing = empty
    assert na.drop("Project Tracker", rec, want, out) == {"dev_type": 1, "traffic_light": 3}
    na.drop("Project Tracker", rec, {"sg_g3_ready": 3}, out)
    na.drop("Sourcing Readiness", rec, {"sr_lines_pass": 3}, out)
    assert out.getvalue().count("Project Tracker sg_g3_ready: not available yet") == 1
    assert out.getvalue().count("Sourcing Readiness sr_lines_pass: not available yet") == 1


def test_v2_live_apps_make_v2_fields_available_on_old_records():
    rec = raw(code_proj="P1")
    fields.reset_not_available()
    assert not fields.available("Project Tracker", rec, "sg_g3_ready")
    assert fields.available("Project Tracker", rec, "traffic_light")         # v1 field
    fields.reset_not_available(["Project Tracker"])
    assert fields.available("Project Tracker", rec, "sg_g3_ready")
    assert not fields.available("Pilot", rec, "batch_yield")
    fields.reset_not_available()


def test_shipped_settings_list_no_v2_app_yet():
    assert crams._library().settings["V2_LIVE_APPS"] == []


# ---------------------------------------------------------------- Lab Scale (ticket #1)
LS = {"sg_enabled": "No", "checkpoint_status": None, "sg_l8_ok": None, "send_to_pd": None, "order_plac": None,
      "rm_deliver": None}


def g2(world, **ls):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    enabled(fake, "P1")
    fake.seed(LAB_SCALE, {"project_fo": "P1", **LS, **ls}, "LS1")
    return fake


def test_lab_scale_changed_values_are_written_then_nothing(world):
    fake = g2(world)
    code, out = status(fake, "P1")
    assert code == EXIT_OK
    [e] = fake.edits(LAB_SCALE)
    assert e["data"]["sg_enabled"] == ["Yes"] and e["data"]["sg_l8_ok"] == ["No"]           # at G2: L-8 still open
    assert e["data"]["checkpoint_status"].startswith("No")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and len(fake.edits(LAB_SCALE)) == 1 and "skipped      Lab Scale LS1  -- no change" in out


@pytest.mark.parametrize("ls,why", [({"send_to_pd": "Yes"}, "send_to_pd = 'Yes'"),
                                    ({"order_plac": "2026-12-01"}, "order_plac = '2026-12-01'"),
                                    ({"rm_deliver": "01-12-2026"}, "rm_deliver = '01-12-2026'")])
def test_lab_scale_safety_rule_skips_a_record_whose_workflow_would_refire(world, ls, why):
    fake = g2(world, **ls)
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(LAB_SCALE) == []
    assert f"skipped      Lab Scale LS1  -- Lab Scale workflow would re-fire ({why}); not written" in out


@pytest.mark.parametrize("on", [False, True])
def test_lab_scale_send_to_supply_is_always_skipped(world, monkeypatch, on):
    """V5.1: branches if / if_6 recreate the Supply task on every edit; no fire-once flag, so the switch does not lift it."""
    switches(monkeypatch, LABSCALE_FIRE_ONCE_LIVE=on)
    fake = g2(world, send_to_su="Yes")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(LAB_SCALE) == []
    assert "skipped      Lab Scale LS1  -- Lab Scale workflow would re-fire (Send to Supply = Yes); not written" in out


def test_lab_scale_fire_once_switch_lifts_the_safety_rule(world, monkeypatch):
    switches(monkeypatch, LABSCALE_FIRE_ONCE_LIVE=True)
    fake = g2(world, send_to_pd="Yes")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and len(fake.edits(LAB_SCALE)) == 1


def test_lab_scale_fields_missing_from_an_old_record_are_empty_and_written(world):
    """Clappia leaves out fields added after a record was last saved: a missing v1 field is empty, not "v2"."""
    fake = g2(world)
    for f in ("checkpoint_status", "sg_l8_ok", "send_to_pd", "order_plac", "rm_deliver"):
        del fake.rec(LAB_SCALE, "LS1")["submissionFieldValues"][f]
    code, out = status(fake, "P1")
    [e] = fake.edits(LAB_SCALE)
    assert code == EXIT_OK and set(e["data"]) == {"sg_enabled", "checkpoint_status", "sg_l8_ok"}
    assert "note: Lab Scale" not in out


def test_v2_live_project_tracker_writes_the_chemist_baseline_on_an_old_record(world, monkeypatch):
    switches(monkeypatch, V2_LIVE_APPS=["Project Tracker"])
    fake = world(project("P1", "Lab Sample"))                            # no sg_chemist_baseline on the record
    run(fake)
    enabled(fake, "P1")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and pt(fake, "P1")["sg_chemist_baseline"] == tc.A


def test_project_query_is_still_never_written(world):
    fake = g2(world)
    fake.seed(PROJECT_QUERY, {"project_co": "P1", "sg_enabled": "No", "sg_cleared_stage": None}, "PQ1")
    status(fake, "P1")
    assert fake.edits(PROJECT_QUERY) == []
    with pytest.raises(WriteRefused):
        GuardedWriter(None, "engine").check("edit", PROJECT_QUERY, {"sg_enabled": ["Yes"]})


# ---------------------------------------------------------------- G1-09 (ticket #2)
def pt_g1(**v):
    return raw(budget_sample_file=v.get("budget", REF1), pm_sign_sample=v.get("sign", "sig.png"),
               pm_sign_sample_date=v.get("date", "24-12-2026"))


def rd(status_="Approved"):
    return [raw(norms_status=status_, norms_sign_date="2026-12-20")]


def test_g1_09_closes_only_when_all_three_hold():
    c = evidence.g1_09(pt_g1(), rd())
    assert c.closed is True and "Approved 2026-12-20" in c.evidence and "signed 2026-12-24" in c.evidence


@pytest.mark.parametrize("pt_,rd_", [(pt_g1(), rd("Pending")), (pt_g1(), []), (pt_g1(budget=None), rd()),
                                     (pt_g1(sign=None), rd())])
def test_g1_09_stays_open_when_one_condition_fails(pt_, rd_):
    assert evidence.g1_09(pt_, rd_).closed is False


def test_g1_09_is_manual_while_the_fields_do_not_exist():
    assert evidence.g1_09(raw(code_proj="P1"), rd(), io.StringIO()).closed is None
    assert evidence.g1_09(pt_g1(), [raw(status="RMC Approval")], io.StringIO()).closed is None


def test_g1_09_counts_as_open_even_if_ticked_while_the_source_says_not_done():
    recs = [{"item_id": "G1-09", "source": "Core template", "item_class": "Standard", "item_status": "Done"}]
    assert crams.apply_closures(recs, {"G1-09": evidence.Closure(False, "x")})[0]["item_status"] == "Open"
    assert crams.apply_closures(recs, {"G1-09": evidence.Closure(None, "x")})[0]["item_status"] == "Done"


# ---------------------------------------------------------------- familiarization (ticket #3)
class _Lib:
    pass


def test_familiarization_drops_the_listed_g2_items(monkeypatch, tmp_path):
    fam = tmp_path / "fam.yaml"
    fam.write_text("drop: [L-9, L-5]\n", encoding="utf-8")
    monkeypatch.setattr(crams, "FAMILIARIZATION_PATH", fam)
    lib = crams._library()
    pm = {**{f: tc.A for f in ("sponsor_email", "project_lead_email", "rd_lead_email", "chemist_email",
                                "analytical_lead_email", "procurement_email", "process_lead_email")},
          "project_code": "P1", "dev_type": "Familiarization"}
    items, dropped = crams.core_items(pm, lib, "G2")
    assert dropped == ["L-5", "L-9"] and len(items) == 15
    assert len(crams.core_items({**pm, "dev_type": "New development"}, lib, "G2")[0]) == 17
    assert len(crams.core_items(pm, lib, "G1")[0]) == 13                    # G2 only


def test_shipped_familiarization_list_is_empty_so_g2_is_full():
    assert crams.familiarization_drop() == frozenset()


# ---------------------------------------------------------------- chemist change (ticket #4, V5.1)
def c0_0b(fake):
    return [c for c in fake.creates(CHECKLIST) if c["data"]["item_id"] == "C0-0b"]


def chemist_world(world):
    fake = world(project("P1", "Lab Sample", sg_chemist_baseline=None))
    run(fake)
    enabled(fake, "P1")
    return fake


def set_chemist(fake, email):
    fake.rec(PROJECT_TRACKER, "PT-P1")["submissionFieldValues"]["chemist_email"] = [email]


def test_chemist_change_creates_one_note_then_the_baseline_follows(world):
    fake = chemist_world(world)
    assert pt(fake, "P1")["sg_chemist_baseline"] == tc.A                 # baseline fills it once
    code, out = status(fake, "P1")
    assert code == EXIT_OK and c0_0b(fake) == []                         # no change: no Note
    set_chemist(fake, OTHER)
    code, out = status(fake, "P1")
    [note] = c0_0b(fake)
    assert code == EXIT_OK and note["data"]["item_class"] == ["Note"]
    assert note["data"]["item_title"] == f"Chemist changed from {tc.A} to {OTHER}"
    assert note["data"]["idempotency_key"] == f"P1|G2|C0-0b|{tc.A.casefold()}>{OTHER}"
    assert pt(fake, "P1")["sg_chemist_baseline"] == OTHER               # V5.1: follows after the Note
    status(fake, "P1")
    assert len(c0_0b(fake)) == 1                                         # re-run: no duplicate
    set_chemist(fake, tc.A)                                              # changed back: a second Note, new key
    status(fake, "P1")
    assert [n["data"]["idempotency_key"] for n in c0_0b(fake)][1] == f"P1|G2|C0-0b|{OTHER}>{tc.A.casefold()}"
    assert pt(fake, "P1")["sg_chemist_baseline"] == tc.A


def test_chemist_dry_run_shows_the_baseline_move_and_writes_nothing(world):
    fake = chemist_world(world)
    set_chemist(fake, OTHER)
    n = len(fake.writes())
    code, out = status(fake, "P1", dry_run=True)
    assert code == EXIT_OK and len(fake.writes()) == n
    assert "would create Checklist item P1|G2|C0-0b|" in out and f"sg_chemist_baseline={OTHER}" in out


def test_failed_chemist_note_keeps_the_baseline(world):
    fake = chemist_world(world)
    set_chemist(fake, OTHER)
    fake.fail[("/submissions/create", CHECKLIST)] = "HTTP 500: down"
    code, out = status(fake, "P1")
    assert code == EXIT_ERRORS and pt(fake, "P1")["sg_chemist_baseline"] == tc.A   # next run tries again


def test_chemist_note_waits_for_the_v2_field(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    enabled(fake, "P1")
    set_chemist(fake, OTHER)
    code, out = status(fake, "P1")
    assert code == EXIT_OK and c0_0b(fake) == []
    assert "Project Tracker sg_chemist_baseline: not available yet" in out


# ---------------------------------------------------------------- G3 template (ticket #6) and pilot guard (C)
def g3_doc():
    return yaml.safe_load((DATA_DIR / "g3_core.yaml").read_text(encoding="utf-8"))


def test_g3_template_items():
    items = g3_doc()["items"]
    assert [i["id"] for i in items] == [f"P-{n}" for n in range(1, 11)] + ["GATE-2"]
    assert sorted(i["id"] for i in items if i["class"] == "Critical") == ["GATE-2", "P-1", "P-4", "P-9"]
    assert [i["id"] for i in items if i["hard_stop"]] == ["P-1"]
    assert [i["id"] for i in items if i["checkpoint"] == "pre_pilot"] == ["P-1", "P-6", "P-7", "P-8"]


def g3(world, **changes):
    fake = world(project("P1", "Pilot Batch", **changes))
    run(fake)
    enabled(fake, "P1")
    return fake


def test_g3_status_red_and_pilot_may_not_start(world):
    fake = g3(world)
    code, out = status(fake, "P1")
    p = pt(fake, "P1")
    assert code == EXIT_OK and p["traffic_light"] == "Red" and p["sg_cleared_stage"] == "Pilot Batch"
    assert p["checkpoint_status"] == "No — pilot may not start; open: P-1, P-6, P-7, P-8"


def test_pilot_already_started_always_says_yes(world):
    fake = g3(world, pilot_ini_1="2026-12-01")
    assert pt(fake, "P1")["checkpoint_status"] == "Yes — pilot already started (baselined)"
    status(fake, "P1")
    assert pt(fake, "P1")["checkpoint_status"] == "Yes — pilot already started; open: P-1, P-6, P-7, P-8"


def test_open_gate_g3_is_idempotent(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    enabled(fake, "P1")
    code, out = tc.call(crams.run_open_gate, fake, "P1", "G3")
    assert code == EXIT_REFUSED and "G2 not passed" in out
    tc.close_gate(fake, "G2")
    fake.rec(PROJECT_TRACKER, "PT-P1")["submissionFieldValues"]["send_to_pilot"] = ["Yes"]
    for _ in range(2):
        code, out = tc.call(crams.run_open_gate, fake, "P1", "G3")
        assert code == EXIT_OK
    assert sum(1 for c in fake.creates(CHECKLIST) if c["data"]["gate"] == ["G3"]) == 11


def test_cleared_reaches_campaign_only_on_g3_green_and_never_moves_back():
    assert next_cleared("Pilot Batch", True, True, g3_green=False) == "Pilot Batch"
    assert next_cleared("Pilot Batch", True, True, g3_green=True) == "Campaign"
    assert next_cleared("Lab Sample", True, False, g3_green=True) == "Lab Sample"
    assert next_cleared("Campaign", True, True, g3_green=False) == "Campaign"


def test_missing_before_pilot_start_option_stops_creates():
    pre = Item(project_code="P1", gate="G3", item_id="P-1", source="Core template", item_title="x",
               acceptance_criterion="x", item_class="Critical", hard_stop=True, checkpoint="pre_pilot")
    assert missing_option(ClappiaError("HTTP 400: invalid option 'Before pilot start' for must_close"), pre)
    assert missing_option(ClappiaError("HTTP 400: bad value for checkpoint"), pre)
    assert not missing_option(ClappiaError("HTTP 500: timeout"), pre)
    assert not missing_option(ClappiaError("bad checkpoint"), dataclasses.replace(pre, checkpoint="gate"))


def test_baseline_stops_with_a_clear_message_when_the_option_is_missing(world):
    fake = world(project("P1", "Pilot Batch"))
    fake.fail[("/submissions/create", CHECKLIST)] = "HTTP 400: 'Before pilot start' is not an option of checkpoint"
    code, out, _ = run(fake)
    assert code == EXIT_ERRORS and 'dropdown has no option \'Before pilot start\'' in out
    assert len(fake.creates(CHECKLIST)) == 1                             # stopped after the first rejection


# ---------------------------------------------------------------- auto-evidence (ticket #7) and Sourcing (A)
def pd_rec(**v):
    base = {"project_fo_1": "P1", **{f: None for f in ("pdr_status", "pdr_approved_date", "pdr_rd_sign", "pdr_pe_sign",
                                                       "pfd_ack_sign", "pfd_ack_date", "pd_opt_report", "pd_stability",
                                                       "pd_dsc_rc", "pd_mass_balance", "pd_solvent_rec",
                                                       "tech_trans_1", "closure_re", "close_pe_sign",
                                                       "close_rd_sign", "pdr_open_comments", "pdr_review_rounds")}}
    return raw(**{**base, **v})


def test_g3_evidence_rules():
    pd_ = [pd_rec(pdr_status="Approved", pdr_rd_sign="a.png", pfd_ack_sign="b.png", pfd_ack_date="20-12-2026",
                  pd_opt_report=REF1, tech_trans_1=REF1)]
    pilot = [raw(batch_yield=["81.5", "83", "80"], batch_recovery=["90", "92", None], batch_coa=["c1", None, "c3"])]
    r = evidence.g3_evidence(raw(budget_pilot_file=None, pm_sign_pilot=None, pm_sign_pilot_date=None), pd_, [], pilot,
                             io.StringIO(), review=Counts())        # V6: P-4 also needs no PDR query open
    assert r["P-2"].closed is False and "present: pd_opt_report" in r["P-2"].evidence
    assert r["P-3"].manual and r["P-3"].evidence == evidence.NOT_AVAILABLE     # V6: eln_norms_ is a v2 field
    assert r["P-5"].closed is False and r["P-5"].evidence.startswith(evidence.NO_DEMO)   # V6: from the ELN log
    assert r["P-4"].manual and r["P-4"].ready and "pdr_rd_sign signed; pdr_pe_sign missing" in r["P-4"].evidence
    assert r["P-6"].closed is True and r["P-6"].evidence == "pfd_ack_sign signed 2026-12-20"
    assert r["GATE-2"].manual and not r["GATE-2"].ready and "closure_re (Closure Report) empty" in r["GATE-2"].evidence
    assert r["P-7"].closed is False and r["P-8"].closed is False
    assert "EM sign-off not captured in Clappia" in r["GATE-2"].evidence
    assert r["P-9"].ready and r["P-9"].evidence == "3 batch(es), yield 80-83 (spread 3), recovery 90-92, CoA 2/3 present"


def test_p9_flags_fewer_than_three_batches():
    r = evidence.g3_evidence(raw(), [], [], [raw(batch_yield=["80", "82"], batch_recovery=[None, None], batch_coa=[None, None])], io.StringIO())
    assert not r["P-9"].ready and r["P-9"].evidence.endswith("FEWER THAN 3 BATCHES")


def test_sourcing_summary_per_stage():
    rec = raw(rm_stage=["Lab sample", "Lab sample", "Pilot", "Pilot", None], rm_coa_status=["Pass", "Pass", "Pass", "Fail", None],
              rm_qc_sign=["q1", "q2", None, "q4", None])
    s = evidence.sourcing(rec)
    assert s.summary == "Lab 2/2 · Pilot 0/2"
    assert s.ready == {"sr_ready_lab": "Yes", "sr_ready_pilot": "No", "sr_ready_comm": "No"}
    assert evidence.sourcing(raw(rm_stage=[None], rm_coa_status=[None], rm_qc_sign=[None])).summary == "no RM lines"


def test_checklist_edits_are_listed_not_made_while_the_switch_is_off(world):
    fake = g3(world)
    fake.seed(PROCESS_DESIGN, pd_rec(pfd_ack_sign="b.png")["submissionFieldValues"], "PD1")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(CHECKLIST) == []
    assert "would edit   Checklist item P1|G3|P-6" in out and "CHECKLIST_EDITS_LIVE off: not written" in out


def test_checklist_edits_with_the_switch_on_write_evidence_and_tick(world, monkeypatch):
    switches(monkeypatch, CHECKLIST_EDITS_LIVE=True)
    fake = g3(world)
    fake.seed(PROCESS_DESIGN, pd_rec(pfd_ack_sign="b.png")["submissionFieldValues"], "PD1")
    code, out = status(fake, "P1")
    [e] = fake.edits(CHECKLIST)
    assert code == EXIT_OK and e["data"] == {"evidence_url": f"https://covvalent.clappia.com/app/{PROCESS_DESIGN}"
                                                              "/submissions/PD1", "ticked": ["Yes"]}
    status(fake, "P1")
    assert len(fake.edits(CHECKLIST)) == 1                               # never written twice


def test_sourcing_is_listed_not_written_while_the_switch_is_off(world):
    fake = g2(world)
    fake.seed(SOURCING, {"project_fo": "P1", "rm_stage": "Lab sample", "rm_coa_status": "Pass", "rm_qc_sign": "q",
                         "sr_lines_pass": None, "sr_ready_lab": None, "sr_ready_pilot": None, "sr_ready_comm": None},
              "SR1")
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.edits(SOURCING) == []
    assert "would update Sourcing Readiness SR1  -- sr_lines_pass=Lab 1/1" in out and "SOURCING_WRITES_LIVE off" in out


# ---------------------------------------------------------------- backfill-flags (addendum D, E; V5.1)
OLD1 = "COV908887-PRO965413-10cc5hmfd055a0000000/RMC_P440E01_(1).xlsx"          # old shape: no timestamp segment
OLD2 = "COV908887-SUP679507-19ehgm0agndha0000000/Paper cost P440E00 (final).pdf"  # other app code, spaces
# O459E7 (ZCC64374687), read 24 Dec: the API value, and the flags the v2 workflow wrote on 23 Dec (Clappia UI)
ZCC_NORMS = "COV908887-PRO965413-1798015097901-464mda8dn5hi00000000/TEST_O459E7_RM_norms_v1.txt"
ZCC_SIGN = "COV908887-PRO965413-1798015097901-5f0n9elbk3em00000000/SIG-20261223_172824a2m.jpeg"


def rule(app, flag):
    return next(r for r in RULES[app] if r.flag == flag)


def test_backfill_date_key_is_v_plus_iso():
    r = rule(LAB_SCALE, "rm_delivery_task")
    assert key_for(r, raw(order_plac="05-01-2027")) == ("v2027-01-05", "", "")
    assert key_for(r, raw(order_plac="2027-01-05")) == ("v2027-01-05", "", "")
    assert key_for(r, raw(order_plac=None)) == (None, "", "")


def test_backfill_keys_match_the_flags_the_v2_workflow_wrote_on_o459e7():
    rec = {"submissionId": "ZCC64374687", "submissionFieldValues": {
        "project_co": ["O459E7"], "rm_norms_f": [[ZCC_NORMS]], "norms_sign": [[ZCC_SIGN]],
        "sg_norms_email_sent": [None], "norms_sign_ref": [None]}}
    p = plan_record(RD_UPDATE, rec)
    assert p.write["sg_norms_email_sent"] == \
        "vCOV908887-PRO965413-1798015097901-464mda8dn5hi00000000/TEST_O459E7_RM_norms_v1.txt"
    assert p.write["norms_sign_ref"] == \
        "vCOV908887-PRO965413-1798015097901-5f0n9elbk3em00000000/SIG-20261223_172824a2m.jpeg"
    assert p.shapes == {"sg_norms_email_sent": "new", "norms_sign_ref": "new"} and not p.old_shape


def test_backfill_file_and_two_file_keys_and_shapes():
    assert key_for(rule(RD_UPDATE, "norms_sign_ref"), raw(norms_sign=[[REF1]])) == ("v" + REF1, "", "new")
    two = rule(RD_UPDATE, "sg_goahead_sent")
    assert key_for(two, raw(give_goahe="Yes", paper_cost=[[REF1]], final_cost_2=[[REF2]])) == \
        ("v" + REF1 + REF2, "", "new")
    assert key_for(two, raw(give_goahe="Yes", paper_cost=[[OLD2]], final_cost_2=[[OLD1]])) == \
        ("v" + OLD2 + OLD1, "", "old")                                   # old shape, other app, spaces, brackets
    assert key_for(two, raw(give_goahe="Yes", paper_cost=[[REF1]], final_cost_2=[[OLD1]]))[2] == "old"
    assert key_for(two, raw(give_goahe="Yes", paper_cost=REF1, final_cost_2=None)) == ("v" + REF1, "", "new")
    assert key_for(two, raw(give_goahe="No", paper_cost=REF1, final_cost_2=REF2)) == (None, "", "")


@pytest.mark.parametrize("val,why", [("COV1-PRO965413-1-ab/x%20y.pdf", "paper_cost has a percent-encoded name"),
                                     ("report.pdf", "paper_cost does not match the reference shape"),
                                     ("https://x/" + REF1, "paper_cost does not match the reference shape")])
def test_backfill_unmatched_file_key_is_skipped_and_said(val, why):
    r = rule(RD_UPDATE, "sg_goahead_sent")
    key, said, _ = key_for(r, raw(give_goahe="Yes", paper_cost=val, final_cost_2=None))
    assert key is None and said.startswith(why)
    assert repr(val)[:40] in said                                    # the table shows the value it saw


def test_backfill_missing_source_or_trigger_field_is_empty_not_skipped():
    two = rule(RD_UPDATE, "sg_goahead_sent")
    assert key_for(two, raw(paper_cost=REF1)) == (None, "", "")          # no give_goahe on the record: not sent
    assert key_for(two, raw(give_goahe="Yes", paper_cost=REF1)) == ("v" + REF1, "", "new")   # no final_cost_2
    p = plan_record(RD_UPDATE, raw(project_co="P1", give_goahe="Yes", paper_cost=REF1, sg_goahead_sent=None))
    assert p.write == {"sg_goahead_sent": "v" + REF1} and p.skip == []


def test_backfill_overwrites_only_empty_or_broken_keys():
    rec = raw(order_plac="2027-01-05", rm_deliver="2027-01-06", rm_delivery_task=BROKEN_KEY, rm_approval_sent="old",
              send_to_pd="No", process_wr=None, rmc_sheet=None, pd_docs_sent=None, project_fo="P1")
    p = plan_record(LAB_SCALE, rec)
    assert p.write == {"rm_delivery_task": "v2027-01-05"}
    assert p.skip == ["rm_approval_sent (holds a different value 'old'; not overwritten)"]


def test_backfill_flag_not_in_the_live_app_is_after_go_live():
    p = plan_record(PILOT, raw(project_co="P1", order_plac="2027-01-05", final_rm_d=None))
    assert p.later == {"rm_delivery_key": "v2027-01-05"} and p.write == {}


def test_backfill_pq_send_to_flags():
    p = plan_record(PROJECT_QUERY, raw(project_co="P1", send_to_rd="Yes", send_to_process="Yes", send_to_supp="No",
                                       sg_rd_sent=None, sg_process_sent=None, sg_supp_sent=None, sg_pdb_created=None))
    assert p.write == {"sg_rd_sent": "Yes", "sg_process_sent": "Yes", "sg_pdb_created": "Yes"} and p.skip == []


def test_backfill_rmc_rejected_go_ahead_skips_the_whole_record():
    p = plan_record(RD_UPDATE, rd_raw("RMC Rejected", project_co="P1", give_goahe="Yes", paper_cost=REF1,
                                      rm_norms_f=REF2, sg_goahead_sent=None, sg_norms_email_sent=None))
    assert p.skip_record == "go-ahead would re-fire (RMC Rejected)" and not p.write and not p.edited
    q = plan_record(RD_UPDATE, rd_raw("RMC Rejected", project_co="P1", give_goahe="No", rm_norms_f=REF2,
                                      sg_norms_email_sent=None))
    assert q.write == {"sg_norms_email_sent": "v" + REF2}


@pytest.mark.parametrize("app,st,vals,names", [
    (RD_UPDATE, "RMC Approved", {}, ["approval_1"]),
    (RD_UPDATE, "Draft", {"send_to_supply": "Yes", "task_for_s": "t"}, ["if_3/if_4"]),
    (RD_UPDATE, "Draft", {"send_to_supply": "Yes", "task_for_s_1": "t"}, ["if_3/if_4"]),
    (RD_UPDATE, "Draft", {"send_to_supply": "Yes"}, []),
    (RD_UPDATE, "RMC Approval", {}, []),
    (RD_UPDATE, "Draft", {"status": "RMC Approved"}, []),            # a form field named status is not {$status}
    (RD_UPDATE, None, {}, ["approval_1"]),                           # status not readable: fail safe, interlocked
    (LAB_SCALE, None, {"send_to_su": "Yes"}, ["if/if_6"]),
    (LAB_SCALE, None, {"sample_dis_1": "2026-12-01"}, ["if_5"]),
    (LAB_SCALE, None, {"send_to_su": "No"}, []),
])
def test_backfill_side_effect_branches(app, st, vals, names):
    key = "project_co" if app == RD_UPDATE else "project_fo"
    assert [b.name for b in plan_record(app, rd_raw(st, **{key: "P1"}, **vals)).branches] == names


@pytest.mark.parametrize("rec,found", [
    ({"status": "RMC Approved"}, ("RMC Approved", "status")),
    ({"status": {"statusName": "RMC Approved"}}, ("RMC Approved", "status")),
    ({"submissionStatus": {"name": "RMC Rejected"}}, ("RMC Rejected", "submissionStatus")),
    ({"submissionMetaData": {"status": "Draft"}}, ("Draft", "submissionMetaData.status")),
    ({"submissionFieldValues": {"$status": ["RMC Approval"]}}, ("RMC Approval", "submissionFieldValues.$status")),
    ({"submissionFieldValues": {"status": ["RMC Approved"]}}, (None, "")),     # a form field, not the status
    ({}, (None, "")),
])
def test_record_status_is_read_outside_the_form_fields(rec, found):
    assert fields.record_status({"submissionId": "R1", **rec}) == found


@pytest.mark.parametrize("field", ["send_to_pd", "order_plac", "sg_enabled", "checkpoint_status", "send_to_su"])
def test_backfill_writer_refuses_trigger_and_other_fields(field):
    with pytest.raises(WriteRefused):
        GuardedWriter(None, "backfill").check("edit", LAB_SCALE, {field: "x"})


def ls_world(n=3, **extra):
    """n Lab Scale records LS1..LSn (P1..Pn) that each need rm_delivery_task; extra: {sid: {field: value}}."""
    fake = tc.LiveFake()
    for i in range(1, n + 1):
        fake.seed(LAB_SCALE, {"project_fo": f"P{i}", "order_plac": f"0{i}-01-2027", "rm_deliver": None,
                              "send_to_pd": None, "process_wr": None, "rmc_sheet": None, "pd_docs_sent": None,
                              "rm_delivery_task": None, "rm_approval_sent": None, **extra.get(f"LS{i}", {})},
                  f"LS{i}")
    return fake


def bf(fake, allowlist, allowed=("P1",), **kw):
    allowlist.write_text("\n".join(allowed), encoding="utf-8")
    out = io.StringIO()
    code = run_backfill(kw.pop("app", "labscale"), env=dict(tc.ENV), out=out, sleep=lambda s: None,
                        client_factory=lambda cfg: ClappiaClient(cfg, transport=fake), **kw)
    return code, out.getvalue()


def test_backfill_dry_run_one_row_per_record_both_scopes_one_read(allowlist):
    fake = ls_world()
    code, out = bf(fake, allowlist)
    assert code == EXIT_OK and fake.writes() == [] and len(fake.calls) == 1
    for i in (1, 2, 3):
        assert f"P{i}        LS{i}           would write: rm_delivery_task=v2027-01-0{i}" in out
    assert "  allow-listed: 1 record(s); 1 need flags" in out and "API calls for --live: 3 now" in out
    assert "  all records: 3 record(s); 3 need flags" in out and "API calls for --live: 5 now" in out


def test_backfill_live_over_max_calls_is_refused_per_scope(allowlist):
    fake = ls_world()
    code, out = bf(fake, allowlist, live=True, max_calls=4, all_records=True)
    assert code == EXIT_REFUSED and fake.writes() == [] and "estimated 5 API calls exceed --max-calls 4" in out
    code, out = bf(fake, allowlist, live=True, max_calls=4)                # allow-listed: 3 calls
    assert code == EXIT_OK and len(fake.edits(LAB_SCALE)) == 1


def test_backfill_live_writes_allow_listed_records_one_edit_each(allowlist):
    fake = ls_world()
    code, out = bf(fake, allowlist, live=True)
    [e] = fake.edits(LAB_SCALE)
    assert code == EXIT_OK and e["submissionId"] == "LS1" and e["data"] == {"rm_delivery_task": "v2027-01-01"}
    code, out = bf(fake, allowlist, live=True)                           # re-run: already set, nothing written
    assert len(fake.edits(LAB_SCALE)) == 1 and "already set: rm_delivery_task" in out


def test_backfill_all_records_writes_every_record(allowlist):
    fake = ls_world()
    code, out = bf(fake, allowlist, live=True, all_records=True)
    assert code == EXIT_OK and [e["submissionId"] for e in fake.edits(LAB_SCALE)] == ["LS1", "LS2", "LS3"]


def test_backfill_record_writes_only_that_record_even_off_the_allowlist(allowlist):
    fake = ls_world()
    code, out = bf(fake, allowlist, record="LS3")
    assert code == EXIT_OK and fake.writes() == [] and "LS1" not in out and "LS3" in out
    code, out = bf(fake, allowlist, live=True, record="LS3")
    assert code == EXIT_OK and [e["submissionId"] for e in fake.edits(LAB_SCALE)] == ["LS3"]
    code, out = bf(fake, allowlist, record="LS9")
    assert code == EXIT_REFUSED and "record LS9 not found" in out


def test_backfill_interlock_refuses_live_until_branches_off(allowlist):
    fake = ls_world(LS1={"send_to_su": "Yes"}, LS2={"sample_dis_1": "2026-12-01"})
    code, out = bf(fake, allowlist, live=True, all_records=True)
    assert code == EXIT_REFUSED and fake.writes() == []
    assert "Switch these steps off in the Clappia designer" in out and "if/if_6 (send_to_su = Yes" in out
    assert "1 record(s)" in out and "if_5" not in out.split("refused:")[1]      # if_5 needs no --branches-off
    assert "LS1           would write" not in out and "runs: if/if_6" in out
    code, out = bf(fake, allowlist, live=True, all_records=True, branches_off=True)
    assert code == EXIT_OK and len(fake.edits(LAB_SCALE)) == 3
    assert fake.edits(LAB_SCALE)[0]["data"] == {"rm_delivery_task": "v2027-01-01"}   # nothing else written


def test_backfill_if_5_alone_needs_no_branches_off(allowlist):
    fake = ls_world(LS1={"sample_dis_1": "2026-12-01"})
    code, out = bf(fake, allowlist, live=True)
    assert code == EXIT_OK and len(fake.edits(LAB_SCALE)) == 1


def rd_world(*recs):
    """R&D records (sid, vals); vals["$st"] is the submission status, put outside submissionFieldValues."""
    fake = tc.LiveFake()
    for sid, vals in recs:
        vals = dict(vals)
        st = vals.pop("$st", "Draft")
        fake.seed(RD_UPDATE, {"rm_norms_f": None, "sg_norms_email_sent": None, **vals}, sid)
        fake.rec(RD_UPDATE, sid)["status"] = {"statusName": st}
    return fake


def test_backfill_counts_shapes_and_suggests_a_safe_old_shape_record(allowlist):
    fake = rd_world(("R1", {"project_co": "P1", "rm_norms_f": [[OLD1]], "$st": "RMC Approved"}),
                    ("R2", {"project_co": "P2", "rm_norms_f": [[OLD1]]}),
                    ("R3", {"project_co": "P3", "rm_norms_f": [[REF1]]}))
    code, out = bf(fake, allowlist, app="rd")
    assert code == EXIT_OK
    assert "    sg_norms_email_sent            1          2           0      0" in out
    assert ("First live step: backfill-flags --app rd --record <one of the records below> --live, then one UI edit "
            "on that record and check the workflow log shows no step fired, before --all-records --live.") in out
    assert "  candidate: P2        R2            old-shape key: sg_norms_email_sent" in out
    assert "candidate: P1" not in out and "candidate: P3" not in out       # R1 runs approval_1; R3 is new shape
    assert "approval_1    1 / 1" in out                                 # R1 (P1) is allow-listed


def test_backfill_no_safe_old_shape_record_is_said(allowlist):
    fake = rd_world(("R1", {"project_co": "P1", "rm_norms_f": [[OLD1]], "$st": "RMC Approved"}))
    code, out = bf(fake, allowlist, app="rd")
    assert "candidate: none (no old-shape record without a multi-file key runs none of the side-effect" in out


def test_backfill_no_old_shape_no_footer(allowlist):
    fake = rd_world(("R3", {"project_co": "P3", "rm_norms_f": [[REF1]]}))
    code, out = bf(fake, allowlist, app="rd")
    assert "First live step" not in out


def test_backfill_unknown_app_is_refused(allowlist):
    code, out = bf(tc.LiveFake(), allowlist, app="nope")
    assert code == EXIT_REFUSED


def test_backfill_cli_dispatch(allowlist, monkeypatch):
    from stagegate.cli import main
    seen = {}
    monkeypatch.setattr(backfill, "run_backfill", lambda app, **kw: seen.update(app=app, **kw) or 0)
    assert main(["backfill-flags", "--profile", "crams", "--app", "rd"]) == 0
    assert seen == {"app": "rd", "live": False, "max_calls": 300, "all_records": False, "record": None,
                    "branches_off": False}
    assert main(["backfill-flags", "--profile", "crams", "--app", "rd", "--record", "R1", "--branches-off"]) == 0
    assert seen["record"] == "R1" and seen["branches_off"] is True
    with pytest.raises(SystemExit):
        main(["backfill-flags", "--profile", "crams", "--app", "rd", "--record", "R1", "--all-records"])
    with pytest.raises(SystemExit):
        main(["backfill-flags", "--profile", "test", "--app", "rd"])     # crams only


# ---------------------------------------------------------------- R&D status text (E3), allow-list
def test_rmc_approval_is_shown_as_rmc_sent():
    from stagegate.profiles import RD_STATUS_TEXT
    assert RD_STATUS_TEXT["RMC Approval"] == "RMC sent, awaiting approval"


def test_shipped_allowlist_has_o459e7():
    codes = (DATA_DIR / "sg_allowlist.txt").read_text(encoding="utf-8").split()
    assert "O459E7" in codes and len([c for c in codes if not c.startswith("#")]) >= 18


# ---------------------------------------------------------------- status --all: allow-listed, not in stage-gate yet
def test_project_not_in_stage_gate_yet_is_info_baselined_without_items_is_an_error(world):
    fake = world(project("P1", "Proposal", sg_enabled="Yes"), project("P2", "Lab Sample", sg_enabled="Yes"))
    code, out = status(fake, "P1")
    assert code == EXIT_OK and fake.writes() == []
    assert "info         Project Tracker PT-P1  -- not in stage-gate yet (no checklist items); run baseline first" in out
    fake.rec(PROJECT_TRACKER, "PT-P2")["submissionFieldValues"]["sg_blockers"] = ["G1: baselined 16 Dec"]
    code, out = status(fake, "P2")
    assert code == EXIT_ERRORS and "no checklist items found; run baseline first" in out


def test_backfill_rd_summary_status_breakdown_and_multi_file_list(allowlist):
    fake = rd_world(("R1", {"project_co": "P1", "rm_norms_f": [[REF1]], "$st": "RMC Approved"}),
                    ("R2", {"project_co": "P2", "rm_norms_f": [[REF1]], "$st": "RMC Approved"}),
                    ("R3", {"project_co": "P3", "rm_norms_f": [[REF1]], "$st": "Draft"}),
                    ("R4", {"project_co": "P4", "rm_norms_f": [[REF1, REF2]], "$st": "Draft"}))
    code, out = bf(fake, allowlist, app="rd")
    assert code == EXIT_OK and len(fake.calls) == 1
    assert "submission status ({$status}) read from: status" in out
    assert "submission status of records that get flags (all records): Draft 2, RMC Approved 2" in out
    assert "approval_1    1 / 2" in out
    assert '  multi-file keys: 1 flag(s), inner strings joined with "||"' in out
    assert "    sg_norms_email_sent    P4        R4            2" in out


def test_backfill_status_not_found_is_said_and_interlocked(allowlist):
    fake = tc.LiveFake()
    fake.seed(RD_UPDATE, {"project_co": "P1", "rm_norms_f": [[REF1]], "sg_norms_email_sent": None}, "R1")
    code, out = bf(fake, allowlist, app="rd")
    assert "read from: NOT FOUND" in out and "WARNING: no record carries a submission status" in out
    assert "top-level keys of R1: submissionFieldValues, submissionId" in out
    code, out = bf(fake, allowlist, app="rd", live=True)
    assert code == EXIT_REFUSED and "approval_1" in out and fake.writes() == []


def test_backfill_footer_lists_at_most_three_candidates(allowlist):
    fake = rd_world(*[(f"R{i}", {"project_co": f"P{i}", "rm_norms_f": [[OLD1]]}) for i in range(1, 6)])
    code, out = bf(fake, allowlist, app="rd")
    assert [ln.split()[2] for ln in out.splitlines() if ln.startswith("  candidate:")] == ["R1", "R2", "R3"]
