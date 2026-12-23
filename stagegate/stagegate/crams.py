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

from stagegate.bulk import Snapshot
from stagegate.clappia import DEFAULT_DOTENV, ClappiaClient, ClappiaError, Config
from stagegate.engine import Item, build_checklist, build_core_items, load_library
from stagegate.inject import (EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, TEST_PREFIX, guard_enabled, load_config,
                              to_payload)
from stagegate.pilot import entry_violations, refuse
from stagegate.profiles import (CHECKLIST, CLEARED_BY_GATE, GATE_LABELS, LAB_SCALE, LABEL_GATES, LS_KEY, LS_LOOKUP,
                                LS_OWNERSHIP, MULTI_SELECT, PQ_KEY, PROJECT_QUERY, PROJECT_TRACKER,
                                PT_CHARTER_FIELDS, PT_CLEARED, PT_GATE, PT_BLOCKERS, PT_KEY, PT_KEY_FALLBACK,
                                PT_MARKER, PT_RISK_FIELDS, PT_ROLE_FIELDS, PT_SEND, PT_SWITCH, READY_FIELD,
                                RISK_MAX_COPIES, RISK_SELECT_FIELDS, SELECT_FIELDS, STAGE_RANK, WORKFLOW_GUARDED,
                                GuardedWriter, WriteRefused, changed, crams_settings, load_allowlist, next_cleared,
                                parse_test_codes, rfv, split_baselined, value)
from stagegate.readback import TARGET, ReadBack
from stagegate.readiness import evaluate, experiments_may_start
from stagegate.risks import CONFIDENCE, SCORES, RiskShapeError, sidecar_from
from stagegate.signoff import assign_signers, item_problems, load_signers, record_problems, refuse_unsigned
from stagegate.status import utc_stamp

END_APP_FIELD = "end_applic_1"
G1_NOT_CLEARED = "No — G1 not cleared"
G2_NOT_OPENED = "No — G2 not opened"
PASSED_BLOCKERS = "None - gate passed"
# V3.1: (toggle, workflow marker) per gate; decided if toggle == "Yes" or marker non-empty. Read only.
PT_DECIDED = {g: (PT_SEND[g], PT_MARKER[g]) for g in PT_SEND}
DECISION_LABEL = {"G1": "Send to R&D", "G2": "Send to pilot"}
OWNERSHIP_LABEL = "Lab Scale ownership"
APPROVED = ("Approve", "Approve with conditions")
SUPPORTED_OPEN = {"G2": {"previous": "G1"}}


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
                     PROJECT_QUERY: lambda: client.get_submissions(PROJECT_QUERY, {PQ_KEY: pc})},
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
    keys += ["info"] if any(s == "info" for s, _, _ in rows) else []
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
            rows.append(("error", target, str(ex)))
    return _confirm(rb, rows) if confirm else True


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
        return self.pm.get(toggle, "") == "Yes" or bool(self.pm.get(marker, "").strip())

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


def read_state(client, pc: str) -> tuple:
    """(State or None, problem). Reads Project Tracker, Checklist, Lab Scale, Project Query."""
    found = read_project(client, pc)
    prob = project_problem(found, pc)
    if prob:
        return None, prob
    records = signed_records([rfv(s) for s in client.get_submissions(CHECKLIST, {"project_code": pc})])
    lab = client.get_submissions(LAB_SCALE, {LS_KEY: pc})
    query = client.get_submissions(PROJECT_QUERY, {PQ_KEY: pc})
    return State(pc, found[0], engine_project(found[0], pc), records, lab, query), None


# ---------------------------------------------------------------- status
def checkpoint_text(st: State, current: str) -> str:
    if current == "G2":
        return experiments_may_start(st.records, "G2")
    return G2_NOT_OPENED if st.passed("G1") else G1_NOT_CLEARED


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
    _library()   # settings errors before the first call
    client = client_factory(cfg)
    return status_project(client, client, pc, gate, dry_run, now, sleep, out)


def status_project(reads, client, pc: str, gate: Optional[str], dry_run: bool, now, sleep, out,
                   rb: Optional[ReadBack] = None, report: Optional[dict] = None) -> int:
    """status of one project. reads: the client, or the run's bulk Snapshot (status --all); writes go to client.
    rb: None = read back this project's writes here; else the shared ReadBack of status --all, which the caller
    confirms once for every project (labels then carry the project code).
    report: filled with gate, light, rows and note for the status --all table."""
    cmd, report = "status", ({} if report is None else report)
    try:
        st, prob = read_state(reads, pc)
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
    if label == GATE_LABELS["G3"] and not any(r.get("gate") == "G3" for r in st.records):
        # V4.1: no G3 template before V5, so a G3 project (baselined there, or moved on) has nothing to evaluate yet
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
    cleared = next_cleared(st.cleared(), st.passed("G1"), st.passed("G2"))
    checkpoint = checkpoint_text(st, current)
    sel_pt = SELECT_FIELDS[PROJECT_TRACKER]

    print(f"{cmd} {pc} {gate} (crams): {light}", file=out)
    print(f"  counts:   open_critical={ev['open_critical']}, open_standard={ev['open_standard']}, "
          f"unacked_notes={ev['unacked_notes']}", file=out)
    print(f"  blockers: {blockers}", file=out)
    for g in ("G1", "G2"):
        state = "passed" if st.passed(g) else "missing: " + ", ".join(st.missing(g))
        items = "baselined" if g in baselined else f"items closed {'Yes' if st.items_closed(g) else 'No'}"
        print(f"  {g}: {items}; {state}", file=out)
    print(f"  stage cleared up to: {cleared}" + ("" if cleared == st.cleared() else f" (was {st.cleared()})"), file=out)
    print(f"  checkpoint: {checkpoint}", file=out)

    rows, writer, ts = [], GuardedWriter(client, "engine"), utc_stamp(now())
    upd = "would update" if dry_run else "updated"
    own = rb is None
    rb = read_back(client, pc, sleep, out) if own else rb

    def write(app, rec, wanted, label_, stamp=None) -> bool:
        """Edit only the fields that differ. True if the record is now as wanted (or nothing to do)."""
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
        if dry_run:
            rows.append((upd, target, shown))
            return True
        try:
            writer.edit(app, sid, diff)
        except ClappiaError as ex:
            if _is_end_app_error(ex):
                rows.append(("skipped", target, f"End Application N/A quirk on project {pc}; not written"))
            else:
                rows.append(("error", target, str(ex)))
            return False
        rows.append((upd, target, shown))
        rb.wrote(app, label_ if own else f"{pc} {label_}", sid, diff, MULTI_SELECT.get(app, ()))
        return True

    if gate != current:
        rows.append(("skipped", f"Project Tracker {st.pt.get('submissionId', '')}",
                     f"not written (evaluated {gate}; current gate is {current}); Lab Scale and Project Query too"))
    else:
        pt_wanted = to_payload({PT_GATE: GATE_LABELS[current], "traffic_light": light,
                                "open_critical": ev["open_critical"], "open_standard": ev["open_standard"],
                                "unacked_notes": ev["unacked_notes"], "sg_blockers": blockers,
                                "checkpoint_status": checkpoint,
                                **{READY_FIELD[g]: v for g, v in ready.items()},
                                PT_CLEARED: cleared}, sel_pt)
        write(PROJECT_TRACKER, st.pt, pt_wanted, "Project Tracker", stamp="last_engine_run")
        _not_written(st, rows)   # V4.1: Lab Scale and Project Query are read, never written (workflow guard)
        if own:
            _confirm(rb, rows)

    _render(rows, out, dry_run)
    report.update(gate=gate, light=light, rows=rows)
    return EXIT_ERRORS if any(s == "error" for s, _, _ in rows) else EXIT_OK


STATUS_APPS = (PROJECT_TRACKER, CHECKLIST, LAB_SCALE, PROJECT_QUERY)
WRITTEN_APPS = ("Project Tracker", "Lab Scale", "Project Query")
RESULT = {EXIT_OK: "ok", EXIT_REFUSED: "refused", EXIT_ERRORS: "error"}
FIELD_NAME = re.compile(r"(?:^|, )([A-Za-z_@][\w@]*)=")   # the field=value pairs of a write row


def app_cell(rows: list, app: str) -> str:
    """What status does (or would do) to one app of one project, for the status --all table."""
    for s, t, d in rows:
        if t == app or t.startswith(app + " "):
            if s in ("would update", "updated"):   # count field names: values (sg_blockers) hold commas
                return f"{s} ({len(FIELD_NAME.findall(d))} field(s))"
            if s == "skipped" and d == "no change":
                return "no change"
            if s == "info":
                return "info: " + ("workflow guard" if WORKFLOW_GUARD in d else
                                   "no G3 items yet" if "no G3 items yet" in d else
                                   "no record" if d.startswith("no ") else d.split(";")[0])
            return s
    return "-"


def status_table(reports: dict, result: dict, out) -> None:
    """One line per project: gate, light and what happens to each written app."""
    w = 24
    print(f"\n{'project':9} {'gate':4} {'light':6} {'Project Tracker':{w}} {'Lab Scale':{w}} {'Project Query':{w}} "
          "result", file=out)
    for pc, r in reports.items():
        cells = [app_cell(r.get("rows", []), a) for a in WRITTEN_APPS]
        note = f"  {r['note']}" if r.get("note") else ""
        print(f"{pc:9} {r.get('gate', '-'):4} {r.get('light', '-'):6} {cells[0]:{w}} {cells[1]:{w}} {cells[2]:{w}} "
              f"{RESULT[result[pc]]}{note}", file=out)


def run_status_all(dry_run: bool = False, env: Optional[dict] = None, dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                   client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                   now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                   sleep: Callable[[float], None] = time.sleep) -> int:
    """status for every project on data/sg_allowlist.txt (V4.1, API quota): the four apps are read once each with
    an OR filter on the allow-listed codes, every project is evaluated as `status --project` would (same checks,
    sg_enabled = Yes included; writes only the fields that differ), then each written app is read back once."""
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
    _library()   # settings errors before the first call
    client = client_factory(cfg)
    snap = Snapshot(client, codes)
    print(f"{cmd} (crams): {len(codes)} allow-listed project(s){', DRY RUN, read only' if dry_run else ''}",
          file=out)
    try:
        snap.load(*STATUS_APPS)
    except ClappiaError as ex:
        print(f"{cmd}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    rb = ReadBack({app: (lambda app=app: snap.reload(app)) for app in STATUS_APPS}, changed, sleep, out)
    result, reports = {}, {}
    for pc in codes:
        print(f"\n--- {pc}", file=out)
        reports[pc] = {}
        result[pc] = status_project(snap, client, pc, None, dry_run, now, sleep, out, rb=rb, report=reports[pc])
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


def _not_written(st: State, rows) -> None:
    """V4.1: status still READS Lab Scale (ownership, the G1 hand-over) and Project Query, but writes neither:
    their edit workflows run on every save (profiles.WORKFLOW_GUARDED). One info row each, with what was found."""
    for target, records, key in (("Lab Scale", st.lab, LS_KEY), ("Project Query", st.query, PQ_KEY)):
        found = ", ".join(r.get("submissionId", "") for r in records) or "none"
        rows.append(("info", target, f"{WORKFLOW_GUARD}; record(s) with {key} {st.pc}: {found}"))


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
    """Open G2: create the G2 core items from the live Project Tracker record and the carry-forward items from
    G1 conditions, then sg_current_gate."""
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
    core = assign_signers(build_core_items(st.pm, lib, gate), st.pm, lib)
    carried, notes = carry_forward_items(st.records, pc, gate)
    items = core + carried
    problems = unsigned(items)
    if problems:
        refuse_unsigned(cmd, problems, out)
        return EXIT_REFUSED

    print(f"{cmd} {pc} {gate} (crams): {len(core)} core items, {len(carried)} carry-forward item(s); {prev} "
          + ("passed" if passed else "precondition SKIPPED (--skip-precondition)"), file=out)
    for n in notes:
        print(f"  note: {n}", file=out)
    rows = []
    writer, rb = GuardedWriter(client, "engine"), read_back(client, pc, sleep, out)
    existing = {r.get("idempotency_key") for r in st.records}
    target = f"Project Tracker {st.pt.get('submissionId', '')}"
    wanted = to_payload({PT_GATE: GATE_LABELS[gate]}, SELECT_FIELDS[PROJECT_TRACKER])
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
        detail = f"{PT_GATE} {st.pm.get(PT_GATE, '')!r} -> {GATE_LABELS[gate]!r}"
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
