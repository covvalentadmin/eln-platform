"""`stagegate open-gate --project FX-n --gate G2`: open the sample gate (G2) for a project that has passed G1.

Clappia is the source of truth: owners and approvers are resolved from the live Projects record (normalised
with fv(), as status does; rd_chemists uses its first address), never from a fixture.

Order (every read before any write; nothing is written if a read, the precondition or the pilot guard fails):
  1. read the Projects record (exactly one), the Gate Decisions and the Gate Items for the project
  2. precondition: the G1 Gate Decision has gate_decision "Pass" AND ownership_accepted "Accepted"
     (--skip-precondition skips this; FX- test projects only)
  3. build the 17 G2 core items from the Projects record (active_core_gates is NOT changed; inject is not
     affected). G2 flag-rule items that inject created at kickoff (e.g. DF-R6) are left as they are.
  4. pilot guard on every email the run would write: item owner/approver, the Decision's receiving lead
  5. writes, idempotent: missing G2 core items (by idempotency_key project|G2|item_id, payload exactly as
     inject's), the G2 Gate Decision if missing (receiving_poc_email = Pilot coordination), and the
     Projects record's current_stage ONLY (a system field), only if it differs. Each batch (items + Decision,
     then current_stage) is read back until visible (readback.py); current_stage waits for the first batch.

--dry-run READS Clappia (it needs the live record) but writes nothing.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Callable, Optional

from stagegate.clappia import DEFAULT_DOTENV, ClappiaClient, ClappiaError, Config, fv
from stagegate.engine import _Resolver, build_core_items, load_library
from stagegate.inject import (EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, TEST_PREFIX, _changed, guard_enabled,
                              guard_project, load_config, read_back, to_payload)
from stagegate.pilot import planned_violations, refuse
from stagegate.readback import TARGET
from stagegate.status import check_system_fields

SUPPORTED = {"G2": {"previous": "G1", "current_stage": "G2 Sample", "receiver_role": "Pilot coordination"}}
# Every Projects field open-gate may write. Must be a subset of settings system_fields.
PROJECT_FIELDS_WRITTEN = ("current_stage",)
CMD = "open-gate"


def _flag(email: str, fallback: bool) -> str:
    return (email or "(none)") + (" [fallback]" if fallback else "")


def precondition_problems(decisions: list, previous: str, pc: str) -> list:
    """What is missing for the previous gate to count as passed (empty list: passed)."""
    if not decisions:
        return [f"no {previous} Gate Decision for {pc}"]
    if len(decisions) > 1:
        return [f"{len(decisions)} {previous} Gate Decisions for {pc}; fix duplicates by hand"]
    d = decisions[0]
    probs = []
    if d.get("gate_decision", "") != "Pass":
        probs.append(f"{previous} gate_decision is {d.get('gate_decision', '')!r} (needs 'Pass')")
    if d.get("ownership_accepted", "") != "Accepted":
        probs.append(f"{previous} ownership_accepted is {d.get('ownership_accepted', '')!r} (needs 'Accepted')")
    return probs


def _render(rows, out, dry_run: bool):
    for s, t, d in rows:
        print(f"  {s:12} {t}" + (f"  -- {d}" if d else ""), file=out)
    keys = (["would create", "would update", "skipped", "error"] if dry_run
            else ["created", "updated", "skipped", "error"])
    totals = ", ".join(f"{k}={sum(1 for s, _, _ in rows if s == k)}" for k in keys)
    print(f"\nsummary{' (DRY RUN, read only, nothing written)' if dry_run else ''}: {totals}", file=out)


def run_open_gate(project: str, gate: str, dry_run: bool = False, allow_live: bool = False,
                  skip_precondition: bool = False, env: Optional[dict] = None,
                  dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                  client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                  sleep: Callable[[float], None] = time.sleep) -> int:
    out = sys.stdout if out is None else out
    pc = project or ""
    spec = SUPPORTED.get(gate)
    if spec is None:
        print(f"{CMD} refused: gate {gate!r} is not supported (supported: {', '.join(SUPPORTED)}). "
              "Nothing done.", file=out)
        return EXIT_REFUSED
    cfg = load_config(env, dotenv_path)
    if not guard_enabled(cfg, CMD, out):
        return EXIT_REFUSED
    if not guard_project(pc, allow_live, out):
        return EXIT_REFUSED
    if skip_precondition and not pc.startswith(TEST_PREFIX):
        print(f"{CMD} refused: --skip-precondition is only allowed for {TEST_PREFIX}* test projects "
              f"(got {pc!r}). Nothing done.", file=out)
        return EXIT_REFUSED

    lib = load_library()
    check_system_fields(PROJECT_FIELDS_WRITTEN, lib.settings, CMD)  # before any API call
    sel = lib.settings.get("select_fields") or {}
    sel_pm, sel_gi, sel_gd = (sel.get(k) for k in ("project_master", "gate_items", "gate_decision"))

    missing = cfg.missing_for_live()
    if missing:
        print(f"Missing config for a live run: {', '.join(missing)}. Nothing done.", file=out)
        return EXIT_REFUSED
    client = client_factory(cfg)
    rb = read_back(client, cfg, pc, sleep, out)

    # 1. Reads (all of them before any write).
    try:
        pms = client.get_submissions(cfg.app_project_master, {"project_code": pc})
        decisions = [fv(s) | {"submissionId": s.get("submissionId", "")}
                     for s in client.get_submissions(cfg.app_gate_decision, {"project_code": pc})]
        existing = {fv(s).get("idempotency_key") for s in client.get_submissions(cfg.app_gate_items,
                                                                                 {"project_code": pc})}
    except ClappiaError as ex:
        print(f"{CMD} {pc}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    if len(pms) != 1:
        print(f"{CMD} refused: {len(pms)} Projects records for {pc}; expected exactly 1. Nothing written.",
              file=out)
        return EXIT_REFUSED
    pm = fv(pms[0])
    pm_sid = pms[0].get("submissionId", "")

    # 2. Precondition: the previous gate passed and ownership accepted.
    prev = [d for d in decisions if d.get("gate", "") == spec["previous"]]
    probs = precondition_problems(prev, spec["previous"], pc)
    if probs and not skip_precondition:
        print(f"{CMD} refused: {spec['previous']} not passed for {pc}. Nothing written.", file=out)
        for p in probs:
            print(f"  {p}", file=out)
        return EXIT_REFUSED

    # 3. Items and Decision, resolved from the Clappia record.
    items = build_core_items(pm, lib, gate)
    receiver, receiver_fb = _Resolver(pm, lib.settings).email(spec["receiver_role"])
    decision = {"project_code": pc, "gate": gate, "receiving_poc_email": receiver}

    # 4. Pilot guard, before any write (the Projects write is current_stage only: no email).
    violations = planned_violations(pc, {}, items, decision, gate, lib.settings)
    if violations:
        refuse(CMD, violations, out, nothing="Nothing written")
        return EXIT_REFUSED

    print(f"{CMD} {pc} {gate}: {len(items)} core items; {spec['previous']} "
          + ("precondition SKIPPED (--skip-precondition)" if probs else "passed and ownership accepted"),
          file=out)
    print(f"apps: project_master={cfg.app_project_master} gate_items={cfg.app_gate_items} "
          f"gate_decision={cfg.app_gate_decision} workplace={cfg.workplace_id}\n", file=out)

    rows = []  # (status, target, detail)
    create, update = ("would create", "would update") if dry_run else ("created", "updated")

    # 5a. Gate Items: create only the missing ones.
    for it in items:
        key = it.idempotency_key
        if key in existing:
            rows.append(("skipped", f"Gate Item {key}", "already exists"))
            continue
        if dry_run:
            who = f"{it.item_class}, owner {_flag(it.owner_email, it.owner_fallback)}"
            if it.item_class != "Standard":
                who += f", approver {_flag(it.approver_email, it.role_fallback)}"
            rows.append((create, f"Gate Item {key}", who))
            continue
        try:
            payload = to_payload(it.to_clappia(), sel_gi)
            sid = client.create_submission(cfg.app_gate_items, payload)
            rows.append((create, f"Gate Item {key}", sid))
            existing.add(key)
            rb.wrote(cfg.app_gate_items, "Gate Item", sid, payload)
        except ClappiaError as ex:
            rows.append(("error", f"Gate Item {key}", str(ex)))

    # 5b. Gate Decision for this gate.
    target = f"Gate Decision {pc}|{gate}"
    found = [d for d in decisions if d.get("gate", "") == gate]
    if len(found) > 1:
        rows.append(("error", target, f"{len(found)} {gate} Gate Decisions; fix duplicates by hand"))
    elif found:
        rows.append(("skipped", target, f"{found[0]['submissionId']} already exists"))
    elif dry_run:
        rows.append((create, target, f"receiving_poc_email={_flag(receiver, receiver_fb)}"))
    else:
        try:
            payload = to_payload(decision, sel_gd)
            sid = client.create_submission(cfg.app_gate_decision, payload)
            rows.append((create, target, sid))
            rb.wrote(cfg.app_gate_decision, "Gate Decision", sid, payload)
        except ClappiaError as ex:
            rows.append(("error", target, str(ex)))

    # 5c. Projects record: current_stage only, only if it differs, and only if every earlier write succeeded
    #     (the stage must never say G2 while its items or Decision are incomplete). The dry run applies the
    #     same rule: its only possible error is a duplicate Decision found by the reads.
    target = f"Project Master {pc}"
    diff = _changed(pm, to_payload({"current_stage": spec["current_stage"]}, sel_pm))
    earlier_errors = sum(1 for s, _, _ in rows if s == "error")
    unseen = rb.confirm()
    if unseen:
        rows.append(("error", TARGET, unseen))
        rows.append(("skipped", target, "current_stage not changed: written records not visible yet; "
                                         "re-run open-gate once they are"))
    elif earlier_errors:
        rows.append(("skipped", target, f"current_stage not changed: {earlier_errors} earlier write error(s); "
                                         "re-run open-gate"))
    elif not diff:
        rows.append(("skipped", target, f"{pm_sid} current_stage already {spec['current_stage']}"))
    else:
        check_system_fields(diff, lib.settings, CMD)  # never anything people typed
        detail = f"{pm_sid} current_stage {pm.get('current_stage', '')!r} -> {spec['current_stage']!r}"
        if dry_run:
            rows.append((update, target, detail))
        else:
            try:
                client.edit_submission(cfg.app_project_master, pm_sid, diff)
                rows.append((update, target, detail))
                rb.wrote(cfg.app_project_master, "Project Master", pm_sid, diff)
            except ClappiaError as ex:
                rows.append(("error", target, str(ex)))
            unseen = rb.confirm()
            if unseen:
                rows.append(("error", TARGET, unseen))

    _render(rows, out, dry_run)
    return EXIT_ERRORS if any(s == "error" for s, _, _ in rows) else EXIT_OK
