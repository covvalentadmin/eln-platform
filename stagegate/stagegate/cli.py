"""stagegate CLI — v0.1. `preview` (offline dry run), `inject` (Clappia write), `status` (traffic light),
`open-gate` (open G2 for a project that has passed G1), `seed-fx` (crams test data only),
`carry-forward` (crams: condition items for a gate already open), `baseline` (crams: start point of
projects already running), `review-summary` (crams, V6: the ELN review-log counts; no Clappia calls).

--profile (V3): `test` (default) = the SG-TEST apps, unchanged; `crams` = the live CRAMS apps
(stagegate/profiles.py), always with --project, never with a fixture."""
import argparse
import dataclasses
import json
import sys

from stagegate.clappia import count_line, reset_call_count
from stagegate.eln import eln_count_line, reset_eln_count
from stagegate.engine import SettingsError, TemplateError, build_checklist, load_library
from stagegate.profiles import DEFAULT_PROFILE, PROFILES


def preview_core_gate(path: str, gate: str) -> int:
    """Offline: list one gate's core-template items for a fixture, routed through the normal engine
    path, whether or not that gate is active. Nothing is injected or sent anywhere."""
    lib = load_library()
    if gate not in lib.cores:
        print(f"no core template for {gate}; loaded: {', '.join(sorted(lib.cores))}", file=sys.stderr)
        return 2
    data = json.load(open(path, encoding="utf-8"))
    items, _ = build_checklist(data["project"], data["sidecar"], dataclasses.replace(lib, core=lib.cores[gate]))
    items = [i for i in items if i.source == "Core template" and i.gate == gate]
    order = {c["id"]: n for n, c in enumerate(lib.cores[gate])}
    items.sort(key=lambda i: order[i.item_id])  # template order
    rows = []
    for i in items:
        owner = i.owner_email + (" [fallback]" if i.owner_fallback else "")  # owner flag, every class
        who = "" if i.item_class == "Standard" else \
            i.approver_email + (" [fallback]" if i.role_fallback else "")    # approver flag
        rows.append((i, owner, who))
    ow = max([len("OWNER")] + [len(o) for _, o, _ in rows]) + 1  # column always wider than its longest value
    print(f"{'GATE':4} {'ITEM':7} {'CLASS':8} {'HS':2} {'CHECKPOINT':14} {'OWNER':{ow}} APPROVER/ACK")
    for i, owner, who in rows:
        print(f"{i.gate:4} {i.item_id:7} {i.item_class:8} {'Y' if i.hard_stop else '-':2} {i.checkpoint:14} "
              f"{owner:{ow}} {who}".rstrip())
    active = lib.settings.get("active_core_gates", ["G1"])
    print(f"\n{gate} core template: {len(items)} items; "
          f"{'ACTIVE' if gate in active else 'not active'} (active_core_gates: {', '.join(active)})")
    return 0


def preview(path: str) -> int:
    data = json.load(open(path, encoding="utf-8"))
    items, log = build_checklist(data["project"], data["sidecar"], load_library())
    print(f"{'GATE':4} {'ITEM':10} {'CLASS':8} {'HS':2} {'SRC':10} APPROVER/ACK")
    for i in items:
        src = {"Core template": "core", "Kickoff register": "kickoff", "Mandatory item": "mandatory",
               "Unmapped kickoff row": "UNMAPPED"}.get(i.source, i.source)
        who = i.approver_email if i.item_class != "Standard" else ""
        print(f"{i.gate:4} {i.item_id:10} {i.item_class:8} {'Y' if i.hard_stop else '-':2} {src:10} {who}"
              + ("  [fallback]" if i.role_fallback and who else ""))
    print("\nimport log:", json.dumps(log))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="stagegate")
    sub = p.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("preview", help="Dry-run a {project, sidecar} JSON; no Clappia calls")
    pv.add_argument("fixture")
    pv.add_argument("--core-gate", metavar="GATE",
                    help="List only this gate's core-template items (e.g. G2), even if the gate is not active")
    ij = sub.add_parser("inject", help="Write a G1 checklist to Clappia (idempotent): test profile from a fixture, "
                        "crams profile from the live Project Tracker record (--project)")
    ij.add_argument("fixture", nargs="?", help="Fixture JSON (test profile only)")
    ij.add_argument("--project", help="Project code (crams profile only), e.g. O459E6")
    ij.add_argument("--dry-run", action="store_true", help="Show the plan; make no API calls at all")
    ij.add_argument("--allow-live", action="store_true", help="Allow project codes that don't start with FX- "
                    "(test profile only; crams: data/sg_allowlist.txt always applies)")
    st = sub.add_parser("status", help="Compute a gate's traffic light from Clappia and write it back")
    st.add_argument("fixture", nargs="?", help="Fixture JSON (project_code is read from it)")
    st.add_argument("--project", help="Project code, e.g. FX-1 (instead of a fixture)")
    st.add_argument("--dry-run", action="store_true", help="Simulate from the fixture; make no API calls at all")
    st.add_argument("--allow-live", action="store_true", help="Allow project codes that don't start with FX-")
    st.add_argument("--gate", help="With --project: evaluate G1 or G2 (crams: also G3) (default: the project's "
                    "current gate; empty means G1). A fixture is always G1")
    st.add_argument("--all", action="store_true", help="crams: every project on data/sg_allowlist.txt, each app "
                    "read once for all of them (instead of --project)")
    og = sub.add_parser("open-gate", help="Open G2 for a project that has passed G1: create the G2 core items "
                        "and Gate Decision from the live Projects record (idempotent)")
    og.add_argument("--project", required=True, help="Project code, e.g. FX-1")
    og.add_argument("--gate", required=True, help="Gate to open: G2 (crams: also G3)")
    og.add_argument("--dry-run", action="store_true",
                    help="READS Clappia (needs the live Projects record) but writes nothing; prints the plan")
    og.add_argument("--allow-live", action="store_true", help="Allow project codes that don't start with FX-")
    og.add_argument("--skip-precondition", action="store_true",
                    help="Open even if G1 is not Pass + Accepted (FX- test projects only)")
    sf = sub.add_parser("seed-fx", help="TEST ONLY (crams): fill a SG_TEST_CODES project's Project Tracker roles, "
                        "charter and kickoff risks, and create its Lab Scale record")
    sf.add_argument("fixture")
    sf.add_argument("--dry-run", action="store_true", help="READS Clappia but writes nothing; prints the plan")
    cf = sub.add_parser("carry-forward", help="crams: create the carry-forward items (conditions of the previous "
                        "gate's signed Critical approvals) for a gate that is already open (idempotent)")
    cf.add_argument("--project", required=True, help="Project code, e.g. O459E6")
    cf.add_argument("--gate", required=True, help="Gate the items go to; only G2 is supported")
    cf.add_argument("--dry-run", action="store_true", help="READS Clappia but writes nothing; prints the plan")
    cf.add_argument("--allow-live", action="store_true", help="No effect: data/sg_allowlist.txt always applies")
    bl = sub.add_parser("baseline", help="crams: put running projects at the gate their status category implies "
                        "(dry run unless --live)")
    mode = bl.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="READS Clappia but writes nothing (the default)")
    mode.add_argument("--live", action="store_true", help="Write to Clappia")
    bl.add_argument("--codes", metavar="FILE", help="Only these project codes, one per line (default: all of "
                    "data/sg_allowlist.txt; codes not in it are skipped)")
    bf = sub.add_parser("backfill-flags", help="crams (V5 go-live): write the fire-once flags of existing records "
                        "(dry run unless --live)")
    bf.add_argument("--app", required=True, choices=("rd", "labscale", "pq", "pilot"),
                    help="rd = 2. R&D Update, labscale = 3. Lab Scale, pq = 1. Project Query, pilot = 4. Pilot")
    bf.add_argument("--max-calls", type=int, default=300, metavar="N",
                    help="--live is refused when the estimated API calls exceed N (default 300)")
    bf.add_argument("--live", action="store_true", help="Write to Clappia (only after the app's v2 is live)")
    scope = bf.add_mutually_exclusive_group()
    scope.add_argument("--all-records", action="store_true",
                       help="--live writes every record (default: allow-listed projects only)")
    scope.add_argument("--record", metavar="SUBMISSION_ID", help="back-fill only this record")
    bf.add_argument("--branches-off", action="store_true",
                    help="confirm the side-effect edit branches are switched off in the Clappia designer (needed for "
                         "--live when a record in scope would run one); changes nothing else")
    rv = sub.add_parser("review-summary", help="crams (V6): the ELN review-log counts per project (PDR and demo "
                        "batch, open / closed, R&D change open); ELN API only, no Clappia calls")
    which = rv.add_mutually_exclusive_group(required=True)
    which.add_argument("--project", help="Project code, e.g. O459E7")
    which.add_argument("--codes", metavar="FILE", help="Project codes, one per line")
    for sp in (ij, st, og, sf, cf, bl, bf, rv):
        sp.add_argument("--profile", choices=PROFILES, default=DEFAULT_PROFILE,
                        help="App set: test = SG-TEST apps (default), crams = live CRAMS apps")
    a = p.parse_args(argv)
    crams = getattr(a, "profile", DEFAULT_PROFILE) == "crams"
    if a.cmd == "seed-fx" and not crams:
        sf.error("seed-fx is for the crams profile only: pass --profile crams")
    if a.cmd == "carry-forward" and not crams:
        cf.error("carry-forward is for the crams profile only: pass --profile crams")
    if a.cmd == "baseline" and not crams:
        bl.error("baseline is for the crams profile only: pass --profile crams")
    if a.cmd == "review-summary" and not crams:
        rv.error("review-summary is for the crams profile only: pass --profile crams")
    if a.cmd == "backfill-flags" and not crams:
        bf.error("backfill-flags is for the crams profile only: pass --profile crams")
    if a.cmd == "status" and a.all and (not crams or a.fixture or a.project or a.gate):
        st.error("--all is for the crams profile only, without a fixture, --project or --gate")
    if a.cmd in ("inject", "status") and crams and not getattr(a, "all", False) and (a.fixture or not a.project):
        (ij if a.cmd == "inject" else st).error("the crams profile takes --project, never a fixture")
    if a.cmd == "inject" and not crams and (a.project or not a.fixture):
        ij.error("the test profile takes a fixture path, not --project")
    if a.cmd == "status" and not crams and bool(a.fixture) == bool(a.project):
        st.error("give exactly one of: a fixture path, or --project")
    if a.cmd == "preview":  # offline: never calls Clappia, output unchanged (FX snapshots)
        return dispatch(a, crams)
    reset_call_count()
    reset_eln_count()
    try:
        return dispatch(a, crams)
    finally:  # every Clappia command, dry runs and failed runs included; the Clappia line stays last
        print(eln_count_line(), flush=True)   # V6: ELN API calls, counted apart
        print(count_line(), flush=True)


def dispatch(a, crams: bool) -> int:
    try:
        if crams:
            from stagegate import crams as cr
            if a.cmd == "review-summary":
                from stagegate.review_log import run_review_summary
                return run_review_summary(project=a.project, codes_file=a.codes)
            if a.cmd == "baseline":
                from stagegate.baseline import run_baseline
                return run_baseline(live=a.live, codes_file=a.codes)
            if a.cmd == "backfill-flags":
                from stagegate.backfill import run_backfill
                return run_backfill(a.app, live=a.live, max_calls=a.max_calls, all_records=a.all_records,
                                    record=a.record, branches_off=a.branches_off)
            if a.cmd == "inject":
                return cr.run_inject(a.project, dry_run=a.dry_run, allow_live=a.allow_live)
            if a.cmd == "status" and a.all:
                return cr.run_status_all(dry_run=a.dry_run)
            if a.cmd == "status":
                return cr.run_status(a.project, gate=a.gate, dry_run=a.dry_run, allow_live=a.allow_live)
            if a.cmd == "open-gate":
                return cr.run_open_gate(a.project, a.gate, dry_run=a.dry_run, allow_live=a.allow_live,
                                        skip_precondition=a.skip_precondition)
            if a.cmd == "carry-forward":
                return cr.run_carry_forward(a.project, a.gate, dry_run=a.dry_run, allow_live=a.allow_live)
            return cr.run_seed_fx(a.fixture, dry_run=a.dry_run)
        if a.cmd == "status":
            from stagegate.status import run_status
            return run_status(a.fixture, a.project, dry_run=a.dry_run, allow_live=a.allow_live, gate=a.gate)
        if a.cmd == "open-gate":
            from stagegate.opengate import run_open_gate
            return run_open_gate(a.project, a.gate, dry_run=a.dry_run, allow_live=a.allow_live,
                                 skip_precondition=a.skip_precondition)
        if a.cmd == "inject":
            from stagegate.inject import run_inject
            return run_inject(a.fixture, dry_run=a.dry_run, allow_live=a.allow_live)
        if a.core_gate:
            return preview_core_gate(a.fixture, a.core_gate)
        return preview(a.fixture)
    except SettingsError as ex:
        print(f"settings error: {one_line(ex)}", file=sys.stderr)
        return 2
    except TemplateError as ex:
        print(f"template error: {one_line(ex)}", file=sys.stderr)
        return 2


def one_line(ex: Exception) -> str:
    """A multi-line error message as one line (every message kept, joined with '; ')."""
    lines = [s.strip() for s in str(ex).splitlines() if s.strip()]
    if len(lines) > 1 and lines[0].endswith(":"):
        return lines[0] + " " + "; ".join(lines[1:])
    return "; ".join(lines)


if __name__ == "__main__":
    sys.exit(main())
