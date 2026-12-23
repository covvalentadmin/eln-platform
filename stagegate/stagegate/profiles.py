"""App profiles (V3).

`test`  : the SG-TEST apps (Project Master / Gate Items / Gate Decision), configured from .env exactly as
          before V3. Nothing in this module is used by the test profile.
`crams` : the live CRAMS apps in workplace COV908887. Everything the script may read or write there is
          hard-coded below; GuardedWriter refuses any other write BEFORE the API call.

crams rules:
  - never create or delete a Project Tracker, Lab Scale or Project Query record (the one exception:
    `seed-fx` creates one Lab Scale record for a code in SG_TEST_CODES)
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
APP_LABELS = {PROJECT_TRACKER: "Project Tracker", CHECKLIST: "Checklist", LAB_SCALE: "Lab Scale",
              PROJECT_QUERY: "Project Query"}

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
PT_SEND = {"G1": "send_to_rd", "G2": "send_to_pilot"}   # read only: the people's gate decision
# Read only (V3.1). The live PT edit workflow resets the Send toggle to "No" after it fires and fills this marker
# (task_for_r_1 = "Sample to be initiated"), so a filled marker also means the gate was decided.
PT_MARKER = {"G1": "task_for_r_1", "G2": "task_for_p"}
PT_QUERY_LINK = "@get_data_f"                           # Project Query submission ID
PT_GATE, PT_CLEARED = "sg_current_gate", "sg_cleared_stage"
PT_CATEGORY, PT_BLOCKERS = "current_st_2", "sg_blockers"
GATE_LABELS = {"G1": "G1 Proposal", "G2": "G2 Sample", "G3": "G3 Pilot"}
LABEL_GATES = {"": "G1", "G1 Proposal": "G1", "G2 Sample": "G2"}
STAGE_RANK = {"Proposal": 1, "Lab Sample": 2, "Pilot Batch": 3, "Campaign": 4}  # anything else: 1
CLEARED_BY_GATE = {"G1": "Lab Sample", "G2": "Pilot Batch", "G3": "Campaign"}
READY_FIELD = {"G1": "sg_g1_ready", "G2": "sg_g2_ready"}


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
    "pilot batch": StartPoint("G3", "Pilot Batch", ("G1", "G2"), checklist=False),
    # cleared "Campaign", not "Pilot Batch": sg_stage_guard blocks every save of a record past its cleared stage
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

# ---------------------------------------------------------------- write allowlists (hard-coded)
CHECKLIST_FIELDS = frozenset({
    "project_code", "gate", "item_id", "source", "item_title", "acceptance_criterion", "item_class",
    "hard_stop", "kickoff_finding", "owner_email", "approver_role", "approver_email", "idempotency_key",
    "superseded", "checkpoint", "kickoff_score",
    "done_by"})   # = engine.Item.to_clappia() keys + done_by (V4.1, crams only; read-only in the app, sent on create)
PT_WRITES = frozenset({"sg_current_gate", "traffic_light", "open_critical", "open_standard", "unacked_notes",
                       "sg_blockers", "checkpoint_status", "sg_g1_ready", "sg_g2_ready", "sg_cleared_stage",
                       "last_engine_run"})
LS_WRITES = frozenset({"sg_enabled", "checkpoint_status", "sg_l8_ok"})
PQ_WRITES = frozenset({"sg_enabled", "sg_cleared_stage"})
# V4.1: role fields baseline may fill, CREATE-ONLY: written only while empty (fill_problems, checked before the edit).
BASELINE_ROLE_FILLS = frozenset({"sponsor_email", "project_lead_email", "rd_lead_email", "chemist_email",
                                 "analytical_lead_email", "procurement_email", "process_lead_email"})
BASELINE_PT_WRITES = frozenset({PT_GATE, PT_CLEARED, PT_BLOCKERS, *READY_FIELD.values(), *BASELINE_ROLE_FILLS})
SEED_PT_WRITES = frozenset(PT_ROLE_FIELDS + PT_CHARTER_FIELDS + PT_RISK_FIELDS)
SEED_LS_CREATE = frozenset({"get_data_f_1", "sg_enabled"})

# (mode, operation, app) -> fields that operation may carry. Anything not listed is refused.
ALLOWED = {
    ("engine", "create", CHECKLIST): CHECKLIST_FIELDS,
    ("engine", "edit", PROJECT_TRACKER): PT_WRITES,
    # V4.1: no ("engine", "edit", LAB_SCALE / PROJECT_QUERY) until their workflows are guarded (WORKFLOW_GUARDED)
    ("baseline", "create", CHECKLIST): CHECKLIST_FIELDS,
    ("baseline", "edit", PROJECT_TRACKER): BASELINE_PT_WRITES,
    ("seed", "edit", PROJECT_TRACKER): SEED_PT_WRITES,
    ("seed", "create", LAB_SCALE): SEED_LS_CREATE,
}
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
WORKFLOW_GUARDED = {LAB_SCALE: LS_WRITES, PROJECT_QUERY: PQ_WRITES}

# Select fields per app: written as ["value"]. MULTI: multi-select (V2-16 comparison).
SELECT_FIELDS = {
    PROJECT_TRACKER: frozenset({"sg_current_gate", "traffic_light", "sg_g1_ready", "sg_g2_ready", "sg_cleared_stage",
                                "stages_in_scope", "gmp_status", "method_status"}),
    LAB_SCALE: frozenset({"sg_enabled", "sg_l8_ok"}),
    PROJECT_QUERY: frozenset({"sg_enabled", "sg_cleared_stage"}),
    CHECKLIST: frozenset({"gate", "source", "item_class", "hard_stop", "superseded", "checkpoint"}),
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
    """Why (mode, op, app, fields) is not allowed; empty list: allowed."""
    fields = set(fields)
    label = APP_LABELS.get(app, app)
    allowed = ALLOWED.get((mode, op, app))
    if allowed is None:
        return [f"{mode} may not {op} {label} records"]
    probs = []
    guarded = sorted(fields & WORKFLOW_GUARDED.get(app, frozenset()))
    if guarded:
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
    return probs


class GuardedWriter:
    """The only way crams code writes. check() raises WriteRefused before the client is touched."""

    def __init__(self, client, mode: str):
        if mode not in ("engine", "seed", "baseline"):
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
    """V4.1 create-only role fields: why writing `fields` over the record `stored` (raw or normalised) is refused.
    A role field may be written only while it is empty."""
    return [f"Project Tracker {f} already holds {value(stored.get(f))!r}; create-only, not overwritten"
            for f in sorted(set(fields) & BASELINE_ROLE_FILLS) if value(stored.get(f)).strip()]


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


def next_cleared(current: str, g1_passed: bool, g2_passed: bool) -> str:
    """sg_cleared_stage after this run. Never moves backwards: the result is the higher of the stored
    stage and what the gates now clear (G1 -> Lab Sample; G2, only after G1 -> Pilot Batch)."""
    target = "Proposal"
    if g1_passed:
        target = CLEARED_BY_GATE["G1"]
        if g2_passed:
            target = CLEARED_BY_GATE["G2"]
    cur = current if current in STAGE_RANK else "Proposal"
    return cur if STAGE_RANK[cur] >= STAGE_RANK[target] else target
