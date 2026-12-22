"""crams `baseline` (V4, V4.1): put projects that are already running at the gate their status category implies.

For each project code (data/sg_allowlist.txt, or a --codes subset of it) the Project Tracker category
current_st_2 gives the start point (profiles.START_POINTS): current gate, stage cleared, and which earlier gates
are "baselined" (no checklist items; named in sg_blockers, kept there by `status`; ready = Yes, so Clappia never
blocks their hand-off toggle). Only the current gate's
checklist is created, with the same items as inject (G1) and open-gate (G2). G3 has no template before V5.

Dry run unless live=True. The allow-list is the only project guard: sg_enabled is shown, not required, because a
project must be baselined BEFORE it is switched on (the Clappia stage check would otherwise block its saves).

Roles (V4.1, signoff.py): empty Project Tracker role fields are filled from data/crams_roles.yaml, create-only (a
field that holds a value is never overwritten). An empty chemist_email gets the top ELN author (eln.py); when the
script fills it, a C0-0 "Confirm chemist" Note asks the R&D lead to confirm or change it. G3 projects have no
checklist to carry that Note, so their ELN suggestion is shown, not written.
Items get owner_email / approver_email = the role's Clappia signer and done_by = the person who does the work.

Held items: an item is created once and never edited, so a project with an item that nobody on
data/clappia_signers.txt can sign gets its gate fields and role fields only (and no ELN chemist: its C0-0 prompt
could not follow). A later run creates the items once that is fixed.

Re-runs: existing items are skipped by idempotency_key; a project that has moved on is reported, never moved back.
One exception, "resume: half-finished baseline": items created but the Project Tracker edit failed. Resumed only if
the gate fields are still G1 Proposal / Proposal, sg_blockers is empty, every existing item is in this run's plan and
none has been acted on (resume_problem); otherwise the project is skipped as moved on.
Write order: items, read back, then the gate fields and role fields in one edit (the role fields re-checked empty
just before it), read back.
"""
from __future__ import annotations

import dataclasses
import time
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Callable, Optional

from stagegate.clappia import DEFAULT_DOTENV, ClappiaClient, ClappiaError, Config
from stagegate.crams import (_confirm, _create_items, _library, _out, carry_forward_items, engine_project, gate_of,
                             inject_items, read_back, signed_records)
from stagegate.eln import ElnClient, ElnError, base_url, load_authors, pick_chemist
from stagegate.engine import build_core_items
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, guard_enabled, load_config, to_payload
from stagegate.profiles import (BASELINE_ROLE_FILLS, BASELINED, CHECKLIST, GATE_LABELS, PROJECT_TRACKER, PT_BLOCKERS,
                                PT_CATEGORY, PT_CLEARED, PT_GATE, PT_KEY, PT_SWITCH, READY_FIELD, SELECT_FIELDS,
                                START_POINTS, GuardedWriter, StartPoint, WriteRefused, changed, fill_problems,
                                load_allowlist, read_codes, rfv, split_baselined)
from stagegate.risks import RiskShapeError, copies
from stagegate.signoff import (CONFIRM_CHEMIST, REPORT_ROLES, assign_signers, confirm_chemist_item, display_name,
                               first_address, item_problems, load_roles, load_signers, resolve)

CHEMIST_FIELD = "chemist_email"


def start_point(category: str) -> Optional[StartPoint]:
    """Start point of a current_st_2 value (trimmed, any case); None: skip the project."""
    return START_POINTS.get((category or "").strip().casefold())


def baselined_text(start: StartPoint) -> str:
    return " | ".join(f"{g}: {BASELINED}" for g in start.baselined)


# ---------------------------------------------------------------- roles (V4.1)
@dataclasses.dataclass
class Context:
    """What every project of one run shares."""
    lib: object
    roles: dict
    signers: frozenset
    eln: Optional[ElnClient]
    authors: dict
    today: date


def role_fills(pc: str, pm: dict, roles: dict) -> dict:
    """crams_roles.yaml values for the role fields that are EMPTY on the record (create-only)."""
    want = {**(roles.get("defaults") or {}), "project_lead_email": (roles.get("project_lead") or {}).get(pc, "")}
    return {f: v for f, v in want.items()
            if f in BASELINE_ROLE_FILLS and f != CHEMIST_FIELD and v and not (pm.get(f) or "").strip()}


def chemist_for(pc: str, pm: dict, start: StartPoint, ctx: Context) -> tuple:
    """(Suggestion to write, or None; what the report says about the chemist)."""
    cur = first_address(pm.get(CHEMIST_FIELD, ""))
    if cur:
        return None, f"existing ({cur})"
    if ctx.eln is None:
        return None, "none (ELN not queried)"
    try:
        rows = ctx.eln.experiments(pc)
    except ElnError as ex:
        return None, f"none (WARNING {ex}; tried again next run)"
    s, why = pick_chemist(rows, ctx.today, ctx.authors)
    if s is None:
        return None, f"none ({why}; tried again next run)"
    desc = (f"ELN: {display_name(s.email, ctx.roles)} {s.email} = {s.username}, {s.n} experiment(s), "
            f"{s.recent} in the last 60 days, last {s.last}")
    if not start.checklist:
        return None, f"{desc}; not written ({start.gate}: no checklist to confirm it)"
    return s, desc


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
    fills: dict = dataclasses.field(default_factory=dict)    # role fields filled (create-only), chemist included
    roles: list = dataclasses.field(default_factory=list)    # signoff.Signoff per REPORT_ROLES
    chemist: str = ""                                        # chemist source, as reported
    resume: bool = False                                     # finishing a half-finished baseline (V4.1)

    @property
    def confirm_chemist(self) -> bool:
        return any(it.item_id == CONFIRM_CHEMIST for it in self.items)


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


# ---------------------------------------------------------------- resume (V4.1)
# A baseline that created its items but whose Project Tracker edit then failed (e.g. Clappia rejecting an old,
# unrelated dropdown value on the record) leaves items on a project still at Clappia's defaults. moved_on() calls
# that "moved on"; it is resumed only if nothing can have happened since: see resume_problem().
RESUME = "resume: half-finished baseline"
DEFAULT_GATE, DEFAULT_CLEARED = GATE_LABELS["G1"], "Proposal"     # Clappia's defaults for an untouched record
UNTOUCHED_STATUSES = frozenset({"", "Open", "Awaiting decision", "Awaiting acknowledgement"})   # item_status formula
ACTION_FIELDS = ("decision", "ack_decision", "evidence_url", "approver_signature", "na_reason", "conditions")


def gate_fields_default(pm: dict) -> bool:
    """sg_current_gate / sg_cleared_stage still G1 Proposal / Proposal and sg_blockers empty."""
    return (pm.get(PT_GATE, "") == DEFAULT_GATE and pm.get(PT_CLEARED, "") == DEFAULT_CLEARED
            and not pm.get(PT_BLOCKERS, "").strip())


def touched(r: dict) -> str:
    """Why a Checklist record (rfv) shows someone has acted on it; "" if untouched."""
    if r.get("ticked", "") not in ("", "No"):
        return f"ticked {r['ticked']!r}"
    for f in ACTION_FIELDS:
        if r.get(f, "").strip():
            return f"{f} set"
    if r.get("item_status", "") not in UNTOUCHED_STATUSES:
        return f"item_status {r['item_status']!r}"
    return ""


def resume_problem(pm: dict, raw: list, plan_keys: set) -> str:
    """"" if a project with checklist items is a half-finished baseline to resume, else why not. ALL must hold:
    gate fields still Clappia's defaults, sg_blockers empty; every existing item is in this run's plan; none touched."""
    if not gate_fields_default(pm):
        return "gate fields are not Clappia's defaults"
    for r in raw:
        key = r.get("idempotency_key", "")
        if key not in plan_keys:
            return f"item {key or r.get('item_id', '?')} is not in this run's plan"
        why = touched(r)
        if why:
            return f"item {key} has been acted on ({why})"
    return ""


def plan_project(client, pc: str, ctx: Context) -> Plan:
    """Reads Project Tracker (by code_proj), the Checklist app and the ELN. Writes nothing."""
    lib, p = ctx.lib, Plan(pc)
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
    raw = [rfv(s) for s in client.get_submissions(CHECKLIST, {"project_code": pc})]
    records = signed_records(raw)
    p.existing = {r.get("idempotency_key") for r in records}
    p.skip = moved_on(pm, start, bool(records))
    resuming = bool(p.skip) and bool(records) and gate_fields_default(pm)   # decided once the plan is known
    if p.skip and not resuming:
        return p

    fills = role_fills(pc, pm, ctx.roles)
    suggestion, p.chemist = chemist_for(pc, pm, start, ctx)

    def build(chemist) -> tuple:
        """(project as filled, every checklist item of the start gate, notes)."""
        pm2 = {**pm, **fills, **({CHEMIST_FIELD: chemist.email} if chemist else {})}
        items, notes = [], []
        if start.checklist:
            if start.gate == "G1":
                items, _, notes = inject_items(rec, pm2, pc, lib)
            else:
                items = build_core_items(pm2, lib, start.gate) + carry_forward_items(records, pc, start.gate)[0]
                if copies(stored):
                    notes = ["kickoff risks are not turned into items at this gate"]
            if chemist:
                items.append(confirm_chemist_item(pc, start.gate, display_name(chemist.email, ctx.roles),
                                                  chemist.n, chemist.last))
            items = assign_signers(items, pm2, lib, ctx.roles, ctx.signers)
        return pm2, items, notes

    try:
        pm2, items, p.notes = build(suggestion)
        missing = [it for it in items if it.idempotency_key not in p.existing]
        if suggestion and item_problems(missing):       # held: no chemist, or its C0-0 prompt could never follow
            suggestion, p.chemist = None, p.chemist + "; not written while items are held"
            pm2, items, p.notes = build(None)
            missing = [it for it in items if it.idempotency_key not in p.existing]
    except RiskShapeError as ex:
        p.skip, p.error = str(ex), True
        return p
    if resuming:
        why = resume_problem(pm, raw, {it.idempotency_key for it in items})
        if why:
            p.skip = f"{p.skip} ({why})"
            return p
        p.skip, p.resume = "", True
    p.items = missing
    problems = item_problems(missing)
    p.held = ["no Clappia signer for " + "; ".join(problems)] if problems else []
    p.roles = [resolve(r, pm2, lib.settings, ctx.roles, ctx.signers) for r in REPORT_ROLES]
    p.fills = {**fills, **({CHEMIST_FIELD: suggestion.email} if suggestion else {})}

    p.start = start
    wanted = {PT_GATE: GATE_LABELS[start.gate], PT_CLEARED: start.cleared, **p.fills}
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
            if set(p.fields) & BASELINE_ROLE_FILLS:      # create-only: re-read, never overwrite a value set since
                now = client.get_submissions(PROJECT_TRACKER, {PT_KEY: p.pc})
                probs = (fill_problems(now[0].get("submissionFieldValues") or {}, p.fields) if len(now) == 1
                         else [f"{len(now)} Project Tracker records with {PT_KEY} {p.pc}"])
                if probs:
                    rows.append(("error", target, "not written: " + "; ".join(probs) + "; re-run"))
                    return rows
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
    if p.resume:
        print(f"  {RESUME}: {len(p.existing)} item(s) already there, none acted on; gate fields still "
              "Clappia's defaults", file=out)
    print("  roles (done by -> signer):", file=out)
    for r in p.roles:
        print(f"    {r.role:16} {r.shown()}", file=out)
    print(f"  chemist: {p.chemist}", file=out)
    print(f"  role fields to fill: {_shown(p.fills) or 'none'}", file=out)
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


def _source(p: Plan) -> str:
    c = p.chemist
    return ("existing" if c.startswith("existing") else "ELN" if c.startswith("ELN") and "not written" not in c
            else "ELN, not written" if c.startswith("ELN") else "none")


def report_table(plans: list, out) -> None:
    """One line per project: what this run does (or would do)."""
    print(f"\n{'project':9} {'start':5} {'items':>5} {'C0-0':4} {'held':>4} {'chemist':17} role fields filled",
          file=out)
    for p in plans:
        if p.start is None:
            print(f"{p.pc:9} {'-':5} {'-':>5} {'-':4} {'-':>4} {'-':17} {'error' if p.error else 'skip'}: {p.skip}",
                  file=out)
            continue
        items = 0 if p.held else len(p.items)
        held = len(p.items) if p.held else 0
        print(f"{p.pc:9} {p.start.gate:5} {items:>5} {'yes' if p.confirm_chemist and not p.held else '-':4} "
              f"{held:>4} {_source(p):17} {', '.join(sorted(p.fills)) or '-'}"
              + (f"  [{RESUME}]" if p.resume else ""), file=out)


def report_totals(plans: list, out) -> None:
    print("\ntotals per start gate:", file=out)
    for gate in GATE_LABELS:
        at = [p for p in plans if p.start and p.start.gate == gate]
        held = [p for p in at if p.held]
        print(f"  {gate}: {len(at)} project(s), {sum(len(p.items) for p in at if not p.held)} item(s) to create, "
              f"{sum(len(p.items) for p in held)} item(s) held in {len(held)} project(s)", file=out)
    started = [p for p in plans if p.start]
    print(f"  {CONFIRM_CHEMIST} confirm-chemist items: {sum(1 for p in started if p.confirm_chemist and not p.held)}"
          f"; role fields filled: {sum(len(p.fills) for p in started)} in "
          f"{sum(1 for p in started if p.fills)} project(s)", file=out)
    skipped = [p.pc for p in plans if p.start is None]
    print(f"  skipped: {len(skipped)}" + (f" ({', '.join(skipped)})" if skipped else ""), file=out)


# ---------------------------------------------------------------- command
def run_baseline(live: bool = False, codes_file: Optional[str] = None, env: Optional[dict] = None,
                 dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                 client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                 sleep: Callable[[float], None] = time.sleep, eln: Optional[ElnClient] = None,
                 today: Optional[date] = None) -> int:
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
    signers = load_signers()
    if not signers:
        print(f"{cmd} refused: data/clappia_signers.txt is missing or empty. Nothing done.", file=out)
        return EXIT_REFUSED

    eln = eln or ElnClient(base_url(env))
    ctx = Context(_library(), load_roles(), signers, eln, load_authors(), today or date.today())
    client = client_factory(cfg)
    print(f"{cmd} (crams): {len(codes)} project(s), {'LIVE' if live else 'DRY RUN, read only'}; "
          f"ELN {eln.base}", file=out)
    plans, rows = [], []
    for pc in codes:   # one project's failure never stops the others
        if pc not in allowed:
            p = Plan(pc, skip="not in data/sg_allowlist.txt")
        else:
            try:
                p = plan_project(client, pc, ctx)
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
    report_table(plans, out)
    report_totals(plans, out)
    if live:
        n = Counter(s for s, _, _ in rows)
        print("\nsummary: " + ", ".join(f"{k}={n[k]}" for k in ("created", "updated", "skipped", "error")), file=out)
    else:
        print("\nDRY RUN: nothing written. Add --live to write.", file=out)
    return EXIT_ERRORS if any(p.error for p in plans) or any(s == "error" for s, _, _ in rows) else EXIT_OK
