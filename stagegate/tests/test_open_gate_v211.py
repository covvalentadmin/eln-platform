"""V2-11: `open-gate --project FX-n --gate G2`. Offline: FakeClappia + the conftest network block."""
import io
import json

import pytest

from stagegate.clappia import ClappiaClient, ClappiaError, fv
from stagegate.cli import main as cli_main
from stagegate.engine import build_checklist, build_core_items, load_library
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, gate_decision_record, to_payload
from stagegate.opengate import run_open_gate
from test_charter_v215 import CHARTER, TEAM, A, D, S
from test_inject import ENV, FX, FakeClappia

LIB = load_library()
SEL_GI = LIB.settings["select_fields"]["gate_items"]
G2_IDS = [c["id"] for c in LIB.cores["G2"]]
PASSED = {"gate_decision": "Pass", "ownership_accepted": "Accepted"}


def seed_project(fake, name="FX-1", decision=PASSED, **record_changes):
    """A project as it stands after inject (+ the charter typed in Clappia) and a G1 decision."""
    d = json.load(open(FX / f"{name}.json", encoding="utf-8"))
    record = {**d["project"], **CHARTER, **TEAM, **record_changes}
    sid = fake.seed("PM", record)
    for it in build_checklist(d["project"], d["sidecar"], LIB)[0]:
        fake.seed("GI", it.to_clappia())
    if decision is not None:
        fake.seed("GD", {**gate_decision_record(d["project"]), **decision})
    return sid, record


def run(fake, project="FX-1", gate="G2", env=ENV, **kw):
    out = io.StringIO()
    code = run_open_gate(project, gate, env=dict(env), out=out,
                         client_factory=lambda cfg: ClappiaClient(cfg, transport=fake), **kw)
    return code, out.getvalue()


def g2_creates(fake):
    return [c["data"] for c in fake.creates("GI")]


def writes(fake):
    return fake.creates() + fake.edits()


# ---------------------------------------------------------------- precondition
@pytest.mark.parametrize("decision,missing", [
    ({"gate_decision": "Hold", "ownership_accepted": "Accepted"}, "G1 gate_decision is 'Hold' (needs 'Pass')"),
    ({"gate_decision": "Pass"}, "G1 ownership_accepted is '' (needs 'Accepted')"),
    ({}, "G1 gate_decision is '' (needs 'Pass')"),
    (None, "no G1 Gate Decision for FX-1"),
])
def test_g1_not_passed_refused_zero_writes(decision, missing):
    fake = FakeClappia()
    seed_project(fake, decision=decision)
    code, out = run(fake)
    assert code == EXIT_REFUSED and writes(fake) == []
    assert "open-gate refused: G1 not passed for FX-1. Nothing written." in out and f"  {missing}" in out


def test_passed_and_accepted_creates_17_items_decision_and_current_stage():
    fake = FakeClappia()
    pm_sid, record = seed_project(fake)
    code, out = run(fake)
    assert code == EXIT_OK
    gi = g2_creates(fake)
    assert [d["item_id"] for d in gi] == G2_IDS and len(gi) == 17
    # payload exactly like inject's, from the Clappia record
    pm = fv(fake.apps["PM"][0])
    assert gi == [to_payload(i.to_clappia(), SEL_GI) for i in build_core_items(pm, LIB, "G2")]
    assert all(d["gate"] == ["G2"] and d["idempotency_key"] == f"FX-1|G2|{d['item_id']}" for d in gi)
    assert {d["item_id"]: d["checkpoint"] for d in gi}["L-8"] == ["Before sample CoA"]
    (dec,) = fake.creates("GD")
    assert dec["data"] == {"project_code": "FX-1", "gate": ["G2"], "receiving_poc_email": CHARTER["pilot_lead_email"]}
    assert [(e["appId"], e["submissionId"], e["data"]) for e in fake.edits()] == [
        ("PM", pm_sid, {"current_stage": ["G2 Sample"]})]
    assert "summary: created=18, updated=1, skipped=0, error=0" in out


def test_receiving_lead_falls_back_to_founder():
    fake = FakeClappia()
    _, record = seed_project(fake, pilot_lead_email="")
    code, out = run(fake, dry_run=True)
    assert f"receiving_poc_email={record['founder_approver_email']} [fallback]" in out
    code, _ = run(fake)
    assert fake.creates("GD")[0]["data"]["receiving_poc_email"] == record["founder_approver_email"]


def test_g2_flag_items_from_kickoff_left_alone():
    fake = FakeClappia()
    seed_project(fake, "FX-2")
    assert any(fv(r)["idempotency_key"] == "FX-2|G2|DF-R6" for r in fake.apps["GI"])
    code, _ = run(fake, "FX-2")
    assert code == EXIT_OK and [d["item_id"] for d in g2_creates(fake)] == G2_IDS
    assert [e["appId"] for e in fake.edits()] == ["PM"]


# ---------------------------------------------------------------- --skip-precondition
def test_skip_precondition_works_for_fx():
    fake = FakeClappia()
    seed_project(fake, decision={"gate_decision": "Hold"})
    code, out = run(fake, skip_precondition=True)
    assert code == EXIT_OK and len(g2_creates(fake)) == 17
    assert "G1 precondition SKIPPED (--skip-precondition)" in out


def test_skip_precondition_refused_for_non_fx():
    fake = FakeClappia()
    code, out = run(fake, project="CV-101", allow_live=True, skip_precondition=True)
    assert code == EXIT_REFUSED and fake.calls == []
    assert "--skip-precondition is only allowed for FX-* test projects (got 'CV-101')" in out


def test_non_fx_refused_without_allow_live():
    fake = FakeClappia()
    code, out = run(fake, project="CV-101")
    assert code == EXIT_REFUSED and fake.calls == [] and "Refusing project_code 'CV-101'" in out


# ---------------------------------------------------------------- roles come from Clappia
def test_l3_approver_follows_clappia_record():
    fake = FakeClappia()
    seed_project(fake, project_lead_email=D)
    run(fake)
    l3 = next(d for d in g2_creates(fake) if d["item_id"] == "L-3")
    assert l3["approver_email"] == D and l3["approver_role"] == "Project Lead"


def test_l3_empty_project_lead_falls_back_flagged():
    fake = FakeClappia()
    _, record = seed_project(fake, project_lead_email="")
    run(fake)
    l3 = next(d for d in g2_creates(fake) if d["item_id"] == "L-3")
    assert l3["approver_email"] == record["bd_poc_email"]
    assert l3["approver_role"] == "Project Lead (fallback: role holder not set)"


def test_chemist_uses_first_address_of_rd_chemists():
    fake = FakeClappia()
    seed_project(fake, rd_chemists=f"{S}, {D}")
    run(fake)
    l1 = next(d for d in g2_creates(fake) if d["item_id"] == "L-1")
    assert l1["owner_email"] == S


# ---------------------------------------------------------------- idempotency
def test_rerun_creates_nothing_and_edits_nothing():
    fake = FakeClappia()
    seed_project(fake)
    run(fake)
    before_c, before_e = len(fake.creates()), len(fake.edits())
    code, out = run(fake)
    assert code == EXIT_OK and len(fake.creates()) == before_c and len(fake.edits()) == before_e
    assert "summary: created=0, updated=0, skipped=19, error=0" in out
    assert "current_stage already G2 Sample" in out


def test_partial_state_only_missing_created():
    fake = FakeClappia()
    _, record = seed_project(fake)
    pm = fv(fake.apps["PM"][0])
    for it in build_core_items(pm, LIB, "G2")[:5]:
        fake.seed("GI", it.to_clappia())
    code, out = run(fake)
    assert code == EXIT_OK and [d["item_id"] for d in g2_creates(fake)] == G2_IDS[5:]
    assert len(g2_creates(fake)) == 12 and "created=13" in out  # 12 items + Decision


def test_existing_g2_decision_not_duplicated():
    fake = FakeClappia()
    seed_project(fake)
    sid = fake.seed("GD", {"project_code": "FX-1", "gate": "G2", "receiving_poc_email": A})
    code, out = run(fake)
    assert code == EXIT_OK and fake.creates("GD") == []
    assert f"skipped      Gate Decision FX-1|G2  -- {sid} already exists" in out


def fail_nth_create(fake, app, n):
    """Test-only failure hook: the n-th create on `app` (1-based) raises, everything else goes to `fake`."""
    seen = {"n": 0}

    def transport(url, headers, body, timeout):
        if url.endswith("/create") and body["appId"] == app:
            seen["n"] += 1
            if seen["n"] == n:
                fake.calls.append((url[len("https://fake.test"):], body))  # recorded, but nothing stored
                raise ClappiaError("HTTP 500: create failed")
        return fake(url, headers, body, timeout)
    return transport


def test_item_create_error_leaves_current_stage_then_rerun_completes():
    fake = FakeClappia()
    seed_project(fake)
    out = io.StringIO()
    code = run_open_gate("FX-1", "G2", env=dict(ENV), out=out,
                         client_factory=lambda cfg: ClappiaClient(cfg, transport=fail_nth_create(fake, "GI", 3)))
    text = out.getvalue()
    assert code == EXIT_ERRORS and fake.edits() == []
    assert "  error        Gate Item FX-1|G2|C0-3  -- HTTP 500: create failed" in text
    assert ("  skipped      Project Master FX-1  -- current_stage not changed: 1 earlier write error(s); "
            "re-run open-gate") in text
    assert "summary: created=17, updated=0, skipped=1, error=1" in text  # 16 items + Decision
    stored = [fv(r)["item_id"] for r in fake.apps["GI"] if fv(r)["gate"] == "G2"]
    assert "C0-3" not in stored and len(stored) == 16

    before = len(fake.creates())
    code, out = run(fake)
    assert code == EXIT_OK
    new = fake.creates()[before:]
    assert [(c["appId"], c["data"]["item_id"]) for c in new] == [("GI", "C0-3")]
    assert "skipped      Gate Decision FX-1|G2" in out
    assert [e["data"] for e in fake.edits()] == [{"current_stage": ["G2 Sample"]}]
    assert "summary: created=1, updated=1, skipped=17, error=0" in out


def test_two_g2_decisions_error_no_create_no_projects_edit():
    fake = FakeClappia()
    seed_project(fake)
    for _ in range(2):
        fake.seed("GD", {"project_code": "FX-1", "gate": "G2", "receiving_poc_email": A})
    code, out = run(fake)
    assert code == EXIT_ERRORS and fake.creates("GD") == [] and fake.edits() == []
    assert "  error        Gate Decision FX-1|G2  -- 2 G2 Gate Decisions; fix duplicates by hand" in out
    assert "current_stage not changed: 1 earlier write error(s); re-run open-gate" in out


# ---------------------------------------------------------------- guards
@pytest.mark.parametrize("field", ["project_lead_email", "pilot_lead_email", "analytical_lead_email"])
def test_non_pilot_email_in_clappia_record_refused_before_any_write(field):
    fake = FakeClappia()
    seed_project(fake, **{field: "outsider@gmail.com"})
    code, out = run(fake)
    assert code == EXIT_REFUSED and writes(fake) == []
    assert "open-gate refused:" in out and "Nothing written." in out and ": outsider@gmail.com" in out
    assert "field 'owner_email'" in out or "field 'approver_email'" in out or "receiving_poc_email" in out


def test_zero_or_two_projects_records_refused():
    fake = FakeClappia()
    code, out = run(fake)
    assert code == EXIT_REFUSED and writes(fake) == [] and "0 Projects records for FX-1" in out
    seed_project(fake)
    fake.seed("PM", {"project_code": "FX-1"})
    code, out = run(fake)
    assert code == EXIT_REFUSED and writes(fake) == [] and "2 Projects records for FX-1" in out


def test_only_current_stage_written_to_projects_record():
    fake = FakeClappia()
    seed_project(fake)
    run(fake)
    assert [set(e["data"]) for e in fake.edits() if e["appId"] == "PM"] == [{"current_stage"}]
    assert "current_stage" in LIB.settings["system_fields"]


def test_current_stage_already_set_not_edited():
    fake = FakeClappia()
    seed_project(fake, current_stage="G2 Sample")
    code, out = run(fake)
    assert code == EXIT_OK and fake.edits() == [] and "updated=0" in out


def test_disabled_does_nothing():
    fake = FakeClappia()
    code, out = run(fake, env={**ENV, "SG_ENABLED": "false"})
    assert code == EXIT_REFUSED and fake.calls == []


# ---------------------------------------------------------------- dry run
def test_dry_run_reads_only_and_prints_plan():
    fake = FakeClappia()
    _, record = seed_project(fake, project_lead_email="")
    code, out = run(fake, dry_run=True)
    assert code == EXIT_OK and writes(fake) == []
    assert {p for p, _ in fake.calls} == {"/submissions/getSubmissions"}
    assert out.count("  would create ") == 18 and out.count("  would update ") == 1
    assert "would create Gate Item FX-1|G2|L-8  -- Critical, owner " in out
    assert f"approver {record['bd_poc_email']} [fallback]" in out  # L-3 / GATE-... Project Lead fallback
    assert "summary (DRY RUN, read only, nothing written): would create=18, would update=1, skipped=0" in out


def test_dry_run_two_g2_decisions_error_and_current_stage_not_changed():
    """V2-12 step 0: the dry run applies the duplicate-Decision rule as the live run does."""
    fake = FakeClappia()
    seed_project(fake)
    for _ in range(2):
        fake.seed("GD", {"project_code": "FX-1", "gate": "G2", "receiving_poc_email": A})
    code, out = run(fake, dry_run=True)
    assert code == EXIT_ERRORS and writes(fake) == []
    assert "  error        Gate Decision FX-1|G2  -- 2 G2 Gate Decisions; fix duplicates by hand" in out
    assert ("  skipped      Project Master FX-1  -- current_stage not changed: 1 earlier write error(s); "
            "re-run open-gate") in out and "  would update " not in out
    assert "summary (DRY RUN, read only, nothing written): would create=17, would update=0, skipped=1, error=1" in out


def test_dry_run_still_enforces_precondition():
    fake = FakeClappia()
    seed_project(fake, decision={"gate_decision": "Hold", "ownership_accepted": "Accepted"})
    code, out = run(fake, dry_run=True)
    assert code == EXIT_REFUSED and writes(fake) == [] and "G1 not passed" in out


# ---------------------------------------------------------------- unsupported gate / CLI / inject untouched
@pytest.mark.parametrize("gate", ["G1", "G3", "g2", ""])
def test_unsupported_gate_refused(gate):
    fake = FakeClappia()
    code, out = run(fake, gate=gate)
    assert code == EXIT_REFUSED and fake.calls == [] and "is not supported (supported: G2)" in out


def test_cli_unsupported_gate_exit_2(capsys, monkeypatch):
    monkeypatch.setenv("SG_ENABLED", "true")
    assert cli_main(["open-gate", "--project", "FX-1", "--gate", "G3"]) == 2
    assert "gate 'G3' is not supported" in capsys.readouterr().out


def test_cli_help_says_dry_run_reads(capsys):
    with pytest.raises(SystemExit):
        cli_main(["open-gate", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "READS Clappia" in text and "writes nothing" in text and "FX- test projects only" in text


def test_g2_still_not_active_and_inject_creates_no_g2_core_items():
    assert LIB.settings["active_core_gates"] == ["G1"]
    d = json.load(open(FX / "FX-1.json", encoding="utf-8"))
    items, _ = build_checklist(d["project"], d["sidecar"], LIB)
    assert not [i for i in items if i.gate == "G2" and i.source == "Core template"]
