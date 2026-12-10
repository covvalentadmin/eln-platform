"""V2-12: status per gate (default = Projects current_stage, --gate overrides), hard stops count only at their own
gate, a passed gate stays Green, and "Experiments may start" (checkpoint_status) at G2.
Offline: FakeClappia + the conftest network block. G2 state is set up with open-gate itself."""
import io

import pytest

from stagegate.clappia import ClappiaClient, fv
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED
from stagegate.opengate import run_open_gate
from stagegate.status import run_status
from test_inject import ENV, FX
from test_inject import FakeClappia
from test_open_gate_v211 import seed_project
from test_status import CLOSED, T1, T2

PRE = ["C0-1", "C0-2", "C0-3", "C0-4", "C0-5", "C0-6", "C0-7", "L-1"]  # "Before first experiment"


def open_g2(fake, **seed):
    """FX-1 after inject with G1 passed, then open-gate G2 (17 G2 items, G2 Decision, current_stage)."""
    seed_project(fake, **seed)
    out = io.StringIO()
    code = run_open_gate("FX-1", "G2", env=dict(ENV), out=out, skip_precondition=True,
                         client_factory=lambda cfg: ClappiaClient(cfg, transport=fake))
    assert code == EXIT_OK, out.getvalue()
    fake.calls.clear()  # tests look at what status does, not open-gate's own writes


def status(fake, gate=None, now=T1, **kw):
    out = io.StringIO()
    kw.setdefault("project", "FX-1")
    code = run_status(env=dict(ENV), out=out, now=lambda: now, gate=gate,
                      client_factory=lambda cfg: ClappiaClient(cfg, transport=fake), **kw)
    return code, out.getvalue()


def recs(fake, gate):
    return [r["submissionFieldValues"] for r in fake.apps["GI"] if fv(r)["gate"] == gate]


def set_status(fake, gate, item_id, value):
    rec = next(r for r in recs(fake, gate) if fv({"submissionFieldValues": r})["item_id"] == item_id)
    rec["item_status"] = value


def close_all(fake, gate, *, except_=()):
    for r in recs(fake, gate):
        f = fv({"submissionFieldValues": r})
        if f["item_id"] not in except_:
            r["item_status"] = CLOSED[f["item_class"]]


def pm_edits(fake):
    return [e["data"] for e in fake.edits() if e["appId"] == "PM"]


def gd_edits(fake, gate):
    sids = {r["submissionId"] for r in fake.apps["GD"] if fv(r)["gate"] == gate}
    return [e["data"] for e in fake.edits() if e["appId"] == "GD" and e["submissionId"] in sids]


# ---------------------------------------------------------------- per-gate light, hard stops at their own gate
def test_g1_light_unaffected_by_open_g2_hard_stop():
    fake = FakeClappia()
    open_g2(fake, decision={"gate_decision": "Hold"})  # G1 not passed; G2 opened for test (skip precondition)
    close_all(fake, "G1")
    code, out = status(fake, gate="G1")
    assert code == EXIT_OK and "status FX-1 G1: Amber" in out  # Ready, awaiting Pass + ownership; not Red
    assert "L-8" not in out and gd_edits(fake, "G1")[0]["blockers"] == "Ready - awaiting Pass + ownership"


def test_g2_red_from_l8_hard_stop_alone():
    fake = FakeClappia()
    open_g2(fake)
    close_all(fake, "G2", except_=("L-8",))
    code, out = status(fake)
    assert code == EXIT_OK and "status FX-1 G2: Red" in out
    assert gd_edits(fake, "G2")[0]["blockers"] == "HARD STOP: L-8"
    assert pm_edits(fake)[0]["traffic_light"] == ["Red"] and pm_edits(fake)[0]["open_critical"] == "1"


def test_g2_red_from_open_g2_critical():
    fake = FakeClappia()
    open_g2(fake)
    close_all(fake, "G2", except_=("L-3",))
    set_status(fake, "G2", "L-3", "Reject")
    code, out = status(fake)
    assert "status FX-1 G2: Red" in out and gd_edits(fake, "G2")[0]["blockers"] == "Critical: L-3"


def test_g2_counts_use_only_g2_items():
    fake = FakeClappia()
    open_g2(fake)  # G1 items all open too
    code, out = status(fake)
    pm = pm_edits(fake)[0]
    # G2 core: Critical C0-1, L-1, L-3, L-8, GATE-1; Note C0-2; 11 Standard
    assert (pm["open_critical"], pm["open_standard"], pm["unacked_notes"]) == ("5", "11", "1")
    assert "G1-01" not in gd_edits(fake, "G2")[0]["blockers"]


def test_g1_green_and_frozen_after_pass_and_accepted_even_with_g2_open():
    fake = FakeClappia()
    open_g2(fake)  # G1 decision Pass + Accepted; G1 items still open; all G2 items open
    code, out = status(fake, gate="G1")
    g1_sid = next(r["submissionId"] for r in fake.apps["GD"] if fv(r)["gate"] == "G1")
    assert code == EXIT_OK and "status FX-1 G1: Green" in out
    assert "  blockers: None - gate passed (Pass + Accepted)" in out and "L-8" not in out
    assert "Project Master S0001: not written (evaluated G1; current gate is G2)" in out and pm_edits(fake) == []
    assert f"Gate Decision G1 {g1_sid}: frozen (Pass + Accepted), not written" in out and fake.edits() == []


def test_frozen_g1_with_reopened_items_and_current_g2_makes_zero_edits():
    fake = FakeClappia()
    open_g2(fake)  # G1 Pass + Accepted, current gate G2
    close_all(fake, "G1")
    set_status(fake, "G1", "G1-01", "")        # reopened
    set_status(fake, "G1", "DF-L5", "Query")   # Note reopened
    code, out = status(fake, gate="G1")
    assert code == EXIT_OK and fake.edits() == []
    assert "status FX-1 G1: Green" in out and "frozen (Pass + Accepted), not written" in out
    assert "  blockers: None - gate passed (Pass + Accepted)" in out


def test_frozen_g1_current_g1_no_decision_edit_projects_green():
    fake = FakeClappia()
    seed_project(fake)  # G1 Pass + Accepted, items open, current_stage empty -> G1
    code, out = status(fake)
    assert code == EXIT_OK and "status FX-1 G1: Green" in out
    assert [e["appId"] for e in fake.edits()] == ["PM"] and pm_edits(fake)[0]["traffic_light"] == ["Green"]
    assert "frozen (Pass + Accepted), not written" in out


# ---------------------------------------------------------------- Experiments may start
def test_checkpoint_status_no_lists_open_pre_experiment_codes():
    fake = FakeClappia()
    open_g2(fake)
    code, out = status(fake)
    assert pm_edits(fake)[0]["checkpoint_status"] == "No — open: " + ", ".join(PRE)
    assert "  experiments may start: No — open: C0-1, C0-2" in out


def test_checkpoint_status_yes_when_all_pre_experiment_closed():
    fake = FakeClappia()
    open_g2(fake)
    for code_ in PRE:
        set_status(fake, "G2", code_, "Done")
    set_status(fake, "G2", "C0-1", "Approve with conditions")
    set_status(fake, "G2", "L-1", "Not applicable")
    set_status(fake, "G2", "C0-3", "Not applicable")
    set_status(fake, "G2", "C0-2", "Taken into account")
    code, out = status(fake)
    assert pm_edits(fake)[0]["checkpoint_status"] == "Yes"
    # later-checkpoint items (L-8 hard stop) still open: the gate itself is Red
    assert "status FX-1 G2: Red" in out


def test_c0_2_note_counts_once_taken_into_account():
    fake = FakeClappia()
    open_g2(fake)
    for code_ in PRE:
        set_status(fake, "G2", code_, "Approve" if code_ in ("C0-1", "L-1") else "Done")
    set_status(fake, "G2", "C0-2", "Query")  # a Note is open until Taken into account
    status(fake, now=T1)
    assert pm_edits(fake)[-1]["checkpoint_status"] == "No — open: C0-2"
    assert pm_edits(fake)[-1]["unacked_notes"] == "1"
    set_status(fake, "G2", "C0-2", "Taken into account")
    status(fake, now=T2)
    assert pm_edits(fake)[-1]["checkpoint_status"] == "Yes" and pm_edits(fake)[-1]["unacked_notes"] == "0"


def test_checkpoint_status_never_written_at_g1():
    fake = FakeClappia()
    seed_project(fake)
    code, out = status(fake)
    assert "status FX-1 G1:" in out and "checkpoint_status" not in pm_edits(fake)[0]
    assert "experiments may start" not in out


def test_checkpoint_status_not_written_for_g2_when_current_is_g1():
    fake = FakeClappia()
    open_g2(fake)
    fake.apps["PM"][0]["submissionFieldValues"]["current_stage"] = ["G1 Proposal"]
    code, out = status(fake, gate="G2")
    assert "status FX-1 G2:" in out and pm_edits(fake) == []
    assert "not written (evaluated G2; current gate is G1)" in out


# ---------------------------------------------------------------- gate selection
@pytest.mark.parametrize("stage,gate", [(None, "G1"), ("G1 Proposal", "G1"), ("G2 Sample", "G2")])
def test_default_gate_follows_current_stage(stage, gate):
    fake = FakeClappia()
    open_g2(fake)
    pm = fake.apps["PM"][0]["submissionFieldValues"]
    if stage is None:
        pm.pop("current_stage")
    else:
        pm["current_stage"] = [stage]
    code, out = status(fake)
    assert code == EXIT_OK and f"status FX-1 {gate}:" in out
    assert len(pm_edits(fake)) == 1  # evaluated gate is the current gate: Projects written


def test_gate_flag_overrides_current_stage():
    fake = FakeClappia()
    open_g2(fake, decision={"gate_decision": "Hold"})  # G1 not passed, so its Decision is written
    code, out = status(fake, gate="G1")
    assert "status FX-1 G1:" in out and gd_edits(fake, "G1") and not gd_edits(fake, "G2")


def test_unknown_current_stage_refused():
    fake = FakeClappia()
    open_g2(fake)
    fake.apps["PM"][0]["submissionFieldValues"]["current_stage"] = ["G3 Pilot"]
    code, out = status(fake)
    assert code == EXIT_REFUSED and fake.edits() == [] and "current_stage 'G3 Pilot'" in out


@pytest.mark.parametrize("kw,msg", [({"gate": "G3"}, "is not supported (supported: G1, G2)"),
                                    ({"gate": "G2", "project": None, "fixture": str(FX / "FX-1.json")},
                                     "is only for --project (a fixture is always G1)")])
def test_bad_gate_flag_refused(kw, msg):
    fake = FakeClappia()
    code, out = status(fake, **kw)
    assert code == EXIT_REFUSED and fake.calls == [] and msg in out


def test_missing_g2_decision_says_run_open_gate():
    fake = FakeClappia()
    open_g2(fake)
    fake.apps["GD"][:] = [r for r in fake.apps["GD"] if fv(r)["gate"] != "G2"]
    code, out = status(fake)
    assert code == EXIT_ERRORS and "no G2 Gate Decision for FX-1; run open-gate first" in out


# ---------------------------------------------------------------- idempotent
def test_rerun_with_nothing_changed_is_no_change_everywhere():
    fake = FakeClappia()
    open_g2(fake)
    status(fake, now=T1)
    n = len(fake.edits())
    code, out = status(fake, now=T2)
    assert code == EXIT_OK and len(fake.edits()) == n
    edit_lines = [l for l in out.splitlines() if l.startswith("    ")]
    assert len(edit_lines) == 2 and all(l.endswith(": no change") for l in edit_lines)
