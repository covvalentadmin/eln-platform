"""crams profile (V3): inject / status / open-gate / seed-fx against the live CRAMS apps.

Apps and field maps: stagegate/profiles.py. Every write goes through profiles.GuardedWriter (hard-coded
allowlist per app; refused before the API call). Clappia is the source of truth: the project, its roles and
its kickoff risks are read from the Project Tracker record; there is no fixture and no Gate Decision app.

Guards, all before any API call: SG_ENABLED=true; the project code is in data/sg_allowlist.txt (V4; --allow-live
does not override it. seed-fx: SG_TEST_CODES instead). After the reads, before any write: the Project Tracker record is
exactly one and has sg_enabled = Yes; every item owner/approver is a Clappia signer (V4.1, signoff.py:
data/clappia_signers.txt replaces settings.yaml pilot_allowlist for crams; seed-fx keeps pilot_allowlist). Role
fields hold the people who do the work and are not checked against any list.

Gates:
  G1 Green: every G1 item closed + G1 decided + Lab Scale ownership_accepted = Accepted
  G2 Green: every G2 item closed + G2 decided
  Decided (V3.1): the Send toggle reads Yes, OR its workflow marker is filled. The live PT edit workflow
  resets send_to_rd / send_to_pilot to "No" after it fires and fills task_for_r_1 / task_for_p, so the
  marker is the lasting trace. Both are read only.
  A Critical item counts as closed only when signed (V3.1): Approve / Approve with conditions needs
  approver_signature; Not applicable needs na_reason (the API accepts decisions without either).
  A gate whose stage is already cleared (sg_cleared_stage) stays Green; sg_cleared_stage never moves back.
Carry-forward (V3.2): when gate N opens (open-gate, or `carry-forward` for a gate already open), every signed
Critical item of gate N-1 decided "Approve with conditions" becomes one Standard item at gate N per line of its
conditions: item_id <parent>-C1, -C2, ..., source "Carry-forward", owner/approver copied from the parent.
Read-back (V3.3): after each write batch the written records are re-read by project code until they show the
values written (readback.py); if they do not, the run ends with an error listing their submission IDs.
--dry-run READS Clappia (it needs the live records) but writes nothing.
"""
from __future__ import annotations

import dataclasses
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import yaml

from stagegate import eln_checks, evidence, fields, review_log
from stagegate.bulk import Snapshot
from stagegate.clappia import DEFAULT_DOTENV, ClappiaClient, ClappiaError, Config
from stagegate.engine import CHECKPOINT_LABELS, DATA_DIR, Item, build_checklist, build_core_items, load_library
from stagegate.fields import available
from stagegate.inject import (EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, TEST_PREFIX, guard_enabled, load_config,
                              to_payload)
from stagegate.pilot import entry_violations, refuse
from stagegate.profiles import (CHECKLIST, CHEMIST_BASELINE, CLEARED_BY_GATE, DEV_TYPE, DEV_TYPES, G3_READY,
                                GATE_LABELS, LAB_SCALE, LABEL_GATES, LS_KEY, LS_L8, LS_LOOKUP, LS_OWNERSHIP, LS_REFIRE,
                                LS_SEND_TO_SUPPLY, MULTI_SELECT, NEVER_TICK, PD_FIELDS, PD_KEY, PD_REFIRE, PILOT,
                                PILOT_KEY, PILOT_STARTED,
                                PQ_DEV_FAM, PQ_KEY,
                                PROCESS_DESIGN, PROJECT_QUERY, PROJECT_TRACKER, PT_CHARTER_FIELDS, PT_CLEARED,
                                PT_GATE, PT_BLOCKERS, PT_KEY, PT_KEY_FALLBACK, PT_MARKER, PT_RISK_FIELDS,
                                PT_ROLE_FIELDS, PT_SEND, PT_SWITCH, RD_KEY, RD_STATUS_TEXT, RD_UPDATE,
                                READY_FIELD, RISK_MAX_COPIES, RISK_SELECT_FIELDS, SELECT_FIELDS, SOURCING, SR_KEY,
                                STAGE_RANK, WORKFLOW_GUARDED, GuardedWriter, WriteRefused, changed, crams_settings,
                                fill_problems, load_allowlist, next_cleared, parse_test_codes, rfv, split_baselined,
                                value)
from stagegate.readback import TARGET, ReadBack
from stagegate.readiness import evaluate, experiments_may_start, is_closed
from stagegate.risks import CONFIDENCE, SCORES, RiskShapeError, sidecar_from
from stagegate.signoff import (CHEMIST_CHANGED, assign_signers, chemist_changed_item, first_address, item_problems,
                               load_signers, record_problems, refuse_unsigned, review_change_item)
from stagegate.status import utc_stamp

END_APP_FIELD = "end_applic_1"
G1_NOT_CLEARED = "No — G1 not cleared"
G2_NOT_OPENED = "No — G2 not opened"
PASSED_BLOCKERS = "None - gate passed"
# V3.1: (toggle, workflow marker) per gate; decided if toggle == "Yes" or marker non-empty. Read only.
# V5: G3 has no marker (send_to_comm only sends an email): the toggle alone decides.
PT_DECIDED = {g: (PT_SEND[g], PT_MARKER.get(g, "")) for g in PT_SEND}
DECISION_LABEL = {"G1": "Send to R&D", "G2": "Send to pilot", "G3": "Send to commercial"}
OWNERSHIP_LABEL = "Lab Scale ownership"
APPROVED = ("Approve", "Approve with conditions")
SUPPORTED_OPEN = {"G2": {"previous": "G1"}, "G3": {"previous": "G2"}}

# V5 (addendum C): the Project Tracker sg_pilot_start_guard blocks every save of a G3 record whose pilot has started
# (pilot_ini_1 filled) unless checkpoint_status starts with "Yes".
PILOT_STARTED_BASELINED = "Yes — pilot already started (baselined)"
PILOT_STARTED_TEXT = "Yes — pilot already started"
PRE_PILOT = CHECKPOINT_LABELS["pre_pilot"]
# V5 switches (data/settings.yaml). Off: live runs list these writes as "would ..." and make none of them.
LS_SWITCH, CHECKLIST_SWITCH, SOURCING_SWITCH = "LABSCALE_FIRE_ONCE_LIVE", "CHECKLIST_EDITS_LIVE", "SOURCING_WRITES_LIVE"
PD_SWITCH = "PD_REVIEW_WRITES_LIVE"   # V6 (B4): Process Design open_revie / closed_rev
PD_REFIRE_TEXT = "Process Design workflow would re-fire"
V2_SWITCH = "V2_LIVE_APPS"   # app labels whose live version is v2: their v2 fields count as available (fields.py)
LS_REFIRE_TEXT = "Lab Scale workflow would re-fire"
LS_SUPPLY_TEXT = f"{LS_REFIRE_TEXT} (Send to Supply = Yes)"
FAMILIARIZATION_PATH = DATA_DIR / "g2_familiarization.yaml"


def switch_on(settings: dict, name: str) -> bool:
    return settings.get(name) is True


def familiarization_drop() -> frozenset:
    """G2 item IDs a Familiarization project does not get (data/g2_familiarization.yaml; default none)."""
    if not FAMILIARIZATION_PATH.is_file():
        return frozenset()
    doc = yaml.safe_load(FAMILIARIZATION_PATH.read_text(encoding="utf-8")) or {}
    return frozenset(str(x) for x in (doc.get("drop") or []))


def core_items(pm: dict, lib, gate: str) -> tuple:
    """(core items of `gate` for the project, IDs dropped). V5 ticket #3: a G2 Familiarization project
    (Project Tracker dev_type) skips the items in data/g2_familiarization.yaml."""
    items = build_core_items(pm, lib, gate)
    if gate != "G2" or pm.get(DEV_TYPE, "") != "Familiarization":
        return items, []
    drop = familiarization_drop()
    return [it for it in items if it.item_id not in drop], sorted(it.item_id for it in items if it.item_id in drop)


def pilot_started(pt: dict) -> bool:
    return bool(value((pt.get("submissionFieldValues") or {}).get(PILOT_STARTED)).strip())


def labscale_refire(rec: dict) -> str:
    """V5 ticket #1 safety rule: why editing this Lab Scale record would re-run its workflow ("" = safe)."""
    v = rfv(rec)
    hits = [f"{f} = {v.get(f)!r}" for f, want in LS_REFIRE
            if (v.get(f, "").strip() == want if want else v.get(f, "").strip())]
    return "; ".join(hits)


# ---------------------------------------------------------------- shared
def _out(out):
    return sys.stdout if out is None else out


def guard_code(pc: str, cfg: Config, allow_live: bool, out, cmd: str, test_only: bool = False) -> bool:
    """crams project-code guard: exact match in data/sg_allowlist.txt, with no override (--allow-live is for the
    test profile). test_only (seed-fx): exact match in SG_TEST_CODES, so test data never reaches a real project."""
    if not pc:
        print(f"{cmd} refused: no project code. Nothing done.", file=out)
        return False
    if test_only:
        codes = parse_test_codes(cfg.test_codes)
        where = f"SG_TEST_CODES ({', '.join(sorted(codes)) or 'empty'})"
    else:
        codes = load_allowlist()
        where = "data/sg_allowlist.txt" + ("" if codes else " (missing or empty)")
    if pc in codes:
        return True
    print(f"{cmd} refused: project code {pc!r} is not in {where}."
          + (" --allow-live does not override this." if allow_live else "") + " Nothing done.", file=out)
    return False


def guard_not_baselined(pm: dict, gate: str, pc: str, out, cmd: str) -> bool:
    """A baselined gate (V4) has no checklist: never create one, and never move the project back to it."""
    if gate not in split_baselined(pm.get(PT_BLOCKERS, ""))[0]:
        return True
    print(f"{cmd} refused: {gate} is baselined for {pc}; it gets no checklist items. Nothing written.", file=out)
    return False


def _preflight(cmd, pc, allow_live, env, dotenv_path, out, test_only=False):
    """Config + every guard that needs no API call. Returns cfg or None (refused, message printed)."""
    cfg = load_config(env, dotenv_path)
    if not guard_enabled(cfg, cmd, out):
        return None
    if not guard_code(pc, cfg, allow_live, out, cmd, test_only):
        return None
    missing = cfg.missing_for_live()
    if missing:
        print(f"Missing config for a live run: {', '.join(missing)}. Nothing done.", file=out)
        return None
    return cfg


def _library():
    lib = load_library()
    return dataclasses.replace(lib, settings=crams_settings(lib.settings))


def read_project(client, pc: str) -> list:
    """Project Tracker records for pc: by code_proj, else by project_co."""
    found = client.get_submissions(PROJECT_TRACKER, {PT_KEY: pc})
    return found or client.get_submissions(PROJECT_TRACKER, {PT_KEY_FALLBACK: pc})


def read_back(client, pc: str, sleep, out) -> ReadBack:
    """ReadBack over the crams apps, read by project code as every command reads them."""
    return ReadBack({PROJECT_TRACKER: lambda: read_project(client, pc),
                     CHECKLIST: lambda: client.get_submissions(CHECKLIST, {"project_code": pc}),
                     LAB_SCALE: lambda: client.get_submissions(LAB_SCALE, {LS_KEY: pc}),
                     PROJECT_QUERY: lambda: client.get_submissions(PROJECT_QUERY, {PQ_KEY: pc}),
                     SOURCING: lambda: client.get_submissions(SOURCING, {SR_KEY: pc}),
                     PROCESS_DESIGN: lambda: client.get_submissions(PROCESS_DESIGN, {PD_KEY: pc})},
                    changed, sleep, out)


def _confirm(rb: ReadBack, rows) -> bool:
    """True if the batch is visible; otherwise an error row with the unseen IDs."""
    unseen = rb.confirm()
    if unseen:
        rows.append(("error", TARGET, unseen))
    return not unseen


def project_problem(found: list, pc: str) -> Optional[str]:
    if len(found) != 1:
        return f"{len(found)} Project Tracker records for {pc}; expected exactly 1"
    if value(found[0].get("submissionFieldValues", {}).get(PT_SWITCH)) != "Yes":
        return f"Project Tracker {found[0].get('submissionId', '')} ({pc}) does not have {PT_SWITCH} = Yes"
    return None


def engine_project(rec: dict, pc: str) -> dict:
    """The Project Tracker record as the engine reads a project: normalised values + project_code."""
    return {**rfv(rec), "project_code": pc}


def unsigned(items) -> list:
    """V4.1: why items (CramsItems from assign_signers, or carry-forward Items) cannot be signed; empty: they can."""
    signers = load_signers()
    return item_problems(items) + record_problems([it for it in items if not hasattr(it, "problems")], signers)


def _render(rows, out, dry_run: bool, keys_live=("created", "updated", "skipped", "error")):
    for s, t, d in rows:
        print(f"  {s:12} {t}" + (f"  -- {d}" if d else ""), file=out)
    keys = ["would create", "would update", "skipped", "error"] if dry_run else list(keys_live)
    # V5: writes behind a switch that is off are listed as "would ..." in live runs too
    keys += [k for k in ("would update", "would edit", "edited", "info")
             if k not in keys and any(s == k for s, _, _ in rows)]
    totals = ", ".join(f"{k}={sum(1 for s, _, _ in rows if s == k)}" for k in keys)
    print(f"\nsummary{' (DRY RUN, read only, nothing written)' if dry_run else ''}: {totals}", file=out)


def _is_end_app_error(ex: Exception) -> bool:
    return END_APP_FIELD in str(ex)


def _create_items(writer, items, existing, dry_run, rows, rb: ReadBack, confirm: bool = True) -> bool:
    """Create the checklist items whose idempotency_key is not in `existing` (every payload is checked
    against the allowlist first, so a refusal happens before the first write), then read them back.
    False if a created item is still not visible. confirm=False: registered on rb only; the caller reads back
    (baseline: once for every project)."""
    sel = SELECT_FIELDS[CHECKLIST]
    payloads = [(it, to_payload(it.to_clappia(), sel)) for it in items if it.idempotency_key not in existing]
    for _, p in payloads:
        writer.check("create", CHECKLIST, p)
    for it in items:
        if it.idempotency_key in existing:
            rows.append(("skipped", f"Checklist item {it.idempotency_key}", "already exists"))
    for it, p in payloads:
        target = f"Checklist item {it.idempotency_key}"
        detail = f"{it.item_class}" + (", HARD STOP" if it.hard_stop else "")
        if dry_run:
            rows.append(("would create", target, detail))
            continue
        try:
            sid = writer.create(CHECKLIST, p)
            rows.append(("created", target, sid))
            existing.add(it.idempotency_key)
            rb.wrote(CHECKLIST, "Checklist item", sid, p)
        except ClappiaError as ex:
            if missing_option(ex, it):
                rows.append(("error", target, f"{ex} -- the Checklist \"Must close before\" dropdown has no option "
                                              f"{PRE_PILOT!r}: add it in Clappia, then re-run. No further items "
                                              "created"))
                break
            rows.append(("error", target, str(ex)))
    return _confirm(rb, rows) if confirm else True


def missing_option(ex: Exception, it) -> bool:
    """V5: a live create of a "Before pilot start" item rejected for its checkpoint value (the option is added to the
    Clappia dropdown by hand before the first live G3 run): stop with a clear message instead of failing every item."""
    msg = str(ex)
    return getattr(it, "checkpoint", "") == "pre_pilot" and (PRE_PILOT in msg or "checkpoint" in msg.casefold())


# ---------------------------------------------------------------- inject
def inject_items(rec: dict, pm: dict, pc: str, lib) -> tuple:
    """(items, import log, skipped-risk messages): the G1 core items + kickoff risks of a Project Tracker record.
    Raises RiskShapeError if the risk section cannot be read."""
    sidecar, risk_problems = sidecar_from(pc, rec.get("submissionId", ""), rec.get("submissionFieldValues") or {},
                                          lib.rules)
    items, log = build_checklist(pm, sidecar, lib)
    return items, log, risk_problems


def run_inject(project: str, dry_run: bool = False, allow_live: bool = False, env: Optional[dict] = None,
               dotenv_path: Optional[Path] = DEFAULT_DOTENV,
               client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
               sleep: Callable[[float], None] = time.sleep) -> int:
    """G1 checklist (core items + kickoff risks) from the live Project Tracker record into the Checklist app.
    Creates only missing idempotency_keys; writes nothing else."""
    out, cmd, pc = _out(out), "inject", project or ""
    cfg = _preflight(cmd, pc, allow_live, env, dotenv_path, out)
    if cfg is None:
        return EXIT_REFUSED
    lib = _library()
    client = client_factory(cfg)
    try:
        found = read_project(client, pc)
        existing = {rfv(s).get("idempotency_key") for s in client.get_submissions(CHECKLIST, {"project_code": pc})}
    except ClappiaError as ex:
        print(f"{cmd} {pc}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    prob = project_problem(found, pc)
    if prob:
        print(f"{cmd} refused: {prob}. Nothing written.", file=out)
        return EXIT_REFUSED
    rec = found[0]
    pm = engine_project(rec, pc)
    if not guard_not_baselined(pm, "G1", pc, out, cmd):
        return EXIT_REFUSED
    try:
        items, log, risk_problems = inject_items(rec, pm, pc, lib)
    except RiskShapeError as ex:
        print(f"{cmd} refused: {ex}. Nothing written.", file=out)
        return EXIT_REFUSED
    items = assign_signers(items, pm, lib)
    problems = unsigned(items)
    if problems:
        refuse_unsigned(cmd, problems, out)
        return EXIT_REFUSED

    print(f"{cmd} {pc} (crams): {len(items)} checklist items from Project Tracker {rec.get('submissionId', '')}, "
          f"import log {json.dumps(log)}", file=out)
    for p in risk_problems:
        print(f"  risk skipped: {p}", file=out)
    print(f"apps: checklist={CHECKLIST} project_tracker={PROJECT_TRACKER} workplace={cfg.workplace_id}\n", file=out)
    rows = []
    try:
        _create_items(GuardedWriter(client, "engine"), items, existing, dry_run, rows,
                      read_back(client, pc, sleep, out))
    except WriteRefused as ex:
        print(f"{cmd} refused: {ex}. Nothing written.", file=out)
        return EXIT_REFUSED
    _render(rows, out, dry_run)
    return EXIT_ERRORS if any(s == "error" for s, _, _ in rows) else EXIT_OK


# ---------------------------------------------------------------- gate state
@dataclasses.dataclass
class State:
    pc: str
    pt: dict             # raw Project Tracker submission
    pm: dict             # engine_project(pt)
    records: list        # checklist items, rfv()
    lab: list            # Lab Scale submissions for pc (raw)
    query: list          # Project Query submissions for pc (raw)
    # V5 (raw; read only for the gate that needs them: R&D Update at G1, Process Design and Pilot at G3)
    sr: list = dataclasses.field(default_factory=list)       # Sourcing Readiness
    rd: list = dataclasses.field(default_factory=list)       # 2. R&D Update
    pd: list = dataclasses.field(default_factory=list)       # Process Design
    pilot: list = dataclasses.field(default_factory=list)    # 4. Pilot
    sids: dict = dataclasses.field(default_factory=dict)     # Checklist idempotency_key -> submissionId

    @property
    def lab_one(self) -> Optional[dict]:
        return self.lab[0] if len(self.lab) == 1 else None

    def ownership(self) -> str:
        return rfv(self.lab_one).get(LS_OWNERSHIP, "") if self.lab_one else ""

    def items_closed(self, gate: str) -> bool:
        """Every item of `gate` closed, and the gate has core items at all (no vacuous Yes)."""
        live = [r for r in self.records if r.get("superseded") != "Yes" and r.get("gate") == gate]
        if not any(r.get("source") == "Core template" for r in live):
            return False
        return evaluate(self.records, gate)["gate_ready"] == "Yes"

    def decided(self, gate: str) -> bool:
        toggle, marker = PT_DECIDED[gate]
        return self.pm.get(toggle, "") == "Yes" or bool(marker and self.pm.get(marker, "").strip())

    def green_now(self, gate: str) -> bool:
        ok = self.items_closed(gate) and self.decided(gate)
        if gate == "G1":
            ok = ok and self.ownership() == "Accepted"
        return ok

    def cleared(self) -> str:
        return self.pm.get(PT_CLEARED, "") or "Proposal"

    def passed(self, gate: str) -> bool:
        """Green now, or its stage already cleared (a passed gate stays passed)."""
        return self.green_now(gate) or STAGE_RANK.get(self.cleared(), 1) >= STAGE_RANK[CLEARED_BY_GATE[gate]]

    def awaiting(self, gate: str) -> list:
        """What the gate still needs besides its items: the decision, and for G1 the Lab Scale ownership."""
        m = []
        if not self.decided(gate):
            m.append(DECISION_LABEL[gate])
        if gate == "G1" and self.ownership() != "Accepted":
            m.append(OWNERSHIP_LABEL + ("" if self.lab_one else " (no Lab Scale record)"))
        return m

    def missing(self, gate: str) -> list:
        return ([] if self.items_closed(gate) else [f"open {gate} items"]) + self.awaiting(gate)


def signed_records(records: list) -> list:
    """Checklist records as status counts them (V3.1). Open, whatever item_status says:
      - a Critical item whose decision is Approve / Approve with conditions but has no approver_signature:
        item_status "Awaiting signature", item_id shown as "<id> (unsigned)"
      - a Critical item decided Not applicable, or a Standard item ticked Not applicable, without na_reason:
        item_status "Awaiting N/A reason", item_id shown as "<id> (no N/A reason)"
    base_item_id keeps the real ID. Records are copied; nothing is written back."""
    out = []
    for r in records:
        r = {**r, "base_item_id": r.get("item_id", "")}
        cls = r.get("item_class")
        if cls in ("Critical", "Standard") and r.get("superseded") != "Yes":
            field = "decision" if cls == "Critical" else "ticked"
            choice = r.get(field, "") or r.get("item_status", "")
            if cls == "Critical" and choice in APPROVED and not r.get("approver_signature", "").strip():
                r["item_status"], r["item_id"] = "Awaiting signature", f"{r['base_item_id']} (unsigned)"
            elif choice == "Not applicable" and not r.get("na_reason", "").strip():
                r["item_status"], r["item_id"] = "Awaiting N/A reason", f"{r['base_item_id']} (no N/A reason)"
        out.append(r)
    return out


def read_state(client, pc: str, extra: bool = False) -> tuple:
    """(State or None, problem). Reads Project Tracker, Checklist, Lab Scale, Project Query.
    extra (V5, status): also Sourcing Readiness, plus R&D Update at G1 (G1-09) and Process Design + 4. Pilot at G3
    (auto-evidence); with a bulk Snapshot each app is read once for every project, on first use."""
    found = read_project(client, pc)
    prob = project_problem(found, pc)
    if prob:
        return None, prob
    raw = client.get_submissions(CHECKLIST, {"project_code": pc})
    records = signed_records([rfv(s) for s in raw])
    lab = client.get_submissions(LAB_SCALE, {LS_KEY: pc})
    query = client.get_submissions(PROJECT_QUERY, {PQ_KEY: pc})
    st = State(pc, found[0], engine_project(found[0], pc), records, lab, query,
               sids={value(s.get("submissionFieldValues", {}).get("idempotency_key")): s.get("submissionId", "")
                     for s in raw})
    if extra:
        gate = LABEL_GATES.get(st.pm.get(PT_GATE, ""))
        st.sr = client.get_submissions(SOURCING, {SR_KEY: pc})
        if gate == "G1":
            st.rd = client.get_submissions(RD_UPDATE, {RD_KEY: pc})
        if gate == "G3" and any(r.get("gate") == "G3" for r in records):
            st.pd = client.get_submissions(PROCESS_DESIGN, {PD_KEY: pc})
            st.pilot = client.get_submissions(PILOT, {PILOT_KEY: pc})
    return st, None


# ---------------------------------------------------------------- status
def checkpoint_text(st: State, current: str) -> str:
    if current == "G3":
        return pilot_may_start(st)
    if current == "G2":
        return experiments_may_start(st.records, "G2")
    return G2_NOT_OPENED if st.passed("G1") else G1_NOT_CLEARED


def pilot_may_start(st: State) -> str:
    """V5 checkpoint_status at G3: Yes only when every G3 item due "Before pilot start" (P-1, P-6, P-7, P-8) is closed.
    Once the pilot has started (pilot_ini_1 filled) the text always starts with "Yes" (addendum C: the
    sg_pilot_start_guard blocks every save otherwise); still-open items are named after it."""
    pre = [r for r in st.records if r.get("superseded") != "Yes" and r.get("gate") == "G3"
           and r.get("checkpoint") == PRE_PILOT]
    open_ = sorted(r["item_id"] for r in pre if not is_closed(r))
    if pilot_started(st.pt):
        return PILOT_STARTED_TEXT + (f"; open: {', '.join(open_)}" if open_ else "")
    if not pre:
        return "No — no G3 items before pilot start found"
    return "Yes — pilot may start" if not open_ else "No — pilot may not start; open: " + ", ".join(open_)


def run_status(project: str, gate: Optional[str] = None, dry_run: bool = False, allow_live: bool = False,
               env: Optional[dict] = None, dotenv_path: Optional[Path] = DEFAULT_DOTENV,
               client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
               now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
               sleep: Callable[[float], None] = time.sleep) -> int:
    out, cmd, pc = _out(out), "status", project or ""
    if gate is not None and gate not in PT_SEND:
        print(f"{cmd} refused: --gate {gate!r} is not supported (supported: {', '.join(PT_SEND)}). "
              "Nothing done.", file=out)
        return EXIT_REFUSED
    cfg = _preflight(cmd, pc, allow_live, env, dotenv_path, out)
    if cfg is None:
        return EXIT_REFUSED
    lib = _library()   # settings errors before the first call
    fields.reset_not_available(lib.settings.get(V2_SWITCH))
    review_log.reset()
    eln_checks.reset()
    client = client_factory(cfg)
    return status_project(client, client, pc, gate, dry_run, now, sleep, out, lib=lib)


def status_project(reads, client, pc: str, gate: Optional[str], dry_run: bool, now, sleep, out,
                   rb: Optional[ReadBack] = None, report: Optional[dict] = None, lib=None) -> int:
    """status of one project. reads: the client, or the run's bulk Snapshot (status --all); writes go to client.
    rb: None = read back this project's writes here; else the shared ReadBack of status --all, which the caller
    confirms once for every project (labels then carry the project code).
    report: filled with gate, light, rows and note for the status --all table.
    V5: Lab Scale (safety rule), Sourcing Readiness (SOURCING_WRITES_LIVE), auto-evidence Checklist edits
    (CHECKLIST_EDITS_LIVE), G1-09, the G3 gate, dev_type, sg_chemist_baseline and the C0-0b chemist-change Note."""
    cmd, report = "status", ({} if report is None else report)
    lib = lib or _library()
    settings = lib.settings
    try:
        st, prob = read_state(reads, pc, extra=True)
    except ClappiaError as ex:
        print(f"{cmd} {pc}: read failed, nothing written: {ex}", file=out)
        report["note"] = f"read failed: {ex}"
        return EXIT_ERRORS
    if prob:
        print(f"{cmd} refused: {prob}. Nothing written.", file=out)
        report["note"] = prob
        return EXIT_REFUSED
    label = st.pm.get(PT_GATE, "")
    current = LABEL_GATES.get(label)
    if current == "G3" and not any(r.get("gate") == "G3" for r in st.records):
        # V4.1: a G3 project without G3 items (baselined there before the V5 template; `baseline` / `open-gate
        # --gate G3` creates them) has nothing to evaluate yet
        held = split_baselined(st.pm.get(PT_BLOCKERS, ""))[0]
        rows = [("info", f"Project Tracker {st.pt.get('submissionId', '')}",
                 ("G3: baselined, no G3 items yet" if held else "G3: no G3 items yet") + "; nothing written")]
        print(f"{cmd} {pc} G3 (crams): not evaluated", file=out)
        _render(rows, out, dry_run)
        report.update(gate="G3", light="-", rows=rows)
        return EXIT_OK
    if current is None:
        print(f"{cmd} refused: Project Tracker {PT_GATE} {label!r} for {pc} is not one of "
              f"{sorted(k for k in LABEL_GATES if k)} (or empty). Nothing written.", file=out)
        report["note"] = f"{PT_GATE} {label!r}"
        return EXIT_REFUSED
    if not st.records and not st.pm.get(PT_BLOCKERS, "").strip():
        # V5: an allow-listed project that has not entered stage-gate yet (no items, sg_blockers empty: never
        # baselined or injected) is info, not an error; a baselined project without items still fails below
        rows = [("info", f"Project Tracker {st.pt.get('submissionId', '')}",
                 "not in stage-gate yet (no checklist items); run baseline first; nothing written")]
        print(f"{cmd} {pc} (crams): not evaluated", file=out)
        _render(rows, out, dry_run)
        report.update(gate=current or "-", light="-", rows=rows)
        return EXIT_OK
    if not st.records:
        held = split_baselined(st.pm.get(PT_BLOCKERS, ""))[0]
        print(f"{cmd} {pc}: no checklist items found; run {'baseline' if held else 'inject'} first. "
              "Nothing written.", file=out)
        report["note"] = "no checklist items"
        return EXIT_ERRORS
    if st.cleared() not in STAGE_RANK:
        print(f"{cmd} refused: Project Tracker {PT_CLEARED} {st.cleared()!r} is not one of {list(STAGE_RANK)}. "
              "Nothing written.", file=out)
        report["note"] = f"{PT_CLEARED} {st.cleared()!r}"
        return EXIT_REFUSED
    problems = record_problems(st.records, load_signers())
    if problems:
        refuse_unsigned(cmd, problems, out)
        report["note"] = "items without a Clappia signer"
        return EXIT_REFUSED

    gate = gate or current
    # V5: sources that close or evidence items (G1-09 at G1, the G3 items at G3); Standard items closed by their
    # source count as Done from here on, whatever the Checklist record says yet
    review = review_log.RUN.counts(pc, out)    # V6: ELN review-log counts (None: unreachable); ELN, not Clappia
    checks = eln_checks.RUN.checks(pc, out)    # V7: B8 dev check + norms check (None: unreachable); ELN, not Clappia
    closures = auto_closures(st, gate, out, review, checks)
    st.records = apply_closures(st.records, closures)
    note = planned_chemist_note(st, current, lib) if gate == current else None
    rv_notes = planned_review_notes(st, current, review, out) if gate == current else []   # V6 (B5)
    real_keys = {r.get("idempotency_key") for r in st.records}          # before the planned Notes are counted
    for n in ([note] if note is not None else []) + rv_notes:
        if n.idempotency_key not in real_keys:
            st.records = st.records + [{"gate": n.gate, "item_id": n.item_id, "base_item_id": n.item_id,
                                        "item_class": "Note", "item_status": "", "source": n.source,
                                        "superseded": "No", "hard_stop": "No", "idempotency_key": n.idempotency_key}]
    ev = evaluate(st.records, gate)
    if st.passed(gate):
        light, blockers = "Green", PASSED_BLOCKERS
    elif ev["traffic_light"] in ("Red", "Amber"):
        light, blockers = ev["traffic_light"], ev["blockers"]
    else:
        light, blockers = "Amber", "Awaiting: " + ", ".join(st.awaiting(gate))
    baselined, baselined_text = split_baselined(st.pm.get(PT_BLOCKERS, ""))
    if baselined:   # V4: the baselined gates stay in front of the open items
        blockers = f"{baselined_text} | {blockers}"
    # V4: a baselined gate has no items and counts as ready, else Clappia would block its hand-off toggle for good
    ready = {g: "Yes" if g in baselined or st.items_closed(g) else "No" for g in READY_FIELD}
    cleared = next_cleared(st.cleared(), st.passed("G1"), st.passed("G2"), st.passed("G3"))
    checkpoint = checkpoint_text(st, current)
    sel_pt = SELECT_FIELDS[PROJECT_TRACKER]
    shown_gates = ("G1", "G2", "G3") if current == "G3" else ("G1", "G2")

    print(f"{cmd} {pc} {gate} (crams): {light}", file=out)
    print(f"  counts:   open_critical={ev['open_critical']}, open_standard={ev['open_standard']}, "
          f"unacked_notes={ev['unacked_notes']}", file=out)
    print(f"  blockers: {blockers}", file=out)
    for g in shown_gates:
        state = "passed" if st.passed(g) else "missing: " + ", ".join(st.missing(g))
        items = "baselined" if g in baselined else f"items closed {'Yes' if st.items_closed(g) else 'No'}"
        print(f"  {g}: {items}; {state}", file=out)
    print(f"  stage cleared up to: {cleared}" + ("" if cleared == st.cleared() else f" (was {st.cleared()})"), file=out)
    print(f"  checkpoint: {checkpoint}", file=out)
    print(f"  review log: {review.line() if review is not None else 'unreachable'}", file=out)   # V6 (B7)
    print(f"  eln checks: {eln_checks.line(checks)}", file=out)                                    # V7
    for item_id, c in closures.items():
        print(f"  evidence {item_id}: " + ("closed by source; " if c.closed else "manual; " if c.manual else "open; ")
              + (c.evidence or "-") + (f"; link {c.url}" if c.url else ""), file=out)
    for r in st.rd:
        s = fields.record_status(r)[0] or ""          # the submission status, not a form field (V5.1)
        if s in RD_STATUS_TEXT:   # E3
            print(f"  R&D Update {r.get('submissionId', '')}: status {s!r} = {RD_STATUS_TEXT[s]}", file=out)

    rows, writer, ts = [], GuardedWriter(client, "engine"), utc_stamp(now())
    chemist_to = ""          # V5.1: the new chemist once its C0-0b Note exists; sg_chemist_baseline then follows
    upd = "would update" if dry_run else "updated"
    own = rb is None
    rb = read_back(client, pc, sleep, out) if own else rb

    def write(app, rec, wanted, label_, stamp=None, switch: Optional[str] = None, verb=("update", "updated"),
              hold: str = "") -> bool:
        """Edit only the fields that differ. True if the record is now as wanted (or nothing to do).
        switch: a settings switch that must be on for a live write; off, the edit is listed as "would ..." only.
        hold (V6): a reason not to write at all (listed as "would ..." too, e.g. Process Design v2 not live)."""
        sid = rec.get("submissionId", "")
        diff = changed(rec.get("submissionFieldValues") or {}, wanted, MULTI_SELECT.get(app, ()))
        target = f"{label_} {sid}"
        if not diff:
            rows.append(("skipped", target, "no change"))
            return True
        if stamp:
            diff[stamp] = ts
        shown = ", ".join(f"{k}={value(v)}" for k, v in diff.items())
        try:
            writer.check("edit", app, diff)
        except WriteRefused as ex:
            rows.append(("error", target, str(ex)))
            return False
        off = switch is not None and not switch_on(settings, switch)
        if dry_run or off or hold:
            rows.append((f"would {verb[0]}", target, shown + (f" ({hold}: not written)" if hold else
                                                              f" ({switch} off: not written)" if off else "")))
            return True
        try:
            writer.edit(app, sid, diff)
        except ClappiaError as ex:
            if _is_end_app_error(ex):
                rows.append(("skipped", target, f"End Application N/A quirk on project {pc}; not written"))
            else:
                rows.append(("error", target, str(ex)))
            return False
        rows.append((verb[1], target, shown))
        rb.wrote(app, label_ if own else f"{pc} {label_}", sid, diff, MULTI_SELECT.get(app, ()))
        return True

    if gate != current:
        rows.append(("skipped", f"Project Tracker {st.pt.get('submissionId', '')}",
                     f"not written (evaluated {gate}; current gate is {current}); Lab Scale and Project Query too"))
    else:
        # 1. the chemist-change Note (V5 ticket #4), created before the gate fields that count it
        if note is not None:
            items = assign_signers([note], st.pm, lib)
            probs = item_problems(items)
            if probs:
                rows.append(("error", f"Checklist item {note.idempotency_key}", "not created: " + "; ".join(probs)))
            else:
                _create_items(writer, items, set(real_keys), dry_run, rows, rb, confirm=False)
                # V5.1: the baseline follows the chemist only once the Note exists (or would be created)
                if any(t == f"Checklist item {note.idempotency_key}" and s in ("created", "would create", "skipped")
                       for s, t, _ in rows):
                    chemist_to = first_address(st.pm.get("chemist_email", ""))
        # 1b. V6 (B5): one Note per open "R&D change needed" review-log entry (created once: <code>-RV-<id>)
        if rv_notes:
            items = assign_signers(rv_notes, st.pm, lib)
            probs = item_problems(items)
            if probs:
                rows.append(("error", f"Checklist item {pc}-RV", "not created: " + "; ".join(probs)))
            else:
                _create_items(writer, items, set(real_keys), dry_run, rows, rb, confirm=False)
        # 2. auto-evidence edits on existing items (CHECKLIST_EDITS_LIVE)
        for item_id, rec, edit in checklist_edits(st, gate, closures):
            write(CHECKLIST, rec, to_payload(edit, SELECT_FIELDS[CHECKLIST]),
                  f"Checklist item {value(rec['submissionFieldValues'].get('idempotency_key'))}",
                  switch=CHECKLIST_SWITCH, verb=("edit", "edited"))
        # 3. Project Tracker
        pt_wanted = {PT_GATE: GATE_LABELS[current], "traffic_light": light,
                     "open_critical": ev["open_critical"], "open_standard": ev["open_standard"],
                     "unacked_notes": ev["unacked_notes"], "sg_blockers": blockers,
                     "checkpoint_status": checkpoint,
                     **{READY_FIELD[g]: v for g, v in ready.items()},
                     PT_CLEARED: cleared}
        dev_notes = []
        v5 = fields.RUN.drop("Project Tracker", st.pt,
                             v5_pt_fields(st, current, baselined, chemist_to, checks=checks, notes=dev_notes), out)
        pt_wanted.update(v5)
        if DEV_TYPE in v5:   # V7: the ELN confirmed type overrides a different Project Query dev_fam
            rows.extend(("info", f"Project Tracker {st.pt.get('submissionId', '')}", n) for n in dev_notes)
        pt_ok = write(PROJECT_TRACKER, st.pt, to_payload(pt_wanted, sel_pt), "Project Tracker",
                      stamp="last_engine_run")
        # 4. Lab Scale (V5 ticket #1) and Sourcing Readiness (addendum A); Project Query is never written
        # 5. Process Design (V6 B4, G3 only: the app is read there): the review-log counts and (V7) the norms result
        later = ("Lab Scale", "Sourcing Readiness") + (("Process Design",) if current == "G3" else ())
        if pt_ok:
            write_lab(st, checkpoint, baselined, settings, write, rows, out)
            write_sourcing(st, write, rows, out)
            if current == "G3":
                write_process_design(st, review, write, rows, checks)
        else:
            for target in later:
                rows.append(("skipped", target, f"Project Tracker not written; {target} left as it is"))
        rows.append(("info", "Project Query", f"{WORKFLOW_GUARD}; record(s) with {PQ_KEY} {st.pc}: "
                                              + (", ".join(r.get("submissionId", "") for r in st.query) or "none")))
        if own:
            _confirm(rb, rows)

    _render(rows, out, dry_run)
    report.update(gate=gate, light=light, rows=rows)
    return EXIT_ERRORS if any(s == "error" for s, _, _ in rows) else EXIT_OK


# ---------------------------------------------------------------- V5 status helpers
def auto_closures(st: State, gate: str, out, review=None, checks=None) -> dict:
    """item_id -> evidence.Closure for the items of `gate` that have a source (ticket #2 G1-09, #7 G3)."""
    if gate == "G1":
        return {"G1-09": evidence.g1_09(st.pt, st.rd, out)} if any(
            r.get("base_item_id", r.get("item_id")) == "G1-09" and r.get("gate") == "G1" for r in st.records) else {}
    if gate == "G3":
        return evidence.g3_evidence(st.pt, st.pd, st.sr, st.pilot, out, review=review, checks=checks)
    return {}


def apply_closures(records: list, closures: dict) -> list:
    """Checklist records as status counts them with the sources applied (copies; nothing written here):
    - a Standard item its source closes counts as Done;
    - G1-09 (ticket #2: closes ONLY when its three conditions hold) counts as open while its source says not done,
      even if ticked; an N/A decision with a reason stays;
    - manual sources and Critical items are left as they are (the approver decides)."""
    out = []
    for r in records:
        c = closures.get(r.get("base_item_id", r.get("item_id")))
        if c is not None and r.get("source") == "Core template" and r.get("item_class") == "Standard" \
                and r.get("superseded") != "Yes" and r.get("item_status") != "Not applicable":
            if c.closed is True:
                r = {**r, "item_status": "Done"}
            elif c.closed is False and r.get("base_item_id", r.get("item_id")) == "G1-09":
                r = {**r, "item_status": "Open"}
        out.append(r)
    return out


def checklist_edits(st: State, gate: str, closures: dict) -> list:
    """(item_id, raw record, fields) for the auto-evidence edits (ticket #7, G1-09): only on template items; never
    a value a person entered: evidence_url only while empty, ticked only while empty or "No" (Standard items the
    source closes), never unticked. Critical items get evidence only.
    V5.2: evidence_url is a Url field: only the source record's link is written (the evidence text stays in the
    status output), and nothing without a link. Items in NEVER_TICK (L-7: the Checklist workflow emails Finance)
    are never ticked."""
    out = []
    for r in st.records:
        iid = r.get("base_item_id", r.get("item_id"))
        c = closures.get(iid)
        sid = st.sids.get(r.get("idempotency_key", ""))
        if c is None or not sid or r.get("gate") != gate or r.get("source") != "Core template" \
                or r.get("superseded") == "Yes" or not c.url \
                or c.evidence in (evidence.NOT_BUILT, evidence.NOT_AVAILABLE):
            continue
        # evidence is never overwritten, so it is written only when final: the source closes a Standard item, or
        # shows a Critical one ready for the approver (P-4 PDR Approved, GATE-2 reports filled, P-9 >= 3 batches).
        # Anything else ("no Process Design record", "pdr_status empty") is reported in the run output only.
        if not (c.closed is True or (r.get("item_class") == "Critical" and c.ready)):
            continue
        rec = {"submissionId": sid, "submissionFieldValues": {k: [v] for k, v in r.items()}}
        edit = {}
        if not r.get("evidence_url", "").strip():
            edit["evidence_url"] = c.url
        if r.get("item_class") == "Standard" and c.closed is True and r.get("ticked", "") in ("", "No") \
                and iid not in NEVER_TICK:
            edit["ticked"] = "Yes"
        if edit:
            out.append((iid, rec, edit))
    return out


def v5_pt_fields(st: State, current: str, baselined: list, chemist_to: str = "", checks=None,
                 notes: Optional[list] = None) -> dict:
    """Project Tracker fields status adds in V5 (addendum A): dev_type, sg_g3_ready at G3, sg_chemist_baseline:
    filled while empty, and set to the new chemist (chemist_to) once the C0-0b Note for the change exists (V5.1).
    dev_type (V7): the ELN confirmed development check type when set (checks: eln_checks.Checks, None =
    unreachable), else Project Query dev_fam ("Not sure" or empty: left as it is). When both are set and differ,
    the ELN value is written and a note is added to `notes`."""
    want = {}
    fam = ""
    q = st.query[0] if len(st.query) == 1 else None
    if q is not None and available("Project Query", q, PQ_DEV_FAM):
        fam = value(q["submissionFieldValues"].get(PQ_DEV_FAM)).strip()
    dev = checks.dev if checks is not None else None
    if dev is not None and dev.confirmed_type in DEV_TYPES:
        want[DEV_TYPE] = dev.confirmed_type
        if fam in DEV_TYPES and fam != dev.confirmed_type and notes is not None:
            notes.append(f"{DEV_TYPE}: ELN check confirmed {dev.confirmed_type} ({dev.confirmed_by or '?'}, "
                         f"{eln_checks.day(dev.confirmed_at)}); Project Query {PQ_DEV_FAM} says {fam}")
    elif fam in DEV_TYPES:
        want[DEV_TYPE] = fam
    if current == "G3":
        crit = [r for r in st.records if r.get("gate") == "G3" and r.get("item_class") == "Critical"
                and r.get("superseded") != "Yes"]
        done = "G3" in baselined or st.cleared() == "Campaign" or (bool(crit) and all(is_closed(r) for r in crit))
        want[G3_READY] = "Yes" if done else "No"
    chemist = first_address(st.pm.get("chemist_email", ""))
    if chemist_to:
        want[CHEMIST_BASELINE] = chemist_to
    elif chemist and not st.pm.get(CHEMIST_BASELINE, "").strip():
        want[CHEMIST_BASELINE] = chemist
    return want


def planned_chemist_note(st: State, current: str, lib) -> Optional[Item]:
    """V5 ticket #4: the C0-0b Note when chemist_email differs from sg_chemist_baseline (None: no change, the first
    run, or the field is not available yet). One per change: its key carries the new email."""
    if not available("Project Tracker", st.pt, CHEMIST_BASELINE):
        return None
    base = first_address(st.pm.get(CHEMIST_BASELINE, ""))
    now_ = first_address(st.pm.get("chemist_email", ""))
    if not base or not now_ or base.casefold() == now_.casefold():
        return None
    return chemist_changed_item(st.pc, current, base, now_)


def l8_ok(st: State, baselined: list) -> str:
    """Lab Scale sg_l8_ok (V5 ticket #1): "Yes" when L-8 is decided Approve / Approve with conditions (and signed).
    A project past G2 (G2 baselined or its stage cleared) has no L-8 item: "Yes"."""
    if "G2" in baselined or STAGE_RANK.get(st.cleared(), 1) >= STAGE_RANK[CLEARED_BY_GATE["G2"]]:
        return "Yes"
    for r in st.records:
        if r.get("base_item_id", r.get("item_id")) == "L-8" and r.get("superseded") != "Yes":
            if r.get("decision", "") in APPROVED and r.get("approver_signature", "").strip():
                return "Yes"
    return "No"


def write_lab(st: State, checkpoint: str, baselined: list, settings: dict, write, rows, out) -> None:
    """Lab Scale (V5 ticket #1): sg_enabled, checkpoint_status, sg_l8_ok, only what changed. Until Lab Scale v2 is
    live (LABSCALE_FIRE_ONCE_LIVE), a record is written only if send_to_pd <> "Yes" and order_plac and rm_deliver
    are empty; otherwise its workflow would re-fire, and it is skipped. V5.1: send_to_su = "Yes" is always skipped
    (branches if / if_6 recreate the Supply task on every edit; no fire-once flag)."""
    target = "Lab Scale"
    if not st.lab:
        rows.append(("info", target, f"no Lab Scale record with {LS_KEY} {st.pc}; not written"))
        return
    if len(st.lab) > 1:
        rows.append(("error", target, f"{len(st.lab)} Lab Scale records for {st.pc}; fix duplicates by hand"))
        return
    rec = st.lab[0]
    if rfv(rec).get(LS_SEND_TO_SUPPLY, "").strip() == "Yes":           # V5.1: whatever LABSCALE_FIRE_ONCE_LIVE says
        rows.append(("skipped", f"{target} {rec.get('submissionId', '')}", f"{LS_SUPPLY_TEXT}; not written"))
        return
    why = "" if switch_on(settings, LS_SWITCH) else labscale_refire(rec)
    if why:
        rows.append(("skipped", f"{target} {rec.get('submissionId', '')}", f"{LS_REFIRE_TEXT} ({why}); not written"))
        return
    wanted = fields.RUN.drop(target, rec, {"sg_enabled": "Yes", "checkpoint_status": checkpoint,
                                           LS_L8: l8_ok(st, baselined)}, out)
    if wanted:
        write(LAB_SCALE, rec, to_payload(wanted, SELECT_FIELDS[LAB_SCALE]), target)


def write_sourcing(st: State, write, rows, out) -> None:
    """Sourcing Readiness (addendum A): sr_lines_pass and sr_ready_lab / _pilot / _comm from the RM lines, one record
    per project. Live only with SOURCING_WRITES_LIVE."""
    target = "Sourcing Readiness"
    if not st.sr:
        rows.append(("info", target, f"no Sourcing Readiness record with {SR_KEY} {st.pc}; not written"))
        return
    if len(st.sr) > 1:
        rows.append(("skipped", target, f"{len(st.sr)} Sourcing Readiness records for {st.pc}; expected 1, "
                                        "not written"))
        return
    rec = st.sr[0]
    s = evidence.sourcing(rec, out)
    wanted = fields.RUN.drop(target, rec, s.wanted(), out) if s else {}
    if not wanted:
        rows.append(("info", f"{target} {rec.get('submissionId', '')}", "fields not available yet; not written"))
        return
    write(SOURCING, rec, to_payload(wanted, SELECT_FIELDS[SOURCING]), target, switch=SOURCING_SWITCH)


def pd_refire(rec: dict) -> str:
    """V6 (B4) safety rule, always on: why editing this Process Design record would re-run its workflow ("" = safe)."""
    v = rfv(rec)
    return "; ".join(f"{f} = {v.get(f)!r}" for f, want in PD_REFIRE if v.get(f, "").strip() == want)


def write_process_design(st: State, review, write, rows, checks=None) -> None:
    """Process Design, one record per project, one edit holding only what changed:
    V6 (B4): open_revie / closed_rev = the ELN review-log open / closed counts (PDR + demo batch); no 0/0 write for
    a project without entries unless the record already holds a value.
    V7: eln_norms_ / eln_norms__1 = the latest Final ELN norms check (result, detail cut to 1,000 characters); no
    Final check and a value stored: both cleared. ELN checks unreachable: the norms fields are left as they are.
    Never a record its workflow would re-run on (PD_REFIRE, always on). Written only when Process Design is in
    V2_LIVE_APPS and PD_REVIEW_WRITES_LIVE is on; otherwise listed as "would update"."""
    target = "Process Design"
    if not st.pd:
        rows.append(("info", target, f"no Process Design record with {PD_KEY} {st.pc}; not written"))
        return
    if len(st.pd) > 1:
        rows.append(("skipped", target, f"{len(st.pd)} Process Design records for {st.pc}; expected 1, not written"))
        return
    rec = st.pd[0]
    sid = rec.get("submissionId", "")
    rtarget = f"{target} {sid}"
    why = pd_refire(rec)
    if why:
        rows.append(("skipped", rtarget, f"{PD_REFIRE_TEXT} ({why}); not written"))
        return
    v = rfv(rec)
    wanted = {}
    # the review part (V6)
    o_id, c_id = PD_FIELDS["review_open"], PD_FIELDS["review_closed"]
    if review is None:
        rows.append(("info", rtarget, f"{review_log.UNREACHABLE_TEXT}; review counts not written"))
    elif not review.any and not (v.get(o_id, "").strip() or v.get(c_id, "").strip()):
        rows.append(("info", rtarget, "no review-log entries; review counts not written"))
    else:
        wanted.update({o_id: str(review.open), c_id: str(review.closed)})
    # the norms part (V7)
    r_id, d_id = PD_FIELDS["norms_result"], PD_FIELDS["norms_detail"]
    if checks is None:
        rows.append(("info", rtarget, f"{eln_checks.UNREACHABLE_TEXT}; norms not written"))
    elif checks.norms.final:
        wanted.update({r_id: checks.norms.result, d_id: str(checks.norms.detail or "")[:eln_checks.DETAIL_MAX]})
    elif v.get(r_id, "").strip() or v.get(d_id, "").strip():
        wanted.update({r_id: "", d_id: ""})
        rows.append(("info", rtarget, "ELN norms check not final; cleared"))
    if not wanted:
        return
    hold = "" if "Process Design" in fields.LIVE_V2 else "Process Design not in V2_LIVE_APPS"
    write(PROCESS_DESIGN, rec, wanted, target, switch=PD_SWITCH, hold=hold)


def planned_review_notes(st: State, current: str, review, out) -> list:
    """V6 (B5): an RV-<id> Note for each Open review-log entry with rd_change_needed (the entries are read only when
    the summary shows rd_change_open > 0)."""
    if review is None or review.rd_change_open <= 0:
        return []
    entries = review_log.RUN.entries(st.pc, out)
    if entries is None:
        return []
    return [review_change_item(st.pc, current, e) for e in entries
            if e.get("status") == "Open" and e.get("rd_change_needed") in (True, 1) and e.get("review_id") is not None]


STATUS_APPS = (PROJECT_TRACKER, CHECKLIST, LAB_SCALE, PROJECT_QUERY, SOURCING)   # read for every project
# V5: read on first use, only when a project needs them (R&D Update: G1; Process Design, 4. Pilot: G3 with items)
STATUS_APPS_LAZY = (RD_UPDATE, PROCESS_DESIGN, PILOT)
WRITTEN_STATUS_APPS = (PROJECT_TRACKER, CHECKLIST, LAB_SCALE, SOURCING, PROCESS_DESIGN)
WRITTEN_APPS = ("Project Tracker", "Lab Scale", "Project Query", "Sourcing Readiness", "Checklist",
                "Process Design")
RESULT = {EXIT_OK: "ok", EXIT_REFUSED: "refused", EXIT_ERRORS: "error"}
FIELD_NAME = re.compile(r"(?:^|, )([A-Za-z_@][\w@]*)=")   # the field=value pairs of a write row


def app_cell(rows: list, app: str) -> str:
    """What status does (or would do) to one app of one project, for the status --all table. Several rows for one
    app (Checklist items) are counted per status: "would edit 3"."""
    mine = [(s, t, d) for s, t, d in rows if t == app or t.startswith(app + " ")]
    if len(mine) > 1:
        n = {}
        for s, _, _ in mine:
            n[s] = n.get(s, 0) + 1
        return ", ".join(f"{s} {k}" for s, k in n.items())
    for s, t, d in mine:
        if s in ("would update", "updated"):   # count field names: values (sg_blockers) hold commas
            off = " off" if "off: not written" in d else ""
            return f"{s} ({len(FIELD_NAME.findall(d))} field(s)){off}"
        if s == "skipped" and d == "no change":
            return "no change"
        if s == "skipped" and d.startswith((LS_REFIRE_TEXT, PD_REFIRE_TEXT)):
            return "skipped: would re-fire"
        if s == "info":
            return "info: " + ("workflow guard" if WORKFLOW_GUARD in d else
                               "no G3 items yet" if "no G3 items yet" in d else
                               "not in stage-gate yet" if d.startswith("not in stage-gate yet") else
                               "no record" if d.startswith("no ") else d.split(";")[0])
        return s
    return "-"


def status_table(reports: dict, result: dict, out) -> None:
    """One line per project: gate, light and what happens to each app status reads or writes."""
    w = 24
    head = " ".join(f"{a:{w}}" for a in WRITTEN_APPS)
    print(f"\n{'project':9} {'gate':4} {'light':6} {head} result", file=out)
    for pc, r in reports.items():
        cells = " ".join(f"{app_cell(r.get('rows', []), a):{w}}" for a in WRITTEN_APPS)
        note = f"  {r['note']}" if r.get("note") else ""
        print(f"{pc:9} {r.get('gate', '-'):4} {r.get('light', '-'):6} {cells} {RESULT[result[pc]]}{note}", file=out)


def run_status_all(dry_run: bool = False, env: Optional[dict] = None, dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                   client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                   now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                   sleep: Callable[[float], None] = time.sleep) -> int:
    """status for every project on data/sg_allowlist.txt (V4.1, API quota): each app is read once with an OR filter
    on the allow-listed codes (V5: R&D Update, Process Design and 4. Pilot only if a project needs them), every
    project is evaluated as `status --project` would (same checks, sg_enabled = Yes included; writes only the fields
    that differ), then each written app is read back once."""
    out, cmd = _out(out), "status --all"
    cfg = load_config(env, dotenv_path)
    if not guard_enabled(cfg, cmd, out):
        return EXIT_REFUSED
    codes = load_allowlist()
    if not codes:
        print(f"{cmd} refused: data/sg_allowlist.txt is missing or empty. Nothing done.", file=out)
        return EXIT_REFUSED
    missing = cfg.missing_for_live()
    if missing:
        print(f"Missing config for a live run: {', '.join(missing)}. Nothing done.", file=out)
        return EXIT_REFUSED
    lib = _library()   # settings errors before the first call
    fields.reset_not_available(lib.settings.get(V2_SWITCH))
    client = client_factory(cfg)
    snap = Snapshot(client, codes)
    print(f"{cmd} (crams): {len(codes)} allow-listed project(s){', DRY RUN, read only' if dry_run else ''}",
          file=out)
    try:
        snap.load(*STATUS_APPS)
    except ClappiaError as ex:
        print(f"{cmd}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    review_log.reset().prefetch(codes, out)   # V6: one ELN summary call (per 100 codes) for every project
    eln_checks.reset().prefetch(codes, out)   # V7: the two ELN check summaries (per 100 codes) for every project
    rb = ReadBack({app: (lambda app=app: snap.reload(app)) for app in WRITTEN_STATUS_APPS}, changed, sleep, out)
    result, reports = {}, {}
    for pc in codes:
        print(f"\n--- {pc}", file=out)
        reports[pc] = {}
        result[pc] = status_project(snap, client, pc, None, dry_run, now, sleep, out, rb=rb, report=reports[pc],
                                    lib=lib)
    unseen = rb.confirm() if rb.pending else None
    if unseen:
        print(f"\nread-back: error -- {unseen}", file=out)
    status_table(reports, result, out)
    by = {k: [pc for pc, c in result.items() if c == k] for k in (EXIT_OK, EXIT_REFUSED, EXIT_ERRORS)}
    print(f"\n{cmd} summary: ok={len(by[EXIT_OK])}, refused={len(by[EXIT_REFUSED])}"
          + (f" ({', '.join(by[EXIT_REFUSED])})" if by[EXIT_REFUSED] else "")
          + f", error={len(by[EXIT_ERRORS])}" + (f" ({', '.join(by[EXIT_ERRORS])})" if by[EXIT_ERRORS] else "")
          + ("; read-back failed" if unseen else ""), file=out)
    return EXIT_ERRORS if unseen or by[EXIT_ERRORS] else EXIT_OK


WORKFLOW_GUARD_TEXT = "workflow guard"
WORKFLOW_GUARD = f"not written ({WORKFLOW_GUARD_TEXT})"


# ---------------------------------------------------------------- carry-forward (V3.2)
CONDITIONS_DECISION = "Approve with conditions"
CARRY_SOURCE = "Carry-forward"


def condition_lines(text: str) -> list:
    """One condition per non-empty line."""
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def carry_forward_items(records: list, pc: str, gate: str) -> tuple:
    """(items, notes). From the previous gate's Critical items decided "Approve with conditions" with conditions
    and an approver_signature: one Standard item at `gate` per condition line. Unsigned parents are not carried
    (a note says so). `records` come from read_state (signed_records: base_item_id is the real ID)."""
    prev = SUPPORTED_OPEN[gate]["previous"]
    items, notes = [], []
    for r in records:
        if (r.get("gate") != prev or r.get("item_class") != "Critical" or r.get("superseded") == "Yes"
                or r.get("decision", "") != CONDITIONS_DECISION):
            continue
        parent = r.get("base_item_id") or r.get("item_id", "")
        lines = condition_lines(r.get("conditions", ""))
        if not lines:
            continue
        if not r.get("approver_signature", "").strip():
            notes.append(f"{parent}: {len(lines)} condition(s) not carried forward: decision not signed")
            continue
        for n, line in enumerate(lines, start=1):
            items.append(Item(pc, gate, f"{parent}-C{n}", CARRY_SOURCE, line, line, "Standard",
                              owner_email=r.get("owner_email", ""), approver_role=r.get("approver_role", ""),
                              approver_email=r.get("approver_email", ""), checkpoint="gate"))
    return items, notes


def gate_of(label: str) -> Optional[str]:
    """Project Tracker sg_current_gate label -> gate ("" -> G1; "G3 Pilot" -> G3; "Closed" -> None)."""
    if not label:
        return "G1"
    head = label.split()[0]
    return head if head in ("G1", "G2", "G3", "G4") else None


def run_carry_forward(project: str, gate: str, dry_run: bool = False, allow_live: bool = False,
                      env: Optional[dict] = None, dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                      client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                      sleep: Callable[[float], None] = time.sleep) -> int:
    """Create the carry-forward items of a gate that is already open. Idempotent; writes nothing else."""
    out, cmd, pc = _out(out), "carry-forward", project or ""
    if gate not in SUPPORTED_OPEN:
        print(f"{cmd} refused: gate {gate!r} is not supported (supported: {', '.join(SUPPORTED_OPEN)}). "
              "Nothing done.", file=out)
        return EXIT_REFUSED
    cfg = _preflight(cmd, pc, allow_live, env, dotenv_path, out)
    if cfg is None:
        return EXIT_REFUSED
    lib = _library()
    client = client_factory(cfg)
    try:
        st, prob = read_state(client, pc)
    except ClappiaError as ex:
        print(f"{cmd} {pc}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    if prob:
        print(f"{cmd} refused: {prob}. Nothing written.", file=out)
        return EXIT_REFUSED
    current = gate_of(st.pm.get(PT_GATE, ""))
    if current is None or current < gate:
        print(f"{cmd} refused: {gate} is not open for {pc} ({PT_GATE} is {st.pm.get(PT_GATE, '')!r}); "
              f"run open-gate first. Nothing written.", file=out)
        return EXIT_REFUSED
    items, notes = carry_forward_items(st.records, pc, gate)
    problems = unsigned(items)
    if problems:
        refuse_unsigned(cmd, problems, out)
        return EXIT_REFUSED
    print(f"{cmd} {pc} {gate} (crams): {len(items)} carry-forward item(s) from "
          f"{SUPPORTED_OPEN[gate]['previous']} conditions", file=out)
    for n in notes:
        print(f"  note: {n}", file=out)
    rows = []
    try:
        _create_items(GuardedWriter(client, "engine"), items, {r.get("idempotency_key") for r in st.records},
                      dry_run, rows, read_back(client, pc, sleep, out))
    except WriteRefused as ex:
        print(f"{cmd} refused: {ex}. Nothing written.", file=out)
        return EXIT_REFUSED
    _render(rows, out, dry_run)
    return EXIT_ERRORS if any(s == "error" for s, _, _ in rows) else EXIT_OK


# ---------------------------------------------------------------- open-gate
def run_open_gate(project: str, gate: str, dry_run: bool = False, allow_live: bool = False,
                  skip_precondition: bool = False, env: Optional[dict] = None,
                  dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                  client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                  sleep: Callable[[float], None] = time.sleep) -> int:
    """Open G2 or G3 (V5): create the gate's core items from the live Project Tracker record and the carry-forward
    items from the previous gate's conditions, then sg_current_gate. V5: a G2 Familiarization project skips the items
    in data/g2_familiarization.yaml; opening G3 on a project whose pilot has started (pilot_ini_1 filled) writes
    checkpoint_status "Yes — pilot already started (baselined)" in the same edit (addendum C)."""
    out, cmd, pc = _out(out), "open-gate", project or ""
    spec = SUPPORTED_OPEN.get(gate)
    if spec is None:
        print(f"{cmd} refused: gate {gate!r} is not supported (supported: {', '.join(SUPPORTED_OPEN)}). "
              "Nothing done.", file=out)
        return EXIT_REFUSED
    if skip_precondition and not pc.startswith(TEST_PREFIX):
        print(f"{cmd} refused: --skip-precondition is only allowed for {TEST_PREFIX}* test projects "
              f"(got {pc!r}). Nothing done.", file=out)
        return EXIT_REFUSED
    cfg = _preflight(cmd, pc, allow_live, env, dotenv_path, out)
    if cfg is None:
        return EXIT_REFUSED
    lib = _library()
    client = client_factory(cfg)
    try:
        st, prob = read_state(client, pc)
    except ClappiaError as ex:
        print(f"{cmd} {pc}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    if prob:
        print(f"{cmd} refused: {prob}. Nothing written.", file=out)
        return EXIT_REFUSED
    if not guard_not_baselined(st.pm, gate, pc, out, cmd):
        return EXIT_REFUSED
    prev = spec["previous"]
    passed = st.passed(prev)
    if not passed and not skip_precondition:
        print(f"{cmd} refused: {prev} not passed for {pc}. Nothing written.", file=out)
        for m in st.missing(prev):
            print(f"  missing: {m}", file=out)
        return EXIT_REFUSED
    built, dropped = core_items(st.pm, lib, gate)
    core = assign_signers(built, st.pm, lib)
    carried, notes = carry_forward_items(st.records, pc, gate)
    items = core + carried
    problems = unsigned(items)
    if problems:
        refuse_unsigned(cmd, problems, out)
        return EXIT_REFUSED

    print(f"{cmd} {pc} {gate} (crams): {len(core)} core items, {len(carried)} carry-forward item(s); {prev} "
          + ("passed" if passed else "precondition SKIPPED (--skip-precondition)"), file=out)
    if dropped:
        print(f"  Familiarization: {len(dropped)} G2 item(s) not created ({', '.join(dropped)})", file=out)
    for n in notes:
        print(f"  note: {n}", file=out)
    rows = []
    writer, rb = GuardedWriter(client, "engine"), read_back(client, pc, sleep, out)
    existing = {r.get("idempotency_key") for r in st.records}
    target = f"Project Tracker {st.pt.get('submissionId', '')}"
    pt_wanted = {PT_GATE: GATE_LABELS[gate]}
    if gate == "G3" and pilot_started(st.pt) and not st.pm.get("checkpoint_status", "").startswith("Yes"):
        pt_wanted["checkpoint_status"] = PILOT_STARTED_BASELINED     # else the record can no longer be saved
    wanted = to_payload(pt_wanted, SELECT_FIELDS[PROJECT_TRACKER])
    try:
        writer.check("edit", PROJECT_TRACKER, wanted)
        visible = _create_items(writer, items, existing, dry_run, rows, rb)
    except WriteRefused as ex:
        print(f"{cmd} refused: {ex}. Nothing written.", file=out)
        return EXIT_REFUSED

    # sg_current_gate only after every item write succeeded and is visible (never G2 with incomplete items).
    errors = sum(1 for s, _, _ in rows if s == "error")
    diff = changed(st.pt.get("submissionFieldValues") or {}, wanted)
    if not visible:
        rows.append(("skipped", target, f"{PT_GATE} not changed: written items not visible yet; re-run open-gate "
                                        "once they are"))
    elif errors:
        rows.append(("skipped", target, f"{PT_GATE} not changed: {errors} earlier write error(s); re-run open-gate"))
    elif not diff:
        rows.append(("skipped", target, f"{PT_GATE} already {GATE_LABELS[gate]}"))
    else:
        detail = (f"{PT_GATE} {st.pm.get(PT_GATE, '')!r} -> {GATE_LABELS[gate]!r}" if PT_GATE in diff
                  else f"{PT_GATE} already {GATE_LABELS[gate]}")
        if "checkpoint_status" in diff:
            detail += f"; checkpoint_status -> {PILOT_STARTED_BASELINED!r} (pilot already started)"
        if dry_run:
            rows.append(("would update", target, detail))
        else:
            try:
                writer.edit(PROJECT_TRACKER, st.pt.get("submissionId", ""), diff)
                rows.append(("updated", target, detail))
                rb.wrote(PROJECT_TRACKER, "Project Tracker", st.pt.get("submissionId", ""), diff)
            except ClappiaError as ex:
                rows.append(("skipped" if _is_end_app_error(ex) else "error", target,
                             f"End Application N/A quirk on project {pc}; not written" if _is_end_app_error(ex)
                             else str(ex)))
            _confirm(rb, rows)
    _render(rows, out, dry_run)
    return EXIT_ERRORS if any(s == "error" for s, _, _ in rows) else EXIT_OK


# ---------------------------------------------------------------- seed-fx (test only)
PT_SID_PLACEHOLDER = "$pt_submission_id"  # fixture lab_scale.get_data_f_1: replaced by the PT record found


def seed_problems(data: dict) -> list:
    """What is wrong with a seed-fx fixture (empty list: fine)."""
    probs = []
    allowed_top = {"_expect", "profile", "project_code", "project_tracker", "risks", "lab_scale"}
    if set(data) - allowed_top:
        probs.append(f"unknown top-level key(s) {sorted(set(data) - allowed_top)}")
    if data.get("profile") != "crams":
        probs.append("profile must be 'crams'")
    pt = data.get("project_tracker") or {}
    bad = sorted(set(pt) - set(PT_ROLE_FIELDS) - set(PT_CHARTER_FIELDS))
    if bad:
        probs.append(f"project_tracker field(s) {bad} are not role or charter fields")
    risks = data.get("risks") or []
    if not 1 <= len(risks) <= RISK_MAX_COPIES:
        probs.append(f"risks: 1..{RISK_MAX_COPIES} copies required, got {len(risks)}")
    for n, r in enumerate(risks, start=1):
        extra = sorted(set(r) - set(PT_RISK_FIELDS))
        if extra:
            probs.append(f"risks[{n}]: unknown field(s) {extra}")
        if str(r.get("risk_score", "")) not in SCORES:
            probs.append(f"risks[{n}].risk_score must be one of {list(SCORES)}")
        if r.get("risk_confidence") not in CONFIDENCE:
            probs.append(f"risks[{n}].risk_confidence must be one of {list(CONFIDENCE)}")
    want_ls = {LS_LOOKUP: PT_SID_PLACEHOLDER, "sg_enabled": "Yes"}
    if data.get("lab_scale") != want_ls:
        probs.append(f"lab_scale must be exactly {json.dumps(want_ls)}")
    return probs


def risk_arrays(risks: list) -> dict:
    """Fixture risk copies -> the risk section in Clappia WRITE form: one element per copy, index-aligned; text
    fields flat (["a", "b"]), dropdowns nested ([["5"], ["4"]]). A field empty in every copy is left out
    (Clappia rejects empty values); otherwise every copy gets a cell, so copies stay aligned."""
    out = {}
    for f in PT_RISK_FIELDS:
        cells = [str(r.get(f, "") or "") for r in risks]
        if any(cells):
            out[f] = [[c] for c in cells] if f in RISK_SELECT_FIELDS else cells
    return out


def flat_cells(raw) -> list:
    """A risk field as one text cell per copy, from the read form (flat) or the write form (nested)."""
    raw = raw if isinstance(raw, list) else ([] if raw is None else [raw])
    return [value(x) if isinstance(x, list) else ("" if x is None else str(x)) for x in raw]


def seed_differs(stored: dict, wanted: dict, multi=()) -> dict:
    """changed(), with the risk section compared cell by cell (written nested, read flat)."""
    diff = changed(stored, {k: v for k, v in wanted.items() if k not in PT_RISK_FIELDS}, multi)
    diff.update({k: v for k, v in wanted.items()
                 if k in PT_RISK_FIELDS and flat_cells(stored.get(k)) != flat_cells(v)})
    return diff


def run_seed_fx(fixture: str, dry_run: bool = False, env: Optional[dict] = None,
                dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                sleep: Callable[[float], None] = time.sleep) -> int:
    """TEST ONLY. Fill a SG_TEST_CODES project's Project Tracker roles, charter and kickoff risks, and create its
    one Lab Scale record (through the get_data_f_1 lookup). Never touches Send to / Send for, sg_enabled or
    end_applic_1."""
    out, cmd = _out(out), "seed-fx"
    data = json.load(open(fixture, encoding="utf-8"))
    pc = data.get("project_code") or ""
    cfg = _preflight(cmd, pc, False, env, dotenv_path, out, test_only=True)
    if cfg is None:
        return EXIT_REFUSED
    probs = seed_problems(data)
    if probs:
        print(f"{cmd} refused: invalid fixture {fixture}. Nothing done.", file=out)
        for p in probs:
            print(f"  {p}", file=out)
        return EXIT_REFUSED
    lib = _library()
    pt_fields = data["project_tracker"]
    violations = entry_violations([(f"Project Tracker {pc}", f, pt_fields.get(f, "")) for f in PT_ROLE_FIELDS],
                                  lib.settings)
    if violations:
        refuse(cmd, violations, out)
        return EXIT_REFUSED
    writer = GuardedWriter(None, "seed")
    pt_wanted = {**to_payload(pt_fields, SELECT_FIELDS[PROJECT_TRACKER]), **risk_arrays(data["risks"])}
    ls_template = to_payload(data["lab_scale"], SELECT_FIELDS[LAB_SCALE])
    ls_guarded = LAB_SCALE in WORKFLOW_GUARDED   # V4.1: no Lab Scale record is created while its workflow is unguarded
    try:  # before any API call
        writer.check("edit", PROJECT_TRACKER, pt_wanted)
        if not ls_guarded:
            writer.check("create", LAB_SCALE, ls_template)
    except WriteRefused as ex:
        print(f"{cmd} refused: {ex}. Nothing done.", file=out)
        return EXIT_REFUSED

    client = client_factory(cfg)
    writer.client = client
    try:
        found = read_project(client, pc)
        lab = client.get_submissions(LAB_SCALE, {LS_KEY: pc})
    except ClappiaError as ex:
        print(f"{cmd} {pc}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    prob = project_problem(found, pc)
    if prob:
        print(f"{cmd} refused: {prob}. Nothing written.", file=out)
        return EXIT_REFUSED
    rec = found[0]
    sid = rec.get("submissionId", "")
    ls_wanted = {**ls_template, LS_LOOKUP: sid}
    stored = rec.get("submissionFieldValues") or {}
    risk_wanted = {f: v for f, v in pt_wanted.items() if f in PT_RISK_FIELDS}
    diff = changed(stored, {k: v for k, v in pt_wanted.items() if k not in PT_RISK_FIELDS},
                   MULTI_SELECT[PROJECT_TRACKER])
    if any(flat_cells(stored.get(f)) != flat_cells(v) for f, v in risk_wanted.items()):
        diff.update(risk_wanted)  # every risk field together: copies stay aligned

    print(f"{cmd} {pc} (crams, TEST ONLY): Project Tracker {sid}, {len(data['risks'])} risk copies", file=out)
    rows, rb = [], read_back(client, pc, sleep, out)
    create, upd = ("would create", "would update") if dry_run else ("created", "updated")
    target = f"Project Tracker {sid}"
    pt_written = False
    if not diff:
        rows.append(("skipped", target, "no change"))
    elif dry_run:
        rows.append((upd, target, f"fields {sorted(diff)}"))
    else:
        try:
            writer.edit(PROJECT_TRACKER, sid, diff)
            rows.append((upd, target, f"fields {sorted(diff)}"))
            pt_written = True
            rb.wrote(PROJECT_TRACKER, "Project Tracker", sid, diff, MULTI_SELECT[PROJECT_TRACKER], seed_differs)
        except ClappiaError as ex:
            rows.append(("error", target, str(ex)))
        _confirm(rb, rows)

    target = "Lab Scale"
    if len(lab) > 1:
        rows.append(("error", target, f"{len(lab)} Lab Scale records for {pc}; fix duplicates by hand"))
    elif lab:
        rows.append(("skipped", f"{target} {lab[0].get('submissionId', '')}", "already exists"))
    elif ls_guarded:
        rows.append(("info", target, f"not created ({WORKFLOW_GUARD_TEXT})"))
    elif dry_run:
        rows.append((create, target, f"{LS_LOOKUP}={sid} (fills {LS_KEY}={pc}), sg_enabled=Yes"))
    else:
        try:
            new = writer.create(LAB_SCALE, ls_wanted)
            # Clappia fills project_fo from the lookup a moment AFTER the create returns (seen live 2026-12-11:
            # an immediate read found nothing, a later one found the record). Read only; never re-create.
            # The lookup is not compared: it reads back as a label, not the ID written (seen live 2026-12-16).
            # Being found by project_fo proves it.
            rb.wrote(LAB_SCALE, target, new, {k: v for k, v in ls_wanted.items() if k != LS_LOOKUP})
            if not _confirm(rb, rows):
                rows.append((create, f"{target} {new}", "accepted by Clappia, not read back"))
            else:
                ids = [b.get("submissionId", "") for b in client.get_submissions(LAB_SCALE, {LS_KEY: pc})]
                if ids == [new]:
                    rows.append((create, f"{target} {new}", f"read back by {LS_KEY}={pc}: exactly 1 record"))
                else:
                    rows.append(("error", f"{target} {new}",
                                 f"read back by {LS_KEY}={pc} found {ids}; expected [{new!r}]"))
        except ClappiaError as ex:
            rows.append(("error", target, f"create rejected (not retried, no dummy files uploaded): {ex}"))

    if pt_written:
        try:  # read back and log the raw repeating-section shape
            back = read_project(client, pc)
            raw = {f: (back[0].get("submissionFieldValues") or {}).get(f) for f in PT_RISK_FIELDS} if back else {}
            print("raw risk section read back: " + json.dumps(raw, ensure_ascii=False), file=out)
        except ClappiaError as ex:
            print(f"read-back failed: {ex}", file=out)
    _render(rows, out, dry_run)
    return EXIT_ERRORS if any(s == "error" for s, _, _ in rows) else EXIT_OK
