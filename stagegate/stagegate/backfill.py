"""crams `backfill-flags` (V5, addendum D/E; V5.1): fill the fire-once-per-round flags of EXISTING records at go-live.

    python -m stagegate backfill-flags --profile crams --app rd|labscale|pq|pilot
        [--all-records | --record <submissionId>] [--max-calls 300] [--branches-off] [--live]

Each v2 workflow step fires once per "round": it writes a key into a flag field and fires again only when the key
changes. Records that went round before v2 have no key, so every step would fire once more on their next save. The
backfill writes the key the workflow would compute, so the v2 conditions stay quiet.

Keys (the workflow's CONCATENATE):
  file / signature  "v" + the file item exactly as the API returns it (a file field reads as a list inside a list:
                    the inner string), e.g. vCOV908887-PRO965413-1798015097901-464mda8dn5hi00000000/x.txt, confirmed
                    on O459E7 (23 Dec). The item must match FILE_REF: any app code, timestamp segment optional
                    ("old shape" without it: not confirmed until go-live, counted apart), any name. Two-file keys join
                    both ("v" + ref1 + ref2); an empty file adds "". A field holding several files gives its inner
                    strings joined with "," (no space), the JavaScript text of a list (V5.2: inferred, not confirmed;
                    counted as "multi-file (unconfirmed)"). A flag is skipped when any file has a name with "%"
                    (percent-encoded: the workflow sees the raw name) or does not match FILE_REF.
  date              "v" + YYYY-MM-DD (E2; read in either date format, E1)
  Project Query     "Yes"
A flag already holding its key is not written; one holding "v[object Object]" (E2, broken date keys) is overwritten;
one holding any other value is left as it is. An R&D record with give_goahe = Yes and status "RMC Rejected" is skipped
whole: by design (E3) its go-ahead fires again on ANY edit, whatever the key.

Scope: the app is always read once (all its records); the dry run shows every record and the counts for both scopes.
--live writes the allow-listed projects only (data/sg_allowlist.txt), every record with --all-records, or the one
record named by --record (allow-listed or not). Refused when the estimate for the chosen scope exceeds --max-calls.

Side effects: every edit also runs the app's existing edit branches on the record's current values (BRANCHES; shown
per record and counted). --live is refused while a record in scope would run a branch marked `interlock` (approval
requests, Supply task re-creation) unless --branches-off confirms those steps are switched off in the Clappia designer
for the go-live window; --branches-off changes nothing else.

One edit per record with all its flags (GuardedWriter mode "backfill": the flag fields of addendum D/E only, never a
trigger field), then one read-back of the app. A flag field (v2) is "not available yet" until the app is in
settings.yaml V2_LIVE_APPS or the record carries it: the dry run shows it as written after go-live, a live run skips
it. A source or trigger field missing from a record is empty (Clappia leaves out fields added after the record was
last saved).

Caution (addendum D): run --live only AFTER the app's v2 is live, in the go-live window; Project Query edits still send
"Project Update from BD" on every save (batch it last).
"""
from __future__ import annotations

import dataclasses
import math
import re
import time
from pathlib import Path
from typing import Callable, Optional

from stagegate import fields
from stagegate.clappia import DEFAULT_DOTENV, PAGE_SIZE, ClappiaClient, ClappiaError, Config, read_count
from stagegate.fields import UNKNOWN, available, iso_date, parse_date, record_status
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, guard_enabled, load_config
from stagegate.profiles import (APP_LABELS, BACKFILL_FLAGS, LAB_SCALE, LS_KEY, PILOT, PILOT_KEY, PQ_KEY,
                                PROJECT_QUERY, RD_KEY, RD_UPDATE, GuardedWriter, WriteRefused, changed,
                                load_allowlist, value)
from stagegate.readback import ReadBack

APPS = {"rd": RD_UPDATE, "labscale": LAB_SCALE, "pq": PROJECT_QUERY, "pilot": PILOT}
APP_ARG = {app: name for name, app in APPS.items()}
KEY_FIELD = {RD_UPDATE: RD_KEY, LAB_SCALE: LS_KEY, PROJECT_QUERY: PQ_KEY, PILOT: PILOT_KEY}
DEFAULT_MAX_CALLS = 300
FILE_REF = re.compile(r"COV\d+-[A-Z]{3}\d{6}-(\d+-)?[0-9a-z]+/.+")    # matched against the whole item
BROKEN_KEY = "v[object Object]"
RMC_REJECTED_SKIP = "go-ahead would re-fire (RMC Rejected)"
NEW, OLD = "new", "old"   # file-reference shapes: with / without the timestamp segment
MULTI = "multi"           # V5.2: a field with several files, inner strings joined with "," (unconfirmed)


@dataclasses.dataclass(frozen=True)
class Rule:
    """flag <- "v" + parts (or "Yes"), when `when` holds. parts: (kind, field) with kind file | date.
    when: (field, value) = that field equals value; "filled" = the first part is filled; "always"."""
    flag: str
    parts: tuple = ()
    when: object = "filled"
    yes: bool = False


RULES = {
    LAB_SCALE: (Rule("pd_docs_sent", (("file", "process_wr"), ("file", "rmc_sheet")), ("send_to_pd", "Yes")),
                Rule("rm_delivery_task", (("date", "order_plac"),)),
                Rule("rm_approval_sent", (("date", "rm_deliver"),))),
    RD_UPDATE: (Rule("sg_review_sent", (("file", "ros_internal"),), ("int_review", "Yes")),
                Rule("sg_process_sent", (("file", "process_writeup"),), ("process_send", "Yes")),
                Rule("sg_goahead_sent", (("file", "paper_cost"), ("file", "final_cost_2")), ("give_goahe", "Yes")),
                Rule("sg_norms_email_sent", (("file", "rm_norms_f"),)),
                Rule("norms_sign_ref", (("file", "norms_sign"),))),                   # E4: signature, same rule
    PROJECT_QUERY: (Rule("sg_rd_sent", (), ("send_to_rd", "Yes"), yes=True),
                    Rule("sg_process_sent", (), ("send_to_process", "Yes"), yes=True),
                    Rule("sg_supp_sent", (), ("send_to_supp", "Yes"), yes=True),
                    Rule("sg_pdb_created", (), "always", yes=True)),
    PILOT: (Rule("rm_delivery_key", (("date", "order_plac"),)),
            Rule("rm_delivery_task", (("date", "final_rm_d"),))),                      # E5
}
assert all({r.flag for r in rules} == BACKFILL_FLAGS[app] for app, rules in RULES.items())


def _v(rec: dict, f: str) -> str:
    return value((rec.get("submissionFieldValues") or {}).get(f)).strip()




@dataclasses.dataclass(frozen=True)
class Branch:
    """An existing edit branch of the app that runs on any edit of a record matching `when`."""
    name: str
    what: str
    when: Callable[[dict], bool]
    interlock: bool = True    # --live refused unless --branches-off


BRANCHES = {
    RD_UPDATE: (Branch("approval_1", 'submission status = "RMC Approved" (or not readable) -> approval request to Aqeedat',
                       lambda r: record_status(r)[0] in ("RMC Approved", UNKNOWN)),   # unknown: fail safe
                Branch("if_3/if_4", "send_to_supply = Yes and task_for_s / task_for_s_1 filled -> archives and "
                                    "recreates the Supply task, emails Aryan",
                       lambda r: _v(r, "send_to_supply") == "Yes" and bool(_v(r, "task_for_s") or _v(r, "task_for_s_1")))),
    LAB_SCALE: (Branch("if/if_6", "send_to_su = Yes -> creates, or archives and recreates, the Supply task, emails "
                                  "team.supply", lambda r: _v(r, "send_to_su") == "Yes"),
                Branch("if_5", "if_5 (same date re-written to the Task tracker; listed only)",
                       lambda r: bool(_v(r, "sample_dis_1")), interlock=False)),
}


def _file_items(rec: dict, field: str) -> list:
    """The file items of a field: the inner strings of the list-inside-a-list the API returns."""
    raw = (rec.get("submissionFieldValues") or {}).get(field)
    out = []

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
        elif x not in (None, ""):
            out.append(str(x))
    walk(raw)
    return out


def _items(rec: dict, field: str) -> list:
    return _file_items(rec, field)


def file_ref(rec: dict, field: str) -> tuple:
    """(reference or "", shape NEW / OLD / MULTI / "", problem). "" for an empty field. Several files: the inner
    strings joined with "," (V5.2, unconfirmed: MULTI). A problem if any file has a "%" in the name or does not
    match FILE_REF."""
    items = _file_items(rec, field)
    if not items:
        return "", "", ""
    shapes = set()
    for s in items:
        shown = s if len(s) <= 70 else s[:67] + "..."
        if "%" in s:
            return "", "", f"{field} has a percent-encoded name: {shown!r}"
        m = FILE_REF.fullmatch(s)
        if m is None:
            return "", "", f"{field} does not match the reference shape: {shown!r}"
        shapes.add(NEW if m.group(1) else OLD)
    if len(items) > 1:
        return ",".join(items), MULTI, ""
    return items[0], shapes.pop(), ""


def key_for(rule: Rule, rec: dict, label: str = "") -> tuple:
    """(key or None, why not, shape). None + "" = the rule does not apply to this record (nothing to write). shape:
    MULTI if a file part holds several files, else OLD if any file part has the old shape, NEW if it has file
    parts, else "". A field missing from the record is
    empty, unless it is a v2 field not available yet (fields.available)."""
    if rule.when == "always":
        pass
    elif rule.when == "filled":
        kind, f = rule.parts[0]
        if not _file_items(rec, f):
            return None, "", ""
    else:
        f, want = rule.when
        if not available(label, rec, f):
            return None, f"{f} not available yet", ""
        if _v(rec, f) != want:
            return None, "", ""
    if rule.yes:
        return "Yes", "", ""
    key, shapes = "v", set()
    for kind, f in rule.parts:
        if not available(label, rec, f):
            return None, f"{f} not available yet", ""
        if kind == "date":
            raw = _v(rec, f)
            d = parse_date(raw)
            if raw and d is None:
                return None, f"{f} {raw!r} is not a date", ""
            key += iso_date(d) if d else ""
        else:
            ref, shape, prob = file_ref(rec, f)
            if prob:
                return None, prob, ""
            key += ref
            if shape:
                shapes.add(shape)
    return key, "", (MULTI if MULTI in shapes else OLD if OLD in shapes else NEW if shapes else "")


@dataclasses.dataclass
class RecordPlan:
    pc: str
    sid: str
    write: dict = dataclasses.field(default_factory=dict)     # flag -> key (fields the live app has)
    later: dict = dataclasses.field(default_factory=dict)     # flag -> key (field not available yet: after go-live)
    shapes: dict = dataclasses.field(default_factory=dict)    # flag -> NEW / OLD / MULTI (file keys only)
    files: dict = dataclasses.field(default_factory=dict)     # flag -> files in its fullest part (MULTI keys)
    skip: list = dataclasses.field(default_factory=list)      # "flag (why)"
    same: list = dataclasses.field(default_factory=list)      # flags already holding their key
    skip_record: str = ""                                      # the whole record is left alone (why)
    branches: list = dataclasses.field(default_factory=list)  # Branch objects an edit of this record would run

    @property
    def edited(self) -> bool:
        """The record gets an edit (now or once the flag fields are live)."""
        return bool(self.write or self.later)

    @property
    def old_shape(self) -> bool:
        return OLD in self.shapes.values()

    @property
    def multi(self) -> bool:
        return MULTI in self.shapes.values()

    @property
    def interlocked(self) -> list:
        return [b for b in self.branches if b.interlock]


def plan_record(app: str, rec: dict) -> RecordPlan:
    v = rec.get("submissionFieldValues") or {}
    p = RecordPlan(value(v.get(KEY_FIELD[app])).strip(), rec.get("submissionId", ""))
    label = APP_LABELS[app]
    if app == RD_UPDATE and _v(rec, "give_goahe") == "Yes" and record_status(rec)[0] == "RMC Rejected":
        p.skip_record = RMC_REJECTED_SKIP
        return p
    for rule in RULES[app]:
        key, why, shape = key_for(rule, rec, label)
        if key is None:
            if why:
                p.skip.append(f"{rule.flag} ({why})")
            continue
        if not available(label, rec, rule.flag):
            p.later[rule.flag] = key
        else:
            cur = _v(rec, rule.flag)
            if cur == key:
                p.same.append(rule.flag)
                continue
            if cur and cur != BROKEN_KEY:
                p.skip.append(f"{rule.flag} (holds a different value {cur!r}; not overwritten)")
                continue
            p.write[rule.flag] = key
        if shape:
            p.shapes[rule.flag] = shape
        if shape == MULTI:
            p.files[rule.flag] = max(len(_file_items(rec, f)) for kind, f in rule.parts if kind == "file")
    p.branches = [b for b in BRANCHES.get(app, ()) if b.when(rec)]
    return p


def estimate(reads: int, plans: list, live_v2: bool) -> int:
    """API calls of a live run: the reads already made + one edit per record with flags + one read-back (pages)."""
    edits = sum(1 for p in plans if p.write or (live_v2 and p.later))
    pages = max(1, math.ceil(edits / PAGE_SIZE)) if edits else 0
    return reads + edits + pages


def _flags(d: dict) -> str:
    return "; ".join(f"{k}={v}" for k, v in d.items())


def interlock_problem(plans: list) -> str:
    """The interlocked branches the live edits of `plans` would run, with counts ("" = none)."""
    counts = {}
    for p in plans:
        if p.write:
            for b in p.interlocked:
                counts[b] = counts.get(b, 0) + 1
    return "; ".join(f"{b.name} ({b.what}): {n} record(s)" for b, n in counts.items())


def live_check_candidates(plans: list, n: int = 3) -> list:
    """Up to n old-shape records that run no interlocked branch and have no multi-file key: candidates for the
    one-record live check of the old shape."""
    return [p for p in plans if p.old_shape and not p.multi and not p.interlocked][:n]


def multi_file_candidate(plans: list):
    """The first record with a multi-file key that runs no interlocked branch (None: there is none)."""
    return next((p for p in plans if p.multi and not p.interlocked), None)


def _multi_keys(p: RecordPlan) -> str:
    return ", ".join(f"{f} ({p.files.get(f, 0)} files)" for f, sh in p.shapes.items() if sh == MULTI)


def run_backfill(app_name: str, live: bool = False, max_calls: int = DEFAULT_MAX_CALLS, env: Optional[dict] = None,
                 dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                 client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                 sleep: Callable[[float], None] = time.sleep, all_records: bool = False,
                 record: Optional[str] = None, branches_off: bool = False) -> int:
    import sys
    out, cmd = (sys.stdout if out is None else out), "backfill-flags"
    app = APPS.get(app_name)
    if app is None:
        print(f"{cmd} refused: --app {app_name!r} is not one of {', '.join(APPS)}. Nothing done.", file=out)
        return EXIT_REFUSED
    if all_records and record:
        print(f"{cmd} refused: give --all-records or --record, not both. Nothing done.", file=out)
        return EXIT_REFUSED
    label = APP_LABELS[app]
    cfg = load_config(env, dotenv_path)
    if not guard_enabled(cfg, cmd, out):
        return EXIT_REFUSED
    missing = cfg.missing_for_live()
    if missing:
        print(f"Missing config for a live run: {', '.join(missing)}. Nothing done.", file=out)
        return EXIT_REFUSED
    allowed = set(load_allowlist())
    from stagegate.crams import V2_SWITCH, _library
    fields.reset_not_available(_library().settings.get(V2_SWITCH))
    client = client_factory(cfg)
    scope_name = (f"record {record}" if record else "every record" if all_records else "allow-listed projects only")
    print(f"{cmd} (crams): {label} {app}, {'LIVE' if live else 'DRY RUN, read only'}; scope for --live: "
          f"{scope_name}; --max-calls {max_calls}", file=out)
    r0 = read_count()
    try:
        records = client.get_submissions(app)         # every record of the app, once
    except ClappiaError as ex:
        print(f"{cmd}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    reads = read_count() - r0
    plans = [plan_record(app, r) for r in records]
    statuses = {r.get("submissionId", ""): record_status(r) for r in records}
    if record:
        plans = [p for p in plans if p.sid == record]
        if not plans:
            print(f"{cmd} refused: record {record} not found in {label}. Nothing written.", file=out)
            return EXIT_REFUSED
    for f in sorted({f for p in plans for f in p.later}):
        fields.RUN.note(label, f, out)

    print(f"\n{'project':9} {'record':13} flags", file=out)
    for p in plans:
        parts = []
        if p.skip_record:
            parts.append("skip record: " + p.skip_record)
        if p.write:
            parts.append(("would write" if not live else "write") + ": " + _flags(p.write))
        if p.later:
            parts.append("after v2 go-live: " + _flags(p.later))
        if p.old_shape:
            parts.append("old-shape key: " + ", ".join(f for f, s in p.shapes.items() if s == OLD))
        if p.multi:
            parts.append("multi-file key (unconfirmed): " + _multi_keys(p))
        if p.same:
            parts.append("already set: " + ", ".join(p.same))
        if p.skip:
            parts.append("skip: " + "; ".join(p.skip))
        if p.edited and p.branches:
            parts.append("runs: " + ", ".join(b.name for b in p.branches))
        print(f"{p.pc or '-':9} {p.sid:13} " + (" | ".join(parts) or "nothing to write"), file=out)

    listed = [p for p in plans if p.pc in allowed]
    scopes = (("allow-listed", listed), ("all records", plans)) if not record else ((f"record {record}", plans),)
    chosen = plans if (record or all_records) else listed
    print(f"\n{label}: {len(records)} record(s) read", file=out)
    for name, ps in scopes:
        edited = [p for p in ps if p.edited]
        print(f"  {name}: {len(ps)} record(s); {len(edited)} need flags ({sum(1 for p in ps if p.write)} now, "
              f"{sum(1 for p in ps if p.later and not p.write)} only after v2 go-live); "
              f"{sum(len(p.write) + len(p.later) for p in ps)} flag(s); "
              f"{sum(len(p.skip) for p in ps)} flag(s) skipped; {sum(1 for p in ps if p.skip_record)} record(s) "
              f"skipped whole; API calls for --live: {estimate(reads, ps, False)} now, "
              f"{estimate(reads, ps, True)} once every flag field is live (v2)", file=out)
    print("  flags (all records)      new-shape  old-shape  multi-file (unconfirmed)  other", file=out)
    for rule in RULES[app]:
        ks = [p.shapes.get(rule.flag, "") for p in plans if rule.flag in p.write or rule.flag in p.later]
        print(f"    {rule.flag:22} {ks.count(NEW):9}  {ks.count(OLD):9}  {ks.count(MULTI):24}  {ks.count(''):5}",
              file=out)
    if BRANCHES.get(app):
        print("  edit branches an edit would run (records that get flags: allow-listed / all records)", file=out)
        for b in BRANCHES[app]:
            n = [sum(1 for p in ps if p.edited and b in p.branches) for ps in (listed, plans)]
            print(f"    {b.name:10} {n[0]:4} / {n[1]:<4} {b.what}", file=out)
    rmc = sum(1 for p in plans if p.skip_record)
    if rmc:
        print(f"  {RMC_REJECTED_SKIP}: {rmc} record(s) skipped whole", file=out)
    if app == RD_UPDATE:
        where = sorted({w for _, w in statuses.values() if w})
        print(f"  submission status ({{$status}}) read from: {', '.join(where) or 'NOT FOUND'}", file=out)
        if not where and records:
            print(f"  WARNING: no record carries a submission status (top-level keys of {records[0].get('submissionId')}:"
                  f" {', '.join(sorted(records[0]))}); approval_1 counts every record and --live needs --branches-off",
                  file=out)
        counts = {}
        for p in plans:
            if p.edited:
                st = statuses.get(p.sid, (UNKNOWN, ""))[0]
                counts[st or "(not readable)"] = counts.get(st or "(not readable)", 0) + 1
        print("  submission status of records that get flags (all records): "
              + (", ".join(f"{k} {n}" for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))) or "none"),
              file=out)
    multi = sorted(((f, p.pc, p.sid, p.files.get(f, 0)) for p in plans if p.edited
                    for f, sh in p.shapes.items() if sh == MULTI), key=lambda t: (t[0], t[1], t[2]))
    if multi:
        print(f"  multi-file keys (unconfirmed): {len(multi)} flag(s), inner strings joined with \",\"", file=out)
        print(f"    {'flag':22} {'project':9} {'record':13} files", file=out)
        for flag, pc, sid, n in multi:
            print(f"    {flag:22} {pc or '-':9} {sid:13} {n}", file=out)

    edited = [p for p in plans if p.edited]
    if any(p.old_shape or p.multi for p in edited):
        safe, mf = live_check_candidates(edited), multi_file_candidate(edited)
        arg = APP_ARG[app]
        print(f"\nFirst live step: backfill-flags --app {arg} --record <one of the records below> --live, then one "
              "UI edit on that record and check the workflow log shows no step fired, before --all-records --live.",
              file=out)
        if any(p.old_shape for p in edited):
            for p in safe:
                print(f"  candidate: {p.pc or '-':9} {p.sid:13} old-shape key: "
                      + ", ".join(f for f, sh in p.shapes.items() if sh == OLD), file=out)
            if not safe:
                print("  candidate: none (no old-shape record without a multi-file key runs none of the side-effect "
                      "branches; needs --branches-off or a record chosen by hand)", file=out)
        if any(p.multi for p in edited):
            print(f"  multi-file candidate: {mf.pc or '-':9} {mf.sid:13} multi-file key (unconfirmed): {_multi_keys(mf)}"
                  if mf else "  multi-file candidate: none (every multi-file record runs a side-effect branch)",
                  file=out)
    if not live:
        print("\nDRY RUN: nothing written. Add --live to write (after the app's v2 is live).", file=out)
        return EXIT_OK

    est = estimate(reads, chosen, live_v2=False)
    if est > max_calls:
        print(f"{cmd} refused: estimated {est} API calls exceed --max-calls {max_calls}. Nothing written.", file=out)
        return EXIT_REFUSED
    todo = [p for p in chosen if p.write]
    locked = interlock_problem(todo)
    if locked and not branches_off:
        print(f"{cmd} refused: these edits would run existing edit branches. Switch these steps off in the Clappia "
              f"designer for the go-live window, then re-run with --branches-off: {locked}. Nothing written.",
              file=out)
        return EXIT_REFUSED
    writer = GuardedWriter(client, "backfill")
    try:
        for p in todo:
            writer.check("edit", app, p.write)       # refused before the first write
    except WriteRefused as ex:
        print(f"{cmd} refused: {ex}. Nothing written.", file=out)
        return EXIT_REFUSED
    rb = ReadBack({app: lambda: client.get_submissions(app)}, changed, sleep, out)
    errors = 0
    for p in todo:
        try:
            writer.edit(app, p.sid, p.write)
            rb.wrote(app, label, p.sid, p.write)
            print(f"  edited {p.pc} {p.sid}: {', '.join(p.write)}", file=out)
        except ClappiaError as ex:
            errors += 1
            print(f"  error  {p.pc} {p.sid}: {ex}", file=out)
    unseen = rb.confirm() if rb.pending else None
    if unseen:
        print(f"read-back: error -- {unseen}", file=out)
    print(f"\nsummary: edited={len(todo) - errors}, error={errors}", file=out)
    return EXIT_ERRORS if errors or unseen else EXIT_OK
