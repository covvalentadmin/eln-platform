"""`stagegate status`: compute a gate's traffic light from live Gate Items and write it back.

Gate (V2-12): with --project, --gate G1|G2, else the project's current gate from the Projects record's
current_stage ("G1 Proposal" -> G1, "G2 Sample" -> G2, empty -> G1). A fixture always means G1.
Reads (per project): Project Master, all Gate Items, the Gate Decisions.
Gate Items' `item_status` is the Clappia formula's output and is used as is (never re-derived).
readiness.evaluate() gives Red / Amber / Ready from THAT gate's items only; the gate's Decision then decides:
  Green  if gate_decision == "Pass" and ownership_accepted == "Accepted" (and it stays Green: a passed
         gate is frozen, whatever later items say; its Decision is not written again and its blockers
         read "None - gate passed (Pass + Accepted)")
  Amber  if Ready otherwise, blockers "Ready - awaiting Pass + ownership"
Writes that gate's Decision (gate_ready, blockers, readiness_checked_at). The Projects record (light,
counts, last_engine_run; at G2 also checkpoint_status "Experiments may start") is written only when the
evaluated gate is the project's CURRENT gate. Only fields that changed are written; the timestamp fields
are added only alongside a real change. The edits are then read back until visible (readback.py).

--dry-run makes NO network calls: it evaluates the fixture's checklist as freshly injected
(every item open, no decision yet) and shows what would be written.

Pilot guard (settings enforce_pilot_allowlist): with a fixture, the fixture's emails are checked
before any API call; with --project, the emails in the records read are checked before any write.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from stagegate.clappia import DEFAULT_DOTENV, ClappiaClient, ClappiaError, Config, fv, norm_value
from stagegate.engine import SettingsError, build_checklist, load_library
from stagegate.inject import (EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, GATE, _changed, clappia_project_fields,
                              gate_decision_record, guard_enabled, guard_project, load_config, read_back,
                              to_payload)
from stagegate.pilot import planned_violations, record_violations, refuse
from stagegate.readback import TARGET
from stagegate.readiness import evaluate, experiments_may_start

AWAITING = "Ready - awaiting Pass + ownership"
PASSED_BLOCKERS = "None - gate passed (Pass + Accepted)"
FROZEN = "frozen (Pass + Accepted), not written"
# Every field status may write to the Projects record. Must be a subset of settings system_fields.
PROJECT_FIELDS_WRITTEN = ("traffic_light", "open_critical", "open_standard", "unacked_notes", "last_engine_run",
                          "checkpoint_status")
# Projects current_stage value -> gate. Empty (never set) is G1.
STAGE_GATES = {"": "G1", "G1 Proposal": "G1", "G2 Sample": "G2"}
GATES = ("G1", "G2")
SET_UP_BY = {"G1": "inject", "G2": "open-gate"}


def check_system_fields(fields, settings: dict, cmd: str = "status") -> None:
    """Raise unless every Projects field `cmd` would write is in settings.yaml system_fields."""
    outside = sorted(set(fields) - set(settings.get("system_fields") or ()))
    if outside:
        raise SettingsError(f"{cmd} would write Projects field(s) {outside} that are not in "
                            "settings.yaml system_fields")


def final_light(ev: dict, decision: dict) -> tuple:
    """(traffic_light, blockers) from evaluate() output and the normalised Gate Decision.
    Pass + Accepted is Green and stays Green (the gate is closed, whatever its items say now)."""
    if is_passed(decision):
        return "Green", PASSED_BLOCKERS
    if ev["traffic_light"] in ("Red", "Amber"):
        return ev["traffic_light"], ev["blockers"]
    return "Amber", AWAITING


def is_passed(decision: dict) -> bool:
    """A gate whose Decision is Pass + Accepted is frozen: Green, and its Decision is never written again."""
    return decision.get("gate_decision") == "Pass" and decision.get("ownership_accepted") == "Accepted"


def utc_stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _report(out, pc, gate, light, ev, blockers, edits, errors, dry_run=False, checkpoint=None):
    print(f"status {pc} {gate}: {light}", file=out)
    print(f"  counts:   open_critical={ev['open_critical']}, open_standard={ev['open_standard']}, "
          f"unacked_notes={ev['unacked_notes']}", file=out)
    print(f"  blockers: {blockers}", file=out)
    if checkpoint is not None:
        print(f"  experiments may start: {checkpoint}", file=out)
    print(f"  {'would write' if dry_run else 'edits'}:", file=out)
    for target, diff in edits:
        if isinstance(diff, str):
            print(f"    {target}: {diff}", file=out)
        elif diff:
            shown = ", ".join(f"{k}={norm_value(v)}" for k, v in diff.items())
            print(f"    {target}: {shown}", file=out)
        else:
            print(f"    {target}: no change", file=out)
    for e in errors:
        print(f"  error: {e}", file=out)
    if dry_run:
        print("\nDRY RUN, no API calls made (simulated: all items open, no Gate Decision values)", file=out)


def run_status(fixture: Optional[str] = None, project: Optional[str] = None, dry_run: bool = False,
               allow_live: bool = False, env: Optional[dict] = None,
               dotenv_path: Optional[Path] = DEFAULT_DOTENV,
               client_factory: Callable[[Config], ClappiaClient] = ClappiaClient,
               out=sys.stdout, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
               gate: Optional[str] = None, sleep: Callable[[float], None] = time.sleep) -> int:
    cfg = load_config(env, dotenv_path)
    if not guard_enabled(cfg, "status", out):
        return EXIT_REFUSED
    if gate is not None and (gate not in GATES or fixture):
        print(f"status refused: --gate {gate!r} " + ("is only for --project (a fixture is always G1)" if fixture
              else f"is not supported (supported: {', '.join(GATES)})") + ". Nothing done.", file=out)
        return EXIT_REFUSED

    data = None
    if fixture:
        data = json.load(open(fixture, encoding="utf-8"))
        pc = data["project"].get("project_code") or data["sidecar"].get("project_code") or ""
    else:
        pc = project or ""
    if not guard_project(pc, allow_live, out):
        return EXIT_REFUSED

    lib = load_library()
    check_system_fields(PROJECT_FIELDS_WRITTEN, lib.settings)  # before any API call
    sel = lib.settings.get("select_fields") or {}
    sel_pm, sel_gd = sel.get("project_master"), sel.get("gate_decision")

    # Pilot guard, fixture mode: the same check as inject, before any API call (live or dry run).
    fixture_items = None
    if data is not None:
        fixture_items, _ = build_checklist(data["project"], data["sidecar"], lib)
        violations = planned_violations(pc, clappia_project_fields(data["project"], lib.settings), fixture_items,
                                        gate_decision_record(data["project"]), GATE, lib.settings)
        if violations:
            refuse("status", violations, out)
            return EXIT_REFUSED

    def pm_fields(light, ev, checkpoint):
        d = {"traffic_light": light, "open_critical": ev["open_critical"],
             "open_standard": ev["open_standard"], "unacked_notes": ev["unacked_notes"]}
        if checkpoint is not None:
            d["checkpoint_status"] = checkpoint
        return to_payload(d, sel_pm)

    def gd_fields(ev, blockers):
        return to_payload({"gate_ready": ev["gate_ready"], "blockers": blockers}, sel_gd)

    if dry_run:
        if data is None:
            print("--dry-run makes no API calls, so it needs a fixture to simulate; "
                  "--project needs a live read.", file=out)
            return EXIT_REFUSED
        records = [{k: norm_value(v) for k, v in it.to_clappia().items()} for it in fixture_items]
        ev = evaluate(records, GATE)
        light, blockers = final_light(ev, {})
        ts = utc_stamp(now())
        _report(out, pc, GATE, light, ev, blockers,
                [("Project Master", {**pm_fields(light, ev, None), "last_engine_run": ts}),
                 (f"Gate Decision {GATE}", {**gd_fields(ev, blockers), "readiness_checked_at": ts})],
                [], dry_run=True)
        return EXIT_OK

    missing = cfg.missing_for_live()
    if missing:
        print(f"Missing config for a live run: {', '.join(missing)}. Nothing done.", file=out)
        return EXIT_REFUSED
    client = client_factory(cfg)
    rb = read_back(client, cfg, pc, sleep, out)
    errors, edits = [], []

    # Reads. Gate Items and the Gate Decision decide the light, so failing either aborts.
    try:
        pms = client.get_submissions(cfg.app_project_master, {"project_code": pc})
        records = [fv(s) for s in client.get_submissions(cfg.app_gate_items, {"project_code": pc})]
        all_decisions = client.get_submissions(cfg.app_gate_decision, {"project_code": pc})
    except ClappiaError as ex:
        print(f"status {pc}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    if not records:
        print(f"status {pc}: no Gate Items found; run inject first. Nothing written.", file=out)
        return EXIT_ERRORS

    # Which gate is current (Projects current_stage), and which gate to evaluate.
    current = None
    if len(pms) == 1:
        stage = fv(pms[0]).get("current_stage", "")
        current = STAGE_GATES.get(stage)
        if current is None:
            print(f"status refused: Projects current_stage {stage!r} for {pc} is not one of "
                  f"{sorted(k for k in STAGE_GATES if k)} (or empty). Nothing written.", file=out)
            return EXIT_REFUSED
    gate = GATE if data is not None else (gate or current or GATE)
    decisions = [s for s in all_decisions if fv(s).get("gate", "") == gate]

    if data is None:
        # Pilot guard, --project mode: no local data, so check what was read, before any write.
        violations = record_violations(pc, [fv(s) for s in pms], records, [fv(s) for s in decisions],
                                       gate, lib.settings)
        if violations:
            refuse("status", violations, out, nothing="Nothing written")
            return EXIT_REFUSED

    decision = {}
    if len(decisions) == 1:
        decision = fv(decisions[0])
    elif not decisions:
        errors.append(f"no {gate} Gate Decision for {pc}; run {SET_UP_BY[gate]} first (light cannot be Green)")
    else:
        errors.append(f"{len(decisions)} {gate} Gate Decisions for {pc}; fix duplicates by hand "
                      "(none used, none written)")

    ev = evaluate(records, gate)
    light, blockers = final_light(ev, decision)
    checkpoint = experiments_may_start(records, gate) if gate == "G2" else None
    ts = utc_stamp(now())

    def write(app, rec, wanted, stamp_field, label):
        sid = rec.get("submissionId", "")
        diff = _changed(fv(rec), wanted)
        if diff:
            diff[stamp_field] = ts
            if app == cfg.app_project_master:
                check_system_fields(diff, lib.settings)  # never anything people typed
            try:
                client.edit_submission(app, sid, diff)
            except ClappiaError as ex:
                errors.append(f"{label} {sid}: {ex}")
                return
            rb.wrote(app, label, sid, diff)
        edits.append((f"{label} {sid}", diff))

    if len(pms) != 1:
        errors.append(f"{len(pms)} Project Master records for {pc}; expected 1 (not written)")
    elif gate != current:
        edits.append((f"Project Master {pms[0].get('submissionId', '')}",
                      f"not written (evaluated {gate}; current gate is {current})"))
    else:
        write(cfg.app_project_master, pms[0], pm_fields(light, ev, checkpoint), "last_engine_run", "Project Master")
    if len(decisions) == 1 and is_passed(decision):
        edits.append((f"Gate Decision {gate} {decisions[0].get('submissionId', '')}", FROZEN))
    elif len(decisions) == 1:
        write(cfg.app_gate_decision, decisions[0], gd_fields(ev, blockers), "readiness_checked_at",
              f"Gate Decision {gate}")

    unseen = rb.confirm()
    if unseen:
        errors.append(f"{TARGET}: {unseen}")
    _report(out, pc, gate, light, ev, blockers, edits, errors, checkpoint=checkpoint)
    return EXIT_ERRORS if errors else EXIT_OK
