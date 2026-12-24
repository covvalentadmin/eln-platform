"""TEMPORARY: tests for POST /api/dev/migrate/sg-b8 (routers/sgchecks.py). Remove with the endpoint."""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import sgchecks

ROOT = Path(__file__).resolve().parent.parent
COLUMNS = {"sg_dev_check": ["check_id", "project_code"], "sg_norms_check": ["check_id"],
           "sg_norms_line": ["line_id", "check_id"]}


class MigrateCursor:
    def __init__(self, log):
        self.log = log
        self._params = ()

    def execute(self, sql, *params):
        self.log.append(("execute", sql))
        self._params = params
        return self

    def fetchone(self):
        return (1,)

    def fetchall(self):
        return [(c,) for c in COLUMNS[self._params[0]]]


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
    """The IF NOT EXISTS batches of sql/SG_B8_checks.sql (split on GO; USE and comments dropped)."""
    text = (ROOT / "sql" / "SG_B8_checks.sql").read_text(encoding="utf-8")
    out = []
    for b in re.split(r"^\s*GO\s*$", text, flags=re.M):
        code = "\n".join(line for line in b.splitlines() if not line.strip().startswith("--"))
        if code.strip().startswith("IF NOT EXISTS"):
            out.append(collapse(code))
    return out


@pytest.fixture
def migrate(monkeypatch):
    conn = MigrateConn()
    monkeypatch.setattr(sgchecks, "_get_conn", lambda: conn)
    app = FastAPI()
    app.include_router(sgchecks.router)
    return TestClient(app), conn


@pytest.mark.parametrize("query", ["", "?confirm=", "?confirm=no", "?confirm=YES", "?confirm=yes%20"])
def test_migrate_needs_confirm_yes(migrate, query):
    client, conn = migrate
    r = client.post("/api/dev/migrate/sg-b8" + query)
    assert r.status_code == 400 and "confirm=yes" in r.json()["detail"]
    assert conn.log == []   # no connection used


def test_migrate_runs_exactly_the_five_batches_of_the_sql_file(migrate):
    client, conn = migrate
    r = client.post("/api/dev/migrate/sg-b8?confirm=yes")
    assert r.status_code == 200
    assert r.json() == {"tables": {t: {"exists": True, "columns": c} for t, c in COLUMNS.items()},
                        "indexes": {"IX_sg_dev_check_project": True, "IX_sg_norms_check_project": True}}
    kinds = [k for k, _ in conn.log]
    assert kinds == ["execute"] * 5 + ["commit"] + ["execute"] * 5 + ["close"]
    sent = [collapse(sql) for _, sql in conn.log[:5]]
    assert sent == sql_file_batches() and len(sent) == 5
    for sql in sent:
        assert "USE " not in sql and " GO" not in sql


def test_migrate_sql_is_embedded_not_read_from_file():
    src = (ROOT / "routers" / "sgchecks.py").read_text(encoding="utf-8")
    assert "open(" not in src and "read_text" not in src
    assert "TEMPORARY: remove after the B8 tables are created." in src
