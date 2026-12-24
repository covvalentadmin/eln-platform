"""V3: the crams profile (live CRAMS apps). Offline: LiveFake + the conftest network block.

LiveFake behaves like the live CRAMS apps as read on 2026-12-11: every field value is a list, an empty field
reads as [null], repeating sections are parallel lists, Select values must be written as lists."""
import io
import json
from pathlib import Path

import pytest

from stagegate import crams
from stagegate.clappia import ClappiaClient, ClappiaError
from stagegate.cli import main as cli_main
from stagegate.engine import Item, load_library
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED
from stagegate.profiles import (CHECKLIST, LAB_SCALE, LS_KEY, LS_LOOKUP, PROJECT_QUERY, PROJECT_TRACKER,
                                PT_RISK_FIELDS, RD_UPDATE, RISK_SELECT_FIELDS, SOURCING,
                                PT_ROLE_FIELDS, PT_WRITES, SELECT_FIELDS, WORKFLOW_GUARDED, GuardedWriter, WriteRefused,
                                crams_settings, next_cleared, parse_test_codes, rfv, same, stage_rank, value,
                                write_problems)
from stagegate.risks import RiskShapeError, copies, parse_risks

FX6 = Path(__file__).resolve().parent.parent / "fixtures" / "FX-6.json"
A = "aqeedat.kaur.sandhu@covvalent.com"
PC = "O459E6"
ENV = {"SG_ENABLED": "true", "CLAPPIA_API_KEY": "k", "CLAPPIA_USER_EMAIL": "bot@example.com",
       "CLAPPIA_BASE_URL": "https://fake.test", "CLAPPIA_WORKPLACE_ID": "WP1", "SG_TEST_CODES": f"{PC}, X1"}
LIB = load_library()
RULES = LIB.rules
RISKS3 = {"risk_finding": ["Class 1 solvent", "EU precursor", "Patent expiry"],
          "risk_rule": ["DF-R5", "DF-G1", "DF-R3"], "risk_score": ["5", "4", "3"],
          "risk_evidence": ["list", "annex", None], "risk_learning_id": [None, None, None],
          "risk_confidence": ["High", "High", "Medium"]}
CLOSED = {"Standard": "Done", "Critical": "Approve", "Note": "Taken into account"}


class LiveFake:
    def __init__(self):
        self.apps, self.calls, self.fail = {}, [], {}  # fail: (path, app) -> message

    def seed(self, app, data, sid):
        vals = {k: (v if isinstance(v, list) else [v]) for k, v in data.items()}
        self.apps.setdefault(app, []).append({"submissionId": sid, "submissionFieldValues": vals})
        return sid

    def rec(self, app, sid):
        return next(r for r in self.apps[app] if r["submissionId"] == sid)

    def writes(self):
        return [(p, b) for p, b in self.calls if not p.endswith("getSubmissions")]

    def creates(self, app=None):
        return [b for p, b in self.calls if p.endswith("/create") and app in (None, b["appId"])]

    def edits(self, app=None):
        return [b for p, b in self.calls if p.endswith("/edit") and app in (None, b["appId"])]

    def __call__(self, url, headers, body, timeout):
        path = url[len("https://fake.test"):]
        self.calls.append((path, json.loads(json.dumps(body))))
        app = body["appId"]
        if (path, app) in self.fail:
            raise ClappiaError(self.fail[(path, app)])
        recs = self.apps.setdefault(app, [])
        if path in ("/submissions/create", "/submissions/edit"):
            data = dict(body["data"])
            for k, v in data.items():
                if app == PROJECT_TRACKER and k in RISK_SELECT_FIELDS:
                    # repeating-section dropdown: one nested one-item list per copy, stored and read flat
                    if not all(isinstance(x, list) and len(x) == 1 for x in v):
                        raise ClappiaError(f'HTTP 400: {{"error":"Multiple values are not allowed for field '
                                           f"'{k}'. Only single value is permitted.\"}}")
                    continue
                if k in SELECT_FIELDS.get(app, ()) and not isinstance(v, list):
                    raise ClappiaError(f"HTTP 400: Select value for {k!r} should be an array")
                if v == "" or v == []:
                    raise ClappiaError(f"HTTP 400: empty value for {k!r}")
            if app == LAB_SCALE and LS_KEY in data:
                raise ClappiaError('HTTP 400: {"error":"Error: pulled fields from other apps cannot be changed"}')
            vals = {k: ([x[0] for x in v] if app == PROJECT_TRACKER and k in RISK_SELECT_FIELDS
                        else v if isinstance(v, list) else [v]) for k, v in data.items()}
            if app == LAB_SCALE and LS_LOOKUP in data:   # the lookup fills project_fo from Project Tracker
                pt = self.rec(PROJECT_TRACKER, data[LS_LOOKUP])
                vals[LS_KEY] = pt["submissionFieldValues"]["code_proj"]
            if path.endswith("create"):
                sid = f"N{len(self.calls):04d}"
                recs.append({"submissionId": sid, "submissionFieldValues": vals})
                return {"submissionId": sid}
            r = next(r for r in recs if r["submissionId"] == body["submissionId"])
            r["submissionFieldValues"].update(vals)
            return {}
        out = [r for r in recs if matches(body.get("filters"), r["submissionFieldValues"])]
        return {"submissions": json.loads(json.dumps(out))}


def matches(q, vals) -> bool:
    """A Clappia filter (nested queries / conditions, each with operator AND or OR; EQ conditions) on one record."""
    if not q:
        return True
    parts = [value(vals.get(c["key"])) == c["value"] for c in q.get("conditions", [])]
    parts += [matches(sub, vals) for sub in q.get("queries", [])]
    return (any if q.get("operator") == "OR" else all)(parts) if parts else True


def pt_record(**changes):
    d = {"code_proj": PC, "project_co": PC, "sg_enabled": "Yes", "sg_current_gate": "G1 Proposal",
         "sg_cleared_stage": "Proposal", "traffic_light": "Not evaluated", "@get_data_f": "PQ1",
         "send_to_rd": None, "send_to_pilot": None, "client_poc_4": "someone@client.example",
         "end_applic_1": "Others", "open_critical": None, **{f: A for f in PT_ROLE_FIELDS}, **RISKS3}
    d.update(changes)
    return d


def world(lab=True, pt=None, pq=None):
    f = LiveFake()
    f.seed(PROJECT_TRACKER, pt or pt_record(), "PT1")
    f.seed(PROJECT_QUERY, pq or {"project_co": PC, "current_st_2": "Proposal", "sg_enabled": None,
                                 "sg_cleared_stage": None}, "PQ1")
    if lab:   # V5: the fields status writes and the safety-rule triggers exist in the live Lab Scale app
        f.seed(LAB_SCALE, {"project_fo": PC, "sg_enabled": "Yes", "ownership_accepted": None, "checkpoint_status": None,
                           "sg_l8_ok": None, "send_to_pd": None, "order_plac": None, "rm_deliver": None}, "LS1")
    return f


def call(fn, fake, *args, env=ENV, **kw):
    out = io.StringIO()
    code = fn(*args, env=dict(env), out=out, client_factory=lambda cfg: ClappiaClient(cfg, transport=fake), **kw)
    return code, out.getvalue()


SIGNATURE = "https://files.example/signature.png"


def decide(v, decision, signature=None, na_reason=None):
    """A Critical decision as Clappia stores it: decision + item_status formula (+ signature / N/A reason)."""
    v["decision"], v["item_status"] = [decision], [decision]
    v["approver_signature"] = [signature]
    v["na_reason"] = [na_reason]


def close_gate(fake, gate):
    for r in fake.apps[CHECKLIST]:
        v = r["submissionFieldValues"]
        if v["gate"] == [gate]:
            if v["item_class"] == ["Critical"]:
                decide(v, "Approve", signature=SIGNATURE)
            else:
                v["item_status"] = [CLOSED[v["item_class"][0]]]


def item(fake, item_id):
    return next(r["submissionFieldValues"] for r in fake.apps[CHECKLIST]
                if r["submissionFieldValues"]["item_id"] == [item_id])


# ---------------------------------------------------------------- field map / allowlist
def test_field_map_and_allowlists():
    it = Item(PC, "G1", "X", "Core template", "t", "c", "Critical", kickoff_score=4)
    from stagegate.profiles import CHECKLIST_FIELDS
    assert set(it.to_clappia()) == CHECKLIST_FIELDS - {"done_by"}    # done_by: crams only (signoff.CramsItem)
    assert PT_WRITES == {"sg_current_gate", "traffic_light", "open_critical", "open_standard", "unacked_notes",
                         "sg_blockers", "checkpoint_status", "sg_g1_ready", "sg_g2_ready", "sg_cleared_stage",
                         "last_engine_run",
                         "sg_g3_ready", "dev_type", "sg_chemist_baseline"}   # V5 (addendum A)
    assert len(PT_ROLE_FIELDS) == 11 and "chemist_email" in PT_ROLE_FIELDS
    s = crams_settings(LIB.settings)
    assert s["role_routing"]["Chemist"] == {"field": "chemist_email", "fallback": "rd_lead_email"}
    assert LIB.settings["role_routing"]["Chemist"]["field"] == "rd_chemists"  # test profile untouched
    assert parse_test_codes(" O459E6, ,X1 ") == {"O459E6", "X1"}


@pytest.mark.parametrize("mode,op,app,fields,why", [
    ("engine", "edit", PROJECT_TRACKER, {"traffic_light", "product_na_1"}, "not in the Project Tracker edit allowlist"),
    ("engine", "edit", PROJECT_TRACKER, {"sg_enabled"}, "is never written"),
    ("engine", "create", PROJECT_TRACKER, {"traffic_light"}, "may not create Project Tracker"),
    ("engine", "create", LAB_SCALE, {"sg_enabled"}, "may not create Lab Scale"),
    ("engine", "create", PROJECT_QUERY, {"sg_enabled"}, "may not create Project Query"),
    ("engine", "edit", LAB_SCALE, {"ownership_accepted"}, "not in the Lab Scale edit allowlist"),   # V5: LS_WRITES only
    ("engine", "edit", LAB_SCALE, {"send_to_pd"}, "Send to / Send for"),
    ("engine", "edit", PROJECT_QUERY, {"current_st_2"}, "may not edit Project Query"),
    ("engine", "edit", PROJECT_QUERY, {"sg_enabled", "sg_cleared_stage"}, "may not edit Project Query"),
    ("seed", "create", LAB_SCALE, {"get_data_f_1", "sg_enabled"}, "its workflow is not guarded yet"),
    ("engine", "create", CHECKLIST, {"item_id", "ticked"}, "not in the Checklist create allowlist"),
    ("engine", "edit", CHECKLIST, {"ticked", "decision"}, "not in the Checklist edit allowlist"),   # V5: 2 fields only
    ("engine", "edit", CHECKLIST, {"finance_sent"}, "never written"),
    ("backfill", "edit", RD_UPDATE, {"sg_norms_email_sent", "norms_sign"}, "not in the R&D Update edit allowlist"),
    ("backfill", "edit", LAB_SCALE, {"pd_docs_sent", "send_to_pd"}, "Send to / Send for"),
    ("backfill", "edit", PROJECT_TRACKER, {"pm_sign_pilot_ref"}, "may not edit Project Tracker"),
    ("backfill", "create", LAB_SCALE, {"pd_docs_sent"}, "may not create Lab Scale"),
    ("engine", "edit", SOURCING, {"sr_ready_pilot", "rm_coa_status"}, "not in the Sourcing Readiness edit allowlist"),
    ("seed", "edit", PROJECT_TRACKER, {"objectives", "send_to_rd"}, "Send to / Send for"),
    ("seed", "edit", PROJECT_TRACKER, {"end_applic_1"}, "never written"),
    ("seed", "edit", PROJECT_TRACKER, {"sg_enabled"}, "is never written"),
    ("seed", "edit", PROJECT_TRACKER, {"traffic_light"}, "not in the Project Tracker edit allowlist"),
    ("seed", "create", LAB_SCALE, {"project_fo", "process_wr"}, "not in the Lab Scale create allowlist"),
    ("seed", "edit", LAB_SCALE, {"sg_enabled"}, "may not edit Lab Scale"),
])
def test_writer_refuses_before_any_api_call(mode, op, app, fields, why):
    assert any(why in p for p in write_problems(mode, op, app, fields))
    fake = LiveFake()
    from stagegate.clappia import Config
    w = GuardedWriter(ClappiaClient(Config(api_key="k", base_url="https://fake.test"), transport=fake), mode)
    with pytest.raises(WriteRefused):
        (w.create(app, dict.fromkeys(fields, "x")) if op == "create"
         else w.edit(app, "S1", dict.fromkeys(fields, "x")))
    assert fake.calls == []


def test_writer_allows_exactly_the_allowlists():
    assert write_problems("engine", "edit", PROJECT_TRACKER, PT_WRITES) == []   # incl. PT's own sg_cleared_stage,
    assert write_problems("seed", "create", LAB_SCALE, {"get_data_f_1"}) == []  # checkpoint_status (per-app guard)
    assert write_problems("seed", "create", LAB_SCALE, {"project_fo", "sg_enabled"})  # pulled field: never sent
    # V4.1: no mode, no operation writes the Lab Scale / Project Query fields while their workflows are unguarded;
    # V5: except status's Lab Scale edit, which runs the per-record safety rule (GUARD_EXCEPTIONS)
    assert write_problems("engine", "edit", LAB_SCALE, WORKFLOW_GUARDED[LAB_SCALE]) == []
    for (mode, op, app) in [(m, o, a) for m in ("engine", "seed", "baseline", "backfill") for o in ("create", "edit")
                            for a in (LAB_SCALE, PROJECT_QUERY)]:
        if (mode, op, app) != ("engine", "edit", LAB_SCALE):
            assert write_problems(mode, op, app, WORKFLOW_GUARDED[app]), (mode, op, app)
    # V5: the new write lists
    from stagegate.profiles import BACKFILL_FLAGS, CHECKLIST_EDITS, SR_WRITES
    assert write_problems("engine", "edit", CHECKLIST, CHECKLIST_EDITS) == []
    assert write_problems("engine", "edit", SOURCING, SR_WRITES) == []
    for app, flags in BACKFILL_FLAGS.items():
        assert write_problems("backfill", "edit", app, flags) == [], app


def test_value_reads_null_as_empty_and_numbers_compare_as_numbers():
    assert value([None]) == "" and value(["a", None, "b"]) == "a, b" and value(None) == ""
    assert same([3], "3") and same(["3.0"], "3") and not same([None], ["No"])
    assert same(["Stage 2 – Pilot, Stage 1 – Lab and sample"], ["Stage 1 – Lab and sample", "Stage 2 – Pilot"],
                multi=True)
    assert stage_rank("CDMO - Custom||Lab Sample") == 2 and stage_rank("Self-development") == 1


# ---------------------------------------------------------------- sg_cleared_stage never backwards
@pytest.mark.parametrize("current,g1,g2,expected", [
    ("Proposal", False, False, "Proposal"),
    ("", False, False, "Proposal"),
    ("Proposal", True, False, "Lab Sample"),
    ("Proposal", True, True, "Pilot Batch"),
    ("Proposal", False, True, "Proposal"),          # G2 alone never clears past G1
    ("Lab Sample", False, False, "Lab Sample"),     # never backwards
    ("Pilot Batch", True, False, "Pilot Batch"),
    ("Campaign", False, False, "Campaign"),
])
def test_next_cleared_never_moves_backwards(current, g1, g2, expected):
    assert next_cleared(current, g1, g2) == expected


# ---------------------------------------------------------------- repeating-section parser
def test_parser_parallel_arrays_stage_from_rule():
    rows, probs = parse_risks(RISKS3, RULES)
    assert probs == []
    assert [(r["rule_id"], r["stage"], r["score"], r["confidence"]) for r in rows] == [
        ("DF-R5", "R&D", 5, "High"), ("DF-G1", "Regulatory", 4, "High"), ("DF-R3", "R&D", 3, "Medium")]
    assert rows[0]["evidence"] == "list" and "evidence" not in rows[2] and "learning_id" not in rows[0]


def test_parser_unfilled_section_has_no_rows():
    assert copies({f: [None] for f in PT_RISK_FIELDS}) == [] and copies({}) == []


def test_parser_skips_and_reports_bad_rows():
    vals = {"risk_finding": ["a", "b", "c", "d", ""], "risk_rule": ["DF-ZZ", "DF-R5", "DF-R5", "", "DF-R5"],
            "risk_score": ["4", "7", "4", "4", "4"], "risk_confidence": ["High", "High", "Sure", "High", "High"]}
    rows, probs = parse_risks(vals, RULES)
    assert rows == []
    assert probs == ["risk copy 1 (DF-ZZ): unknown rule code 'DF-ZZ' (not in flag_rules_g1.yaml); row skipped",
                     "risk copy 2 (DF-R5): score '7' is not one of ['1', '2', '3', '4', '5']; row skipped",
                     "risk copy 3 (DF-R5): confidence 'Sure' is not one of ['High', 'Medium', 'Low']; row skipped",
                     "risk copy 4: no rule code; row skipped",
                     "risk copy 5 (DF-R5): no finding; row skipped"]


def test_parser_refuses_ragged_arrays():
    with pytest.raises(RiskShapeError, match="different copy counts"):
        copies({"risk_finding": ["a", "b"], "risk_rule": ["DF-R5"]})


def test_parser_field_never_filled_reads_as_single_null():
    vals = {**RISKS3, "risk_learning_id": [None], "risk_evidence": [None]}
    rows, probs = parse_risks(vals, RULES)
    assert probs == [] and len(rows) == 3 and all("evidence" not in r for r in rows)


# ---------------------------------------------------------------- guards
def test_code_not_on_allowlist_refused_before_any_call():
    fake = world()
    code, out = call(crams.run_inject, fake, "O450E00")
    assert code == EXIT_REFUSED and fake.calls == [] and "not in data/sg_allowlist.txt" in out


def test_allow_live_does_not_override_the_allowlist():
    fake = world()
    code, out = call(crams.run_inject, fake, "O450E00", allow_live=True)
    assert code == EXIT_REFUSED and fake.calls == [] and "--allow-live does not override this" in out


def test_sg_enabled_not_yes_refused_no_writes():
    fake = world(pt=pt_record(sg_enabled=None))
    for fn, args in ((crams.run_inject, (PC,)), (crams.run_status, (PC,)), (crams.run_open_gate, (PC, "G2"))):
        code, out = call(fn, fake, *args)
        assert code == EXIT_REFUSED and "does not have sg_enabled = Yes" in out
    assert fake.writes() == []


def test_signer_guard_role_without_signer_refused_client_contacts_ignored():
    """V4.1: the BD POC has no signer fallback, so a BD POC outside clappia_signers.txt cannot sign."""
    fake = world(pt=pt_record(bd_poc_email="outsider@covvalent.com"))
    code, out = call(crams.run_inject, fake, PC)
    assert code == EXIT_REFUSED and "sign-off problem(s)" in out and "someone@client" not in out
    assert "BD POC: done by outsider@covvalent.com (not a Clappia signer); no signer fallback" in out
    assert fake.writes() == []
    code, _ = call(crams.run_inject, world(), PC)   # client_poc_4 holds a client address: not checked
    assert code == EXIT_OK


# ---------------------------------------------------------------- inject
def test_inject_creates_16_items_then_nothing():
    fake = world()
    code, out = call(crams.run_inject, fake, PC)
    assert code == EXIT_OK, out
    made = [c["data"] for c in fake.creates()]
    assert {c["appId"] for c in fake.creates()} == {CHECKLIST} and fake.edits() == []
    assert len(made) == 16
    ids = {d["item_id"]: d for d in made}
    assert {"DF-R5", "DF-G1", "DF-R3"} <= set(ids) and sum(1 for i in ids if i.startswith("G1-")) == 13
    assert ids["DF-R5"]["hard_stop"] == ["Yes"] and ids["DF-R5"]["item_class"] == ["Critical"]
    assert ids["DF-R3"]["item_class"] == ["Note"] and ids["DF-G1"]["item_class"] == ["Critical"]
    assert all(d["gate"] == ["G1"] and d["idempotency_key"] == f"{PC}|G1|{d['item_id']}" for d in made)
    assert {d.get("approver_email") for d in made} - {None, ""} == {A}
    assert "summary: created=16, updated=0, skipped=0, error=0" in out
    code, out = call(crams.run_inject, fake, PC)
    assert code == EXIT_OK and "summary: created=0, updated=0, skipped=16, error=0" in out


def test_inject_dry_run_reads_only():
    fake = world()
    code, out = call(crams.run_inject, fake, PC, dry_run=True)
    assert code == EXIT_OK and fake.writes() == [] and "would create=16" in out


def test_inject_reports_skipped_risk_rows():
    fake = world(pt=pt_record(risk_rule=["DF-R5", "DF-NOPE", "DF-R3"]))
    code, out = call(crams.run_inject, fake, PC)
    assert code == EXIT_OK and len(fake.creates()) == 15
    assert "risk skipped: risk copy 2 (DF-NOPE): unknown rule code" in out


# ---------------------------------------------------------------- status
def pt_vals(fake):
    return rfv(fake.rec(PROJECT_TRACKER, "PT1"))


def test_status_fresh_g1_red_and_rerun_no_change():
    fake = world()
    call(crams.run_inject, fake, PC)
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK, out
    pt = pt_vals(fake)
    assert pt["traffic_light"] == "Red" and pt["sg_g1_ready"] == "No" and pt["sg_g2_ready"] == "No"
    assert pt["sg_cleared_stage"] == "Proposal" and pt["checkpoint_status"] == "No — G1 not cleared"
    assert "HARD STOP: DF-R5" in pt["sg_blockers"] and pt["last_engine_run"]
    (pt_edit,) = fake.edits(PROJECT_TRACKER)
    assert set(pt_edit["data"]) <= PT_WRITES and "sg_enabled" not in pt_edit["data"]
    # V5: Lab Scale is written again (safety rule passes: nothing set); Project Query is read, never written
    (ls_edit,) = fake.edits(LAB_SCALE)
    assert ls_edit["data"] == {"checkpoint_status": "No — G1 not cleared", "sg_l8_ok": ["No"]}
    assert fake.edits(PROJECT_QUERY) == []
    assert "info         Project Query  -- not written (workflow guard); record(s) with project_co O459E6: PQ1" in out
    n = len(fake.writes())
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK and len(fake.writes()) == n and out.count("no change") == 2


def test_status_without_lab_scale_skips_and_reports():
    fake = world(lab=False)
    call(crams.run_inject, fake, PC)
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK and "info         Lab Scale  -- no Lab Scale record with project_fo O459E6; not written" \
                               in out and "error=0, info=3" in out     # Lab Scale, Sourcing Readiness, Project Query
    assert "missing: open G1 items, Send to R&D, Lab Scale ownership (no Lab Scale record)" in out


def test_status_g1_green_clears_lab_sample():
    fake = world(pt=pt_record(send_to_rd="Yes"))
    call(crams.run_inject, fake, PC)
    close_gate(fake, "G1")
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK and "  blockers: Awaiting: Lab Scale ownership" in out
    assert pt_vals(fake)["traffic_light"] == "Amber" and pt_vals(fake)["sg_g1_ready"] == "Yes"
    fake.rec(LAB_SCALE, "LS1")["submissionFieldValues"]["ownership_accepted"] = ["Accepted"]
    code, out = call(crams.run_status, fake, PC)
    pt = pt_vals(fake)
    assert pt["traffic_light"] == "Green" and pt["sg_cleared_stage"] == "Lab Sample"
    assert pt["checkpoint_status"] == "No — G2 not opened"
    assert fake.edits(PROJECT_QUERY) == []                                    # V4.1 workflow guard
    assert rfv(fake.rec(LAB_SCALE, "LS1"))["checkpoint_status"] == "No — G2 not opened"   # V5: Lab Scale written


def test_status_cleared_stage_never_moves_back_when_items_reopen():
    fake = world(pt=pt_record(sg_cleared_stage="Lab Sample"))
    call(crams.run_inject, fake, PC)       # every item open, send_to_rd empty
    code, out = call(crams.run_status, fake, PC)
    pt = pt_vals(fake)
    assert pt["sg_cleared_stage"] == "Lab Sample" and pt["traffic_light"] == "Green"
    assert all("sg_cleared_stage" not in e["data"] for e in fake.edits(PROJECT_TRACKER))


def test_status_end_application_quirk_skips_and_continues():
    fake = world()
    call(crams.run_inject, fake, PC)
    fake.fail[("/submissions/edit", PROJECT_TRACKER)] = (
        'HTTP 400: Invalid option: "Not applicable" ... End Application(end_applic_1)')
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK and "End Application N/A quirk on project O459E6" in out
    assert fake.edits(LAB_SCALE) == [] and fake.edits(PROJECT_QUERY) == []
    assert all("end_applic_1" not in b.get("data", {}) for _, b in fake.writes())


@pytest.mark.parametrize("pt,pq", [(pt_record(**{"@get_data_f": "OTHER"}), None),          # id mismatch
                                   (None, {"project_co": PC, "current_st_2": "Lab Sample"}),   # past cleared
                                   (None, None)])                                               # writable before V4.1
def test_status_never_writes_project_query(pt, pq):
    fake = world(pt=pt, pq=pq)
    call(crams.run_inject, fake, PC)
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK and fake.edits(PROJECT_QUERY) == []
    assert out.count("not written (workflow guard)") == 1                                     # V5: Project Query only


def test_status_dry_run_reads_only():
    fake = world()
    call(crams.run_inject, fake, PC)
    n = len(fake.writes())
    code, out = call(crams.run_status, fake, PC, dry_run=True)
    assert code == EXIT_OK and len(fake.writes()) == n and "would update" in out


# ---------------------------------------------------------------- V3.1: decided via workflow marker, signed Criticals
@pytest.mark.parametrize("gate,toggle,marker", [("G1", "send_to_rd", "task_for_r_1"),
                                                ("G2", "send_to_pilot", "task_for_p")])
def test_gate_decided_via_workflow_marker_when_toggle_reset(gate, toggle, marker):
    """The live PT workflow sets the toggle back to "No" and fills the marker: still decided."""
    fake = world(pt=pt_record(**{toggle: "No", marker: "Sample to be initiated"}))
    st, _ = crams.read_state(ClappiaClient(crams.load_config(dict(ENV), None), transport=fake), PC)
    assert st.decided(gate) and DECISION_LABEL_OF[gate] not in st.awaiting(gate)
    fake2 = world(pt=pt_record(**{toggle: "No", marker: None}))
    st2, _ = crams.read_state(ClappiaClient(crams.load_config(dict(ENV), None), transport=fake2), PC)
    assert not st2.decided(gate) and DECISION_LABEL_OF[gate] in st2.awaiting(gate)


DECISION_LABEL_OF = {"G1": "Send to R&D", "G2": "Send to pilot"}


def test_g1_green_via_marker_with_toggle_reset_to_no():
    fake = world(pt=pt_record(send_to_rd="No", task_for_r_1="Sample to be initiated"))
    call(crams.run_inject, fake, PC)
    close_gate(fake, "G1")
    fake.rec(LAB_SCALE, "LS1")["submissionFieldValues"]["ownership_accepted"] = ["Accepted"]
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK and pt_vals(fake)["traffic_light"] == "Green"
    assert pt_vals(fake)["sg_cleared_stage"] == "Lab Sample"
    assert all(not ({"send_to_rd", "task_for_r_1", "task_for_p", "send_to_pilot"} & set(b.get("data", {})))
               for _, b in fake.writes())


def test_g2_green_via_marker_with_toggle_reset_to_no():
    fake = world(pt=pt_record(send_to_rd="No", task_for_r_1="Sample to be initiated",
                              send_to_pilot="No", task_for_p="Pilot to be initiated"))
    call(crams.run_inject, fake, PC)
    close_gate(fake, "G1")
    fake.rec(LAB_SCALE, "LS1")["submissionFieldValues"]["ownership_accepted"] = ["Accepted"]
    assert call(crams.run_open_gate, fake, PC, "G2")[0] == EXIT_OK
    close_gate(fake, "G2")
    code, out = call(crams.run_status, fake, PC)
    assert code == EXIT_OK and pt_vals(fake)["traffic_light"] == "Green"
    assert pt_vals(fake)["sg_cleared_stage"] == "Pilot Batch" and pt_vals(fake)["sg_g2_ready"] == "Yes"


@pytest.mark.parametrize("decision,signature,na_reason,closed,label", [
    ("Approve", None, None, False, "DF-G1 (unsigned)"),
    ("Approve with conditions", None, None, False, "DF-G1 (unsigned)"),
    ("Approve", SIGNATURE, None, True, None),
    ("Approve with conditions", SIGNATURE, None, True, None),
    ("Not applicable", None, "Reagent dropped from route", True, None),
    ("Not applicable", None, None, False, "DF-G1 (no N/A reason)"),
    ("Reject", SIGNATURE, None, False, "DF-G1"),
])
def test_critical_closed_only_when_signed(decision, signature, na_reason, closed, label):
    fake = world()
    call(crams.run_inject, fake, PC)
    close_gate(fake, "G1")
    decide(item(fake, "DF-G1"), decision, signature, na_reason)
    code, out = call(crams.run_status, fake, PC)
    pt = pt_vals(fake)
    assert (pt["sg_g1_ready"] == "Yes") is closed
    if closed:
        assert pt["traffic_light"] == "Amber" and pt["sg_blockers"] == "Awaiting: Send to R&D, Lab Scale ownership"
        assert pt["open_critical"] == "0"
    else:
        assert pt["traffic_light"] == "Red" and pt["sg_blockers"] == f"Critical: {label}"
        assert pt["open_critical"] == "1"


@pytest.mark.parametrize("ticked,item_status,na_reason,closed", [
    ("Not applicable", "Not applicable", None, False),
    ("Not applicable", "Not applicable", "No customer spec at this stage", True),
    ("Yes", "Done", None, True),
    ("No", "Open", None, False),
])
def test_standard_not_applicable_needs_na_reason(ticked, item_status, na_reason, closed):
    fake = world()
    call(crams.run_inject, fake, PC)
    close_gate(fake, "G1")
    v = item(fake, "G1-05")
    v["ticked"], v["item_status"], v["na_reason"] = [ticked], [item_status], [na_reason]
    call(crams.run_status, fake, PC)
    pt = pt_vals(fake)
    assert (pt["sg_g1_ready"] == "Yes") is closed
    if closed:
        assert pt["sg_blockers"] == "Awaiting: Send to R&D, Lab Scale ownership"
    else:
        label = "G1-05 (no N/A reason)" if ticked == "Not applicable" else "G1-05"
        assert pt["traffic_light"] == "Amber" and pt["sg_blockers"] == f"Standard: {label}"
        assert pt["open_standard"] == "1"


def test_unsigned_hard_stop_shows_under_hard_stop():
    fake = world()
    call(crams.run_inject, fake, PC)
    close_gate(fake, "G1")
    decide(item(fake, "DF-R5"), "Approve")
    call(crams.run_status, fake, PC)
    assert pt_vals(fake)["sg_blockers"] == "HARD STOP: DF-R5 (unsigned)"


def test_signed_records_copies_and_keeps_base_id():
    recs = [{"item_id": "X", "item_class": "Critical", "decision": "Approve", "item_status": "Approve"}]
    out = crams.signed_records(recs)
    assert out[0]["item_id"] == "X (unsigned)" and out[0]["base_item_id"] == "X"
    assert out[0]["item_status"] == "Awaiting signature" and recs[0]["item_id"] == "X"   # input untouched


@pytest.mark.parametrize("field", ["send_to_rd", "task_for_r_1", "task_for_p", "send_to_pilot", "current_st_2"])
def test_decision_fields_never_writable(field):
    for mode in ("engine", "seed"):
        assert write_problems(mode, "edit", PROJECT_TRACKER, {field})


# ---------------------------------------------------------------- open-gate
def test_open_gate_refused_until_g1_passed_then_opens_g2():
    fake = world()
    call(crams.run_inject, fake, PC)
    code, out = call(crams.run_open_gate, fake, PC, "G2")
    assert code == EXIT_REFUSED and "G1 not passed" in out and len(fake.creates()) == 16
    code, out = call(crams.run_open_gate, fake, PC, "G2", skip_precondition=True)
    assert code == EXIT_REFUSED and "--skip-precondition is only allowed for FX-" in out
    close_gate(fake, "G1")
    fake.rec(PROJECT_TRACKER, "PT1")["submissionFieldValues"]["send_to_rd"] = ["Yes"]
    fake.rec(LAB_SCALE, "LS1")["submissionFieldValues"]["ownership_accepted"] = ["Accepted"]
    code, out = call(crams.run_open_gate, fake, PC, "G2")
    assert code == EXIT_OK, out
    g2 = [c["data"] for c in fake.creates()][16:]
    assert len(g2) == 17 and all(d["gate"] == ["G2"] for d in g2)
    assert [e["data"] for e in fake.edits(PROJECT_TRACKER)] == [{"sg_current_gate": ["G2 Sample"]}]
    # status at G2: experiments-may-start text; V5: Lab Scale written again, L-8 decides sg_l8_ok
    code, out = call(crams.run_status, fake, PC)
    assert pt_vals(fake)["checkpoint_status"].startswith("No — open:")
    assert rfv(fake.rec(LAB_SCALE, "LS1"))["sg_l8_ok"] == "No"
    decide(item(fake, "L-8"), "Approve with conditions")          # unsigned: not OK yet
    call(crams.run_status, fake, PC)
    assert rfv(fake.rec(LAB_SCALE, "LS1"))["sg_l8_ok"] == "No"
    item(fake, "L-8")["approver_signature"] = [SIGNATURE]
    call(crams.run_status, fake, PC)
    assert rfv(fake.rec(LAB_SCALE, "LS1"))["sg_l8_ok"] == "Yes"


# ---------------------------------------------------------------- V3.2: carry-forward
def g1_passed_world(conditions="Replace benzene before scale-up", signed=True, parent="DF-R5"):
    """O459E6 after G1: every item closed (signed), G1 decided, Lab Scale ownership accepted; `parent` decided
    Approve with conditions."""
    fake = world(pt=pt_record(send_to_rd="No", task_for_r_1="Sample to be initiated"))
    call(crams.run_inject, fake, PC)
    close_gate(fake, "G1")
    v = item(fake, parent)
    decide(v, "Approve with conditions", signature=SIGNATURE if signed else None)
    v["conditions"] = [conditions]
    fake.rec(LAB_SCALE, "LS1")["submissionFieldValues"]["ownership_accepted"] = ["Accepted"]
    return fake


def cf_creates(fake):
    return [c["data"] for c in fake.creates(CHECKLIST) if c["data"].get("source") == ["Carry-forward"]]


def test_open_gate_creates_carry_forward_item_from_signed_condition():
    fake = g1_passed_world()
    call(crams.run_status, fake, PC)                      # a signed approval with conditions closes the item
    assert pt_vals(fake)["traffic_light"] == "Green"
    code, out = call(crams.run_open_gate, fake, PC, "G2")
    assert code == EXIT_OK, out
    assert "17 core items, 1 carry-forward item(s)" in out
    parent = item(fake, "DF-R5")
    (d,) = cf_creates(fake)
    assert d["item_id"] == "DF-R5-C1" and d["gate"] == ["G2"] and d["item_class"] == ["Standard"]
    assert d["item_title"] == d["acceptance_criterion"] == "Replace benzene before scale-up"
    assert d["idempotency_key"] == f"{PC}|G2|DF-R5-C1" and d["checkpoint"] == ["Before gate decision"]
    assert d["owner_email"] == parent["owner_email"][0] and d["approver_email"] == parent["approver_email"][0]
    assert d["approver_role"] == parent["approver_role"][0] and d["hard_stop"] == ["No"]
    assert len(fake.creates(CHECKLIST)) == 16 + 18
    assert [e["data"] for e in fake.edits(PROJECT_TRACKER)][-1] == {"sg_current_gate": ["G2 Sample"]}


@pytest.mark.parametrize("conditions,expected", [
    ("Replace benzene", ["DF-R5-C1"]),
    ("Replace benzene\nRe-test residual solvent\r\n\n  Confirm supplier  ", ["DF-R5-C1", "DF-R5-C2", "DF-R5-C3"]),
])
def test_carry_forward_one_item_per_condition_line(conditions, expected):
    fake = g1_passed_world(conditions=conditions)
    assert call(crams.run_open_gate, fake, PC, "G2")[0] == EXIT_OK
    made = cf_creates(fake)
    assert [d["item_id"] for d in made] == expected
    assert made[-1]["item_title"] == condition_last(conditions)


def condition_last(text):
    return [ln.strip() for ln in text.splitlines() if ln.strip()][-1]


def test_carry_forward_skips_unsigned_empty_and_plain_approve():
    recs = crams.signed_records([
        {"item_id": "A", "gate": "G1", "item_class": "Critical", "decision": "Approve with conditions",
         "item_status": "Approve with conditions", "conditions": "x"},                              # unsigned
        {"item_id": "B", "gate": "G1", "item_class": "Critical", "decision": "Approve with conditions",
         "approver_signature": SIGNATURE, "conditions": "  \n "},                                   # no lines
        {"item_id": "C", "gate": "G1", "item_class": "Critical", "decision": "Approve",
         "approver_signature": SIGNATURE, "conditions": "x"},                                        # no conditions decision
        {"item_id": "D", "gate": "G1", "item_class": "Critical", "decision": "Approve with conditions",
         "approver_signature": SIGNATURE, "conditions": "x", "superseded": "Yes"},                  # superseded
        {"item_id": "E", "gate": "G2", "item_class": "Critical", "decision": "Approve with conditions",
         "approver_signature": SIGNATURE, "conditions": "x"},                                        # wrong gate
        {"item_id": "F", "gate": "G1", "item_class": "Standard", "decision": "Approve with conditions",
         "approver_signature": SIGNATURE, "conditions": "x"},                                        # not Critical
    ])
    items, notes = crams.carry_forward_items(recs, PC, "G2")
    assert items == [] and notes == ["A: 1 condition(s) not carried forward: decision not signed"]


def test_carry_forward_command_for_open_gate_is_idempotent():
    fake = g1_passed_world()
    assert call(crams.run_open_gate, fake, PC, "G2")[0] == EXIT_OK
    item(fake, "DF-G1")["decision"] = ["Approve with conditions"]          # a later condition on another parent
    item(fake, "DF-G1")["item_status"] = ["Approve with conditions"]
    item(fake, "DF-G1")["conditions"] = ["Licence copy on file"]
    n = len(fake.writes())
    code, out = call(crams.run_carry_forward, fake, PC, "G2", dry_run=True)
    assert code == EXIT_OK and "would create Checklist item O459E6|G2|DF-G1-C1" in out
    assert "skipped      Checklist item O459E6|G2|DF-R5-C1  -- already exists" in out
    assert len(fake.writes()) == n                        # dry run: reads only
    code, out = call(crams.run_carry_forward, fake, PC, "G2")
    assert code == EXIT_OK and "summary: created=1, updated=0, skipped=1, error=0" in out
    assert fake.edits(PROJECT_TRACKER)[-1]["data"] == {"sg_current_gate": ["G2 Sample"]}   # nothing new on PT
    edits_before = len(fake.edits())
    code, out = call(crams.run_carry_forward, fake, PC, "G2")
    assert code == EXIT_OK and "created=0" in out and len(fake.edits()) == edits_before


def test_carry_forward_command_refuses_gate_not_open():
    fake = g1_passed_world()
    code, out = call(crams.run_carry_forward, fake, PC, "G2")
    assert code == EXIT_REFUSED and "G2 is not open for O459E6" in out and fake.creates(CHECKLIST)[16:] == []
    code, out = call(crams.run_carry_forward, fake, PC, "G3")            # V5: G3 supported, but not open
    assert code == EXIT_REFUSED and "G3 is not open for O459E6" in out
    code, out = call(crams.run_carry_forward, fake, PC, "G4")
    assert code == EXIT_REFUSED and "not supported" in out


def test_carry_forward_cli_is_crams_only(capsys):
    with pytest.raises(SystemExit):
        cli_main(["carry-forward", "--project", PC, "--gate", "G2"])
    assert "carry-forward is for the crams profile only" in capsys.readouterr().err


def test_fx6_risk_evidence_are_urls():
    d = json.load(open(FX6, encoding="utf-8"))
    assert [r["risk_evidence"] for r in d["risks"]] == [
        "https://example.com/O459E6-route-reagent-list",
        "https://example.com/O459E6-EU-273-2004-annex",
        "https://example.com/O459E6-patent-family-search"]


# ---------------------------------------------------------------- seed-fx
def seed_world():
    f = LiveFake()
    f.seed(PROJECT_TRACKER, pt_record(**{fl: None for fl in PT_ROLE_FIELDS + PT_RISK_FIELDS}), "PT1")
    return f


@pytest.fixture
def unguarded(monkeypatch):
    """The Lab Scale create path as it works once the Lab Scale workflow is guarded (V4.1: it is not yet, so
    WORKFLOW_GUARDED blocks every Lab Scale write; see test_seed_fx_creates_no_lab_scale_while_guarded)."""
    from stagegate import profiles
    monkeypatch.setattr(profiles, "WORKFLOW_GUARDED", {})
    monkeypatch.setattr(crams, "WORKFLOW_GUARDED", {})


def test_seed_fx_creates_no_lab_scale_while_guarded():
    fake = seed_world()
    code, out = call(crams.run_seed_fx, fake, str(FX6))
    assert code == EXIT_OK, out
    assert fake.creates(LAB_SCALE) == [] and [e["appId"] for e in fake.edits()] == [PROJECT_TRACKER]
    assert "info         Lab Scale  -- not created (workflow guard)" in out
    code, out = call(crams.run_seed_fx, fake, str(FX6), dry_run=True)
    assert "not created (workflow guard)" in out and "would create=0" in out


def test_seed_fx_writes_only_seed_fields_and_creates_lab_scale(unguarded):
    fake = seed_world()
    code, out = call(crams.run_seed_fx, fake, str(FX6))
    assert code == EXIT_OK, out
    (edit,) = fake.edits()
    assert edit["appId"] == PROJECT_TRACKER and edit["submissionId"] == "PT1"
    data = edit["data"]
    assert not any(k.startswith(("send_to", "send_for")) or k in ("sg_enabled", "end_applic_1") for k in data)
    assert data["risk_rule"] == ["DF-R5", "DF-G1", "DF-R3"]                       # text: flat
    assert data["risk_score"] == [["5"], ["4"], ["3"]]                             # dropdown: nested
    assert data["risk_confidence"] == [["High"], ["High"], ["Medium"]]
    assert fake.rec(PROJECT_TRACKER, "PT1")["submissionFieldValues"]["risk_score"] == ["5", "4", "3"]  # reads flat
    assert "risk_learning_id" not in data          # empty in every copy: not sent
    assert data["stages_in_scope"] == ["Stage 1 – Lab and sample", "Stage 2 – Pilot"]
    assert all(data[f] == A for f in PT_ROLE_FIELDS)
    (create,) = fake.creates()
    assert create["appId"] == LAB_SCALE and create["data"] == {"get_data_f_1": "PT1", "sg_enabled": ["Yes"]}
    (ls,) = fake.apps[LAB_SCALE]
    assert f"Lab Scale {ls['submissionId']}  -- read back by project_fo=O459E6: exactly 1 record" in out
    assert 'raw risk section read back: {"risk_finding": ["TEST: route uses benzene' in out
    # and the seeded record injects 16 items
    code, out = call(crams.run_inject, fake, PC)
    assert code == EXIT_OK and len(fake.creates(CHECKLIST)) == 16
    # re-run: nothing to do
    n = len(fake.writes())
    code, out = call(crams.run_seed_fx, fake, str(FX6))
    assert code == EXIT_OK and len(fake.writes()) == n and "no change" in out and "already exists" in out


def test_live_fake_rejects_flat_dropdown_lists_in_risk_section_like_clappia():
    fake = seed_world()
    from stagegate.clappia import Config
    client = ClappiaClient(Config(api_key="k", base_url="https://fake.test", workplace_id="WP1",
                                  user_email="bot@example.com"), transport=fake)
    with pytest.raises(ClappiaError, match="Multiple values are not allowed for field 'risk_score'"):
        client.edit_submission(PROJECT_TRACKER, "PT1", {"risk_score": ["5", "4", "3"]})
    with pytest.raises(ClappiaError, match="pulled fields from other apps cannot be changed"):
        client.create_submission(LAB_SCALE, {"project_fo": PC, "sg_enabled": ["Yes"]})


def test_seed_fx_lab_scale_readback_waits_for_lookup_to_fill(unguarded):
    """Live: project_fo is filled a moment after the create; the read-back retries (read only)."""
    fake = seed_world()
    real = fake.__call__
    pending = {}

    def late(url, headers, body, timeout):
        out = real(url, headers, body, timeout)
        if url.endswith("/create") and body["appId"] == LAB_SCALE:       # hide project_fo for 2 reads
            rec = fake.rec(LAB_SCALE, out["submissionId"])["submissionFieldValues"]
            pending["v"], pending["n"] = rec.pop(LS_KEY), 2
        elif url.endswith("getSubmissions") and pending.get("n") is not None:
            pending["n"] -= 1
            if pending["n"] < 0:
                fake.apps[LAB_SCALE][0]["submissionFieldValues"][LS_KEY] = pending.pop("v")
                pending["n"] = None
        return out

    waits = []
    out = io.StringIO()
    code = crams.run_seed_fx(str(FX6), env=dict(ENV), out=out, sleep=waits.append,
                             client_factory=lambda cfg: ClappiaClient(cfg, transport=late))
    assert code == EXIT_OK, out.getvalue()
    assert "read back by project_fo=O459E6: exactly 1 record" in out.getvalue()
    assert len(waits) >= 1 and len(fake.creates(LAB_SCALE)) == 1      # waited, never re-created


def test_seed_fx_partly_seeded_risks_rewrites_all_risk_fields_then_no_change():
    """As live O459E6 stood on 2026-12-11 17:40: finding/rule/score/confidence written, evidence not."""
    d = json.load(open(FX6, encoding="utf-8"))
    part = {f: [str(r[f]) for r in d["risks"]] for f in ("risk_finding", "risk_rule", "risk_score", "risk_confidence")}
    fake = LiveFake()
    fake.seed(PROJECT_TRACKER, pt_record(**{**{fl: None for fl in PT_ROLE_FIELDS + PT_RISK_FIELDS}, **part}), "PT1")
    code, out = call(crams.run_seed_fx, fake, str(FX6), dry_run=True)
    assert code == EXIT_OK and fake.writes() == []
    assert "'risk_evidence'" in out and "'risk_score'" in out       # all risk fields go together
    code, out = call(crams.run_seed_fx, fake, str(FX6))
    (edit,) = fake.edits()
    assert set(edit["data"]) >= {"risk_finding", "risk_rule", "risk_score", "risk_evidence", "risk_confidence"}
    assert "risk_learning_id" not in edit["data"]
    n = len(fake.writes())
    code, out = call(crams.run_seed_fx, fake, str(FX6))
    assert code == EXIT_OK and len(fake.writes()) == n and "Project Tracker PT1  -- no change" in out


def test_seed_fx_refuses_codes_outside_test_codes_even_with_env_override(tmp_path):
    fake = seed_world()
    env = {**ENV, "SG_TEST_CODES": "X1"}
    code, out = call(crams.run_seed_fx, fake, str(FX6), env=env)
    assert code == EXIT_REFUSED and fake.calls == []


def test_seed_fx_refuses_send_fields(tmp_path):
    d = json.load(open(FX6, encoding="utf-8"))
    d["project_tracker"]["send_to_rd"] = "Yes"
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(d), encoding="utf-8")
    fake = seed_world()
    code, out = call(crams.run_seed_fx, fake, str(p))
    assert code == EXIT_REFUSED and "not role or charter fields" in out and fake.calls == []


def test_seed_fx_lab_scale_create_rejected_is_reported_not_retried(unguarded):
    fake = seed_world()
    fake.fail[("/submissions/create", LAB_SCALE)] = "HTTP 400: process_wr is required"
    code, out = call(crams.run_seed_fx, fake, str(FX6))
    assert code == EXIT_ERRORS and "create rejected (not retried, no dummy files uploaded)" in out
    assert len(fake.creates(LAB_SCALE)) == 1


# ---------------------------------------------------------------- CLI
@pytest.mark.parametrize("argv,msg", [
    (["inject", "--project", PC], "the test profile takes a fixture path"),
    (["inject", "fixtures/FX-1.json", "--profile", "crams"], "the crams profile takes --project"),
    (["status", "fixtures/FX-1.json", "--profile", "crams"], "the crams profile takes --project"),
    (["seed-fx", str(FX6)], "seed-fx is for the crams profile only"),
])
def test_cli_profile_argument_errors(argv, msg, capsys):
    with pytest.raises(SystemExit):
        cli_main(argv)
    assert msg in capsys.readouterr().err
