"""Read-after-write check (V3.3). Clappia's search index lags behind writes: a record can be missing from
getSubmissions, or come back with its old values, for some seconds after create / edit returned. A command that
ended (or went on) before that could be followed by a read that misses its records and creates them twice.

Every write is registered with wrote(); confirm() then re-runs the same project-code reads the commands use and
matches on submission ID until every record shows the values written: TRIES reads, waiting WAITS_S in between.
Read only: never writes, never repeats a write.
"""
from __future__ import annotations

from typing import Callable, Optional

from stagegate.clappia import ClappiaError

WAITS_S = (2, 4, 8, 16)      # seconds between tries
TRIES = len(WAITS_S) + 1     # 5: the first read is immediate
TARGET = "Read-back"         # row label of a failed confirm()


class ReadBack:
    """fetch: {app: () -> the project's getSubmissions records}.
    differs(stored raw values, written values, multi-select fields) -> the fields that differ."""

    def __init__(self, fetch: dict, differs: Callable, sleep: Callable[[float], None], out):
        self.fetch, self.differs, self.sleep, self.out = fetch, differs, sleep, out
        self.pending = []  # (app, label, submission ID, written values, multi-select fields, differs)

    def wrote(self, app: str, label: str, sid: str, data: dict, multi=(), differs: Optional[Callable] = None):
        self.pending.append((app, label, sid, dict(data), multi, differs or self.differs))

    def confirm(self) -> Optional[str]:
        """None once everything registered since the last confirm() is visible as written, else the error text
        listing every submission ID still missing or stale. Either way the next batch starts empty."""
        left, total = self.confirm_left()
        return unseen_text(left, total) if left else None

    def confirm_left(self) -> tuple:
        """([(write, why)] still not visible after TRIES reads, batch size); the next batch starts empty.
        write = (app, label, submission ID, data, multi, differs). Bulk callers (V4.1) attribute the IDs to
        their projects themselves."""
        batch, self.pending = self.pending, []
        left = [(w, "") for w in batch]
        for wait in (*WAITS_S, None):
            left = self._unseen([w for w, _ in left])
            if not left:
                return [], len(batch)
            if wait is not None:
                print(f"  read-back: {len(left)} of {len(batch)} written record(s) not visible yet; "
                      f"waiting {wait}s", file=self.out)
                self.sleep(wait)
        return left, len(batch)

    def _unseen(self, batch: list) -> list:
        """[(write, why)] for the writes not visible now; each app is read once."""
        reads = {}
        for app in dict.fromkeys(w[0] for w in batch):
            try:
                reads[app] = {s.get("submissionId"): s.get("submissionFieldValues") or {} for s in self.fetch[app]()}
            except ClappiaError as ex:
                reads[app] = ex  # a failed read uses up a try, like a miss
        left = []
        for w in batch:
            app, _, sid, data, multi, differs = w
            seen = reads[app]
            if isinstance(seen, ClappiaError):
                left.append((w, f"read failed: {seen}"))
            elif sid not in seen:
                left.append((w, "not found"))
            else:
                stale = sorted(differs(seen[sid], data, multi))
                if stale:
                    left.append((w, f"old values in {', '.join(stale)}"))
        return left


def unseen_text(left: list, total: int) -> str:
    """The error text for writes still not visible after TRIES reads."""
    ids = "; ".join(f"{label} {sid} ({why})" for (_, label, sid, *_), why in left)
    return (f"{len(left)} of {total} written record(s) not visible after {TRIES} tries: {ids}. "
            "Clappia accepted these writes: check the IDs there and do not re-run until they show, "
            "or records may be created twice")
