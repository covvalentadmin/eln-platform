"""V5 helpers shared by status, open-gate, baseline and backfill-flags.

Dates (addendum E1): every workflow-written date is YYYY-MM-DD now; a few old records still hold DD-MM-YYYY.
parse_date reads both (a time after the date is ignored); the script only ever WRITES YYYY-MM-DD (iso_date).

v2 fields (ticket "Context"): the new Clappia fields (profiles.V2_FIELDS) exist only in each app's v2 version until
go-live. Clappia leaves a field out of a record that was last saved before the field existed, so absence alone does
not say whether the app has the field: a v1 field missing from a record is just empty. A v2 field is available when
its app is listed in settings.yaml V2_LIVE_APPS (switched to v2), or when the record carries it; otherwise it is
"not available yet": skipped, never an error, and logged ONCE per run per app and field (NotAvailable).
"""
from __future__ import annotations

import re
from datetime import date
from typing import Iterable, Optional

from stagegate.profiles import V2_FIELDS

_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DMY = re.compile(r"(\d{2})-(\d{2})-(\d{4})")


def parse_date(raw) -> Optional[date]:
    """A date read from Clappia: YYYY-MM-DD or DD-MM-YYYY at the start of the value (anything after it, e.g. a
    time, is ignored). None if empty or not a valid date in either form."""
    s = (raw if isinstance(raw, str) else "" if raw is None else str(raw)).strip()
    for rx, order in ((_ISO, (1, 2, 3)), (_DMY, (3, 2, 1))):
        m = rx.match(s)
        if m and (len(s) == 10 or not s[10].isdigit()):
            try:
                return date(*(int(m.group(i)) for i in order))
            except ValueError:
                return None
    return None


def iso_date(d: date) -> str:
    """The only date format the script writes."""
    return d.strftime("%Y-%m-%d")


def has_field(rec: Optional[dict], field: str) -> bool:
    """Does a raw Clappia record carry this field at all (it exists in the app's live version)?"""
    return bool(rec) and field in (rec.get("submissionFieldValues") or {})


LIVE_V2: frozenset = frozenset()   # app labels switched to v2 (settings.yaml V2_LIVE_APPS), set per run


def available(label: str, rec: Optional[dict], field: str) -> bool:
    """May the script read or write `field` of this record of app `label`? Always for a v1 field (missing = empty);
    for a v2 field only once its app is live on v2 or the record carries the field."""
    if field not in V2_FIELDS.get(label, ()):
        return True
    return label in LIVE_V2 or has_field(rec, field)


class NotAvailable:
    """Run-wide log of v2 fields missing from the live apps: each (app, field) is printed once."""

    def __init__(self):
        self.seen = set()

    def note(self, label: str, field: str, out) -> None:
        if (label, field) not in self.seen:
            self.seen.add((label, field))
            print(f"  note: {label} {field}: not available yet (v2 field; skipped until go-live)", file=out)

    def drop(self, label: str, rec: Optional[dict], wanted: dict, out) -> dict:
        """`wanted` without the fields `rec` does not carry (each logged once)."""
        keep = {}
        for k, v in wanted.items():
            if available(label, rec, k):
                keep[k] = v
            else:
                self.note(label, k, out)
        return keep


UNKNOWN = None   # submission status not found in the record
_STATUS_KEYS = ("status", "submissionStatus", "$status")
_META_KEYS = ("submissionMetaData", "submissionMetadata", "metaData", "metadata", "meta")


def _status_text(x) -> Optional[str]:
    if isinstance(x, dict):
        x = next((x[k] for k in ("statusName", "name", "status", "value") if k in x), None)
    if isinstance(x, list):
        x = x[0] if len(x) == 1 else None
    return x.strip() if isinstance(x, str) else None


def record_status(rec: dict) -> tuple:
    """(submission status, where it was found) or (UNKNOWN, ""). The workflow's {$status} is the SUBMISSION status
    (a standard field, "$status" in API filters), not a form field: it is read outside submissionFieldValues
    (top level, or a metadata block), with "$status" inside submissionFieldValues as a last resort."""
    for k in _STATUS_KEYS:
        if k in rec and _status_text(rec[k]) is not None:
            return _status_text(rec[k]), k
    for m in _META_KEYS:
        meta = rec.get(m)
        if isinstance(meta, dict):
            for k in _STATUS_KEYS:
                if k in meta and _status_text(meta[k]) is not None:
                    return _status_text(meta[k]), f"{m}.{k}"
    sv = (rec.get("submissionFieldValues") or {}).get("$status")
    if _status_text(sv) is not None:
        return _status_text(sv), "submissionFieldValues.$status"
    return UNKNOWN, ""


RUN = NotAvailable()   # reset at the start of every crams command (reset_not_available)


def reset_not_available(live_apps: Iterable[str] = ()) -> NotAvailable:
    """Start of every crams command: a fresh once-per-run log, and the apps settings.yaml V2_LIVE_APPS lists."""
    global RUN, LIVE_V2
    RUN, LIVE_V2 = NotAvailable(), frozenset(live_apps or ())
    return RUN
