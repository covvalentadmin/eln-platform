"""
routers/sgchecks.py — B8 ELN checks for stage-gate (development check, norms check, process data)

Development check (suggests Development / Familiarization; the R&D lead confirms)
POST   /api/sg/dev-check/run                 — three evidence layers + suggestion; reads only, saves nothing
GET    /api/sg/dev-check/prefill/{code}      — product name, CAS and limiting-agent CAS from ELN (empty if none)
GET    /api/sg/dev-check/summary?codes=A,B   — per code, the latest confirmed type (read by the V7 script)
GET    /api/sg/dev-check/{code}              — latest check + history
POST   /api/sg/dev-check                     — save a check (the run is repeated server-side)
PATCH  /api/sg/dev-check/{check_id}          — action confirm / reopen

Norms check (G3 item P-3)
GET    /api/sg/norms/candidates/{code}?experiments=1,2 — RM totals and product dry weight from ELN
GET    /api/sg/norms/summary?codes=A,B       — per code, the latest Final check: result + detail (V7 script)
GET    /api/sg/norms/{code}                  — latest check with lines + history
POST   /api/sg/norms                         — create a Draft with lines
PUT    /api/sg/norms/{check_id}              — replace header values and lines while Draft
PATCH  /api/sg/norms/{check_id}              — action finalise / reopen

Process data
GET    /api/sg/process-data/{code}           — one row per experiment (newest first, at most 200) + completeness

Reads the ELN tables (eln_*) and writes only sg_dev_check / sg_norms_check / sg_norms_line in ELNAnalytics
(sql/SG_B8_checks.sql). Never calls Clappia. All SQL is parameterised; table names are fixed.

ELN units (eln_experiment_materials.unit, checked on the live data 24 Dec 2026): code 3 = mg; code 6 = microlitres
(ELN stores µL; shown as mL = quantity / 1000). ELN moles are never used to derive a liquid's mass (they mostly
ignore density). Other codes are returned as "unit n" and need a typed value. Product dry_wt is mg.
"""

import json
import os
import re
from datetime import datetime, date
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator

router = APIRouter()

CODE_RE = re.compile(r"^[A-Z0-9]{4,12}$")
CODE_PATTERN = r"^[A-Z0-9]{4,12}$"
MAX_SUMMARY_CODES = 100
TYPES = ("Development", "Familiarization")

# ELN material unit codes: code -> (kind, factor applied to the stored quantity)
UNITS = {3: ("mass_mg", Decimal("1")),          # milligrams
         6: ("volume_ul", Decimal("0.001"))}    # microlitres; quantity / 1000 = mL
MIN_NAME_LEN = 4             # shorter product names: CAS match only (layer 1)
COMMON_SHARE = Decimal("0.25")   # a key CAS used by more than 25% of all ELN projects is a common reagent
STRONG_SCORE = 2.3           # AI Search reranker score marked "strong" (layer 3b)
MAX_KEY_CAS, MAX_TERMS, MIN_TERM_LEN = 20, 10, 3
FIRST_EXPERIMENTS = 5
SEARCH_TOP = 10
TERM_ROWS = 200              # keyword hits read per reaction term
MAX_EXPERIMENTS = 50         # experiments per norms check
MAX_LINES = 200
PROCESS_ROWS = 200
DETAIL_MAX = 1000

KG_Q = Decimal("0.000001")   # DECIMAL(18,6)
PCT_Q = Decimal("0.0001")    # DECIMAL(18,4)


# ── DB helpers (local copies of the routers/report.py pattern, as routers/review.py) ──────────────
def _get_conn():
    import pyodbc  # imported here so tests (which replace _get_conn) need no ODBC driver
    conn_str = (
        f"DRIVER={{ODBC Driver 18 for SQL Server}};"
        f"SERVER={os.environ['SQL_SERVER']};"
        f"DATABASE={os.environ['SQL_DATABASE']};"
        f"UID={os.environ['SQL_USERNAME']};"
        f"PWD={os.environ['SQL_PASSWORD']};"
        f"TrustServerCertificate=yes;"
        f"Connection Timeout=30;"
    )
    return pyodbc.connect(conn_str)


def _serialize(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def _clean(rows):
    return [{k: _serialize(v) for k, v in row.items()} for row in rows]


def _rows_to_dicts(cur):
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _search(query: str, top: int) -> list:
    """AI Search (the routers/search.py index): semantic + vector hits. Imported here so this module needs no
    Azure packages at import time; tests replace this function."""
    from azure.identity import ManagedIdentityCredential
    from azure.search.documents import SearchClient
    from azure.search.documents.models import VectorizableTextQuery
    client = SearchClient(endpoint=os.environ["SEARCH_ENDPOINT"], index_name=os.environ["SEARCH_INDEX"],
                          credential=ManagedIdentityCredential())
    results = client.search(
        search_text=query, top=top, query_type="semantic", semantic_configuration_name="eln-semantic",
        vector_queries=[VectorizableTextQuery(text=query, k_nearest_neighbors=50, fields="embedding",
                                              exhaustive=False)],
        select=["exp_number_full", "experiment_id", "project_code", "experiment_title"])
    return [{"project_code": r.get("project_code"), "exp_number_full": r.get("exp_number_full"),
             "experiment_id": r.get("experiment_id"), "title": r.get("experiment_title"),
             "reranker_score": r.get("@search.reranker_score")} for r in results]


def _check_code(code: str) -> str:
    if not CODE_RE.match(code or ""):
        raise HTTPException(400, detail=f"invalid project code {code!r}: expected 4-12 capital letters or digits")
    return code


def _codes(codes: str) -> list:
    wanted = []
    for c in codes.split(","):
        c = c.strip()
        if c and c not in wanted:
            wanted.append(c)
    if not wanted:
        raise HTTPException(400, detail="codes is empty")
    if len(wanted) > MAX_SUMMARY_CODES:
        raise HTTPException(400, detail=f"at most {MAX_SUMMARY_CODES} codes per request, got {len(wanted)}")
    for c in wanted:
        _check_code(c)
    return wanted


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _dec(v) -> Optional[Decimal]:
    if v is None or v == "":
        return None
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _db(v):
    """A Decimal as a plain string for binding (SQL Server converts it to DECIMAL exactly)."""
    return format(v, "f") if isinstance(v, Decimal) else v


def _ph(n: int) -> str:
    return ",".join("?" * n)


def _text_list(items, max_n: int, min_len: int = 1) -> list:
    out = []
    for s in items or []:
        s = " ".join(str(s or "").split())
        if len(s) >= min_len and s.casefold() not in {o.casefold() for o in out}:
            out.append(s)
    return out[:max_n]


# ── Pydantic models ───────────────────────────────────────────────────────────
class DevRun(BaseModel):
    project_code: str = Field(pattern=CODE_PATTERN)
    product_name: Optional[str] = Field(default=None, max_length=300)
    cas_number: Optional[str] = Field(default=None, max_length=50)
    key_cas: List[str] = Field(default_factory=list)
    reaction_terms: List[str] = Field(default_factory=list)
    route_text: Optional[str] = None

    @field_validator("product_name", "cas_number", "route_text")
    @classmethod
    def _optional_text(cls, v):
        return _blank_to_none(v)


class DevSave(DevRun):
    created_by: str = Field(max_length=200)

    @field_validator("created_by")
    @classmethod
    def _required(cls, v):
        v = (v or "").strip()
        if not v:
            raise ValueError("must not be empty")
        return v


class DevPatch(BaseModel):
    action: Literal["confirm", "reopen"]
    confirmed_type: Optional[Literal["Development", "Familiarization"]] = None
    confirmed_by: Optional[str] = Field(default=None, max_length=200)
    note: Optional[str] = None

    @field_validator("confirmed_by", "note")
    @classmethod
    def _optional_text(cls, v):
        return _blank_to_none(v)


class NormsLineIn(BaseModel):
    rm_name: Optional[str] = Field(default=None, max_length=300)
    cas_number: Optional[str] = Field(default=None, max_length=50)
    final_norm_kg_per_kg: Optional[float] = Field(default=None, ge=0)
    eln_mass_mg: Optional[float] = Field(default=None, ge=0)
    eln_volume_ml: Optional[float] = Field(default=None, ge=0)
    density_g_per_ml: Optional[float] = Field(default=None, gt=0)
    actual_kg: Optional[float] = Field(default=None, ge=0)
    actual_kg_source: Optional[Literal["ELN", "typed"]] = None

    @field_validator("rm_name", "cas_number")
    @classmethod
    def _optional_text(cls, v):
        return _blank_to_none(v)

    @model_validator(mode="after")
    def _named(self):
        if not (self.rm_name or self.cas_number):
            raise ValueError("a line needs rm_name or cas_number")
        if self.actual_kg_source == "typed" and self.actual_kg is None:
            raise ValueError("actual_kg_source 'typed' needs actual_kg")
        return self


class NormsBody(BaseModel):
    experiment_ids: List[int] = Field(default_factory=list, max_length=MAX_EXPERIMENTS)
    tolerance_pct: float = Field(default=10, ge=0, le=100)
    product_kg: Optional[float] = Field(default=None, gt=0)
    product_kg_source: Optional[Literal["ELN", "typed"]] = None
    lines: List[NormsLineIn] = Field(default_factory=list, max_length=MAX_LINES)

    @model_validator(mode="after")
    def _pkg(self):
        if self.product_kg is None:
            self.product_kg_source = None
        elif self.product_kg_source is None:
            self.product_kg_source = "typed"
        return self


class NormsCreate(NormsBody):
    project_code: str = Field(pattern=CODE_PATTERN)
    created_by: str = Field(max_length=200)

    @field_validator("created_by")
    @classmethod
    def _required(cls, v):
        v = (v or "").strip()
        if not v:
            raise ValueError("must not be empty")
        return v


class NormsPatch(BaseModel):
    action: Literal["finalise", "reopen"]
    finalised_by: Optional[str] = Field(default=None, max_length=200)

    @field_validator("finalised_by")
    @classmethod
    def _optional_text(cls, v):
        return _blank_to_none(v)


# ── Development check ─────────────────────────────────────────────────────────
EXP_JOIN = ("FROM eln_experiments e "
            "JOIN eln_project_teams pt ON e.project_team_id = pt.project_team_id "
            "JOIN eln_projects p ON pt.project_id = p.project_id ")
NOT_OWN = "COALESCE(p.project_code, '') <> ?"


def _group(rows: list, extra=None) -> list:
    """rows with project_code / project_title / exp_number_full -> one entry per project, first 5 experiments."""
    by = {}
    for r in rows:
        pc = r.get("project_code") or "(no code)"
        e = by.setdefault(pc, {"project_code": pc, "project_title": r.get("project_title"),
                               "experiment_count": 0, "experiments": [], "_seen": set()})
        x = r.get("exp_number_full")
        if x and x not in e["_seen"]:
            e["_seen"].add(x)
            e["experiment_count"] += 1
            if len(e["experiments"]) < FIRST_EXPERIMENTS:
                e["experiments"].append(x)
        if extra:
            extra(e, r)
    out = []
    for e in by.values():
        e.pop("_seen")
        out.append(e)
    return sorted(out, key=lambda e: (-e["experiment_count"], e["project_code"]))


def _layer_same_product(cur, req: DevRun) -> dict:
    hits = {}

    def add(pc, title, why, exps=()):
        h = hits.setdefault(pc, {"project_code": pc, "project_title": title, "matched_by": [], "experiments": []})
        if why not in h["matched_by"]:
            h["matched_by"].append(why)
        for x in exps:
            if x and x not in h["experiments"] and len(h["experiments"]) < FIRST_EXPERIMENTS:
                h["experiments"].append(x)

    if req.cas_number:
        cur.execute("SELECT p.project_code, p.title AS project_title FROM eln_projects p "
                    "WHERE p.cas_number = ? AND " + NOT_OWN, req.cas_number, req.project_code)
        for r in _rows_to_dicts(cur):
            add(r["project_code"] or "(no code)", r["project_title"], "CAS")
    name = req.product_name or ""
    name_used = len(name) >= MIN_NAME_LEN
    if name_used:
        kw = f"%{name}%"
        cur.execute("SELECT p.project_code, p.title AS project_title FROM eln_projects p "
                    "WHERE (p.title LIKE ? OR p.generic_name LIKE ?) AND " + NOT_OWN, kw, kw, req.project_code)
        for r in _rows_to_dicts(cur):
            add(r["project_code"] or "(no code)", r["project_title"], "project name")
        cur.execute("SELECT p.project_code, p.title AS project_title, e.exp_number_full "
                    "FROM eln_experiment_products ep JOIN eln_experiments e ON ep.experiment_id = e.experiment_id "
                    "JOIN eln_project_teams pt ON e.project_team_id = pt.project_team_id "
                    "JOIN eln_projects p ON pt.project_id = p.project_id "
                    "WHERE ep.product_name LIKE ? AND " + NOT_OWN, kw, req.project_code)
        for r in _rows_to_dicts(cur):
            add(r["project_code"] or "(no code)", r["project_title"], "product name", [r["exp_number_full"]])
    projects = sorted(hits.values(), key=lambda h: h["project_code"])
    note = None if name_used or not name else f"product name shorter than {MIN_NAME_LEN} characters: CAS match only"
    return {"projects": projects, "count": len(projects), "note": note}


def _layer_starting_materials(cur, req: DevRun, key_cas: list) -> dict:
    if not key_cas:
        return {"projects": [], "count": 0, "common": [], "total_projects": None}
    cur.execute("SELECT COUNT(*) FROM eln_projects")
    total = int(cur.fetchone()[0] or 0)
    cur.execute("SELECT m.cas_number, p.project_code, p.title AS project_title, e.exp_number_full, pt.project_id "
                "FROM eln_experiment_materials m JOIN eln_experiments e ON m.experiment_id = e.experiment_id "
                "JOIN eln_project_teams pt ON e.project_team_id = pt.project_team_id "
                "JOIN eln_projects p ON pt.project_id = p.project_id "
                "WHERE m.is_active = 1 AND m.cas_number IN (" + _ph(len(key_cas)) + ")", *key_cas)
    rows = _rows_to_dicts(cur)
    used_by = {c: set() for c in key_cas}
    for r in rows:
        used_by.setdefault(r["cas_number"], set()).add(r["project_id"])
    common = []
    for c in key_cas:
        n = len(used_by.get(c, ()))
        if total and Decimal(n) / Decimal(total) > COMMON_SHARE:
            common.append({"cas_number": c, "projects_using": n, "total_projects": total,
                           "share_pct": float((Decimal(n) * 100 / Decimal(total)).quantize(Decimal("0.1")))})
    common_cas = {c["cas_number"] for c in common}

    def cas_of(e, r):
        e.setdefault("cas_matched", [])
        if r["cas_number"] not in e["cas_matched"]:
            e["cas_matched"].append(r["cas_number"])

    kept = [r for r in rows if r["cas_number"] not in common_cas and (r["project_code"] or "") != req.project_code]
    projects = _group(kept, cas_of)
    return {"projects": projects, "count": len(projects), "common": common, "total_projects": total}


def _layer_keywords(cur, req: DevRun, terms: list) -> list:
    out = []
    for t in terms:
        kw = f"%{t}%"
        cur.execute(
            "SELECT e.experiment_id, e.exp_number_full, e.created_date, p.project_code, p.title AS project_title "
            + EXP_JOIN + "WHERE (e.objective LIKE ? OR e.conclusion LIKE ?) AND " + NOT_OWN + " "
            "UNION "
            "SELECT e.experiment_id, e.exp_number_full, e.created_date, p.project_code, p.title AS project_title "
            "FROM eln_experiment_procedure pr JOIN eln_experiments e ON pr.experiment_id = e.experiment_id "
            "JOIN eln_project_teams pt ON e.project_team_id = pt.project_team_id "
            "JOIN eln_projects p ON pt.project_id = p.project_id "
            "WHERE pr.observations LIKE ? AND " + NOT_OWN + " "
            "UNION "
            "SELECT e.experiment_id, e.exp_number_full, e.created_date, p.project_code, p.title AS project_title "
            "FROM eln_experiment_materials m JOIN eln_experiments e ON m.experiment_id = e.experiment_id "
            "JOIN eln_project_teams pt ON e.project_team_id = pt.project_team_id "
            "JOIN eln_projects p ON pt.project_id = p.project_id "
            "WHERE m.raw_material_name LIKE ? AND " + NOT_OWN + " "
            "ORDER BY created_date DESC OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY",
            kw, kw, req.project_code, kw, req.project_code, kw, req.project_code, TERM_ROWS)
        projects = _group(_rows_to_dicts(cur))
        out.append({"term": t, "projects": projects, "count": len(projects)})
    return out


def _layer_semantic(req: DevRun, terms: list) -> dict:
    query = " ".join(x for x in [req.route_text or ""] + terms if x).strip()
    if not query:
        return {"query": "", "hits": [], "strong_count": 0, "note": "no route text or reaction terms"}
    try:
        raw = _search(query, SEARCH_TOP)
    except Exception as e:  # the check still runs: the suggestion does not depend on this layer
        return {"query": query, "hits": [], "strong_count": 0, "error": f"AI Search unavailable: {e}"}
    hits = []
    for h in raw:
        if (h.get("project_code") or "") == req.project_code:
            continue
        score = h.get("reranker_score")
        hits.append({**h, "strong": score is not None and float(score) >= STRONG_SCORE})
    return {"query": query, "hits": hits, "strong_count": sum(1 for h in hits if h["strong"])}


def run_dev_check(cur, req: DevRun) -> dict:
    key_cas = _text_list(req.key_cas, MAX_KEY_CAS)
    terms = _text_list(req.reaction_terms, MAX_TERMS, MIN_TERM_LEN)
    same = _layer_same_product(cur, req)
    shared = _layer_starting_materials(cur, req, key_cas)
    keywords = _layer_keywords(cur, req, terms)
    semantic = _layer_semantic(req, terms)
    similar = ({p["project_code"] for p in shared["projects"]}
               | {p["project_code"] for k in keywords for p in k["projects"]}
               | {h["project_code"] for h in semantic["hits"] if h["strong"] and h.get("project_code")})
    return {
        "project_code": req.project_code,
        "inputs": {"product_name": req.product_name, "cas_number": req.cas_number, "key_cas": key_cas,
                   "reaction_terms": terms, "route_text": req.route_text},
        "same_product": same,
        "shared_starting_materials": shared,
        "same_reaction_type": {"keywords": keywords, "semantic": semantic},
        "suggestion": "Familiarization" if same["count"] else "Development",
        "similar_chemistry": len(similar),
    }


@router.post("/api/sg/dev-check/run")
def dev_check_run(req: DevRun):
    conn = _get_conn()
    try:
        return run_dev_check(conn.cursor(), req)
    finally:
        conn.close()


@router.get("/api/sg/dev-check/prefill/{project_code}")
def dev_check_prefill(project_code: str):
    _check_code(project_code)
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT title, generic_name, cas_number FROM eln_projects WHERE project_code = ?", project_code)
        rows = _rows_to_dicts(cur)
        if not rows:
            return {"project_code": project_code, "in_eln": False, "product_name": "", "cas_number": "",
                    "key_cas": []}
        p = rows[0]
        cur.execute("SELECT m.cas_number, m.raw_material_name " + "FROM eln_experiment_materials m "
                    "JOIN eln_experiments e ON m.experiment_id = e.experiment_id "
                    "JOIN eln_project_teams pt ON e.project_team_id = pt.project_team_id "
                    "JOIN eln_projects p ON pt.project_id = p.project_id "
                    "WHERE p.project_code = ? AND m.is_active = 1 AND m.is_limiting_agent = 1 "
                    "AND m.cas_number IS NOT NULL", project_code)
        key = []
        for r in _rows_to_dicts(cur):
            c = (r["cas_number"] or "").strip()
            if c and c not in [k["cas_number"] for k in key]:
                key.append({"cas_number": c, "name": r["raw_material_name"]})
        return {"project_code": project_code, "in_eln": True,
                "product_name": (p.get("generic_name") or p.get("title") or "").strip(),
                "cas_number": (p.get("cas_number") or "").strip(),
                "key_cas": [k["cas_number"] for k in key], "key_cas_names": key}
    finally:
        conn.close()


DEV_COLS = ("check_id, project_code, product_name, cas_number, key_cas, reaction_terms, route_text, suggestion, "
            "evidence_json, confirmed_type, confirmed_by, confirmed_at, note, created_by, created_at")


def _dev_rows(rows):
    out = _clean(rows)
    for r in out:
        for k in ("key_cas", "reaction_terms"):
            r[k] = [x for x in (r.get(k) or "").split(",") if x]
        ev = r.pop("evidence_json", None)
        r["evidence"] = json.loads(ev) if ev else None
    return out


def _fetch_dev(cur, check_id: int) -> dict:
    cur.execute("SELECT " + DEV_COLS + " FROM sg_dev_check WHERE check_id = ? AND is_deleted = 0", check_id)
    rows = _dev_rows(_rows_to_dicts(cur))
    if not rows:
        raise HTTPException(404, detail=f"development check {check_id} not found")
    return rows[0]


@router.get("/api/sg/dev-check/summary")
def dev_check_summary(codes: str = Query(..., description="Comma-separated project codes, at most 100")):
    wanted = _codes(codes)
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT check_id, project_code, confirmed_type, confirmed_by, confirmed_at FROM sg_dev_check "
                    "WHERE is_deleted = 0 AND confirmed_type IS NOT NULL AND project_code IN (" + _ph(len(wanted))
                    + ") ORDER BY check_id", *wanted)
        latest = {}
        for r in _clean(_rows_to_dicts(cur)):
            latest[r["project_code"]] = r          # ascending check_id: the last one wins
    finally:
        conn.close()
    return {"projects": [{"project_code": c,
                          "confirmed_type": latest[c]["confirmed_type"] if c in latest else None,
                          "confirmed_by": latest[c]["confirmed_by"] if c in latest else None,
                          "confirmed_at": latest[c]["confirmed_at"] if c in latest else None,
                          "check_id": latest[c]["check_id"] if c in latest else None} for c in wanted]}


@router.get("/api/sg/dev-check/{project_code}")
def dev_check_list(project_code: str):
    _check_code(project_code)
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT " + DEV_COLS + " FROM sg_dev_check WHERE project_code = ? AND is_deleted = 0 "
                    "ORDER BY check_id DESC", project_code)
        rows = _dev_rows(_rows_to_dicts(cur))
    finally:
        conn.close()
    history = [{k: v for k, v in r.items() if k != "evidence"} for r in rows[1:]]
    return {"project_code": project_code, "latest": rows[0] if rows else None, "history": history}


@router.post("/api/sg/dev-check", status_code=201)
def dev_check_save(req: DevSave):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        res = run_dev_check(cur, req)
        inp = res["inputs"]
        cur.execute(
            "INSERT INTO sg_dev_check (project_code, product_name, cas_number, key_cas, reaction_terms, route_text, "
            "suggestion, evidence_json, created_by) OUTPUT INSERTED.check_id VALUES (?,?,?,?,?,?,?,?,?)",
            req.project_code, inp["product_name"], inp["cas_number"], ",".join(inp["key_cas"]) or None,
            ",".join(inp["reaction_terms"]) or None, inp["route_text"], res["suggestion"], json.dumps(res),
            req.created_by)
        check_id = cur.fetchone()[0]
        conn.commit()
        return _fetch_dev(cur, check_id)
    finally:
        conn.close()


@router.patch("/api/sg/dev-check/{check_id}")
def dev_check_patch(check_id: int, req: DevPatch):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        row = _fetch_dev(cur, check_id)
        if req.action == "confirm":
            if row["confirmed_type"]:
                raise HTTPException(400, detail="check is already confirmed: reopen it first")
            if not req.confirmed_type or not req.confirmed_by:
                raise HTTPException(400, detail="confirm needs confirmed_type and confirmed_by")
            cur.execute("UPDATE sg_dev_check SET confirmed_type = ?, confirmed_by = ?, confirmed_at = SYSUTCDATETIME(), "
                        "note = ? WHERE check_id = ? AND is_deleted = 0",
                        req.confirmed_type, req.confirmed_by, req.note, check_id)
        else:
            if not row["confirmed_type"]:
                raise HTTPException(400, detail="check is not confirmed")
            cur.execute("UPDATE sg_dev_check SET confirmed_type = NULL, confirmed_by = NULL, confirmed_at = NULL "
                        "WHERE check_id = ? AND is_deleted = 0", check_id)
        conn.commit()
        return _fetch_dev(cur, check_id)
    finally:
        conn.close()


# ── Norms check ───────────────────────────────────────────────────────────────
def compute_line(line: dict, product_kg, tolerance_pct) -> dict:
    """The server's figures for one norms line (every save). Returns the line with actual_kg, actual_kg_source,
    actual_kg_per_kg, deviation_pct, within_tolerance and `missing` (empty = complete)."""
    norm = _dec(line.get("final_norm_kg_per_kg"))
    mass = _dec(line.get("eln_mass_mg"))
    vol = _dec(line.get("eln_volume_ml"))
    dens = _dec(line.get("density_g_per_ml"))
    pkg = _dec(product_kg)
    tol = _dec(tolerance_pct)
    missing = []
    if line.get("actual_kg_source") == "typed" and line.get("actual_kg") is not None:
        actual, src = _dec(line["actual_kg"]), "typed"
    elif mass is not None:
        actual, src = mass / Decimal(1_000_000), "ELN"
    elif vol is not None and dens is not None:
        actual, src = vol * dens / Decimal(1000), "ELN"   # mL x g/mL = g; / 1000 = kg
    else:
        actual, src = None, None
        missing.append("density" if vol is not None else "actual kg (ELN mass, volume + density, or typed)")
    if norm is None or norm == 0:
        missing.append("final norm")
    if pkg is None or pkg <= 0:
        missing.append("product kg")
    kpk = dev = within = None
    if actual is not None and pkg is not None and pkg > 0:
        kpk = actual / pkg
        if norm:
            dev = ((kpk - norm) / norm * 100).quantize(PCT_Q, rounding=ROUND_HALF_UP)
            within = abs(dev) <= tol
    return {**line,
            "actual_kg": actual.quantize(KG_Q, rounding=ROUND_HALF_UP) if actual is not None else None,
            "actual_kg_source": src,
            "actual_kg_per_kg": kpk.quantize(KG_Q, rounding=ROUND_HALF_UP) if kpk is not None else None,
            "deviation_pct": dev, "within_tolerance": within, "missing": missing, "incomplete": bool(missing)}


LINE_COLS = ("line_id, check_id, rm_name, cas_number, final_norm_kg_per_kg, eln_mass_mg, eln_volume_ml, "
             "density_g_per_ml, actual_kg, actual_kg_source, actual_kg_per_kg, deviation_pct, within_tolerance")
NORMS_COLS = ("check_id, project_code, experiment_ids, tolerance_pct, status, result, product_kg, product_kg_source, "
              "created_by, created_at, updated_at, finalised_by, finalised_at")


def _fetch_norms(cur, check_id: int, lines: bool = True) -> dict:
    cur.execute("SELECT " + NORMS_COLS + " FROM sg_norms_check WHERE check_id = ? AND is_deleted = 0", check_id)
    rows = _clean(_rows_to_dicts(cur))
    if not rows:
        raise HTTPException(404, detail=f"norms check {check_id} not found")
    h = rows[0]
    h["experiment_ids"] = [int(x) for x in (h.get("experiment_ids") or "").split(",") if x.strip()]
    if lines:
        cur.execute("SELECT " + LINE_COLS + " FROM sg_norms_line WHERE check_id = ? ORDER BY line_id", check_id)
        out = []
        for ln in _clean(_rows_to_dicts(cur)):
            if ln.get("within_tolerance") is not None:
                ln["within_tolerance"] = bool(ln["within_tolerance"])
            # `missing` is recomputed from the stored inputs (it is not a column)
            ln["missing"] = compute_line(ln, h["product_kg"], h["tolerance_pct"])["missing"]
            ln["incomplete"] = bool(ln["missing"])
            out.append(ln)
        h["lines"] = out
        h["incomplete_lines"] = sum(1 for ln in out if ln["incomplete"])
    return h


def _save_lines(cur, check_id: int, body: NormsBody) -> None:
    cur.execute("DELETE FROM sg_norms_line WHERE check_id = ?", check_id)
    for ln in body.lines:
        c = compute_line(ln.model_dump(), body.product_kg, body.tolerance_pct)
        cur.execute(
            "INSERT INTO sg_norms_line (check_id, rm_name, cas_number, final_norm_kg_per_kg, eln_mass_mg, "
            "eln_volume_ml, density_g_per_ml, actual_kg, actual_kg_source, actual_kg_per_kg, deviation_pct, "
            "within_tolerance) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            check_id, ln.rm_name, ln.cas_number, *[_db(_dec(getattr(ln, k))) for k in (
                "final_norm_kg_per_kg", "eln_mass_mg", "eln_volume_ml", "density_g_per_ml")],
            _db(c["actual_kg"]), c["actual_kg_source"], _db(c["actual_kg_per_kg"]), _db(c["deviation_pct"]),
            None if c["within_tolerance"] is None else (1 if c["within_tolerance"] else 0))


def _project_experiments(cur, project_code: str, ids: list) -> dict:
    """experiment_id -> exp_number_full for the ids that belong to the project; 400 for any other id."""
    if not ids:
        return {}
    cur.execute("SELECT e.experiment_id, e.exp_number_full " + EXP_JOIN
                + "WHERE p.project_code = ? AND e.experiment_id IN (" + _ph(len(ids)) + ")", project_code, *ids)
    found = {int(r["experiment_id"]): r["exp_number_full"] for r in _rows_to_dicts(cur)}
    other = [i for i in ids if i not in found]
    if other:
        raise HTTPException(400, detail=f"experiment(s) {other} are not experiments of {project_code}")
    return found


def _ids(experiments: str) -> list:
    out = []
    for x in (experiments or "").split(","):
        x = x.strip()
        if not x:
            continue
        if not x.isdigit():
            raise HTTPException(400, detail=f"invalid experiment id {x!r}")
        if int(x) not in out:
            out.append(int(x))
    if len(out) > MAX_EXPERIMENTS:
        raise HTTPException(400, detail=f"at most {MAX_EXPERIMENTS} experiments, got {len(out)}")
    return out


@router.get("/api/sg/norms/candidates/{project_code}")
def norms_candidates(project_code: str, experiments: str = Query(..., description="Comma-separated experiment ids")):
    _check_code(project_code)
    ids = _ids(experiments)
    if not ids:
        raise HTTPException(400, detail="experiments is empty")
    conn = _get_conn()
    try:
        cur = conn.cursor()
        names = _project_experiments(cur, project_code, ids)
        cur.execute("SELECT experiment_id, raw_material_name, cas_number, quantity, unit "
                    "FROM eln_experiment_materials WHERE is_active = 1 AND experiment_id IN (" + _ph(len(ids)) + ") "
                    "ORDER BY experiment_id, raw_material_id", *ids)
        mats = _rows_to_dicts(cur)
        cur.execute("SELECT experiment_id, product_name, dry_wt FROM eln_experiment_products "
                    "WHERE is_active = 1 AND experiment_id IN (" + _ph(len(ids)) + ") "
                    "ORDER BY experiment_id, reaction_product_id", *ids)
        prods = _rows_to_dicts(cur)
    finally:
        conn.close()

    groups, skipped = {}, 0
    for m in mats:
        cas = (m.get("cas_number") or "").strip()
        name = " ".join(str(m.get("raw_material_name") or "").split())
        key = ("cas", cas) if cas else ("name", name.casefold())
        g = groups.setdefault(key, {"rm_name": name or None, "cas_number": cas or None, "names": [],
                                    "experiments": set(), "_mass": None, "_vol": None, "other_units": {}})
        if name and name not in g["names"]:
            g["names"].append(name)
        q = _dec(m.get("quantity"))
        if q is None or q <= 0:
            skipped += 1
            continue
        g["experiments"].add(int(m["experiment_id"]))
        kind = UNITS.get(m.get("unit"))
        if kind and kind[0] == "mass_mg":
            g["_mass"] = (g["_mass"] or Decimal(0)) + q * kind[1]
        elif kind and kind[0] == "volume_ul":
            g["_vol"] = (g["_vol"] or Decimal(0)) + q * kind[1]
        else:
            label = f"unit {m.get('unit')}"
            g["other_units"][label] = float(Decimal(str(g["other_units"].get(label, 0))) + q)
    rows = []
    for g in groups.values():
        rows.append({"rm_name": g["rm_name"], "cas_number": g["cas_number"], "names": g["names"],
                     "experiment_count": len(g["experiments"]),
                     "eln_mass_mg": float(g["_mass"]) if g["_mass"] is not None else None,
                     "eln_volume_ml": float(g["_vol"]) if g["_vol"] is not None else None,
                     "other_units": g["other_units"] or None})
    rows.sort(key=lambda r: ((r["rm_name"] or r["cas_number"] or "").casefold()))
    dry = [_dec(p.get("dry_wt")) for p in prods]
    dry = [d for d in dry if d is not None and d > 0]
    total_mg = sum(dry, Decimal(0)) if dry else None
    return {"project_code": project_code,
            "experiments": [{"experiment_id": i, "exp_number_full": names[i]} for i in ids],
            "materials": rows, "skipped_rows": skipped,
            "products": _clean(prods),
            "product_dry_wt_mg": float(total_mg) if total_mg is not None else None,
            "product_kg": float((total_mg / Decimal(1_000_000)).quantize(KG_Q)) if total_mg is not None else None,
            "units_note": "ELN unit 3 = mg; unit 6 = µL (shown as mL = quantity / 1000); other units need a "
                          "typed value"}


def _norms_text(ln: dict) -> str:
    def n(v):
        d = _dec(v)
        return "-" if d is None else format(d.normalize(), "f")
    dev = _dec(ln.get("deviation_pct"))
    return (f"{ln.get('rm_name') or ln.get('cas_number')}: norm {n(ln.get('final_norm_kg_per_kg'))}, "
            f"actual {n(ln.get('actual_kg_per_kg'))}, dev {dev:+.1f}% (out)")


@router.get("/api/sg/norms/summary")
def norms_summary(codes: str = Query(..., description="Comma-separated project codes, at most 100")):
    wanted = _codes(codes)
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT check_id, project_code FROM sg_norms_check WHERE is_deleted = 0 AND status = 'Final' "
                    "AND project_code IN (" + _ph(len(wanted)) + ") ORDER BY check_id", *wanted)
        latest = {}
        for r in _rows_to_dicts(cur):
            latest[r["project_code"]] = int(r["check_id"])
        checks = {pc: _fetch_norms(cur, cid) for pc, cid in latest.items()}
    finally:
        conn.close()
    out = []
    for c in wanted:
        h = checks.get(c)
        if not h:
            out.append({"project_code": c, "result": None, "finalised_at": None, "detail": None, "check_id": None})
            continue
        detail = "; ".join(_norms_text(ln) for ln in h["lines"] if ln.get("within_tolerance") is False)
        if len(detail) > DETAIL_MAX:
            detail = detail[:DETAIL_MAX - 1] + "…"
        out.append({"project_code": c, "result": h["result"], "finalised_at": h["finalised_at"],
                    "detail": detail, "check_id": h["check_id"]})
    return {"projects": out}


@router.get("/api/sg/norms/{project_code}")
def norms_list(project_code: str):
    _check_code(project_code)
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT check_id FROM sg_norms_check WHERE project_code = ? AND is_deleted = 0 "
                    "ORDER BY check_id DESC", project_code)
        ids = [int(r[0]) for r in cur.fetchall()]
        latest = _fetch_norms(cur, ids[0]) if ids else None
        history = [_fetch_norms(cur, i, lines=False) for i in ids[1:]]
    finally:
        conn.close()
    return {"project_code": project_code, "latest": latest, "history": history}


@router.post("/api/sg/norms", status_code=201)
def norms_create(req: NormsCreate):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        _project_experiments(cur, req.project_code, req.experiment_ids)
        cur.execute(
            "INSERT INTO sg_norms_check (project_code, experiment_ids, tolerance_pct, status, product_kg, "
            "product_kg_source, created_by) OUTPUT INSERTED.check_id VALUES (?,?,?,'Draft',?,?,?)",
            req.project_code, ",".join(str(i) for i in req.experiment_ids) or None, _db(_dec(req.tolerance_pct)),
            _db(_dec(req.product_kg)), req.product_kg_source, req.created_by)
        check_id = cur.fetchone()[0]
        _save_lines(cur, check_id, req)
        conn.commit()
        return _fetch_norms(cur, check_id)
    finally:
        conn.close()


@router.put("/api/sg/norms/{check_id}")
def norms_update(check_id: int, req: NormsBody):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        h = _fetch_norms(cur, check_id, lines=False)
        if h["status"] != "Draft":
            raise HTTPException(400, detail="check is Final: reopen it before editing")
        _project_experiments(cur, h["project_code"], req.experiment_ids)
        cur.execute("UPDATE sg_norms_check SET experiment_ids = ?, tolerance_pct = ?, product_kg = ?, "
                    "product_kg_source = ?, updated_at = SYSUTCDATETIME() WHERE check_id = ? AND is_deleted = 0",
                    ",".join(str(i) for i in req.experiment_ids) or None, _db(_dec(req.tolerance_pct)),
                    _db(_dec(req.product_kg)), req.product_kg_source, check_id)
        _save_lines(cur, check_id, req)
        conn.commit()
        return _fetch_norms(cur, check_id)
    finally:
        conn.close()


@router.patch("/api/sg/norms/{check_id}")
def norms_patch(check_id: int, req: NormsPatch):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        h = _fetch_norms(cur, check_id)
        if req.action == "finalise":
            if h["status"] != "Draft":
                raise HTTPException(400, detail="check is already Final")
            if not req.finalised_by:
                raise HTTPException(400, detail="finalise needs finalised_by")
            if not h["lines"]:
                raise HTTPException(400, detail="cannot finalise: the check has no lines")
            if h["product_kg"] is None:
                raise HTTPException(400, detail="cannot finalise: product kg is missing")
            if h["incomplete_lines"]:
                raise HTTPException(400, detail=f"cannot finalise: {h['incomplete_lines']} incomplete line(s)")
            result = "Pass" if all(ln["within_tolerance"] for ln in h["lines"]) else "Fail"
            cur.execute("UPDATE sg_norms_check SET status = 'Final', result = ?, finalised_by = ?, "
                        "finalised_at = SYSUTCDATETIME(), updated_at = SYSUTCDATETIME() "
                        "WHERE check_id = ? AND is_deleted = 0", result, req.finalised_by, check_id)
        else:
            if h["status"] != "Final":
                raise HTTPException(400, detail="check is already Draft")
            cur.execute("UPDATE sg_norms_check SET status = 'Draft', result = NULL, finalised_by = NULL, "
                        "finalised_at = NULL, updated_at = SYSUTCDATETIME() WHERE check_id = ? AND is_deleted = 0",
                        check_id)
        conn.commit()
        return _fetch_norms(cur, check_id)
    finally:
        conn.close()


# ── Process data ──────────────────────────────────────────────────────────────
NUM_RE = re.compile(r"(?<![\d.])-?\d+(?:\.\d+)?")   # "25-30" -> 25, 30 (a dash after a digit is a range)


def max_temperature(texts) -> Optional[float]:
    vals = [float(m) for t in texts for m in NUM_RE.findall(str(t or ""))]
    return max(vals) if vals else None


@router.get("/api/sg/process-data/{project_code}")
def process_data(project_code: str):
    _check_code(project_code)
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) " + EXP_JOIN + "WHERE p.project_code = ?", project_code)
        total = int(cur.fetchone()[0] or 0)
        cur.execute("SELECT e.experiment_id, e.exp_number_full, e.start_date, e.created_date, e.experiment_status "
                    + EXP_JOIN + "WHERE p.project_code = ? "
                    "ORDER BY e.created_date DESC, e.experiment_id DESC OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY",
                    project_code, PROCESS_ROWS)
        exps = _rows_to_dicts(cur)
        ids = [int(e["experiment_id"]) for e in exps]
        prods, procs = {}, {}
        if ids:
            cur.execute("SELECT experiment_id, product_name, dry_wt, crude_yield, purified_yield, purity, "
                        "e_factor_actual, atom_economy FROM eln_experiment_products "
                        "WHERE is_active = 1 AND experiment_id IN (" + _ph(len(ids)) + ") "
                        "ORDER BY experiment_id, reaction_product_id", *ids)
            for r in _rows_to_dicts(cur):
                prods.setdefault(int(r["experiment_id"]), r)        # the first product of the experiment
            cur.execute("SELECT experiment_id, temperature FROM eln_experiment_procedure "
                        "WHERE is_active = 1 AND is_header = 0 AND experiment_id IN (" + _ph(len(ids)) + ")", *ids)
            for r in _rows_to_dicts(cur):
                procs.setdefault(int(r["experiment_id"]), []).append(r["temperature"])
    finally:
        conn.close()

    rows = []
    for e in _clean(exps):
        i = int(e["experiment_id"])
        p = _clean([prods[i]])[0] if i in prods else {}
        steps = procs.get(i, [])
        rows.append({"experiment_id": i, "exp_number_full": e["exp_number_full"],
                     "date": e.get("start_date") or e.get("created_date"), "status": e.get("experiment_status"),
                     "product_name": p.get("product_name"), "dry_wt_mg": p.get("dry_wt"),
                     "crude_yield": p.get("crude_yield"), "purified_yield": p.get("purified_yield"),
                     "purity": p.get("purity"), "e_factor": p.get("e_factor_actual"),
                     "atom_economy": p.get("atom_economy"), "procedure_steps": len(steps),
                     "max_temperature": max_temperature(steps)})

    def has(k):
        return sum(1 for r in rows if r[k] not in (None, 0, ""))

    completeness = {"experiments": len(rows), "total_experiments": total, "truncated": total > len(rows),
                    "with_dry_weight": has("dry_wt_mg"),
                    "with_yield": sum(1 for r in rows if r["crude_yield"] or r["purified_yield"]),
                    "with_purity": has("purity"), "with_procedure_steps": has("procedure_steps")}
    return {"project_code": project_code, "completeness": completeness, "experiments": rows}


# TEMPORARY: remove after the B8 tables are created.
# One-shot migration for sql/SG_B8_checks.sql, same pattern as the B7 and AIE-407 endpoints: this App Service
# reaches ELNAnalytics and Cloud Shell does not. Runs exactly the five idempotent batches of that file (without
# USE / GO: the connection is already on ELNAnalytics); not a general SQL endpoint. Needs ?confirm=yes.
SG_B8_CREATE_DEV_CHECK = """
IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_dev_check')
BEGIN
    CREATE TABLE sg_dev_check (
        check_id         INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_dev_check PRIMARY KEY,
        project_code     NVARCHAR(20)  NOT NULL,
        product_name     NVARCHAR(300) NULL,
        cas_number       NVARCHAR(50)  NULL,
        key_cas          NVARCHAR(MAX) NULL,
        reaction_terms   NVARCHAR(MAX) NULL,
        route_text       NVARCHAR(MAX) NULL,
        suggestion       NVARCHAR(20)  NOT NULL
                         CONSTRAINT CK_sg_dev_check_suggestion CHECK (suggestion IN ('Development', 'Familiarization')),
        evidence_json    NVARCHAR(MAX) NULL,
        confirmed_type   NVARCHAR(20)  NULL
                         CONSTRAINT CK_sg_dev_check_confirmed CHECK (confirmed_type IN ('Development', 'Familiarization')),
        confirmed_by     NVARCHAR(200) NULL,
        confirmed_at     DATETIME2     NULL,
        note             NVARCHAR(MAX) NULL,
        created_by       NVARCHAR(200) NOT NULL,
        created_at       DATETIME2     NOT NULL CONSTRAINT DF_sg_dev_check_created DEFAULT SYSUTCDATETIME(),
        is_deleted       BIT           NOT NULL CONSTRAINT DF_sg_dev_check_deleted DEFAULT 0
    );
END
"""

SG_B8_CREATE_NORMS_CHECK = """
IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_norms_check')
BEGIN
    CREATE TABLE sg_norms_check (
        check_id          INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_norms_check PRIMARY KEY,
        project_code      NVARCHAR(20)   NOT NULL,
        experiment_ids    NVARCHAR(MAX)  NULL,
        tolerance_pct     DECIMAL(5,2)   NOT NULL CONSTRAINT DF_sg_norms_check_tol DEFAULT 10,
        status            NVARCHAR(10)   NOT NULL CONSTRAINT DF_sg_norms_check_status DEFAULT 'Draft'
                          CONSTRAINT CK_sg_norms_check_status CHECK (status IN ('Draft', 'Final')),
        result            NVARCHAR(10)   NULL
                          CONSTRAINT CK_sg_norms_check_result CHECK (result IN ('Pass', 'Fail')),
        product_kg        DECIMAL(18,6)  NULL,
        product_kg_source NVARCHAR(10)   NULL
                          CONSTRAINT CK_sg_norms_check_pkg_src CHECK (product_kg_source IN ('ELN', 'typed')),
        created_by        NVARCHAR(200)  NOT NULL,
        created_at        DATETIME2      NOT NULL CONSTRAINT DF_sg_norms_check_created DEFAULT SYSUTCDATETIME(),
        updated_at        DATETIME2      NULL,
        finalised_by      NVARCHAR(200)  NULL,
        finalised_at      DATETIME2      NULL,
        is_deleted        BIT            NOT NULL CONSTRAINT DF_sg_norms_check_deleted DEFAULT 0
    );
END
"""

SG_B8_CREATE_NORMS_LINE = """
IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_norms_line')
BEGIN
    CREATE TABLE sg_norms_line (
        line_id              INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_norms_line PRIMARY KEY,
        check_id             INT            NOT NULL
                             CONSTRAINT FK_sg_norms_line_check REFERENCES sg_norms_check (check_id),
        rm_name              NVARCHAR(300)  NULL,
        cas_number           NVARCHAR(50)   NULL,
        final_norm_kg_per_kg DECIMAL(18,6)  NULL,
        eln_mass_mg          DECIMAL(18,4)  NULL,
        eln_volume_ml        DECIMAL(18,4)  NULL,
        density_g_per_ml     DECIMAL(10,4)  NULL,
        actual_kg            DECIMAL(18,6)  NULL,
        actual_kg_source     NVARCHAR(10)   NULL
                             CONSTRAINT CK_sg_norms_line_src CHECK (actual_kg_source IN ('ELN', 'typed')),
        actual_kg_per_kg     DECIMAL(18,6)  NULL,
        deviation_pct        DECIMAL(18,4)  NULL,
        within_tolerance     BIT            NULL
    );
END
"""

SG_B8_INDEX_DEV_CHECK = """
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID('sg_dev_check') AND name = 'IX_sg_dev_check_project'
)
BEGIN
    CREATE INDEX IX_sg_dev_check_project ON sg_dev_check (project_code);
END
"""

SG_B8_INDEX_NORMS_CHECK = """
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID('sg_norms_check') AND name = 'IX_sg_norms_check_project'
)
BEGIN
    CREATE INDEX IX_sg_norms_check_project ON sg_norms_check (project_code);
END
"""

SG_B8_BATCHES = (SG_B8_CREATE_DEV_CHECK, SG_B8_CREATE_NORMS_CHECK, SG_B8_CREATE_NORMS_LINE, SG_B8_INDEX_DEV_CHECK, SG_B8_INDEX_NORMS_CHECK)
SG_B8_TABLES = ("sg_dev_check", "sg_norms_check", "sg_norms_line")
SG_B8_INDEXES = (("sg_dev_check", "IX_sg_dev_check_project"), ("sg_norms_check", "IX_sg_norms_check_project"))


@router.post("/api/dev/migrate/sg-b8")
def migrate_sg_b8(confirm: str = Query(default="")):
    if confirm != "yes":
        raise HTTPException(400, detail="Pass ?confirm=yes to run this migration.")
    conn = _get_conn()
    try:
        cur = conn.cursor()
        for batch in SG_B8_BATCHES:
            cur.execute(batch)
        conn.commit()
        tables = {}
        for t in SG_B8_TABLES:
            cur.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = ? "
                        "ORDER BY ORDINAL_POSITION", t)
            tables[t] = [row[0] for row in cur.fetchall()]
        indexes = {}
        for t, ix in SG_B8_INDEXES:
            cur.execute("SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(?) AND name = ?", t, ix)
            indexes[ix] = cur.fetchone() is not None
        return {"tables": {t: {"exists": bool(cols), "columns": cols} for t, cols in tables.items()},
                "indexes": indexes}
    except Exception as e:
        raise HTTPException(500, detail=str(e))
    finally:
        conn.close()
