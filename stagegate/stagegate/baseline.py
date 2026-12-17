"""crams `baseline` (V4): put projects that are already running at the gate their status category implies.

For each project code (data/sg_allowlist.txt, or a --codes subset of it) the Project Tracker category
current_st_2 gives the start point (profiles.START_POINTS): current gate, stage cleared, and which earlier gates
are "baselined" (no checklist items; named in sg_blockers, kept there by `status`; ready = Yes, so Clappia never
blocks their hand-off toggle). Only the current gate's
checklist is created, with the same items as inject (G1) and open-gate (G2). G3 has no template before V5.

Dry run unless live=True. The allow-list is the only project guard: sg_enabled is shown, not required, because a
project must be baselined BEFORE it is switched on (the Clappia stage check would otherwise block its saves).

Held items: an item is created once and never edited, so a project with an item whose owner or approver has no
email (after the settings.yaml fallbacks), or with an email outside pilot_allowlist, gets its gate fields only.
A later run creates the items once that is fixed.

Re-runs: existing items are skipped by idempotency_key; a project that has moved on is reported, never moved back.
Write order: items, read back, then the gate fields in one edit, read back.
"""
from __future__ import annotations

import dataclasses
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

from stagegate.clappia import DEFAULT_DOTENV, ClappiaClient, ClappiaError, Config
from stagegate.crams import (_confirm, _create_items, _library, _out, carry_forward_items, engine_project, gate_of,
                             inject_items, item_entries, read_back, role_entries, signed_records)
from stagegate.engine import RECEIVING_POC, build_core_items
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, guard_enabled, load_config, to_payload
from stagegate.pilot import entry_violations
from stagegate.profiles import (BASELINED, CHECKLIST, GATE_LABELS, PROJECT_TRACKER, PT_BLOCKERS, PT_CATEGORY,
                                PT_CLEARED, PT_GATE, PT_KEY, PT_SWITCH, READY_FIELD, SELECT_FIELDS, START_POINTS,
                                GuardedWriter, StartPoint, WriteRefused, changed, load_allowlist, read_codes, rfv, split_baselined)
from stagegate.risks import RiskShapeError, copies


def start_point(category: str) -> Optional[StartPoint]:
    """Start point of a current_st_2 value (trimmed, any case); None: skip the project."""
    return START_POINTS.get((category or "").strip().casefold())


def baselined_text(start: StartPoint) -> str:
    return " | ".join(f"{g}: {BASELINED}" for g in start.baselined)


# ---------------------------------------------------------------- missing roles
def role_sources(role: str, settings: dict) -> list:
    """Project Tracker fields that can supply `role`, in the order the engine tries them."""
    if role == RECEIVING_POC:
        return ["rd_lead_email"]
    r = (settings.get("role_routing") or {}).get(role)
    if r:
        return [r["field"], r["fallback"]]
    own = (settings.get("role_fields") or {}).get(role)
    fallback = (settings.get("role_fallbacks") or {}).get(role) or "founder_approver_email"
    return list(dict.fromkeys(f for f in (own, fallback) if f))


def missing_roles(items, lib) -> list:
    """["Sponsor (sponsor_email or founder_approver_email)", ...]: roles `items` need that have no email.
    Every item needs an owner; Critical items and Notes also need an approver."""
    owners = {(c["gate"], c["id"]): c["owner_role"] for core in lib.cores.values() for c in core}
    roles = []
    for it in items:
        if not it.owner_email:
            roles.append(owners.get((it.gate, it.item_id), "BD POC"))
        if it.item_class != "Standard" and not it.approver_email:
            roles.append(it.approver_role.split(" + ")[0])
    return [f"{r} ({' or '.join(role_sources(r, lib.settings))})" for r in dict.fromkeys(roles)]


# ---------------------------------------------------------------- plan
@dataclasses.dataclass
class Plan:
    pc: str
    sid: str = ""
    category: str = ""
    enabled: str = ""
    start: Optional[StartPoint] = None                       # None: skipped, see `skip`
    skip: str = ""                                           # why nothing is written
    error: bool = False                                      # skip is a problem, not a rule
    items: list = dataclasses.field(default_factory=list)    # missing checklist items
    existing: set = dataclasses.field(default_factory=set)   # idempotency keys already there
    held: list = dataclasses.field(default_factory=list)     # why `items` are not created now
    notes: list = dataclasses.field(default_factory=list)
    fields: dict = dataclasses.field(default_factory=dict)   # Project Tracker edit (only what differs)
    ready: dict = dataclasses.field(default_factory=dict)    # gate -> its ready flag after this run


def moved_on(pm: dict, start: StartPoint, has_items: bool) -> str:
    """Empty if the project can be baselined at `start` (never started, or already baselined there), else why not."""
    label, cleared = pm.get(PT_GATE, ""), pm.get(PT_CLEARED, "")
    if label == GATE_LABELS[start.gate] and cleared == start.cleared:
        return ""
    # Clappia's defaults for an untouched record: "G1 Proposal" / "Proposal"
    if gate_of(label) == "G1" and cleared in ("", "Proposal") and not has_items:
        return ""
    return (f"already in stage-gate at {label or '(no gate)'}, cleared {cleared or '(none)'}"
            f"{', with checklist items' if has_items else ''}; not moved")


def plan_project(client, pc: str, lib) -> Plan:
    """Reads Project Tracker (by code_proj) and the Checklist app. Writes nothing."""
    p = Plan(pc)
    found = client.get_submissions(PROJECT_TRACKER, {PT_KEY: pc})
    if len(found) != 1:
        p.skip, p.error = f"{len(found)} Project Tracker records with {PT_KEY} {pc}; expected exactly 1", True
        return p
    rec = found[0]
    stored, pm = rec.get("submissionFieldValues") or {}, engine_project(rec, pc)
    p.sid, p.category, p.enabled = rec.get("submissionId", ""), pm.get(PT_CATEGORY, ""), pm.get(PT_SWITCH, "")
    start = start_point(p.category)
    if start is None:
        p.skip = f"no start point for category {p.category!r}"
        return p
    records = signed_records([rfv(s) for s in client.get_submissions(CHECKLIST, {"project_code": pc})])
    p.existing = {r.get("idempotency_key") for r in records}
    p.skip = moved_on(pm, start, bool(records))
    if p.skip:
        return p

    if start.checklist:
        try:
            if start.gate == "G1":
                items, _, p.notes = inject_items(rec, pm, pc, lib)
            else:
                items = build_core_items(pm, lib, start.gate) + carry_forward_items(records, pc, start.gate)[0]
                if copies(stored):
                    p.notes = ["kickoff risks are not turned into items at this gate"]
        except RiskShapeError as ex:
            p.skip, p.error = str(ex), True
            return p
        p.items = [it for it in items if it.idempotency_key not in p.existing]
        p.held = hold_reasons(pc, pm, p.items, lib)

    p.start = start
    wanted = {PT_GATE: GATE_LABELS[start.gate], PT_CLEARED: start.cleared}
    if start.baselined and not split_baselined(pm.get(PT_BLOCKERS, ""))[0]:
        wanted[PT_BLOCKERS] = baselined_text(start)
    p.ready = {g: pm.get(f, "") for g, f in READY_FIELD.items()}
    p.ready.update({g: "Yes" for g in start.baselined})
    # Current gate: No while items are missing or nothing is recorded yet; otherwise what `status` last wrote.
    if start.gate in READY_FIELD and (p.items or not p.ready[start.gate]):
        p.ready[start.gate] = "No"
    wanted.update({READY_FIELD[g]: v for g, v in p.ready.items()})   # to_payload drops a blank
    p.fields = changed(stored, to_payload(wanted, SELECT_FIELDS[PROJECT_TRACKER]))
    return p


def hold_reasons(pc: str, pm: dict, items: list, lib) -> list:
    """Why the missing items must not be created yet; empty: create them."""
    if not items:
        return []
    roles = missing_roles(items, lib)
    out = ["no email for " + "; ".join(roles)] if roles else []
    bad = entry_violations(role_entries(pc, pm) + item_entries(items), lib.settings)
    if bad:
        out.append("not on settings.yaml pilot_allowlist: " + ", ".join(sorted({v.rsplit(": ", 1)[1] for v in bad})))
    return out


# ---------------------------------------------------------------- write
def apply_project(client, p: Plan, sleep, out) -> list:
    """Live writes of one plan. Returns (status, target, detail) rows."""
    rows, writer, rb = [], GuardedWriter(client, "baseline"), read_back(client, p.pc, sleep, out)
    target = f"Project Tracker {p.sid}"
    if p.fields:
        writer.check("edit", PROJECT_TRACKER, p.fields)   # refused before the first write
    if not p.held:
        _create_items(writer, p.items, set(p.existing), False, rows, rb)   # adds an error row if any is not visible
    if not p.fields:
        rows.append(("skipped", target, "no change"))
    elif any(s == "error" for s, _, _ in rows):
        rows.append(("skipped", target, "gate fields not set: the checklist is not complete; fix the errors above, "
                                        "then re-run"))
    else:
        try:
            writer.edit(PROJECT_TRACKER, p.sid, p.fields)
            rows.append(("updated", target, _shown(p.fields)))
            rb.wrote(PROJECT_TRACKER, "Project Tracker", p.sid, p.fields)
        except ClappiaError as ex:
            rows.append(("error", target, str(ex)))
        _confirm(rb, rows)
    return rows


# ---------------------------------------------------------------- report
def _shown(fields: dict) -> str:
    return ", ".join(f"{k}={v[0] if isinstance(v, list) else v}" for k, v in fields.items())


def _ids(items) -> str:
    return f"{len(items)}" + (f" ({', '.join(it.item_id for it in items)})" if items else "")


def report_plan(p: Plan, out) -> None:
    print(f"\n{p.pc}  {PT_CATEGORY}={p.category or '(blank)'}  {PT_SWITCH}={p.enabled or '(blank)'}", file=out)
    if p.start is None:
        print(f"  {'error' if p.error else 'skip'}: {p.skip}", file=out)
        return
    s = p.start
    print(f"  start gate {s.gate} | cleared {s.cleared} | baselined: {baselined_text(s) or 'none'}", file=out)
    if not s.checklist:
        print(f"  items to create: 0 (no {s.gate} template before V5)", file=out)
    elif p.held:
        print(f"  items to create: 0; HELD: {_ids(p.items)}", file=out)
        for h in p.held:
            print(f"    held: {h}", file=out)
    else:
        print(f"  items to create: {_ids(p.items)}", file=out)
    for n in p.notes:
        print(f"  note: {n}", file=out)
    print("  " + " | ".join(f"{g.lower()}_ready={v or '(blank)'}" for g, v in p.ready.items()), file=out)
    print(f"  gate fields: {_shown(p.fields) or 'no change'}", file=out)


def report_totals(plans: list, out) -> None:
    print("\ntotals per start gate:", file=out)
    for gate in GATE_LABELS:
        at = [p for p in plans if p.start and p.start.gate == gate]
        held = [p for p in at if p.held]
        print(f"  {gate}: {len(at)} project(s), {sum(len(p.items) for p in at if not p.held)} item(s) to create, "
              f"{sum(len(p.items) for p in held)} item(s) held in {len(held)} project(s)", file=out)
    skipped = [p.pc for p in plans if p.start is None]
    print(f"  skipped: {len(skipped)}" + (f" ({', '.join(skipped)})" if skipped else ""), file=out)


# ---------------------------------------------------------------- command
def run_baseline(live: bool = False, codes_file: Optional[str] = None, env: Optional[dict] = None,
                 dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                 client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                 sleep: Callable[[float], None] = time.sleep) -> int:
    out, cmd = _out(out), "baseline"
    cfg = load_config(env, dotenv_path)
    if not guard_enabled(cfg, cmd, out):
        return EXIT_REFUSED
    allowed = load_allowlist()
    if not allowed:
        print(f"{cmd} refused: data/sg_allowlist.txt is missing or empty. Nothing done.", file=out)
        return EXIT_REFUSED
    try:
        codes = read_codes(codes_file) if codes_file else allowed
    except (OSError, UnicodeError) as ex:
        print(f"{cmd} refused: cannot read --codes {codes_file}: {ex}. Nothing done.", file=out)
        return EXIT_REFUSED
    if not codes:
        print(f"{cmd} refused: no project codes in {codes_file}. Nothing done.", file=out)
        return EXIT_REFUSED
    missing = cfg.missing_for_live()
    if missing:
        print(f"Missing config for a live run: {', '.join(missing)}. Nothing done.", file=out)
        return EXIT_REFUSED

    lib, client = _library(), client_factory(cfg)
    print(f"{cmd} (crams): {len(codes)} project(s), {'LIVE' if live else 'DRY RUN, read only'}", file=out)
    plans, rows = [], []
    for pc in codes:   # one project's failure never stops the others
        if pc not in allowed:
            p = Plan(pc, skip="not in data/sg_allowlist.txt")
        else:
            try:
                p = plan_project(client, pc, lib)
            except ClappiaError as ex:
                p = Plan(pc, skip=f"read failed, nothing written: {ex}", error=True)
        plans.append(p)
        report_plan(p, out)
        if live and p.start:
            try:
                done = apply_project(client, p, sleep, out)
            except WriteRefused as ex:
                done = [("error", pc, f"{ex}. Nothing written for this project")]
            for s, t, d in done:
                print(f"    {s:8} {t}  -- {d}", file=out)
            rows += done
    report_totals(plans, out)
    if live:
        n = Counter(s for s, _, _ in rows)
        print("\nsummary: " + ", ".join(f"{k}={n[k]}" for k in ("created", "updated", "skipped", "error")), file=out)
    else:
        print("\nDRY RUN: nothing written. Add --live to write.", file=out)
    return EXIT_ERRORS if any(p.error for p in plans) or any(s == "error" for s, _, _ in rows) else EXIT_OK
