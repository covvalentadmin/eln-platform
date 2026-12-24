"""V7: the B8 ELN checks (development check, norms check), read only.

GET {ELN_API_BASE}/api/sg/dev-check/summary?codes=A,B -> {"projects": [{project_code, confirmed_type, confirmed_by,
    confirmed_at, check_id}]}     confirmed_type: "Development", "Familiarization" or null
GET {ELN_API_BASE}/api/sg/norms/summary?codes=A,B     -> {"projects": [{project_code, result, finalised_at, detail,
    check_id}]}                   result: "Pass", "Fail" or null (no Final check: never run, or reopened)
At most 100 codes per call; every code gets a row.

ELN API calls, not Clappia calls (eln.counted_get, "ELN API calls this run"). ELN unreachable or an HTTP error:
warned once per run, no data for any code (None), never an exception that stops the run. HTTP 404 on these routes
(an ELN API older than B8) is warned apart and treated the same way, so nothing is cleared on an old API.
"""
from __future__ import annotations

import dataclasses
import urllib.error
import urllib.parse
from datetime import datetime
from typing import Optional

from stagegate import eln

MAX_CODES = 100
DEV_ROUTE, NORMS_ROUTE = "/api/sg/dev-check/summary", "/api/sg/norms/summary"
UNREACHABLE_TEXT = "ELN checks unreachable"
OLD_API_TEXT = "ELN API older than B8: no ELN checks"
DETAIL_MAX = 1000
PASS, FAIL = "Pass", "Fail"


class ChecksUnavailable(RuntimeError):
    def __init__(self, text: str, old: bool = False):
        super().__init__(text)
        self.old = old


def day(iso) -> str:
    """'2026-12-24T10:15:00' -> '24 Dec 2026' (the text as given when it is not a date)."""
    s = str(iso or "").strip()
    if not s:
        return ""
    try:
        return datetime.fromisoformat(s[:19]).strftime("%d %b %Y").lstrip("0")
    except ValueError:
        return s


@dataclasses.dataclass(frozen=True)
class DevCheck:
    confirmed_type: Optional[str] = None
    confirmed_by: Optional[str] = None
    confirmed_at: Optional[str] = None
    check_id: Optional[int] = None

    def text(self) -> str:
        if not self.confirmed_type:
            return "no confirmed dev check"
        return f"dev check {self.confirmed_type} (confirmed {day(self.confirmed_at)})"


@dataclasses.dataclass(frozen=True)
class NormsResult:
    result: Optional[str] = None
    finalised_at: Optional[str] = None
    detail: Optional[str] = None
    check_id: Optional[int] = None

    @property
    def final(self) -> bool:
        return self.result in (PASS, FAIL)

    def text(self) -> str:
        return f"norms {self.result}" if self.final else "no final norms check"


@dataclasses.dataclass(frozen=True)
class Checks:
    dev: DevCheck = DevCheck()
    norms: NormsResult = NormsResult()

    def line(self) -> str:
        return f"{self.dev.text()}; {self.norms.text()}"


def _row(rows, code: str) -> dict:
    for r in rows:
        if isinstance(r, dict) and r.get("project_code") == code:
            return r
    return {}


class ElnChecks:
    """The two summary reads. get(url, timeout) -> parsed JSON (default: eln.counted_get, counted as ELN calls)."""

    def __init__(self, base: str = eln.DEFAULT_BASE, get=None, timeout: float = 30.0):
        self.base, self.get, self.timeout = base.rstrip("/"), get or eln.counted_get, timeout

    def _rows(self, route: str, chunk: list) -> list:
        url = f"{self.base}{route}?" + urllib.parse.urlencode({"codes": ",".join(chunk)})
        try:
            data = self.get(url, self.timeout)
        except urllib.error.HTTPError as ex:
            if ex.code == 404:
                raise ChecksUnavailable(OLD_API_TEXT, old=True) from None
            raise ChecksUnavailable(f"{UNREACHABLE_TEXT}: {ex}") from None
        except (urllib.error.URLError, OSError, ValueError) as ex:
            raise ChecksUnavailable(f"{UNREACHABLE_TEXT}: {ex}") from None
        rows = data.get("projects") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ChecksUnavailable(f"{UNREACHABLE_TEXT}: unexpected response {str(data)[:80]!r}")
        return rows

    def summary(self, codes) -> dict:
        """{code: Checks}: one GET per route per 100 codes. A code the API leaves out has no check."""
        wanted = list(dict.fromkeys(c for c in codes if c))
        out = {}
        for i in range(0, len(wanted), MAX_CODES):
            chunk = wanted[i:i + MAX_CODES]
            dev_rows = self._rows(DEV_ROUTE, chunk)
            norms_rows = self._rows(NORMS_ROUTE, chunk)
            for c in chunk:
                d, n = _row(dev_rows, c), _row(norms_rows, c)
                out[c] = Checks(
                    DevCheck(d.get("confirmed_type") or None, d.get("confirmed_by"), d.get("confirmed_at"),
                             d.get("check_id")),
                    NormsResult(n.get("result") or None, n.get("finalised_at"), n.get("detail"), n.get("check_id")))
        return out


class ChecksRun:
    """One command's view of the ELN checks: fetched once (prefetch for status --all), warnings once."""

    def __init__(self, client: Optional[ElnChecks] = None):
        self._client = client
        self.by_code: dict = {}
        self.failed: set = set()
        self.warned: set = set()

    @property
    def client(self) -> ElnChecks:
        if self._client is None:
            self._client = ElnChecks(eln.base_url())
        return self._client

    def warn(self, kind: str, text: str, out) -> None:
        if kind not in self.warned:
            self.warned.add(kind)
            print(f"  warning: {text}", file=out)

    def prefetch(self, codes, out) -> "ChecksRun":
        todo = [c for c in dict.fromkeys(codes) if c and c not in self.by_code and c not in self.failed]
        if not todo:
            return self
        try:
            self.by_code.update(self.client.summary(todo))
        except ChecksUnavailable as ex:
            self.failed.update(todo)
            self.warn("old" if ex.old else "unreachable",
                      f"{ex}; dev_type from Project Query, P-3 from Process Design, norms not written", out)
        return self

    def checks(self, code: str, out) -> Optional[Checks]:
        """Checks, or None when the ELN checks are unreachable (or the ELN API predates B8)."""
        self.prefetch([code], out)
        return self.by_code.get(code)


RUN = ChecksRun()   # reset at the start of every crams status command (reset)


def reset(client: Optional[ElnChecks] = None) -> ChecksRun:
    global RUN
    RUN = ChecksRun(client)
    return RUN


def line(checks: Optional[Checks]) -> str:
    return checks.line() if checks is not None else UNREACHABLE_TEXT
