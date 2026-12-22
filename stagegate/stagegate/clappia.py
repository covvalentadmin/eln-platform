"""Thin client for Clappia's public REST API (stdlib only).

Endpoints (confirmed 2026-11-15 against the official Postman collection at developer.clappia.com):
  POST {base}/submissions/create          body {appId, workplaceId, requestingUserEmailAddress, data}
                                          -> {"submissionId": ..., "submissionFieldValues": {...}}
  POST {base}/submissions/edit            body {appId, workplaceId, requestingUserEmailAddress, submissionId, data}
  POST {base}/submissions/getSubmissions  body {appId, workplaceId, requestingUserEmailAddress,
                                                pageSize, forward, filters, lastSubmissionId?}
                                          -> {"submissions": [{"submissionId", "submissionFieldValues", ...}],
                                              "metadata": {...}, "lastSubmissionId": ...}
Auth: header `x-api-key: <workplace API key>`.

The API key is never logged, printed or included in exceptions.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional

DEFAULT_BASE_URL = "https://api-public-v4.clappia.com"
DEFAULT_DOTENV = Path(__file__).resolve().parent.parent / ".env"
PAGE_SIZE = 100
MAX_PAGES = 200  # hard stop against a pagination loop

# transport(url, headers, body_dict, timeout) -> parsed JSON dict. Swapped out in tests.
Transport = Callable[[str, dict, dict, float], dict]


class ClappiaError(RuntimeError):
    pass


# ---------------------------------------------------------------- API call counter
# Every HTTP request counts (each getSubmissions page, each create/edit), sent whether or not it then failed:
# the workplace has a per-cycle API quota. cli.main resets it and prints it at the end of every Clappia command.
_calls = 0


def call_count() -> int:
    return _calls


def reset_call_count() -> None:
    global _calls
    _calls = 0


# ---------------------------------------------------------------- config
def load_dotenv(path: Optional[Path] = DEFAULT_DOTENV, environ: Optional[dict] = None) -> None:
    """Tiny .env parser: KEY=VALUE lines, # comments, optional quotes. Never overrides existing vars."""
    environ = os.environ if environ is None else environ
    if path is None or not Path(path).is_file():
        return
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:]
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        if k and k not in environ:
            environ[k] = v


@dataclass(frozen=True)
class Config:
    api_key: str = field(default="", repr=False)
    base_url: str = DEFAULT_BASE_URL
    workplace_id: str = "COV908887"
    user_email: str = ""
    app_project_master: str = "SGT708875"
    app_gate_items: str = "SGT584136"
    app_gate_decision: str = "SGT087528"
    enabled: bool = False
    timeout: float = 30.0
    test_codes: str = ""  # SG_TEST_CODES (V3 crams profile): comma-separated exact project codes

    @classmethod
    def from_env(cls, env: Optional[Mapping] = None) -> "Config":
        e = os.environ if env is None else env
        g = lambda k, d="": (e.get(k) or d).strip()  # noqa: E731
        return cls(
            api_key=g("CLAPPIA_API_KEY"),
            base_url=g("CLAPPIA_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
            workplace_id=g("CLAPPIA_WORKPLACE_ID", cls.workplace_id),
            user_email=g("CLAPPIA_USER_EMAIL"),
            app_project_master=g("SG_APP_PROJECT_MASTER", cls.app_project_master),
            app_gate_items=g("SG_APP_GATE_ITEMS", cls.app_gate_items),
            app_gate_decision=g("SG_APP_GATE_DECISION", cls.app_gate_decision),
            enabled=g("SG_ENABLED").lower() == "true",
            timeout=float(g("CLAPPIA_TIMEOUT", "30")),
            test_codes=g("SG_TEST_CODES"),
        )

    def missing_for_live(self) -> list:
        need = {"CLAPPIA_API_KEY": self.api_key, "CLAPPIA_WORKPLACE_ID": self.workplace_id,
                "CLAPPIA_USER_EMAIL": self.user_email}
        return [k for k, v in need.items() if not v]


# ---------------------------------------------------------------- transport
def urllib_transport(url: str, headers: dict, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as ex:
        detail = ex.read().decode("utf-8", "replace")[:500]
        raise ClappiaError(f"HTTP {ex.code} from {url}: {detail}") from None
    except urllib.error.URLError as ex:
        raise ClappiaError(f"network error calling {url}: {ex.reason}") from None
    try:
        return json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        raise ClappiaError(f"non-JSON response from {url}: {raw[:200]}") from None


# ---------------------------------------------------------------- client
class ClappiaClient:
    def __init__(self, cfg: Config, transport: Transport = urllib_transport):
        if not cfg.api_key:
            raise ClappiaError("CLAPPIA_API_KEY is not set")
        self.cfg = cfg
        self._transport = transport
        self.calls = 0  # requests sent by this client (the run total is call_count())

    def __repr__(self) -> str:  # never expose the key
        return f"ClappiaClient(base_url={self.cfg.base_url!r}, workplace_id={self.cfg.workplace_id!r})"

    def _post(self, path: str, body: dict) -> dict:
        headers = {"x-api-key": self.cfg.api_key, "Content-Type": "application/json"}
        payload = {"workplaceId": self.cfg.workplace_id,
                   "requestingUserEmailAddress": self.cfg.user_email, **body}
        global _calls
        _calls += 1
        self.calls += 1
        out = self._transport(f"{self.cfg.base_url}{path}", headers, payload, self.cfg.timeout)
        if isinstance(out, dict) and out.get("error"):
            raise ClappiaError(f"{path}: {out['error']}")
        return out

    def create_submission(self, app_id: str, data: dict) -> str:
        out = self._post("/submissions/create", {"appId": app_id, "data": data})
        sid = out.get("submissionId")
        if not sid:
            raise ClappiaError(f"create on {app_id} returned no submissionId")
        return sid

    def edit_submission(self, app_id: str, submission_id: str, data: dict) -> None:
        self._post("/submissions/edit", {"appId": app_id, "submissionId": submission_id, "data": data})

    def get_submissions(self, app_id: str, equals: Optional[dict] = None) -> list:
        """All submissions in app_id whose custom fields equal `equals` (AND). Follows pagination."""
        conditions = [{"operator": "EQ", "filterKeyType": "CUSTOM", "key": k, "value": str(v)}
                      for k, v in (equals or {}).items()]
        body = {"appId": app_id, "pageSize": PAGE_SIZE, "forward": True}
        if conditions:
            body["filters"] = {"queries": [{"queries": [], "conditions": conditions, "operator": "AND"}],
                               "conditions": [], "operator": "AND"}
        results, last = [], None
        for _ in range(MAX_PAGES):
            page_body = dict(body, lastSubmissionId=last) if last else body
            out = self._post("/submissions/getSubmissions", page_body)
            page = out.get("submissions") or []
            results.extend(page)
            nxt = out.get("lastSubmissionId")
            if len(page) < PAGE_SIZE or not nxt or nxt == last:
                break
            last = nxt
        else:
            raise ClappiaError(f"getSubmissions on {app_id} exceeded {MAX_PAGES} pages")
        # The client-side re-check is authoritative (server EQ on Select fields is not trusted).
        return [s for s in results
                if all(fv(s).get(k, "") == norm_value(v) for k, v in (equals or {}).items())]


def norm_value(value) -> str:
    """Comparable form of a field value: Select lists -> 'a, b'; anything else -> str(value)."""
    if isinstance(value, list):
        return ", ".join(str(x) for x in value)
    return str(value)


def split_multi(value) -> list:
    """Options of a multi-select value, however Clappia returns it: a list of strings, each of which may
    be several options joined with "," (Clappia reads ["a, b"]), or a bare string. Parts are stripped,
    empties dropped, lists flattened."""
    if value is None:
        return []
    parts = value if isinstance(value, list) else [value]
    return [p.strip() for x in parts for p in str(x).split(",") if p.strip()]


def same_value(stored, wanted, multi: bool = False) -> bool:
    """Does a Clappia value equal a payload value?
    multi=True (a multi_select_fields field): both sides split with split_multi() and compared as multisets.
    Otherwise lists compare as multisets, so the same options in a different order are equal; a single
    value equals a one-item list; else norm_value()."""
    if multi:
        return sorted(split_multi(stored)) == sorted(split_multi(wanted))

    def as_list(v):
        if isinstance(v, list):
            return sorted(str(x) for x in v)
        return [] if v is None or v == "" else [str(v)]
    if isinstance(stored, list) or isinstance(wanted, list):
        return as_list(stored) == as_list(wanted)
    return norm_value("" if stored is None else stored) == norm_value(wanted)


def fv(submission: dict) -> dict:
    """Normalised field values of a getSubmissions record (every value is a str)."""
    return {k: norm_value(v) for k, v in (submission.get("submissionFieldValues") or {}).items()}
