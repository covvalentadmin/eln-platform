"""
routers/review.py — B7 process review log (PDR queries and demo-batch observations)

GET    /api/review/summary?codes=A,B  — counts per project (read by the stage-gate script, item P-3)
GET    /api/review/{project_code}     — entries (not deleted) + counts
POST   /api/review                    — create an entry
PATCH  /api/review/{review_id}        — action respond / close / reopen
DELETE /api/review/{review_id}        — soft delete
POST   /api/dev/migrate/sg-b7         — TEMPORARY one-shot table creation (remove after use)

Writes only to ELNAnalytics.sg_review_log (sql/SG_B7_review_log.sql). Never calls Clappia.
Sign-in as for /api/ai/notes: the dashboard sends the signed-in user's email (/.auth/me).
All SQL is parameterised; the table name is fixed.
"""

import os
import re
from datetime import datetime, date
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

router = APIRouter()

CODE_RE = re.compile(r"^[A-Z0-9]{4,12}$")
CODE_PATTERN = r"^[A-Z0-9]{4,12}$"
MAX_SUMMARY_CODES = 100
BIT_COLS = ("deviation", "rd_change_needed")

ENTRY_COLS = (
    "review_id, project_code, source, pdr_revision, step_no, step_text, entry, deviation, "
    "comments, next_step, rd_change_needed, rd_response, change_made, status, raised_by, "
    "answered_by, closed_by, created_at, updated_at, closed_at"
)


# ── DB helpers (local copies of the routers/report.py pattern) ────────────────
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
    return v


def _clean(rows):
    return [{k: _serialize(v) for k, v in row.items()} for row in rows]


def _rows_to_dicts(cur):
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _entries(rows):
    out = _clean(rows)
    for r in out:
        for col in BIT_COLS:
            if col in r and r[col] is not None:
                r[col] = bool(r[col])
    return out


def _check_code(code: str) -> str:
    if not CODE_RE.match(code or ""):
        raise HTTPException(400, detail=f"invalid project code {code!r}: expected 4-12 capital letters or digits")
    return code


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


# ── Pydantic models ───────────────────────────────────────────────────────────
class ReviewCreate(BaseModel):
    project_code: str = Field(pattern=CODE_PATTERN)
    source: Literal["PDR", "Demo batch"]
    pdr_revision: Optional[int] = Field(default=None, ge=0)
    step_no: Optional[int] = Field(default=None, ge=0)
    step_text: Optional[str] = Field(default=None, max_length=500)
    entry: str
    deviation: bool = False
    comments: Optional[str] = None
    next_step: Optional[str] = None
    raised_by: str = Field(max_length=200)

    @field_validator("entry", "raised_by")
    @classmethod
    def _required_text(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("step_text", "comments", "next_step")
    @classmethod
    def _optional_text(cls, v):
        return _blank_to_none(v)


class ReviewPatch(BaseModel):
    action: Literal["respond", "close", "reopen"]
    rd_response: Optional[str] = None
    change_made: Optional[str] = None
    rd_change_needed: Optional[bool] = None
    answered_by: Optional[str] = Field(default=None, max_length=200)
    closed_by: Optional[str] = Field(default=None, max_length=200)

    @field_validator("rd_response", "change_made", "answered_by", "closed_by")
    @classmethod
    def _optional_text(cls, v):
        return _blank_to_none(v)


# ── Routes ────────────────────────────────────────────────────────────────────
# /summary is declared before /{project_code} so "summary" is never read as a project code.
@router.get("/api/review/summary")
def review_summary(codes: str = Query(..., description="Comma-separated project codes, at most 100")):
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

    placeholders = ",".join("?" * len(wanted))
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT project_code, "
            "SUM(CASE WHEN status = 'Open' THEN 1 ELSE 0 END) AS open_count, "
            "SUM(CASE WHEN status = 'Closed' THEN 1 ELSE 0 END) AS closed_count, "
            "SUM(CASE WHEN status = 'Open' AND rd_change_needed = 1 THEN 1 ELSE 0 END) AS rd_change_open, "
            "MAX(pdr_revision) AS max_pdr_revision, "
            "MAX(COALESCE(updated_at, created_at)) AS last_updated "
            "FROM sg_review_log WHERE is_deleted = 0 AND project_code IN (" + placeholders + ") "
            "GROUP BY project_code",
            *wanted,
        )
        found = {r["project_code"]: r for r in _clean(_rows_to_dicts(cur))}
    finally:
        conn.close()

    rows = []
    for c in wanted:
        r = found.get(c)
        rows.append({
            "project_code": c,
            "open": int(r["open_count"] or 0) if r else 0,
            "closed": int(r["closed_count"] or 0) if r else 0,
            "rd_change_open": int(r["rd_change_open"] or 0) if r else 0,
            "max_pdr_revision": r["max_pdr_revision"] if r else None,
            "last_updated": r["last_updated"] if r else None,
        })
    return {"projects": rows}


@router.get("/api/review/{project_code}")
def list_review(project_code: str):
    _check_code(project_code)
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT " + ENTRY_COLS + " FROM sg_review_log "
            "WHERE project_code = ? AND is_deleted = 0 "
            "ORDER BY source, step_no, created_at, review_id",
            project_code,
        )
        entries = _entries(_rows_to_dicts(cur))
    finally:
        conn.close()
    counts = {
        "open": sum(1 for e in entries if e["status"] == "Open"),
        "closed": sum(1 for e in entries if e["status"] == "Closed"),
        "rd_change_open": sum(1 for e in entries if e["status"] == "Open" and e["rd_change_needed"]),
    }
    return {"project_code": project_code, "entries": entries, "counts": counts}


def _fetch_entry(cur, review_id: int):
    cur.execute(
        "SELECT " + ENTRY_COLS + " FROM sg_review_log WHERE review_id = ? AND is_deleted = 0",
        review_id,
    )
    rows = _entries(_rows_to_dicts(cur))
    if not rows:
        raise HTTPException(404, detail=f"review entry {review_id} not found")
    return rows[0]


@router.post("/api/review", status_code=201)
def create_review(req: ReviewCreate):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO sg_review_log (project_code, source, pdr_revision, step_no, step_text, entry, "
            "deviation, comments, next_step, raised_by) "
            "OUTPUT INSERTED.review_id VALUES (?,?,?,?,?,?,?,?,?,?)",
            req.project_code, req.source, req.pdr_revision, req.step_no, req.step_text, req.entry,
            1 if req.deviation else 0, req.comments, req.next_step, req.raised_by,
        )
        review_id = cur.fetchone()[0]
        conn.commit()
        return _fetch_entry(cur, review_id)
    finally:
        conn.close()


@router.patch("/api/review/{review_id}")
def patch_review(review_id: int, req: ReviewPatch):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur_entry = _fetch_entry(cur, review_id)
        status = cur_entry["status"]

        if req.action == "respond":
            if status != "Open":
                raise HTTPException(400, detail="entry is Closed: reopen it before responding")
            if not req.rd_response:
                raise HTTPException(400, detail="respond needs rd_response")
            if not req.answered_by:
                raise HTTPException(400, detail="respond needs answered_by")
            rd_change = cur_entry["rd_change_needed"] if req.rd_change_needed is None else req.rd_change_needed
            cur.execute(
                "UPDATE sg_review_log SET rd_response = ?, change_made = ?, rd_change_needed = ?, "
                "answered_by = ?, updated_at = SYSUTCDATETIME() WHERE review_id = ? AND is_deleted = 0",
                req.rd_response, req.change_made, 1 if rd_change else 0, req.answered_by, review_id,
            )
        elif req.action == "close":
            if status != "Open":
                raise HTTPException(400, detail="entry is already Closed")
            if not req.closed_by:
                raise HTTPException(400, detail="close needs closed_by")
            if not (cur_entry["rd_response"] or "").strip():
                raise HTTPException(400, detail="cannot close: R&D has not responded (rd_response is empty)")
            cur.execute(
                "UPDATE sg_review_log SET status = 'Closed', closed_by = ?, closed_at = SYSUTCDATETIME(), "
                "updated_at = SYSUTCDATETIME() WHERE review_id = ? AND is_deleted = 0",
                req.closed_by, review_id,
            )
        else:  # reopen
            if status != "Closed":
                raise HTTPException(400, detail="entry is already Open")
            cur.execute(
                "UPDATE sg_review_log SET status = 'Open', closed_by = NULL, closed_at = NULL, "
                "updated_at = SYSUTCDATETIME() WHERE review_id = ? AND is_deleted = 0",
                review_id,
            )
        conn.commit()
        return _fetch_entry(cur, review_id)
    finally:
        conn.close()


# TEMPORARY: remove after the B7 table is created (24 Dec).
# One-shot migration for sql/SG_B7_review_log.sql, same pattern as the AIE-407 endpoint (22 Jul): this App
# Service reaches ELNAnalytics and Cloud Shell does not. Runs exactly the two idempotent batches of that file
# (without USE / GO: the connection is already on ELNAnalytics); not a general SQL endpoint. Needs ?confirm=yes.
SG_B7_CREATE_TABLE = """
IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_review_log')
BEGIN
    CREATE TABLE sg_review_log (
        review_id        INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_review_log PRIMARY KEY,
        project_code     NVARCHAR(20)  NOT NULL,
        source           NVARCHAR(20)  NOT NULL
                         CONSTRAINT CK_sg_review_log_source CHECK (source IN ('PDR', 'Demo batch')),
        pdr_revision     INT           NULL,
        step_no          INT           NULL,
        step_text        NVARCHAR(500) NULL,
        entry            NVARCHAR(MAX) NOT NULL,
        deviation        BIT           NOT NULL CONSTRAINT DF_sg_review_log_deviation DEFAULT 0,
        comments         NVARCHAR(MAX) NULL,
        next_step        NVARCHAR(MAX) NULL,
        rd_change_needed BIT           NOT NULL CONSTRAINT DF_sg_review_log_rd_change DEFAULT 0,
        rd_response      NVARCHAR(MAX) NULL,
        change_made      NVARCHAR(MAX) NULL,
        status           NVARCHAR(10)  NOT NULL CONSTRAINT DF_sg_review_log_status DEFAULT 'Open'
                         CONSTRAINT CK_sg_review_log_status CHECK (status IN ('Open', 'Closed')),
        raised_by        NVARCHAR(200) NOT NULL,
        answered_by      NVARCHAR(200) NULL,
        closed_by        NVARCHAR(200) NULL,
        created_at       DATETIME2     NOT NULL CONSTRAINT DF_sg_review_log_created DEFAULT SYSUTCDATETIME(),
        updated_at       DATETIME2     NULL,
        closed_at        DATETIME2     NULL,
        is_deleted       BIT           NOT NULL CONSTRAINT DF_sg_review_log_deleted DEFAULT 0
    );
END
"""

SG_B7_CREATE_INDEX = """
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID('sg_review_log') AND name = 'IX_sg_review_log_project_status'
)
BEGIN
    CREATE INDEX IX_sg_review_log_project_status ON sg_review_log (project_code, status);
END
"""


@router.post("/api/dev/migrate/sg-b7")
def migrate_sg_b7(confirm: str = Query(default="")):
    if confirm != "yes":
        raise HTTPException(400, detail="Pass ?confirm=yes to run this migration.")
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(SG_B7_CREATE_TABLE)
        cur.execute(SG_B7_CREATE_INDEX)
        conn.commit()
        cur.execute("SELECT 1 FROM sys.tables WHERE name = 'sg_review_log'")
        table_exists = cur.fetchone() is not None
        cur.execute(
            "SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID('sg_review_log') "
            "AND name = 'IX_sg_review_log_project_status'"
        )
        index_exists = cur.fetchone() is not None
        cur.execute(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = 'sg_review_log' ORDER BY ORDINAL_POSITION"
        )
        columns = [row[0] for row in cur.fetchall()]
        return {"table_exists": table_exists, "index_exists": index_exists, "columns": columns}
    except Exception as e:
        raise HTTPException(500, detail=str(e))
    finally:
        conn.close()


@router.delete("/api/review/{review_id}")
def delete_review(review_id: int):
    conn = _get_conn()
    try:
        cur = conn.cursor()
        _fetch_entry(cur, review_id)
        cur.execute(
            "UPDATE sg_review_log SET is_deleted = 1, updated_at = SYSUTCDATETIME() "
            "WHERE review_id = ? AND is_deleted = 0",
            review_id,
        )
        conn.commit()
        return {"review_id": review_id, "deleted": True}
    finally:
        conn.close()
