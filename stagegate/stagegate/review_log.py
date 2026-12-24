"""V6 (B1): the ELN process review log (B7), read only.

GET {ELN_API_BASE}/api/review/summary?codes=A,B  -> {"projects": [{project_code, open, closed, rd_change_open,
    open_pdr, closed_pdr, open_demo, closed_demo, ...}]}   (at most 100 codes per call; every code gets a row)
GET {ELN_API_BASE}/api/review/{code}              -> {"entries": [...], "counts": {...}}

These are ELN API calls, not Clappia calls: they are counted apart (eln.counted_get, "ELN API calls this run").
ELN unreachable or an HTTP error: warned once per run; the items that need the log stay manual ("ELN review log
unreachable"); never an exception that stops the run. An ELN API deployed before V6 has no per-source counts: the
log is read, but P-4 / P-5 stay manual ("ELN API older than V6: no per-source counts"), warned once per run.
"""
from __future__ import annotations

import dataclasses
import re
import urllib.error
import urllib.parse
from typing import Optional

from stagegate import eln

MAX_CODES = 100
SOURCE_KEYS = ("open_pdr", "closed_pdr", "open_demo", "closed_demo")
CODE_RE = re.compile(r"^[A-Z0-9]{4,12}$")
UNREACHABLE_TEXT = "ELN review log unreachable"
OLD_API_TEXT = "ELN API older than V6: no per-source counts"
DASHBOARD_URL = "https://zealous-field-085c0ae00.7.azurestaticapps.net"


class ReviewUnreachable(RuntimeError):
    pass


@dataclasses.dataclass(frozen=True)
class Counts:
    open: int = 0
    closed: int = 0
    rd_change_open: int = 0
    open_pdr: int = 0
    closed_pdr: int = 0
    open_demo: int = 0
    closed_demo: int = 0
    per_source: bool = True          # False: the ELN API predates V6 (no per-source keys)

    @property
    def any(self) -> bool:
        return self.open + self.closed > 0

    def line(self) -> str:
        """The status / review-summary text."""
        if not self.any:
            return "no entries"
        if not self.per_source:
            return f"open {self.open}, closed {self.closed}, R&D change open {self.rd_change_open} ({OLD_API_TEXT})"
        return (f"PDR {self.open_pdr}/{self.closed_pdr}, demo {self.open_demo}/{self.closed_demo}, "
                f"R&D change open {self.rd_change_open}")


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def counts_from_row(row: dict) -> Counts:
    per_source = all(k in row for k in SOURCE_KEYS)
    return Counts(open=_int(row.get("open")), closed=_int(row.get("closed")),
                  rd_change_open=_int(row.get("rd_change_open")),
                  **{k: _int(row.get(k)) for k in SOURCE_KEYS}, per_source=per_source)


class ReviewLog:
    """The two reads. get(url, timeout) -> parsed JSON (default: eln.counted_get, counted as ELN calls)."""

    def __init__(self, base: str = eln.DEFAULT_BASE, get=None, timeout: float = 30.0):
        self.base, self.get, self.timeout = base.rstrip("/"), get or eln.counted_get, timeout

    def _fetch(self, url: str):
        try:
            return self.get(url, self.timeout)
        except (urllib.error.URLError, OSError, ValueError) as ex:     # HTTPError is a URLError
            raise ReviewUnreachable(f"{UNREACHABLE_TEXT}: {ex}") from None

    def summary(self, codes) -> dict:
        """{code: Counts}, one GET per 100 codes. A code the API leaves out counts as no entries."""
        wanted = list(dict.fromkeys(c for c in codes if c))
        out = {}
        for i in range(0, len(wanted), MAX_CODES):
            chunk = wanted[i:i + MAX_CODES]
            data = self._fetch(f"{self.base}/api/review/summary?" + urllib.parse.urlencode({"codes": ",".join(chunk)}))
            rows = data.get("projects") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ReviewUnreachable(f"{UNREACHABLE_TEXT}: unexpected response {str(data)[:80]!r}")
            for r in rows:
                if isinstance(r, dict) and r.get("project_code") in chunk:
                    out[r["project_code"]] = counts_from_row(r)
            for c in chunk:
                out.setdefault(c, Counts())
        return out

    def entries(self, code: str) -> list:
        data = self._fetch(f"{self.base}/api/review/{urllib.parse.quote(code, safe='')}")
        rows = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ReviewUnreachable(f"{UNREACHABLE_TEXT}: unexpected response {str(data)[:80]!r}")
        return rows


class ReviewRun:
    """One command's view of the review log: counts fetched once (prefetch for status --all), warnings once."""

    def __init__(self, log: Optional[ReviewLog] = None):
        self._log = log
        self.counts_by_code: dict = {}
        self.failed: set = set()
        self.warned: set = set()

    @property
    def log(self) -> ReviewLog:
        if self._log is None:
            self._log = ReviewLog(eln.base_url())
        return self._log

    def warn(self, kind: str, text: str, out) -> None:
        if kind not in self.warned:
            self.warned.add(kind)
            print(f"  warning: {text}", file=out)

    def prefetch(self, codes, out) -> None:
        todo = [c for c in dict.fromkeys(codes) if c not in self.counts_by_code and c not in self.failed]
        if not todo:
            return
        try:
            got = self.log.summary(todo)
        except ReviewUnreachable as ex:
            self.failed.update(todo)
            self.warn("unreachable", f"{ex}; the items that need it stay manual", out)
            return
        self.counts_by_code.update(got)
        if any(not c.per_source for c in got.values()):
            self.warn("old", f"{OLD_API_TEXT}; P-4 and P-5 stay manual until Part A is deployed", out)

    def counts(self, code: str, out) -> Optional[Counts]:
        """Counts, or None when the log is unreachable."""
        self.prefetch([code], out)
        return self.counts_by_code.get(code)

    def entries(self, code: str, out) -> Optional[list]:
        try:
            return self.log.entries(code)
        except ReviewUnreachable as ex:
            self.warn("unreachable", f"{ex}; the items that need it stay manual", out)
            return None


RUN = ReviewRun()   # reset at the start of every crams status command (reset)


def reset(log: Optional[ReviewLog] = None) -> ReviewRun:
    global RUN
    RUN = ReviewRun(log)
    return RUN


def run_review_summary(project: Optional[str] = None, codes_file: Optional[str] = None, out=None,
                       log: Optional[ReviewLog] = None, checks=None) -> int:
    """B6: `review-summary --profile crams (--project X | --codes FILE)`: ELN only, never a Clappia call.
    V7: two more lines per project, the B8 ELN checks (dev check, norms check). checks: an eln_checks.ElnChecks."""
    from stagegate import eln_checks
    import sys
    from stagegate.profiles import load_allowlist
    out = out or sys.stdout
    if project:
        codes = [project.strip()]
    else:
        try:
            with open(codes_file, encoding="utf-8") as fh:
                codes = [ln.strip() for ln in fh if ln.strip() and not ln.strip().startswith("#")]
        except OSError as ex:
            print(f"review-summary refused: cannot read {codes_file}: {ex}. Nothing done.", file=out)
            return 2
    bad = [c for c in codes if not CODE_RE.match(c)]
    if bad:
        print(f"review-summary refused: invalid project code(s) {bad}: expected 4-12 capital letters or digits. "
              "Nothing done.", file=out)
        return 2
    codes = list(dict.fromkeys(codes))
    if not codes:
        print("review-summary refused: no project codes. Nothing done.", file=out)
        return 2
    allowed = set(load_allowlist())
    try:
        got = (log or ReviewLog(eln.base_url())).summary(codes)
    except ReviewUnreachable as ex:
        print(f"review-summary: {ex}", file=out)
        return 1
    try:
        chk = (checks or eln_checks.ElnChecks(eln.base_url())).summary(codes)
    except eln_checks.ChecksUnavailable as ex:
        chk = {}
        print(f"warning: {ex}", file=out)
    print(f"{'project':9} {'PDR open':>8} {'PDR closed':>10} {'demo open':>9} {'demo closed':>11} "
          f"{'R&D change open':>15}", file=out)
    old = False
    for c in codes:
        n = got[c]
        old |= not n.per_source
        pdr = (f"{n.open_pdr:>8} {n.closed_pdr:>10}" if n.per_source else f"{'-':>8} {'-':>10}")
        demo = (f"{n.open_demo:>9} {n.closed_demo:>11}" if n.per_source else f"{'-':>9} {'-':>11}")
        tail = ("" if c in allowed else "  (not allow-listed)") + ("" if n.any else "  no entries")
        print(f"{c:9} {pdr} {demo} {n.rd_change_open:>15}{tail}", file=out)
        k = chk.get(c)
        print(f"  {k.dev.text() if k else 'dev check: -'}", file=out)
        print(f"  {k.norms.text() if k else 'norms: -'}", file=out)
    if old:
        print(f"note: {OLD_API_TEXT} (open/closed totals only)", file=out)
    return 0
