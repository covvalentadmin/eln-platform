"""B7 review log API (routers/review.py).

routers.review._get_conn is replaced by an in-memory SQLite database with the same columns, so the
router's real SQL (WHERE, ORDER BY, IN list, counts) runs without SQL Server. Three T-SQL bits are
translated: SYSUTCDATETIME(), OUTPUT INSERTED.<col> and BIT. main.py is read as text, not imported.
"""

import re
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import review

ROOT = Path(__file__).resolve().parent.parent
NOW = "STRFTIME('%Y-%m-%dT%H:%M:%f','now')"

SCHEMA = f"""
CREATE TABLE sg_review_log (
    review_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    project_code     TEXT NOT NULL,
    source           TEXT NOT NULL CHECK (source IN ('PDR', 'Demo batch')),
    pdr_revision     INTEGER NULL,
    step_no          INTEGER NULL,
    step_text        TEXT NULL,
    entry            TEXT NOT NULL,
    deviation        INTEGER NOT NULL DEFAULT 0,
    comments         TEXT NULL,
    next_step        TEXT NULL,
    rd_change_needed INTEGER NOT NULL DEFAULT 0,
    rd_response      TEXT NULL,
    change_made      TEXT NULL,
    status           TEXT NOT NULL DEFAULT 'Open' CHECK (status IN ('Open', 'Closed')),
    raised_by        TEXT NOT NULL,
    answered_by      TEXT NULL,
    closed_by        TEXT NULL,
    created_at       TEXT NOT NULL DEFAULT ({NOW}),
    updated_at       TEXT NULL,
    closed_at        TEXT NULL,
    is_deleted       INTEGER NOT NULL DEFAULT 0
)
"""


def tsql_to_sqlite(sql: str) -> str:
    sql = sql.replace("SYSUTCDATETIME()", NOW)
    sql = re.sub(r"OUTPUT INSERTED\.(\w+) VALUES (\(.*\))", r"VALUES \2 RETURNING \1", sql)
    return sql


class FakeCursor:
    def __init__(self, conn, log):
        self._cur = conn.cursor()
        self._log = log

    def execute(self, sql, *params):
        self._log.append((sql, params))
        self._cur.execute(tsql_to_sqlite(sql), params)
        return self

    @property
    def description(self):
        return self._cur.description

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()


class FakeConn:
    def __init__(self, db, log):
        self._db = db
        self._log = log

    def cursor(self):
        return FakeCursor(self._db, self._log)

    def commit(self):
        self._db.commit()

    def close(self):
        pass


class LoggedDb(sqlite3.Connection):
    """sqlite connection that also keeps the (T-SQL, params) the router sent."""
    sql_log: list


@pytest.fixture
def db(monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False, factory=LoggedDb)
    conn.execute(SCHEMA)
    conn.sql_log = []
    monkeypatch.setattr(review, "_get_conn", lambda: FakeConn(conn, conn.sql_log))
    yield conn
    conn.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(review.router)
    return TestClient(app)


USER = "aqeedat.kaur.sandhu@covvalent.com"
RD = "devendar.vanga@covvalent.com"


def add(client, **over):
    body = {"project_code": "O459E7", "source": "PDR", "pdr_revision": 1, "step_no": 1,
            "step_text": "Charge toluene", "entry": "Why 10 vol?", "raised_by": USER}
    body.update(over)
    return client.post("/api/review", json=body)


def respond(client, rid, **over):
    body = {"action": "respond", "rd_response": "Needed for solubility", "change_made": "",
            "rd_change_needed": False, "answered_by": RD}
    body.update(over)
    return client.patch(f"/api/review/{rid}", json=body)


def close(client, rid, by=USER):
    return client.patch(f"/api/review/{rid}", json={"action": "close", "closed_by": by})


# ── create ────────────────────────────────────────────────────────────────────
def test_create_returns_the_new_entry(client):
    r = add(client, deviation=True, comments="  ", next_step="Ask R&D")
    assert r.status_code == 201
    e = r.json()
    assert e["review_id"] == 1
    assert e["project_code"] == "O459E7" and e["source"] == "PDR" and e["pdr_revision"] == 1
    assert e["status"] == "Open" and e["deviation"] is True and e["rd_change_needed"] is False
    assert e["comments"] is None and e["next_step"] == "Ask R&D"
    assert e["raised_by"] == USER and e["created_at"] and e["closed_at"] is None


def test_create_demo_batch_without_step_fields(client):
    r = add(client, source="Demo batch", pdr_revision=None, step_no=None, step_text=None,
            entry="Exotherm to 42 C at addition")
    assert r.status_code == 201
    assert r.json()["source"] == "Demo batch" and r.json()["step_no"] is None


@pytest.mark.parametrize("source", ["Lab", "pdr", "", "Demo Batch"])
def test_invalid_source_is_422(client, db, source):
    assert add(client, source=source).status_code == 422
    assert db.execute("SELECT COUNT(*) FROM sg_review_log").fetchone()[0] == 0


@pytest.mark.parametrize("code", ["o459e7", "O45", "O459E7O459E7X", "O459-E7", "O459 E7", ""])
def test_invalid_project_code_is_422(client, db, code):
    assert add(client, project_code=code).status_code == 422
    assert db.execute("SELECT COUNT(*) FROM sg_review_log").fetchone()[0] == 0


@pytest.mark.parametrize("field", ["entry", "raised_by"])
def test_entry_and_raised_by_are_required(client, field):
    assert add(client, **{field: "   "}).status_code == 422
    body = {"project_code": "O459E7", "source": "PDR", "entry": "x", "raised_by": USER}
    del body[field]
    assert client.post("/api/review", json=body).status_code == 422


def test_step_text_longer_than_500_is_422(client):
    assert add(client, step_text="x" * 501).status_code == 422


# ── list ──────────────────────────────────────────────────────────────────────
def test_list_orders_by_source_step_and_time_with_counts(client):
    add(client, source="PDR", step_no=3, entry="q3")
    add(client, source="Demo batch", step_no=2, entry="d2")
    add(client, source="PDR", step_no=1, entry="q1")
    add(client, source="Demo batch", step_no=1, entry="d1")
    add(client, project_code="P023E2", entry="other project")
    rid = add(client, source="PDR", step_no=1, entry="q1b").json()["review_id"]
    respond(client, rid, rd_change_needed=True)

    body = client.get("/api/review/O459E7").json()
    assert [e["entry"] for e in body["entries"]] == ["d1", "d2", "q1", "q1b", "q3"]
    assert body["counts"] == {"open": 5, "closed": 0, "rd_change_open": 1}
    assert all(e["project_code"] == "O459E7" for e in body["entries"])
    assert "is_deleted" not in body["entries"][0]


def test_list_empty_project(client):
    assert client.get("/api/review/H000E03").json() == {
        "project_code": "H000E03", "entries": [], "counts": {"open": 0, "closed": 0, "rd_change_open": 0}}


def test_list_invalid_code_is_400(client):
    assert client.get("/api/review/o459e7").status_code == 400


# ── respond / close / reopen ──────────────────────────────────────────────────
def test_respond_sets_the_rd_fields(client):
    rid = add(client).json()["review_id"]
    r = respond(client, rid, change_made="Reduced to 8 vol", rd_change_needed=True)
    assert r.status_code == 200
    e = r.json()
    assert e["rd_response"] == "Needed for solubility" and e["change_made"] == "Reduced to 8 vol"
    assert e["rd_change_needed"] is True and e["answered_by"] == RD
    assert e["updated_at"] and e["status"] == "Open"


def test_respond_needs_rd_response_and_answered_by(client):
    rid = add(client).json()["review_id"]
    assert respond(client, rid, rd_response="  ").status_code == 400
    assert respond(client, rid, answered_by=None).status_code == 400


def test_respond_without_rd_change_needed_keeps_the_stored_value(client):
    rid = add(client).json()["review_id"]
    respond(client, rid, rd_change_needed=True)
    r = client.patch(f"/api/review/{rid}", json={"action": "respond", "rd_response": "Updated", "answered_by": RD})
    assert r.json()["rd_change_needed"] is True and r.json()["rd_response"] == "Updated"


def test_close_is_refused_without_rd_response(client, db):
    rid = add(client).json()["review_id"]
    r = close(client, rid)
    assert r.status_code == 400 and "rd_response" in r.json()["detail"]
    assert db.execute("SELECT status, closed_at FROM sg_review_log").fetchone() == ("Open", None)


def test_close_needs_closed_by(client):
    rid = add(client).json()["review_id"]
    respond(client, rid)
    assert client.patch(f"/api/review/{rid}", json={"action": "close"}).status_code == 400


def test_close(client):
    rid = add(client).json()["review_id"]
    respond(client, rid)
    r = close(client, rid)
    assert r.status_code == 200
    e = r.json()
    assert e["status"] == "Closed" and e["closed_by"] == USER and e["closed_at"] and e["updated_at"]
    assert client.get("/api/review/O459E7").json()["counts"] == {"open": 0, "closed": 1, "rd_change_open": 0}


def test_reopen_clears_closed_fields(client):
    rid = add(client).json()["review_id"]
    respond(client, rid)
    close(client, rid)
    r = client.patch(f"/api/review/{rid}", json={"action": "reopen"})
    assert r.status_code == 200
    e = r.json()
    assert e["status"] == "Open" and e["closed_by"] is None and e["closed_at"] is None
    assert e["rd_response"] == "Needed for solubility"   # the answer is kept


def test_state_rules(client):
    rid = add(client).json()["review_id"]
    assert client.patch(f"/api/review/{rid}", json={"action": "reopen"}).status_code == 400  # already Open
    respond(client, rid)
    close(client, rid)
    assert close(client, rid).status_code == 400                                              # already Closed
    assert respond(client, rid).status_code == 400                                            # reopen first


def test_patch_unknown_action_is_422(client):
    rid = add(client).json()["review_id"]
    assert client.patch(f"/api/review/{rid}", json={"action": "approve"}).status_code == 422


def test_patch_and_delete_unknown_id_are_404(client):
    assert respond(client, 99).status_code == 404
    assert client.delete("/api/review/99").status_code == 404


# ── delete ────────────────────────────────────────────────────────────────────
def test_soft_delete(client, db):
    rid = add(client).json()["review_id"]
    keep = add(client, entry="keep").json()["review_id"]
    r = client.delete(f"/api/review/{rid}")
    assert r.status_code == 200 and r.json() == {"review_id": rid, "deleted": True}
    assert db.execute("SELECT is_deleted FROM sg_review_log WHERE review_id = ?", (rid,)).fetchone() == (1,)
    body = client.get("/api/review/O459E7").json()
    assert [e["review_id"] for e in body["entries"]] == [keep]
    assert client.delete(f"/api/review/{rid}").status_code == 404
    assert close(client, rid).status_code == 404


# ── summary ───────────────────────────────────────────────────────────────────
def test_summary_for_codes_with_and_without_entries(client):
    a = add(client, pdr_revision=1).json()["review_id"]
    b = add(client, pdr_revision=2).json()["review_id"]
    add(client, source="Demo batch", pdr_revision=None, step_no=1)
    respond(client, a)
    close(client, a)
    respond(client, b, rd_change_needed=True)
    gone = add(client, project_code="P023E2", pdr_revision=7).json()["review_id"]
    client.delete(f"/api/review/{gone}")

    r = client.get("/api/review/summary", params={"codes": "O459E7, H000E03,P023E2,O459E7"})
    assert r.status_code == 200
    rows = r.json()["projects"]
    assert [x["project_code"] for x in rows] == ["O459E7", "H000E03", "P023E2"]
    o = rows[0]
    assert (o["open"], o["closed"], o["rd_change_open"], o["max_pdr_revision"]) == (2, 1, 1, 2)
    assert o["last_updated"]
    for empty in rows[1:]:   # no entries, or only deleted ones
        assert empty == {"project_code": empty["project_code"], "open": 0, "closed": 0,
                         "rd_change_open": 0, "max_pdr_revision": None, "last_updated": None}


def test_summary_route_is_not_captured_as_a_project_code(client):
    r = client.get("/api/review/summary", params={"codes": "O459E7"})
    assert r.status_code == 200 and "projects" in r.json()


def test_summary_uses_a_parameterised_in_list(client, db):
    client.get("/api/review/summary", params={"codes": "O459E7,P023E2,H000E03"})
    sql, params = db.sql_log[-1]
    assert "IN (?,?,?)" in sql and params == ("O459E7", "P023E2", "H000E03")
    assert "O459E7" not in sql


def test_summary_more_than_100_codes_is_400(client):
    codes = ",".join(f"C{i:04d}" for i in range(101))
    r = client.get("/api/review/summary", params={"codes": codes})
    assert r.status_code == 400 and "100" in r.json()["detail"]
    ok = ",".join(f"C{i:04d}" for i in range(100))
    assert client.get("/api/review/summary", params={"codes": ok}).status_code == 200


@pytest.mark.parametrize("codes", ["O459E7,o459e7", "O459E7,X1", "O459E7;DROP", "", " , "])
def test_summary_invalid_or_empty_codes_are_400(client, codes):
    assert client.get("/api/review/summary", params={"codes": codes}).status_code == 400


def test_summary_without_codes_is_422(client):
    assert client.get("/api/review/summary").status_code == 422


# ── wiring and SQL hygiene ────────────────────────────────────────────────────
def test_main_includes_the_review_router():
    text = (ROOT / "main.py").read_text(encoding="utf-8")
    assert re.search(r"^from routers import .*\breview\b", text, re.M)
    assert "app.include_router(review.router)" in text


def test_summary_route_is_declared_before_the_project_route():
    paths = [r.path for r in review.router.routes]
    assert paths.index("/api/review/summary") < paths.index("/api/review/{project_code}")


def test_router_sql_has_no_f_strings_with_request_values():
    src = (ROOT / "routers" / "review.py").read_text(encoding="utf-8")
    for call in re.findall(r"cur\.execute\(\s*(.*?),\n", src, re.S):
        assert not call.lstrip().startswith(("f\"", "f'")), call
    assert "sg_review_log" in src and "{table" not in src


def test_review_module_needs_no_pyodbc_or_report_import():
    src = (ROOT / "routers" / "review.py").read_text(encoding="utf-8")
    assert "from routers.report" not in src and "import report" not in src
    assert not re.search(r"^import pyodbc", src, re.M)


# ── TEMPORARY migrate endpoint (remove with it) ───────────────────────────────
class MigrateCursor:
    def __init__(self, log):
        self.log = log
        self._last = ""

    def execute(self, sql, *params):
        self.log.append(("execute", sql))
        self._last = sql
        return self

    def fetchone(self):
        return (1,)

    def fetchall(self):
        assert "INFORMATION_SCHEMA.COLUMNS" in self._last
        return [("review_id",), ("project_code",), ("source",)]


class MigrateConn:
    def __init__(self):
        self.log = []

    def cursor(self):
        return MigrateCursor(self.log)

    def commit(self):
        self.log.append(("commit", None))

    def close(self):
        self.log.append(("close", None))


def collapse(sql: str) -> str:
    return " ".join(sql.split())


def sql_file_batches():
    """The IF NOT EXISTS batches of sql/SG_B7_review_log.sql (split on GO; USE and comments dropped)."""
    text = (ROOT / "sql" / "SG_B7_review_log.sql").read_text(encoding="utf-8")
    batches = re.split(r"^\s*GO\s*$", text, flags=re.M)
    out = []
    for b in batches:
        code = "\n".join(line for line in b.splitlines() if not line.strip().startswith("--"))
        if code.strip().startswith("IF NOT EXISTS"):
            out.append(collapse(code))
    return out


@pytest.fixture
def migrate(monkeypatch):
    conn = MigrateConn()
    monkeypatch.setattr(review, "_get_conn", lambda: conn)
    app = FastAPI()
    app.include_router(review.router)
    return TestClient(app), conn


@pytest.mark.parametrize("query", ["", "?confirm=", "?confirm=no", "?confirm=YES", "?confirm=yes%20"])
def test_migrate_needs_confirm_yes(migrate, query):
    client, conn = migrate
    r = client.post("/api/dev/migrate/sg-b7" + query)
    assert r.status_code == 400 and "confirm=yes" in r.json()["detail"]
    assert conn.log == []   # no connection used


def test_migrate_runs_exactly_the_two_batches_of_the_sql_file(migrate):
    client, conn = migrate
    r = client.post("/api/dev/migrate/sg-b7?confirm=yes")
    assert r.status_code == 200
    assert r.json() == {"table_exists": True, "index_exists": True,
                        "columns": ["review_id", "project_code", "source"]}
    kinds = [k for k, _ in conn.log]
    assert kinds == ["execute", "execute", "commit", "execute", "execute", "execute", "close"]
    sent = [collapse(sql) for k, sql in conn.log[:2]]
    file_batches = sql_file_batches()
    assert len(file_batches) == 2
    assert sent == file_batches
    for sql in sent:
        assert "USE " not in sql and " GO" not in sql


def test_migrate_sql_is_embedded_not_read_from_file():
    src = (ROOT / "routers" / "review.py").read_text(encoding="utf-8")
    assert "SG_B7_review_log.sql" in src            # named in the comment only
    assert "open(" not in src and "read_text" not in src
    assert "TEMPORARY: remove after the B7 table is created (24 Dec)." in src


def test_sql_script_is_idempotent_and_matches_the_ticket():
    sql = (ROOT / "sql" / "SG_B7_review_log.sql").read_text(encoding="utf-8")
    assert "USE ELNAnalytics;" in sql and sql.count("\nGO") >= 3
    assert "IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_review_log')" in sql
    assert "IX_sg_review_log_project_status ON sg_review_log (project_code, status)" in sql
    for col in ("review_id        INT IDENTITY", "source IN ('PDR', 'Demo batch')", "status IN ('Open', 'Closed')",
                "DEFAULT SYSUTCDATETIME()", "is_deleted       BIT           NOT NULL"):
        assert col in sql, col
