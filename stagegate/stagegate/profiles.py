"""App profiles (V3).

`test`  : the SG-TEST apps (Project Master / Gate Items / Gate Decision), configured from .env exactly as
          before V3. Nothing in this module is used by the test profile.
`crams` : the live CRAMS apps in workplace COV908887. Everything the script may read or write there is
          hard-coded below; GuardedWriter refuses any other write BEFORE the API call.

crams rules:
  - never create or delete a Project Tracker, Lab Scale or Project Query record (seed-fx's Lab Scale create stays
    blocked by the V4.1 workflow guard)
  - never write Project Query (V4.1 workflow guard: its edit workflow acts on current values on every save)
  - V5: status writes Lab Scale sg_enabled / checkpoint_status / sg_l8_ok, changed values only, and skips a record
    whose workflow would re-fire (send_to_pd = Yes, order_plac or rm_deliver filled) until LABSCALE_FIRE_ONCE_LIVE
  - V5: Checklist evidence_url / ticked edits only with CHECKLIST_EDITS_LIVE, Sourcing Readiness only with
    SOURCING_WRITES_LIVE (data/settings.yaml); off, live runs list them as "would ..." and make none
  - V5: backfill-flags writes only the fire-once flag fields of addendum D/E (BACKFILL_FLAGS), never a trigger
  - V5: dates are written YYYY-MM-DD only; a v2 field missing from the live app is skipped and noted once
  - never write end_applic_1, never write Project Tracker sg_enabled, never write a Send to / Send for field,
    never write Checklist finance_sent (V4.1)
  - baseline writes a Project Tracker role field only while it is empty (V4.1, create-only)
  - project codes must be in data/sg_allowlist.txt (V4; --allow-live does not override it)
  - seed-fx writes test data, so it stays on SG_TEST_CODES (.env, comma-separated exact codes)
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path

PROFILES = ("test", "crams")
DEFAULT_PROFILE = "test"

# ---------------------------------------------------------------- crams apps
PROJECT_TRACKER = "PRO634792"   # projects record
CHECKLIST = "STA077565"         # Stage-Gate Checklist (same fields as SG-TEST Gate Items SGT584136)
LAB_SCALE = "VEN417614"         # 3. Lab Scale Development: G1 hand-over + G2 checks
PROJECT_QUERY = "PRO348491"     # 1. Project Query: status category guard
TASK_TRACKER = "RUB799831"      # read only: post-write check that no workflow created tasks
# V5 (IDs from the saved app definitions, 24 Dec 2026)
RD_UPDATE = "PRO965413"         # 2. R&D Update: G1-09 (norms_status); backfill-flags --app rd
PROCESS_DESIGN = "QPG427984"    # Process Design: G3 auto-evidence; V6 writes open_revie / closed_rev (B4)
SOURCING = "CVB534684"          # Sourcing Readiness: sr_lines_pass / sr_ready_* (SOURCING_WRITES_LIVE)
PILOT = "LAB467963"             # 4. Pilot: P-9 batch yields; backfill-flags --app pilot
APP_LABELS = {PROJECT_TRACKER: "Project Tracker", CHECKLIST: "Checklist", LAB_SCALE: "Lab Scale",
              PROJECT_QUERY: "Project Query", RD_UPDATE: "R&D Update", PROCESS_DESIGN: "Process Design",
              SOURCING: "Sourcing Readiness", PILOT: "Pilot"}
RD_KEY, PD_KEY, SR_KEY, PILOT_KEY = "project_co", "project_fo_1", "project_fo", "project_co"

# ---------------------------------------------------------------- Project Tracker field map
PT_KEY, PT_KEY_FALLBACK = "code_proj", "project_co"
PT_SWITCH = "sg_enabled"                       # process only records with "Yes"; never written
PT_ROLE_FIELDS = ("sponsor_email", "project_lead_email", "bd_poc_email", "rd_lead_email", "chemist_email",
                  "analytical_lead_email", "procurement_email", "process_lead_email", "pilot_lead_email",
                  "founder_approver_email", "csio_approver_email")
PT_CHARTER_FIELDS = ("stages_in_scope", "baseline_route", "objectives", "out_of_scope", "gmp_status",
                     "regulatory_note", "spec_document_link", "method_status", "assumptions",
                     "target_rmc_usd_kg", "deliverables", "stage_timeline")
PT_RISK_FIELDS = ("risk_finding", "risk_rule", "risk_score", "risk_evidence", "risk_learning_id",
                  "risk_confidence")
RISK_MAX_COPIES = 30
# Dropdowns inside the risk section: WRITTEN as nested one-item lists per copy ([["5"], ["4"]]); a flat list is
# rejected as a multi-value ("Multiple values are not allowed"). Text fields are written flat; reads are flat.
# (Verified on O459E6, 2026-12-11.)
RISK_SELECT_FIELDS = frozenset({"risk_score", "risk_confidence"})
PT_SEND = {"G1": "send_to_rd", "G2": "send_to_pilot", "G3": "send_to_comm"}   # read only: the people's decision
# Read only (V3.1). The live PT edit workflow resets the Send toggle to "No" after it fires and fills this marker
# (task_for_r_1 = "Sample to be initiated"), so a filled marker also means the gate was decided.
# G3 has no marker (V5): the send_to_comm branch only sends one email, so send_to_comm = "Yes" is the decision.
PT_MARKER = {"G1": "task_for_r_1", "G2": "task_for_p"}
PT_QUERY_LINK = "@get_data_f"                           # Project Query submission ID
PT_GATE, PT_CLEARED = "sg_current_gate", "sg_cleared_stage"
PT_CATEGORY, PT_BLOCKERS = "current_st_2", "sg_blockers"
GATE_LABELS = {"G1": "G1 Proposal", "G2": "G2 Sample", "G3": "G3 Pilot"}
LABEL_GATES = {"": "G1", "G1 Proposal": "G1", "G2 Sample": "G2", "G3 Pilot": "G3"}
STAGE_RANK = {"Proposal": 1, "Lab Sample": 2, "Pilot Batch": 3, "Campaign": 4}  # anything else: 1
CLEARED_BY_GATE = {"G1": "Lab Sample", "G2": "Pilot Batch", "G3": "Campaign"}
READY_FIELD = {"G1": "sg_g1_ready", "G2": "sg_g2_ready"}
# V5 (addendum A): G3's guard field. Unlike G1/G2 it is "Yes" when every G3 CRITICAL item is closed (or G3 is
# baselined / the project is already in Campaign). Written only for projects at G3, so G1/G2 writes are unchanged.
G3_READY = "sg_g3_ready"
DEV_TYPE = "dev_type"                       # Project Tracker, from Project Query dev_fam (addendum A)
CHEMIST_BASELINE = "sg_chemist_baseline"    # Project Tracker: the chemist the checklist was built for
PILOT_STARTED = "pilot_ini_1"               # Project Tracker: filled once the pilot has started (addendum C)
PQ_DEV_FAM = "dev_fam"
DEV_TYPES = ("Development", "Familiarization")


@dataclass(frozen=True)
class StartPoint:
    """Where `baseline` (V4) puts a project that is already running."""
    gate: str
    cleared: str               # sg_cleared_stage
    baselined: tuple = ()      # earlier gates: marked in sg_blockers, no checklist items
    checklist: bool = True     # False: the gate has no template yet (G3 comes in V5)


BASELINED = "baselined 16 Dec"
# Project Tracker current_st_2, trimmed and casefolded. Any other category is skipped.
START_POINTS = {
    "proposal": StartPoint("G1", "Proposal"),
    "lab sample": StartPoint("G2", "Lab Sample", ("G1",)),
    "sample": StartPoint("G2", "Lab Sample", ("G1",)),
    "pilot batch": StartPoint("G3", "Pilot Batch", ("G1", "G2")),     # V5: G3 template (data/g3_core.yaml)
    # cleared "Campaign", not "Pilot Batch": sg_stage_guard blocks every save of a record past its cleared stage.
    # G3 is already passed: no G3 items, sg_g3_ready = Yes (addendum A).
    "campaign": StartPoint("G3", "Campaign", ("G1", "G2"), checklist=False),
}

# ---------------------------------------------------------------- Lab Scale / Project Query field map
LS_KEY, LS_OWNERSHIP, LS_L8 = "project_fo", "ownership_accepted", "sg_l8_ok"
# project_fo is pulled from Project Tracker and cannot be written. A Lab Scale record is created through its
# lookup field instead: get_data_f_1 = the Project Tracker submissionId; Clappia then fills project_fo.
LS_LOOKUP = "get_data_f_1"
L8_ITEM = "L-8"
L8_OK_STATUSES = ("Approve", "Approve with conditions", "Not applicable")
PQ_KEY, PQ_CATEGORY = "project_co", "current_st_2"
# V5 Lab Scale safety rule (ticket #1): until Lab Scale v2 (fire-once flags) is live, an edit re-runs these
# workflow steps on the record's current values. A record is written only if none of them is set.
LS_REFIRE = (("send_to_pd", "Yes"), ("order_plac", None), ("rm_deliver", None))   # None: any non-empty value
# V5.1: branches "if" / "if_6" (send_to_su = Yes) create, or archive and recreate, the Supply task and email
# team.supply on EVERY edit; v2 has no fire-once flag for them, so this check stays when LABSCALE_FIRE_ONCE_LIVE is on.
LS_SEND_TO_SUPPLY = "send_to_su"

# ---------------------------------------------------------------- V5 read-only evidence sources
# Process Design (QPG427984) v2: every field the script reads, in one map (V5.2: field IDs read in the designer on
# 24 Dec). None = no field ID yet: the item stays manual and the dry run says "source not built yet" (P-3 waits for
# ELN build B8). P-5 is manual: pdr_open_comments (free text) and pdr_review_rounds (text) are shown in status only.
PD_FIELDS = {
    "pdr_status": "pdr_status", "pdr_approved_date": "pdr_approved_date",        # P-4: "Draft"/"In review"/"Approved"
    "pdr_rd_sign": "pdr_rd_sign", "pdr_pe_sign": "pdr_pe_sign",                 # P-4 evidence: R&D, Process Eng.
    "pfd_ack_sign": "pfd_ack_sign", "pfd_ack_date": "pfd_ack_date",             # P-6
    "pd_opt_report": "pd_opt_report", "pd_stability": "pd_stability", "pd_dsc_rc": "pd_dsc_rc",   # P-2
    "pd_mass_balance": "pd_mass_balance", "pd_solvent_rec": "pd_solvent_rec",
    "pdr_open_comments": "pdr_open_comments", "pdr_review_rounds": "pdr_review_rounds",          # P-5 (shown only)
    "tech_trans_1": "tech_trans_1", "closure_re": "closure_re",                 # GATE-2 files
    "close_pe_sign": "close_pe_sign", "close_rd_sign": "close_rd_sign",         # GATE-2 signatures (no EM field)
    # V6 (24 Dec): P-3 reads the ELN norms check (filled by B8); status writes the review-log counts (B4)
    "norms_result": "eln_norms_", "norms_detail": "eln_norms__1",               # P-3: "Pass"/"Fail" + detail text
    "review_open": "open_revie", "review_closed": "closed_rev",                 # B4: ELN review-log counts
}
NORMS_PASS, NORMS_FAIL = "Pass", "Fail"
# V6 (B4) / V7: the only Process Design fields any command writes (status, PD_REVIEW_WRITES_LIVE, Process Design
# v2 live): the review-log counts and the ELN norms result
PD_WRITES = frozenset({PD_FIELDS["review_open"], PD_FIELDS["review_closed"],
                       PD_FIELDS["norms_result"], PD_FIELDS["norms_detail"]})   # V7: + the ELN norms result
# V6 (B4) safety rule, always on (as LS_SEND_TO_SUPPLY): the Process Design edit workflow runs these branches on
# every edit. A record holding any of them is never written. (field, value)
PD_REFIRE = (("equipment_", "Yes"), ("send_final", "Yes"), ("send_mappi", "Yes"), ("send_mappi_1", "Yes"),
             ("send_to_bd", "Yes"), ("overheads__2", "Yes"), ("project_ca", "Solvent Recovery"))
PD_STATUSES = ("Draft", "In review", "Approved")
GATE2_FIELDS = ("tech_trans_1", "closure_re", "close_pe_sign", "close_rd_sign")
EM_NOT_CAPTURED = "EM sign-off not captured in Clappia"
P2_UPLOADS = ("pd_opt_report", "pd_stability", "pd_dsc_rc", "pd_mass_balance", "pd_solvent_rec")
# 2. R&D Update (G1-09) and Project Tracker (G1-09, P-7)
RD_NORMS_STATUS, RD_NORMS_DATE, RD_STATUS = "norms_status", "norms_sign_date", "status"
RD_STATUS_TEXT = {"RMC Approval": "RMC sent, awaiting approval"}               # E3
PT_SAMPLE_BUDGET = ("budget_sample_file", "pm_sign_sample", "pm_sign_sample_date")
PT_PILOT_BUDGET = ("budget_pilot_file", "pm_sign_pilot", "pm_sign_pilot_date")
# Sourcing Readiness: repeating RM lines (parallel lists) and the summary the script writes (addendum A)
SR_STAGE, SR_COA, SR_QC = "rm_stage", "rm_coa_status", "rm_qc_sign"
# V5.2: rm_stage options matched exactly (option, summary label, ready field); rm_coa_status "Pending"/"Pass"/"Fail";
# rm_qc_sign a signature; sr_ready_* dropdowns "No"/"Yes"; sr_lines_pass text.
SR_STAGES = (("Lab sample", "Lab", "sr_ready_lab"), ("Pilot", "Pilot", "sr_ready_pilot"),
             ("Commercial", "Comm", "sr_ready_comm"))
SR_COA_PASS = "Pass"
SR_SUMMARY = "sr_lines_pass"
PILOT_YIELD, PILOT_RECOVERY, PILOT_COA = "batch_yield", "batch_recovery", "batch_coa"   # 4. Pilot repeating (P-9)
# V5.2: Checklist evidence_url is a text field with Validation = Url: only the Clappia link of the source record.
CLAPPIA_BASE = "https://covvalent.clappia.com"


def record_url(app: str, submission_id: str) -> str:
    """The Clappia link of a record, the only value written to Checklist evidence_url ("" without an id)."""
    return f"{CLAPPIA_BASE}/app/{app}/submissions/{submission_id}" if app and submission_id else ""


# V5.2: the live Checklist edit workflow emails Finance once on AND(item_id = "L-7", ticked = "Yes",
# finance_sent = ""). The engine never ticks these items (evidence only).
NEVER_TICK = frozenset({"L-7"})

# ---------------------------------------------------------------- write allowlists (hard-coded)
CHECKLIST_FIELDS = frozenset({
    "project_code", "gate", "item_id", "source", "item_title", "acceptance_criterion", "item_class",
    "hard_stop", "kickoff_finding", "owner_email", "approver_role", "approver_email", "idempotency_key",
    "superseded", "checkpoint", "kickoff_score",
    "done_by"})   # = engine.Item.to_clappia() keys + done_by (V4.1, crams only; read-only in the app, sent on create)
PT_WRITES = frozenset({"sg_current_gate", "traffic_light", "open_critical", "open_standard", "unacked_notes",
                       "sg_blockers", "checkpoint_status", "sg_g1_ready", "sg_g2_ready", "sg_cleared_stage",
                       "last_engine_run",
                       G3_READY, DEV_TYPE, CHEMIST_BASELINE})   # V5 (addendum A); sg_chemist_baseline write-once
LS_WRITES = frozenset({"sg_enabled", "checkpoint_status", "sg_l8_ok"})
PQ_WRITES = frozenset({"sg_enabled", "sg_cleared_stage"})
SR_WRITES = frozenset({SR_SUMMARY, *(f for _, _, f in SR_STAGES)})
# V5 auto-evidence (ticket #7, G1-09): the only Checklist fields the engine edits. Never a value a person entered
# (evidence_url only while empty; ticked only while empty or "No", never unticked); CHECKLIST_EDITS_LIVE.
CHECKLIST_EDITS = frozenset({"evidence_url", "ticked"})
# V4.1: role fields baseline may fill, CREATE-ONLY: written only while empty (fill_problems, checked before the edit).
BASELINE_ROLE_FILLS = frozenset({"sponsor_email", "project_lead_email", "rd_lead_email", "chemist_email",
                                 "analytical_lead_email", "procurement_email", "process_lead_email"})
# V5: baseline fills sg_chemist_baseline only while empty; status moves it to the new chemist after a C0-0b Note (V5.1)
CREATE_ONLY = BASELINE_ROLE_FILLS | {CHEMIST_BASELINE}
BASELINE_PT_WRITES = frozenset({PT_GATE, PT_CLEARED, PT_BLOCKERS, *READY_FIELD.values(), *BASELINE_ROLE_FILLS,
                                G3_READY, DEV_TYPE, CHEMIST_BASELINE,
                                "checkpoint_status"})      # V5 addendum C: "Yes — pilot already started (baselined)"
# V5 backfill-flags (addendum D/E): the fire-once flags per app, and nothing else. A trigger field is never in here.
BACKFILL_FLAGS = {
    LAB_SCALE: frozenset({"pd_docs_sent", "rm_delivery_task", "rm_approval_sent"}),
    RD_UPDATE: frozenset({"sg_review_sent", "sg_process_sent", "sg_goahead_sent", "sg_norms_email_sent",
                          "norms_sign_ref"}),
    PROJECT_QUERY: frozenset({"sg_rd_sent", "sg_process_sent", "sg_supp_sent", "sg_pdb_created"}),
    PILOT: frozenset({"rm_delivery_key", "rm_delivery_task"}),
}
# V5: fields that exist only in an app's v2 version (addendum A, B, D, E4). Until the app is listed in settings.yaml
# V2_LIVE_APPS, such a field counts as available only on a record that carries it; otherwise it is "not available
# yet" (skipped, noted once). Any OTHER field missing from a record is simply empty: Clappia leaves out fields that
# did not exist when the record was last saved, so a missing v1 field is never "not available".
V2_FIELDS = {
    "Project Tracker": frozenset({G3_READY, DEV_TYPE, CHEMIST_BASELINE, *PT_SAMPLE_BUDGET, *PT_PILOT_BUDGET}),
    "Lab Scale": BACKFILL_FLAGS[LAB_SCALE],
    "R&D Update": frozenset({RD_NORMS_STATUS, RD_NORMS_DATE, "norms_sign"}) | BACKFILL_FLAGS[RD_UPDATE],
    "Project Query": frozenset({PQ_DEV_FAM}) | BACKFILL_FLAGS[PROJECT_QUERY],
    "Sourcing Readiness": frozenset({SR_STAGE, SR_COA, SR_QC}) | SR_WRITES,
    "Process Design": frozenset(f for f in PD_FIELDS.values() if f),
    "Pilot": frozenset({PILOT_YIELD, PILOT_RECOVERY, PILOT_COA}) | BACKFILL_FLAGS[PILOT],
}
SEED_PT_WRITES = frozenset(PT_ROLE_FIELDS + PT_CHARTER_FIELDS + PT_RISK_FIELDS)
SEED_LS_CREATE = frozenset({"get_data_f_1", "sg_enabled"})

# (mode, operation, app) -> fields that operation may carry. Anything not listed is refused.
ALLOWED = {
    ("engine", "create", CHECKLIST): CHECKLIST_FIELDS,
    ("engine", "edit", PROJECT_TRACKER): PT_WRITES,
    # V5: status writes Lab Scale again, with the per-record safety rule (LS_REFIRE, crams.labscale_refire).
    # Still no ("engine", "edit", PROJECT_QUERY) until its workflow is guarded (WORKFLOW_GUARDED).
    ("engine", "edit", LAB_SCALE): LS_WRITES,
    ("engine", "edit", SOURCING): SR_WRITES,          # V5; live only with SOURCING_WRITES_LIVE
    ("engine", "edit", CHECKLIST): CHECKLIST_EDITS,   # V5; live only with CHECKLIST_EDITS_LIVE
    ("engine", "edit", PROCESS_DESIGN): PD_WRITES,    # V6; live only with v2 live and PD_REVIEW_WRITES_LIVE
    ("baseline", "create", CHECKLIST): CHECKLIST_FIELDS,
    ("baseline", "edit", PROJECT_TRACKER): BASELINE_PT_WRITES,
    ("seed", "edit", PROJECT_TRACKER): SEED_PT_WRITES,
    ("seed", "create", LAB_SCALE): SEED_LS_CREATE,
    **{("backfill", "edit", app): flags for app, flags in BACKFILL_FLAGS.items()},
}
# V5: the one place a WORKFLOW_GUARDED field may still be written (Lab Scale, with the safety rule).
GUARD_EXCEPTIONS = frozenset({("engine", "edit", LAB_SCALE)})
# Any app, any mode: End Application, the hand-off workflow markers, the status category and status, and the
# Checklist finance_sent flag (V4.1: a Clappia workflow owns it).
NEVER_WRITE = frozenset({"end_applic_1", "task_for_r_1", "task_for_p", "current_st_2", "current_st_3",
                         "finance_sent"})
PT_NEVER_WRITE = frozenset({PT_SWITCH})         # Project Tracker sg_enabled
NEVER_PREFIXES = ("send_to", "send_for")        # the people's Send to / Send for toggles
# V4.1: Project Query and Lab Scale run their edit workflows on every save and act on the record's current values
# (checked 22 Dec 2026 via the connector). Project Query's would email Harendra and Devendar, create RM-norms tasks,
# duplicate Project Tracker records (create_sub_6 / create_sub_1) and a Product Database record (create_sub_8,
# unconditional) on every edit; Lab Scale's (28 email steps) is unchecked. Until those workflows are guarded, no
# command in any mode writes these fields in these apps (per app: Project Tracker's own fields of the same names,
# e.g. sg_cleared_stage and checkpoint_status, are not affected).
# V5: Lab Scale is written by status again under the per-record safety rule (GUARD_EXCEPTIONS); every other mode
# (seed-fx's Lab Scale create) stays blocked.
WORKFLOW_GUARDED = {LAB_SCALE: LS_WRITES, PROJECT_QUERY: PQ_WRITES}

# Select fields per app: written as ["value"]. MULTI: multi-select (V2-16 comparison).
# V5 assumption: the new v2 Yes/No and type fields are dropdowns like sg_g1_ready (sg_g3_ready, dev_type, sr_ready_*).
SELECT_FIELDS = {
    PROJECT_TRACKER: frozenset({"sg_current_gate", "traffic_light", "sg_g1_ready", "sg_g2_ready", "sg_cleared_stage",
                                "stages_in_scope", "gmp_status", "method_status", G3_READY, DEV_TYPE}),
    LAB_SCALE: frozenset({"sg_enabled", "sg_l8_ok"}),
    PROJECT_QUERY: frozenset({"sg_enabled", "sg_cleared_stage"}),
    CHECKLIST: frozenset({"gate", "source", "item_class", "hard_stop", "superseded", "checkpoint", "ticked"}),
    SOURCING: frozenset({f for _, _, f in SR_STAGES}),
}
MULTI_SELECT = {PROJECT_TRACKER: frozenset({"stages_in_scope"})}

# Role routing differences from settings.yaml (the test profile keeps rd_chemists).
ROLE_ROUTING_OVERRIDES = {"Chemist": {"field": "chemist_email", "fallback": "rd_lead_email"}}


def crams_settings(settings: dict) -> dict:
    """settings.yaml as the crams profile uses it: role_routing with ROLE_ROUTING_OVERRIDES applied."""
    s = copy.deepcopy(settings)
    s["role_routing"] = {**(s.get("role_routing") or {}), **copy.deepcopy(ROLE_ROUTING_OVERRIDES)}
    return s


# ---------------------------------------------------------------- guards
class WriteRefused(RuntimeError):
    """A write outside the crams allowlist. Raised before any API call."""


def write_problems(mode: str, op: str, app: str, fields) -> list:
    """Why (mode, op, app, fields) is not allowed; empty list: allowed. With a dict (the payload) the values are
    checked too (V5.2): Checklist evidence_url only as an https:// link, and L-7 is never ticked."""
    data = fields if isinstance(fields, dict) else {}
    fields = set(fields)
    label = APP_LABELS.get(app, app)
    allowed = ALLOWED.get((mode, op, app))
    if allowed is None:
        return [f"{mode} may not {op} {label} records"]
    probs = []
    guarded = sorted(fields & WORKFLOW_GUARDED.get(app, frozenset()))
    if guarded and (mode, op, app) not in GUARD_EXCEPTIONS:
        probs.append(f"{label} field(s) {guarded} are never written: its workflow is not guarded yet")
    if not fields:
        probs.append(f"empty {op} on {label}")
    if fields - allowed:
        probs.append(f"field(s) {sorted(fields - allowed)} not in the {label} {op} allowlist")
    if fields & NEVER_WRITE:
        probs.append(f"field(s) {sorted(fields & NEVER_WRITE)} are never written")
    if app == PROJECT_TRACKER and fields & PT_NEVER_WRITE:
        probs.append(f"Project Tracker {sorted(fields & PT_NEVER_WRITE)} is never written")
    sends = sorted(f for f in fields if f.startswith(NEVER_PREFIXES))
    if sends:
        probs.append(f"Send to / Send for field(s) {sends} are never written")
    if app == CHECKLIST and "evidence_url" in data and not value(data["evidence_url"]).strip().startswith("https://"):
        probs.append("Checklist evidence_url takes only a link (Validation = Url): "
                     f"{value(data['evidence_url'])[:60]!r} is not https://")
    if app == CHECKLIST and "ticked" in data and value(data.get("item_id")).strip() in NEVER_TICK:
        probs.append(f"Checklist {value(data.get('item_id')).strip()} is never ticked by the script (Finance email)")
    return probs


class GuardedWriter:
    """The only way crams code writes. check() raises WriteRefused before the client is touched."""

    def __init__(self, client, mode: str):
        if mode not in ("engine", "seed", "baseline", "backfill"):
            raise ValueError(f"unknown write mode {mode!r}")
        self.client, self.mode = client, mode

    def check(self, op: str, app: str, data: dict) -> None:
        probs = write_problems(self.mode, op, app, data)
        if probs:
            raise WriteRefused(f"{op} on {APP_LABELS.get(app, app)} refused: " + "; ".join(probs))

    def create(self, app: str, data: dict) -> str:
        self.check("create", app, data)
        return self.client.create_submission(app, data)

    def edit(self, app: str, submission_id: str, data: dict) -> None:
        self.check("edit", app, data)
        self.client.edit_submission(app, submission_id, data)


def parse_test_codes(raw: str) -> frozenset:
    """SG_TEST_CODES: comma-separated exact project codes (blanks ignored)."""
    return frozenset(c.strip() for c in (raw or "").split(",") if c.strip())


ALLOWLIST_PATH = Path(__file__).resolve().parent.parent / "data" / "sg_allowlist.txt"


def read_codes(path) -> list:
    """Project codes from a text file: one per line, # comments and blank lines ignored, duplicates dropped, file
    order kept. UTF-8, or UTF-16 with a BOM (PowerShell 5.1 can write either)."""
    raw = Path(path).read_bytes()
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    codes = (line.split("#", 1)[0].strip() for line in text.splitlines())
    return list(dict.fromkeys(c for c in codes if c))


def load_allowlist() -> list:
    """The codes crams commands may write to (V4). A missing file allows nothing."""
    return read_codes(ALLOWLIST_PATH) if ALLOWLIST_PATH.is_file() else []


def fill_problems(stored: dict, fields) -> list:
    """V4.1 create-only role fields (V5: and sg_chemist_baseline): why writing `fields` over the record `stored` (raw
    or normalised) is refused. Such a field may be written only while it is empty."""
    return [f"Project Tracker {f} already holds {value(stored.get(f))!r}; create-only, not overwritten"
            for f in sorted(set(fields) & CREATE_ONLY) if value(stored.get(f)).strip()]


_BASELINED_PART = re.compile(r"(G[1-4]): baselined \S.*")


def split_baselined(blockers: str) -> tuple:
    """(baselined gates, their text) at the start of an sg_blockers value:
    "G1: baselined 16 Dec | Standard: L-2" -> (["G1"], "G1: baselined 16 Dec")."""
    gates, parts = [], []
    for part in (blockers or "").split(" | "):
        m = _BASELINED_PART.fullmatch(part.strip())
        if not m:
            break
        gates.append(m.group(1))
        parts.append(part.strip())
    return gates, " | ".join(parts)


# ---------------------------------------------------------------- reading live values
def value(raw) -> str:
    """One field as text. Live CRAMS apps return every field as a list, and an empty field as [null]:
    null and "" items are dropped, the rest joined with ", ". (clappia.fv would turn [null] into "None".)"""
    if isinstance(raw, list):
        return ", ".join(str(x) for x in raw if x is not None and x != "")
    return "" if raw is None else str(raw)


def rfv(submission: dict) -> dict:
    """Normalised field values of a live CRAMS record (value() of each field)."""
    return {k: value(v) for k, v in (submission.get("submissionFieldValues") or {}).items()}


def _num(s: str):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def same(stored, wanted, multi: bool = False) -> bool:
    """Does a stored value (raw or value()-normalised) equal a payload value? Numbers compare as numbers
    ("3" == 3 == "3.0"); multi-select options compare as sorted sets of comma-separated parts."""
    a, b = value(stored), value(wanted)
    if multi:
        split = lambda s: sorted(p.strip() for p in s.split(",") if p.strip())  # noqa: E731
        return split(a) == split(b)
    if a == b:
        return True
    na, nb = _num(a), _num(b)
    return na is not None and nb is not None and na == nb


def changed(stored: dict, wanted: dict, multi=()) -> dict:
    """Fields of `wanted` (payload form) that differ from `stored`."""
    return {k: v for k, v in wanted.items() if not same(stored.get(k), v, multi=k in multi)}


def stage_rank(stage: str) -> int:
    """Category rank as the Clappia sg_stage_guard computes it (leaf after '||'; unknown -> 1)."""
    leaf = (stage or "").split("||")[-1].strip()
    return STAGE_RANK.get(leaf, 1)


def next_cleared(current: str, g1_passed: bool, g2_passed: bool, g3_green: bool = False) -> str:
    """sg_cleared_stage after this run. Never moves backwards: the result is the higher of the stored
    stage and what the gates now clear (G1 -> Lab Sample; G2, only after G1 -> Pilot Batch; V5: G3 Green, only
    after G1 and G2 -> Campaign)."""
    target = "Proposal"
    if g1_passed:
        target = CLEARED_BY_GATE["G1"]
        if g2_passed:
            target = CLEARED_BY_GATE["G2"]
            if g3_green:
                target = CLEARED_BY_GATE["G3"]
    cur = current if current in STAGE_RANK else "Proposal"
    return cur if STAGE_RANK[cur] >= STAGE_RANK[target] else target
