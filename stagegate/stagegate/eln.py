"""ELN chemist suggestion (V4.1, crams baseline). Read only.

GET {ELN_API_BASE}/api/experiments?project_code=<code>&limit=1000 returns the project's experiments, newest first,
each with `author` (ELN username) and `created_date`. The suggested chemist is the author with the most experiments
in the last 60 days; if nobody has one in that window, the author with the most overall. The username becomes an
email through data/eln_authors.yaml. No experiments, or an author not in that file: no suggestion (chemist_email
stays empty and the next run tries again). ELN unreachable: ElnError; baseline warns and carries on.
"""
from __future__ import annotations

import dataclasses
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import yaml

DEFAULT_BASE = "https://eln-api-covvalent-asfhf0abbvh2bphd.southindia-01.azurewebsites.net"
AUTHORS_PATH = Path(__file__).resolve().parent.parent / "data" / "eln_authors.yaml"
AUTHORS_FILE = "data/eln_authors.yaml"
RECENT_DAYS = 60
LIMIT = 1000


class ElnError(RuntimeError):
    pass


def http_get_json(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# V6: ELN API calls are counted apart from Clappia calls (the Clappia quota does not cover them) and printed by
# every command as "ELN API calls this run: n", next to the Clappia line.
_eln_calls = 0


def counted_get(url: str, timeout: float):
    """http_get_json (looked up at call time, so tests can replace it), counted as one ELN API call."""
    global _eln_calls
    _eln_calls += 1
    return http_get_json(url, timeout)


def reset_eln_count() -> None:
    global _eln_calls
    _eln_calls = 0


def eln_count() -> int:
    return _eln_calls


def eln_count_line() -> str:
    return f"ELN API calls this run: {_eln_calls}"


def base_url(env: Optional[dict] = None) -> str:
    """ELN_API_BASE (environment / .env), else DEFAULT_BASE."""
    e = os.environ if env is None else env
    return ((e.get("ELN_API_BASE") or "").strip() or DEFAULT_BASE).rstrip("/")


class ElnClient:
    def __init__(self, base: str = DEFAULT_BASE, get=None, timeout: float = 30.0):
        self.base, self.get, self.timeout = base.rstrip("/"), get or counted_get, timeout

    def url(self, code: str) -> str:
        return f"{self.base}/api/experiments?" + urllib.parse.urlencode({"project_code": code, "limit": LIMIT})

    def experiments(self, code: str) -> list:
        try:
            data = self.get(self.url(code), self.timeout)
        except (urllib.error.URLError, OSError, ValueError) as ex:
            raise ElnError(f"ELN unreachable: {ex}") from None
        if not isinstance(data, list):
            raise ElnError(f"ELN unreachable: unexpected response {str(data)[:80]!r}")
        return data


def load_authors() -> dict:
    """ELN username -> email. A missing file maps nobody."""
    if not AUTHORS_PATH.is_file():
        return {}
    with open(AUTHORS_PATH, encoding="utf-8") as fh:
        return dict((yaml.safe_load(fh) or {}).get("authors") or {})


@dataclasses.dataclass(frozen=True)
class Suggestion:
    username: str
    email: str
    n: int             # the author's experiments on the project, all time
    recent: int        # ... in the last RECENT_DAYS
    last: str          # date of the newest one (YYYY-MM-DD)


def _date(v) -> Optional[date]:
    try:
        return date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None


def pick_chemist(rows: list, today: date, authors: dict) -> tuple:
    """(Suggestion or None, reason when None)."""
    total, recent, last = Counter(), Counter(), {}
    since = today - timedelta(days=RECENT_DAYS)
    for r in rows:
        a = str(r.get("author") or "").strip()
        if not a:
            continue
        total[a] += 1
        d = _date(r.get("created_date"))
        if d:
            last[a] = max(last.get(a, d), d)
            if d >= since:
                recent[a] += 1
    if not total:
        return None, "no ELN experiments"
    pool = recent or total
    top = max(pool, key=lambda a: (pool[a], last.get(a, date.min), a))
    by_case = {k.casefold(): v for k, v in authors.items()}
    email = authors.get(top) or by_case.get(top.casefold())
    if not email:
        return None, f"top ELN author {top!r} ({total[top]} experiments) is not in {AUTHORS_FILE}"
    return Suggestion(top, email, total[top], recent[top], str(last.get(top, "?"))), ""
