"""crams `backfill-flags` (V5, addendum D/E): fill the fire-once-per-round flags of EXISTING records at go-live.

    python -m stagegate backfill-flags --profile crams --app rd|labscale|pq|pilot [--max-calls 300] [--live]

Each v2 workflow step fires once per "round": it writes a key into a flag field and fires again only when the key
changes. Records that went round before v2 have no key, so every step would fire once more on their next save. The
backfill writes the key the workflow would compute, so the v2 conditions stay quiet.

Keys (the workflow's CONCATENATE):
  file / signature  "v" + Clappia's file reference, e.g. vCOV908887-PRO965413-1798015097901-464mda8dn5hi00000000/x.txt.
                    Two-file keys join the references ("v" + ref1 + ref2); an empty file adds "". A flag is skipped
                    only when one part holds more than one file, or its value does not match the reference shape
                    (a percent-encoded name counts as not matching: the workflow sees the raw name).
  date              "v" + YYYY-MM-DD (E2; read in either date format, E1)
  Project Query     "Yes"
A flag already holding its key is not written; one holding "v[object Object]" (E2, broken date keys) is overwritten;
one holding any other value is left as it is.

Dry run unless --live: the app is read once (all its records), one row per record with the flags it would write, and
the estimated calls. --live: refused when the estimate exceeds --max-calls (default 300); one edit per record with
all its flags (GuardedWriter mode "backfill": the flag fields of addendum D/E only, never a trigger field), then one
read-back of the app. Live writes only allow-listed projects (data/sg_allowlist.txt, the V4 rule); the dry run shows
every record. A flag field (v2) is "not available yet" until the app is in settings.yaml V2_LIVE_APPS or the record
carries it: the dry run shows it as written after go-live, a live run skips it. A source or trigger field missing
from a record is empty (Clappia leaves out fields added after the record was last saved).

Caution (addendum D): these edits trigger the live edit workflows. Run --live only AFTER the app's v2 is live, in the
go-live window; Project Query edits still send "Project Update from BD" on every save (batch it last).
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
from stagegate.fields import available, iso_date, parse_date
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED, guard_enabled, load_config
from stagegate.profiles import (APP_LABELS, BACKFILL_FLAGS, LAB_SCALE, LS_KEY, PILOT, PILOT_KEY, PQ_KEY,
                                PROJECT_QUERY, RD_KEY, RD_UPDATE, GuardedWriter, WriteRefused, changed,
                                load_allowlist, value)
from stagegate.readback import ReadBack

APPS = {"rd": RD_UPDATE, "labscale": LAB_SCALE, "pq": PROJECT_QUERY, "pilot": PILOT}
KEY_FIELD = {RD_UPDATE: RD_KEY, LAB_SCALE: LS_KEY, PROJECT_QUERY: PQ_KEY, PILOT: PILOT_KEY}
DEFAULT_MAX_CALLS = 300
REF = re.compile(r"COV\d+-[A-Z]{3}\d{6}-\d+-[0-9a-z]+/[^\s?#,\"'<>%]+")
BROKEN_KEY = "v[object Object]"


@dataclasses.dataclass(frozen=True)
class Rule:
    """flag <- "v" + parts (or "Yes"), when `when` holds. parts: (kind, field) with kind file | date; field None = no
    field ID known yet (the flag is skipped and says so). when: (field, value) = that field equals value;
    "filled" = the first part is filled; "always"."""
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
                Rule("norms_sign_ref", (("file", "norms_sign"),))),                   # E4: signature
    # The Project Query "Send to" field IDs for Process and Supply are not known yet (None): those flags are skipped.
    PROJECT_QUERY: (Rule("sg_rd_sent", (), ("send_to_rd", "Yes"), yes=True),
                    Rule("sg_process_sent", (), (None, "Yes"), yes=True),
                    Rule("sg_supp_sent", (), (None, "Yes"), yes=True),
                    Rule("sg_pdb_created", (), "always", yes=True)),
    PILOT: (Rule("rm_delivery_key", (("date", "order_plac"),)),
            Rule("rm_delivery_task", (("date", "final_rm_d"),))),                      # E5
}
assert all({r.flag for r in rules} == BACKFILL_FLAGS[app] for app, rules in RULES.items())


def _items(rec: dict, field: str) -> list:
    raw = (rec.get("submissionFieldValues") or {}).get(field)
    raw = raw if isinstance(raw, list) else [raw]
    return [x for x in raw if x not in (None, "")]


def file_ref(rec: dict, field: str) -> tuple:
    """(reference or "", problem). "" for an empty field; a problem if it holds more than one file or does not match
    the reference shape."""
    items = _items(rec, field)
    if not items:
        return "", ""
    if len(items) > 1:
        return "", f"{field} holds {len(items)} files"
    s = str(items[0])
    found = list(REF.finditer(s))
    # a match cut short by "%" is a percent-encoded name: the workflow sees the raw name, so the key cannot be matched
    if len(found) != 1 or s[found[0].end():found[0].end() + 1] == "%":
        shown = s if len(s) <= 70 else s[:67] + "..."
        return "", f"{field} does not match the reference shape: {shown!r}"
    return found[0].group(0), ""


def key_for(rule: Rule, rec: dict, label: str = "") -> tuple:
    """(key or None, why not). None + "" = the rule does not apply to this record (nothing to write). A field missing
    from the record is empty, unless it is a v2 field not available yet (fields.available)."""
    if rule.when == "always":
        pass
    elif rule.when == "filled":
        kind, f = rule.parts[0]
        if not _items(rec, f):
            return None, ""
    else:
        f, want = rule.when
        if f is None:
            return None, "source field ID not known yet"
        if not available(label, rec, f):
            return None, f"{f} not available yet"
        if value((rec.get("submissionFieldValues") or {}).get(f)).strip() != want:
            return None, ""
    if rule.yes:
        return "Yes", ""
    key = "v"
    for kind, f in rule.parts:
        if not available(label, rec, f):
            return None, f"{f} not available yet"
        if kind == "date":
            raw = value((rec.get("submissionFieldValues") or {}).get(f)).strip()
            d = parse_date(raw)
            if raw and d is None:
                return None, f"{f} {raw!r} is not a date"
            key += iso_date(d) if d else ""
        else:
            ref, prob = file_ref(rec, f)
            if prob:
                return None, prob
            key += ref
    return key, ""


@dataclasses.dataclass
class RecordPlan:
    pc: str
    sid: str
    write: dict = dataclasses.field(default_factory=dict)     # flag -> key (fields the live app has)
    later: dict = dataclasses.field(default_factory=dict)     # flag -> key (field not available yet: after go-live)
    skip: list = dataclasses.field(default_factory=list)      # "flag (why)"
    same: list = dataclasses.field(default_factory=list)      # flags already holding their key


def plan_record(app: str, rec: dict) -> RecordPlan:
    v = rec.get("submissionFieldValues") or {}
    p = RecordPlan(value(v.get(KEY_FIELD[app])).strip(), rec.get("submissionId", ""))
    label = APP_LABELS[app]
    for rule in RULES[app]:
        key, why = key_for(rule, rec, label)
        if key is None:
            if why:
                p.skip.append(f"{rule.flag} ({why})")
            continue
        if not available(label, rec, rule.flag):
            p.later[rule.flag] = key
            continue
        cur = value(v.get(rule.flag)).strip()
        if cur == key:
            p.same.append(rule.flag)
        elif cur and cur != BROKEN_KEY:
            p.skip.append(f"{rule.flag} (holds a different value {cur!r}; not overwritten)")
        else:
            p.write[rule.flag] = key
    return p


def estimate(reads: int, plans: list, live_v2: bool) -> int:
    """API calls of a live run: the reads already made + one edit per record with flags + one read-back (pages)."""
    edits = sum(1 for p in plans if p.write or (live_v2 and p.later))
    pages = max(1, math.ceil(edits / PAGE_SIZE)) if edits else 0
    return reads + edits + pages


def _flags(d: dict) -> str:
    return "; ".join(f"{k}={v}" for k, v in d.items())


def run_backfill(app_name: str, live: bool = False, max_calls: int = DEFAULT_MAX_CALLS, env: Optional[dict] = None,
                 dotenv_path: Optional[Path] = DEFAULT_DOTENV,
                 client_factory: Callable[[Config], ClappiaClient] = ClappiaClient, out=None,
                 sleep: Callable[[float], None] = time.sleep) -> int:
    import sys
    out, cmd = (sys.stdout if out is None else out), "backfill-flags"
    app = APPS.get(app_name)
    if app is None:
        print(f"{cmd} refused: --app {app_name!r} is not one of {', '.join(APPS)}. Nothing done.", file=out)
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
    print(f"{cmd} (crams): {label} {app}, {'LIVE' if live else 'DRY RUN, read only'}; --max-calls {max_calls}",
          file=out)
    r0 = read_count()
    try:
        records = client.get_submissions(app)         # every record of the app, once
    except ClappiaError as ex:
        print(f"{cmd}: read failed, nothing written: {ex}", file=out)
        return EXIT_ERRORS
    reads = read_count() - r0
    plans = [plan_record(app, r) for r in records]
    not_available = sorted({f for p in plans for f in p.later})
    for f in not_available:
        fields.RUN.note(label, f, out)

    print(f"\n{'project':9} {'record':13} flags", file=out)
    for p in plans:
        parts = []
        if p.write:
            parts.append(("would write" if not live else "write") + ": " + _flags(p.write))
        if p.later:
            parts.append("after v2 go-live: " + _flags(p.later))
        if p.same:
            parts.append("already set: " + ", ".join(p.same))
        if p.skip:
            parts.append("skip: " + "; ".join(p.skip))
        print(f"{p.pc or '-':9} {p.sid:13} " + (" | ".join(parts) or "nothing to write"), file=out)

    with_flags = [p for p in plans if p.write or p.later]
    est = estimate(reads, plans, live_v2=False)
    est_v2 = estimate(reads, plans, live_v2=True)
    skipped = sum(1 for p in plans for s in p.skip if "not known yet" not in s)
    print(f"\n{label}: {len(records)} record(s); {len(with_flags)} need flags "
          f"({sum(1 for p in plans if p.write)} now, {sum(1 for p in plans if p.later and not p.write)} only after "
          f"v2 go-live); {sum(len(p.write) + len(p.later) for p in plans)} flag(s); {skipped} flag(s) skipped "
          "(key not matched exactly or field not readable)", file=out)
    for rule in RULES[app]:
        n = sum(1 for p in plans if rule.flag in p.write or rule.flag in p.later)
        print(f"  {rule.flag:22} {n}", file=out)
    print(f"estimated API calls for --live: {est} now ({reads} read(s) + edits + read-back); {est_v2} once every "
          f"flag field is live (v2); --max-calls {max_calls}", file=out)
    outside = sorted({p.pc for p in with_flags if p.pc not in allowed})
    if outside:
        print(f"note: {len(outside)} project(s) not on data/sg_allowlist.txt; --live does not write their records",
              file=out)
    if not live:
        print("\nDRY RUN: nothing written. Add --live to write (after the app's v2 is live).", file=out)
        return EXIT_OK

    if est > max_calls:
        print(f"{cmd} refused: estimated {est} API calls exceed --max-calls {max_calls}. Nothing written.", file=out)
        return EXIT_REFUSED
    writer = GuardedWriter(client, "backfill")
    todo = [p for p in plans if p.write and p.pc in allowed]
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
