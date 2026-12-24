"""B8 ELN checks API (routers/sgchecks.py).

routers.sgchecks._get_conn is replaced by an in-memory SQLite database holding the ELN tables the router reads
(seeded below) and the three B8 tables, so the router's real SQL runs. T-SQL bits translated: SYSUTCDATETIME(),
OUTPUT INSERTED.<col>, OFFSET 0 ROWS FETCH NEXT n ROWS ONLY. routers.sgchecks._search is replaced by a fake
AI Search. main.py is read as text, not imported.
"""

import re
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import sgchecks

ROOT = Path(__file__).resolve().parent.parent
NOW = "STRFTIME('%Y-%m-%dT%H:%M:%f','now')"
USER = "aqeedat.kaur.sandhu@covvalent.com"
RD = "devendar.vanga@covvalent.com"

SCHEMA = f"""
CREATE TABLE eln_projects (project_id INTEGER PRIMARY KEY, project_code TEXT, title TEXT, generic_name TEXT,
    cas_number TEXT);
CREATE TABLE eln_project_teams (project_team_id INTEGER PRIMARY KEY, project_id INTEGER);
CREATE TABLE eln_experiments (experiment_id INTEGER PRIMARY KEY, project_team_id INTEGER, exp_number_full TEXT,
    objective TEXT, conclusion TEXT, experiment_status INTEGER, start_date TEXT, created_date TEXT);
CREATE TABLE eln_experiment_materials (raw_material_id INTEGER PRIMARY KEY AUTOINCREMENT, experiment_id INTEGER,
    raw_material_name TEXT, cas_number TEXT, quantity REAL, unit INTEGER, moles REAL,
    is_limiting_agent INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1);
CREATE TABLE eln_experiment_products (reaction_product_id INTEGER PRIMARY KEY AUTOINCREMENT, experiment_id INTEGER,
    product_name TEXT, dry_wt REAL, crude_yield REAL, purified_yield REAL, purity REAL, e_factor_actual REAL,
    atom_economy REAL, is_active INTEGER DEFAULT 1);
CREATE TABLE eln_experiment_procedure (procedure_row_id INTEGER PRIMARY KEY AUTOINCREMENT, experiment_id INTEGER,
    step_order INTEGER, operation TEXT, temperature TEXT, observations TEXT, is_header INTEGER DEFAULT 0,
    is_active INTEGER DEFAULT 1);
CREATE TABLE sg_dev_check (check_id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL,
    product_name TEXT, cas_number TEXT, key_cas TEXT, reaction_terms TEXT, route_text TEXT,
    suggestion TEXT NOT NULL CHECK (suggestion IN ('Development', 'Familiarization')), evidence_json TEXT,
    confirmed_type TEXT CHECK (confirmed_type IN ('Development', 'Familiarization')), confirmed_by TEXT,
    confirmed_at TEXT, note TEXT, created_by TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT ({NOW}),
    is_deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE sg_norms_check (check_id INTEGER PRIMARY KEY AUTOINCREMENT, project_code TEXT NOT NULL,
    experiment_ids TEXT, tolerance_pct REAL NOT NULL DEFAULT 10,
    status TEXT NOT NULL DEFAULT 'Draft' CHECK (status IN ('Draft', 'Final')),
    result TEXT CHECK (result IN ('Pass', 'Fail')), product_kg REAL,
    product_kg_source TEXT CHECK (product_kg_source IN ('ELN', 'typed')), created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT ({NOW}), updated_at TEXT, finalised_by TEXT, finalised_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE sg_norms_line (line_id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id INTEGER NOT NULL REFERENCES sg_norms_check (check_id), rm_name TEXT, cas_number TEXT,
    final_norm_kg_per_kg REAL, eln_mass_mg REAL, eln_volume_ml REAL, density_g_per_ml REAL, actual_kg REAL,
    actual_kg_source TEXT CHECK (actual_kg_source IN ('ELN', 'typed')), actual_kg_per_kg REAL, deviation_pct REAL,
    within_tolerance INTEGER);
"""

PROJECTS = [  # id, code, title, generic, cas — 8 projects: a CAS used by more than 2 of them is "common"
    (1, "H003E2", "H003E2 Fluoroanisole", "4-Fluoroanisole", "459-60-9"),
    (2, "A100E1", "Anisole derivative", "4-Fluoroanisole", "459-60-9"),
    (3, "B200E1", "Bromo project", "Bromobenzene", "108-86-1"),
    (4, "C300E1", "Chloro project", "Chlorobenzene", "108-90-7"),
    (5, "D400E1", "Empty one", None, None),
    (6, "E500E1", "Empty two", None, None),
    (7, "F600E1", "Empty three", None, None),
    (8, "G700E1", "Empty four", None, None),
]
EXPERIMENTS = [  # id, team (= project id), number, objective, conclusion, created
    (10, 1, "R&D/H003E2/1", "Nitration of anisole", None, "2026-12-01"),
    (11, 1, "R&D/H003E2/2", "Repeat", None, "2026-12-02"),
    (20, 2, "R&D/A100E1/1", "Methylation", None, "2026-11-01"),
    (30, 3, "R&D/B200E1/1", "Nitration step", None, "2026-10-01"),
    (31, 3, "R&D/B200E1/2", "Workup", "nitration complete", "2026-10-02"),
    (40, 4, "R&D/C300E1/1", "Suzuki coupling", None, "2026-09-01"),
]
SM, DCM = "371-41-5", "75-09-2"
MATERIALS = [  # experiment, name, cas, quantity, unit, limiting
    (10, "4-Fluorophenol", SM, 500000, 3, 1),
    (10, "DCM", DCM, 100000, 6, 0),
    (10, "Mystery salt", None, 7, 9, 0),
    (10, "IPA", "67-63-0", -999000, 3, 0),
    (11, "4-Fluorophenol", SM, 250000, 3, 1),
    (11, "Dichloromethane", DCM, 50000, 6, 0),
    (30, "4-fluorophenol", SM, 1000, 3, 1),
    (30, "DCM", DCM, 10000, 6, 0),
    (40, "DCM", DCM, 20000, 6, 0),
    (40, "Nitric acid", "7697-37-2", 5000, 6, 0),
]
PRODUCTS = [  # experiment, name, dry_wt (mg), crude, purified, purity
    (10, "4-Fluoroanisole", 83500, None, 41.75, 98.5),
    (11, "4-Fluoroanisole", None, None, None, None),
    (20, "4-Fluoroanisole", 1000, 50, None, None),
    (30, "Bromo thing", 0, None, None, None),
]
PROCEDURE = [  # experiment, temperature, header
    (10, "25-30 °C", 0), (10, "-10 to 0 °C", 0), (10, "RT", 0), (10, "999", 1),
]


def tsql_to_sqlite(sql: str) -> str:
    sql = sql.replace("SYSUTCDATETIME()", NOW)
    sql = re.sub(r"OUTPUT INSERTED\.(\w+) VALUES (\(.*\))", r"VALUES \2 RETURNING \1", sql)
    sql = re.sub(r"OFFSET 0 ROWS FETCH NEXT (\?|\d+) ROWS ONLY", r"LIMIT \1", sql)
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
        self._db, self._log = db, log

    def cursor(self):
        return FakeCursor(self._db, self._log)

    def commit(self):
        self._db.commit()

    def close(self):
        pass


class LoggedDb(sqlite3.Connection):
    sql_log: list


def seed(conn):
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO eln_projects VALUES (?,?,?,?,?)", PROJECTS)
    conn.executemany("INSERT INTO eln_project_teams VALUES (?,?)", [(p[0], p[0]) for p in PROJECTS])
    conn.executemany("INSERT INTO eln_experiments (experiment_id, project_team_id, exp_number_full, objective, "
                     "conclusion, created_date, experiment_status) VALUES (?,?,?,?,?,?,2)", EXPERIMENTS)
    conn.executemany("INSERT INTO eln_experiment_materials (experiment_id, raw_material_name, cas_number, quantity, "
                     "unit, is_limiting_agent) VALUES (?,?,?,?,?,?)", MATERIALS)
    conn.executemany("INSERT INTO eln_experiment_products (experiment_id, product_name, dry_wt, crude_yield, "
                     "purified_yield, purity) VALUES (?,?,?,?,?,?)", PRODUCTS)
    conn.executemany("INSERT INTO eln_experiment_procedure (experiment_id, temperature, is_header) VALUES (?,?,?)",
                     PROCEDURE)
    conn.commit()


SEARCH_HITS = [
    {"project_code": "H003E2", "exp_number_full": "R&D/H003E2/1", "experiment_id": 10, "title": "own",
     "reranker_score": 3.1},
    {"project_code": "C300E1", "exp_number_full": "R&D/C300E1/1", "experiment_id": 40, "title": "strong",
     "reranker_score": 2.3},
    {"project_code": "E500E1", "exp_number_full": "R&D/E500E1/9", "experiment_id": 99, "title": "weak",
     "reranker_score": 1.9},
]


@pytest.fixture
def db(monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False, factory=LoggedDb)
    seed(conn)
    conn.sql_log = []
    searches = []

    def fake_search(q, top, exclude_project=None):
        searches.append((q, top, exclude_project))
        return [dict(h) for h in SEARCH_HITS]

    monkeypatch.setattr(sgchecks, "_get_conn", lambda: FakeConn(conn, conn.sql_log))
    monkeypatch.setattr(sgchecks, "_search", fake_search)
    conn.searches = searches
    yield conn
    conn.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(sgchecks.router)
    return TestClient(app)


def run_body(**over):
    body = {"project_code": "H003E2", "product_name": "4-Fluoroanisole", "cas_number": "459-60-9",
            "key_cas": [SM, DCM], "reaction_terms": ["nitration"], "route_text": "Nitration then methylation"}
    body.update(over)
    return body


# ── Development check ─────────────────────────────────────────────────────────
def test_run_layer1_same_product_excludes_own_project(client):
    r = client.post("/api/sg/dev-check/run", json=run_body())
    assert r.status_code == 200
    same = r.json()["same_product"]
    codes = [p["project_code"] for p in same["projects"]]
    assert codes == ["A100E1"]                                # H003E2 itself is never a hit
    a = same["projects"][0]
    assert set(a["matched_by"]) == {"CAS", "project name", "product name"}
    assert a["experiments"] == ["R&D/A100E1/1"]
    assert r.json()["suggestion"] == "Familiarization"


def test_run_no_same_product_suggests_development(client):
    r = client.post("/api/sg/dev-check/run", json=run_body(product_name="Novel thing", cas_number="1-2-3"))
    assert r.json()["same_product"]["count"] == 0
    assert r.json()["suggestion"] == "Development"


def test_run_short_product_name_uses_cas_only(client):
    r = client.post("/api/sg/dev-check/run", json=run_body(product_name="Ani", cas_number=None))
    same = r.json()["same_product"]
    assert same["count"] == 0 and "CAS match only" in same["note"]


def test_run_layer2_shared_starting_materials_and_common_reagent(client):
    r = client.post("/api/sg/dev-check/run", json=run_body())
    shared = r.json()["shared_starting_materials"]
    # DCM is used by 3 of 8 projects (37.5% > 25%): common, not counted
    assert [c["cas_number"] for c in shared["common"]] == [DCM]
    assert shared["common"][0]["projects_using"] == 3 and shared["common"][0]["share_pct"] == 37.5
    # the starting material is used by 2 of 8 (exactly 25%): not common; own project excluded from the hits
    assert [p["project_code"] for p in shared["projects"]] == ["B200E1"]
    b = shared["projects"][0]
    assert b["cas_matched"] == [SM] and b["experiment_count"] == 1 and b["experiments"] == ["R&D/B200E1/1"]
    assert "C300E1" not in [p["project_code"] for p in shared["projects"]]   # it only shares DCM


def test_common_reagent_is_left_out_of_similar_chemistry(client):
    only_dcm = client.post("/api/sg/dev-check/run", json=run_body(key_cas=[DCM], reaction_terms=[],
                                                                  route_text=None)).json()
    assert only_dcm["shared_starting_materials"]["count"] == 0
    assert only_dcm["similar_chemistry"] == 0


def test_run_layer3_keywords_and_semantic(client, db):
    j = client.post("/api/sg/dev-check/run", json=run_body()).json()
    kw = j["same_reaction_type"]["keywords"]
    assert kw[0]["term"] == "nitration"
    nit = {p["project_code"]: p for p in kw[0]["projects"]}
    assert set(nit) == {"B200E1"}                             # objective and conclusion of both experiments
    assert nit["B200E1"]["experiment_count"] == 2
    sem = j["same_reaction_type"]["semantic"]
    assert [h["project_code"] for h in sem["hits"]] == ["C300E1", "E500E1"]   # own project dropped
    assert [h["strong"] for h in sem["hits"]] == [True, False]                # 2.3 is strong
    assert db.searches == [("Nitration then methylation nitration", 10, "H003E2")]   # own project filtered
    # similar chemistry: B200E1 (layers 2 and 3a), C300E1 (3b strong); E500E1 is weak only
    assert j["similar_chemistry"] == 2


def test_run_keyword_term_matches_material_names(client):
    j = client.post("/api/sg/dev-check/run", json=run_body(reaction_terms=["nitric"], key_cas=[])).json()
    assert [p["project_code"] for p in j["same_reaction_type"]["keywords"][0]["projects"]] == ["C300E1"]


def test_run_search_failure_keeps_the_check(client, monkeypatch):
    calls = []

    def boom(q, top, exclude_project=None):
        calls.append(exclude_project)
        raise RuntimeError("index down")
    monkeypatch.setattr(sgchecks, "_search", boom)
    j = client.post("/api/sg/dev-check/run", json=run_body()).json()
    assert "AI Search unavailable: index down" in j["same_reaction_type"]["semantic"]["error"]
    assert j["suggestion"] == "Familiarization"
    assert calls == ["H003E2"]                                  # not a filter rejection: no retry


class HttpResponseError(Exception):
    """Stand-in for azure.core.exceptions.HttpResponseError (matched by class name)."""


def test_run_search_filter_rejected_falls_back_to_post_filtered_top_50(client, monkeypatch):
    calls = []
    own = [{"project_code": "H003E2", "exp_number_full": f"R&D/H003E2/{i}", "reranker_score": 3.0}
           for i in range(12)]
    other = [{"project_code": f"X{i:03d}E1", "exp_number_full": f"R&D/X{i:03d}E1/1", "reranker_score": 2.5}
             for i in range(15)]

    def fake(q, top, exclude_project=None):
        calls.append((top, exclude_project))
        if exclude_project:
            raise HttpResponseError("Invalid expression: project_code is not filterable")
        return own + other
    monkeypatch.setattr(sgchecks, "_search", fake)
    sem = client.post("/api/sg/dev-check/run", json=run_body()).json()["same_reaction_type"]["semantic"]
    assert calls == [(10, "H003E2"), (50, None)]
    assert len(sem["hits"]) == 10 and all(h["project_code"] != "H003E2" for h in sem["hits"])
    assert sem["hits"][0]["project_code"] == "X000E1" and sem["strong_count"] == 10
    assert sem["note"] == "own-project filter unavailable: post-filtered top 50"
    assert "error" not in sem


def test_run_search_fallback_with_only_own_hits(client, monkeypatch):
    def fake(q, top, exclude_project=None):
        if exclude_project:
            raise HttpResponseError("not filterable")
        return [{"project_code": "H003E2", "exp_number_full": "R&D/H003E2/1", "reranker_score": 3.0}]
    monkeypatch.setattr(sgchecks, "_search", fake)
    sem = client.post("/api/sg/dev-check/run", json=run_body()).json()["same_reaction_type"]["semantic"]
    assert sem["hits"] == [] and "all top 50 hits are this project's own experiments" in sem["note"]


def test_run_search_fallback_failure_is_an_error(client, monkeypatch):
    def fake(q, top, exclude_project=None):
        if exclude_project:
            raise HttpResponseError("not filterable")
        raise RuntimeError("index down")
    monkeypatch.setattr(sgchecks, "_search", fake)
    sem = client.post("/api/sg/dev-check/run", json=run_body()).json()["same_reaction_type"]["semantic"]
    assert sem["hits"] == [] and sem["error"] == "AI Search unavailable: index down"


def test_run_saves_nothing(client, db):
    client.post("/api/sg/dev-check/run", json=run_body())
    assert db.execute("SELECT COUNT(*) FROM sg_dev_check").fetchone()[0] == 0
    assert not any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for s, _ in db.sql_log)


def test_prefill_with_eln_data(client):
    j = client.get("/api/sg/dev-check/prefill/H003E2").json()
    assert j["in_eln"] is True and j["product_name"] == "4-Fluoroanisole" and j["cas_number"] == "459-60-9"
    assert j["key_cas"] == [SM]


def test_prefill_without_eln_data(client):
    j = client.get("/api/sg/dev-check/prefill/O459E7").json()
    assert j == {"project_code": "O459E7", "in_eln": False, "product_name": "", "cas_number": "", "key_cas": []}


def save_dev(client, **over):
    return client.post("/api/sg/dev-check", json={**run_body(**over), "created_by": USER})


def test_save_confirm_reopen_and_summary_only_confirmed(client):
    r = save_dev(client)
    assert r.status_code == 201
    c = r.json()
    assert c["suggestion"] == "Familiarization" and c["confirmed_type"] is None
    assert c["key_cas"] == [SM, DCM] and c["evidence"]["same_product"]["count"] == 1
    s = client.get("/api/sg/dev-check/summary?codes=H003E2,O459E7").json()["projects"]
    assert s[0]["confirmed_type"] is None and s[1]["confirmed_type"] is None       # saved, not confirmed

    r = client.patch(f"/api/sg/dev-check/{c['check_id']}",
                     json={"action": "confirm", "confirmed_type": "Development", "confirmed_by": RD,
                           "note": "new route"})
    assert r.status_code == 200 and r.json()["confirmed_type"] == "Development" and r.json()["confirmed_at"]
    s = client.get("/api/sg/dev-check/summary?codes=H003E2").json()["projects"][0]
    assert s["confirmed_type"] == "Development" and s["confirmed_by"] == RD and s["confirmed_at"]

    assert client.patch(f"/api/sg/dev-check/{c['check_id']}",
                        json={"action": "confirm", "confirmed_type": "Familiarization",
                              "confirmed_by": RD}).status_code == 400            # reopen first
    r = client.patch(f"/api/sg/dev-check/{c['check_id']}", json={"action": "reopen"})
    assert r.json()["confirmed_type"] is None
    assert client.get("/api/sg/dev-check/summary?codes=H003E2").json()["projects"][0]["confirmed_type"] is None
    assert client.patch(f"/api/sg/dev-check/{c['check_id']}", json={"action": "reopen"}).status_code == 400


def test_summary_takes_the_latest_confirmed_check(client):
    a = save_dev(client).json()["check_id"]
    client.patch(f"/api/sg/dev-check/{a}", json={"action": "confirm", "confirmed_type": "Development",
                                                  "confirmed_by": RD})
    b = save_dev(client).json()["check_id"]                    # newer, not confirmed: the confirmed one stays
    assert client.get("/api/sg/dev-check/summary?codes=H003E2").json()["projects"][0]["check_id"] == a
    client.patch(f"/api/sg/dev-check/{b}", json={"action": "confirm", "confirmed_type": "Familiarization",
                                                  "confirmed_by": RD})
    s = client.get("/api/sg/dev-check/summary?codes=H003E2").json()["projects"][0]
    assert s["check_id"] == b and s["confirmed_type"] == "Familiarization"


def test_confirm_needs_type_and_user(client):
    cid = save_dev(client).json()["check_id"]
    assert client.patch(f"/api/sg/dev-check/{cid}", json={"action": "confirm",
                                                          "confirmed_by": RD}).status_code == 400
    assert client.patch(f"/api/sg/dev-check/{cid}", json={"action": "confirm",
                                                          "confirmed_type": "Development"}).status_code == 400


def test_dev_check_typed_inputs_for_a_code_without_eln(client):
    r = save_dev(client, project_code="O459E7", product_name="Brand new molecule", cas_number="999-99-9",
                 key_cas=[], reaction_terms=["suzuki"], route_text=None)
    assert r.status_code == 201 and r.json()["suggestion"] == "Development"
    j = client.get("/api/sg/dev-check/O459E7").json()
    assert j["latest"]["check_id"] == r.json()["check_id"] and j["history"] == []


def test_dev_check_list_latest_and_history(client):
    a = save_dev(client).json()["check_id"]
    b = save_dev(client).json()["check_id"]
    j = client.get("/api/sg/dev-check/H003E2").json()
    assert j["latest"]["check_id"] == b and [h["check_id"] for h in j["history"]] == [a]
    assert "evidence" not in j["history"][0]


def test_dev_check_unknown_id_404(client):
    assert client.patch("/api/sg/dev-check/999", json={"action": "reopen"}).status_code == 404


# ── Norms check ───────────────────────────────────────────────────────────────
def test_candidates_mg_ul_unknown_units_and_product_weight(client):
    r = client.get("/api/sg/norms/candidates/H003E2?experiments=10,11")
    assert r.status_code == 200
    j = r.json()
    m = {(x["cas_number"] or x["rm_name"]): x for x in j["materials"]}
    assert m[SM]["eln_mass_mg"] == 750000 and m[SM]["eln_volume_ml"] is None
    assert m[DCM]["eln_volume_ml"] == 150.0 and m[DCM]["eln_mass_mg"] is None      # 150,000 µL = 150 mL
    assert m[DCM]["names"] == ["DCM", "Dichloromethane"]                         # grouped by CAS
    assert m["Mystery salt"]["other_units"] == {"unit 9": 7} and m["Mystery salt"]["eln_mass_mg"] is None
    assert m["67-63-0"]["eln_mass_mg"] is None and j["skipped_rows"] == 1      # negative quantity skipped
    assert j["product_dry_wt_mg"] == 83500 and j["product_kg"] == 0.0835        # exp 11 has no dry weight
    assert [e["exp_number_full"] for e in j["experiments"]] == ["R&D/H003E2/1", "R&D/H003E2/2"]


def test_candidates_missing_product_weight_is_null(client):
    j = client.get("/api/sg/norms/candidates/H003E2?experiments=11").json()
    assert j["product_dry_wt_mg"] is None and j["product_kg"] is None


def test_candidates_refuse_other_projects_experiments(client):
    r = client.get("/api/sg/norms/candidates/H003E2?experiments=10,30")
    assert r.status_code == 400 and "[30]" in r.json()["detail"]
    assert client.get("/api/sg/norms/candidates/H003E2?experiments=abc").status_code == 400


LINES = [
    {"rm_name": "4-Fluorophenol", "cas_number": SM, "final_norm_kg_per_kg": 9.0, "eln_mass_mg": 750000},
    {"rm_name": "DCM", "cas_number": DCM, "final_norm_kg_per_kg": 2.4, "eln_volume_ml": 150,
     "density_g_per_ml": 1.33},
]


def create_norms(client, lines=LINES, product_kg=0.0835, **over):
    body = {"project_code": "H003E2", "experiment_ids": [10, 11], "product_kg": product_kg,
            "product_kg_source": "ELN", "lines": lines, "created_by": USER}
    body.update(over)
    return client.post("/api/sg/norms", json=body)


def test_create_computes_mg_and_ml_lines(client):
    r = create_norms(client)
    assert r.status_code == 201
    c = r.json()
    assert c["status"] == "Draft" and c["result"] is None and c["tolerance_pct"] == 10
    sm, dcm = c["lines"]
    assert sm["actual_kg"] == 0.75 and sm["actual_kg_source"] == "ELN"            # mg / 1e6
    assert sm["actual_kg_per_kg"] == pytest.approx(8.982036, abs=1e-6)
    assert sm["deviation_pct"] == pytest.approx(-0.1996, abs=1e-4) and sm["within_tolerance"] is True
    assert dcm["actual_kg"] == pytest.approx(0.1995)                              # 150 mL x 1.33 g/mL / 1000
    assert dcm["deviation_pct"] == pytest.approx(-0.4491, abs=1e-4)
    assert c["incomplete_lines"] == 0


def test_missing_density_is_incomplete(client):
    lines = [dict(LINES[1], density_g_per_ml=None)]
    c = create_norms(client, lines=lines).json()
    ln = c["lines"][0]
    assert ln["incomplete"] is True and ln["missing"] == ["density"] and ln["actual_kg"] is None
    assert ln["within_tolerance"] is None and c["incomplete_lines"] == 1


def test_typed_actual_wins_over_eln(client):
    lines = [dict(LINES[0], actual_kg=0.8, actual_kg_source="typed")]
    ln = create_norms(client, lines=lines).json()["lines"][0]
    assert ln["actual_kg"] == 0.8 and ln["actual_kg_source"] == "typed"
    assert ln["eln_mass_mg"] == 750000                                            # kept, not used


def test_typed_source_needs_a_value(client):
    lines = [dict(LINES[0], actual_kg_source="typed")]
    assert create_norms(client, lines=lines).status_code == 422


@pytest.mark.parametrize("actual,within", [(1.1, True), (0.9, True), (1.1001, False), (0.8999, False)])
def test_tolerance_edge_exactly_10_pct_is_within(client, actual, within):
    lines = [{"rm_name": "X", "final_norm_kg_per_kg": 1.0, "actual_kg": actual, "actual_kg_source": "typed"}]
    ln = create_norms(client, lines=lines, product_kg=1.0).json()["lines"][0]
    assert ln["within_tolerance"] is within


def test_line_needs_a_name(client):
    assert create_norms(client, lines=[{"final_norm_kg_per_kg": 1}]).status_code == 422


def test_finalise_refused_when_incomplete_or_no_product_kg(client):
    cid = create_norms(client, lines=[dict(LINES[1], density_g_per_ml=None)]).json()["check_id"]
    r = client.patch(f"/api/sg/norms/{cid}", json={"action": "finalise", "finalised_by": RD})
    assert r.status_code == 400 and "1 incomplete line" in r.json()["detail"]
    cid2 = create_norms(client, product_kg=None).json()["check_id"]
    r = client.patch(f"/api/sg/norms/{cid2}", json={"action": "finalise", "finalised_by": RD})
    assert r.status_code == 400 and "product kg" in r.json()["detail"]


def test_finalise_pass_then_reopen_clears_result(client):
    cid = create_norms(client).json()["check_id"]
    r = client.patch(f"/api/sg/norms/{cid}", json={"action": "finalise", "finalised_by": RD})
    assert r.status_code == 200 and r.json()["status"] == "Final" and r.json()["result"] == "Pass"
    assert client.put(f"/api/sg/norms/{cid}", json={"lines": LINES}).status_code == 400   # Final: no edits
    r = client.patch(f"/api/sg/norms/{cid}", json={"action": "reopen"})
    assert r.json()["status"] == "Draft" and r.json()["result"] is None and r.json()["finalised_by"] is None


def test_finalise_fail(client):
    lines = [dict(LINES[0], final_norm_kg_per_kg=7.0)]       # actual 8.98 kg/kg: +28%
    cid = create_norms(client, lines=lines).json()["check_id"]
    assert client.patch(f"/api/sg/norms/{cid}",
                        json={"action": "finalise", "finalised_by": RD}).json()["result"] == "Fail"


def test_update_adds_deletes_and_renames_lines(client):
    c = create_norms(client).json()
    typed = {"rm_name": "Sodium carbonate", "final_norm_kg_per_kg": 1.0, "actual_kg": 0.09,
             "actual_kg_source": "typed"}                    # added by hand, no ELN source
    renamed = dict(LINES[0], rm_name="4-Fluorophenol (merged)")
    r = client.put(f"/api/sg/norms/{c['check_id']}", json={"experiment_ids": [10], "product_kg": 0.1,
                                                            "lines": [renamed, typed]})   # DCM line deleted
    assert r.status_code == 200
    j = r.json()
    assert [ln["rm_name"] for ln in j["lines"]] == ["4-Fluorophenol (merged)", "Sodium carbonate"]
    assert j["product_kg"] == 0.1 and j["product_kg_source"] == "typed" and j["experiment_ids"] == [10]
    assert j["lines"][0]["actual_kg_per_kg"] == 7.5                                # recomputed: 0.75 / 0.1
    assert j["lines"][1]["actual_kg_per_kg"] == 0.9 and j["lines"][1]["within_tolerance"] is True
    assert client.get("/api/sg/norms/H003E2").json()["latest"]["lines"] == j["lines"]


def test_update_refuses_other_projects_experiments(client):
    cid = create_norms(client).json()["check_id"]
    assert client.put(f"/api/sg/norms/{cid}", json={"experiment_ids": [30], "lines": LINES}).status_code == 400


def test_norms_summary_only_final_and_detail(client):
    lines = [dict(LINES[0], final_norm_kg_per_kg=7.0), LINES[1]]
    cid = create_norms(client, lines=lines).json()["check_id"]
    s = client.get("/api/sg/norms/summary?codes=H003E2").json()["projects"][0]
    assert s["result"] is None and s["detail"] is None                             # Draft only
    client.patch(f"/api/sg/norms/{cid}", json={"action": "finalise", "finalised_by": RD})
    s = client.get("/api/sg/norms/summary?codes=H003E2").json()["projects"][0]
    assert s["result"] == "Fail" and s["finalised_at"]
    assert s["detail"] == "4-Fluorophenol: norm 7, actual 8.982036, dev +28.3% (out)"   # Fail: unchanged


def test_norms_summary_detail_on_pass(client):
    cid = create_norms(client).json()["check_id"]           # deviations -0.1996% and -0.4491%
    client.patch(f"/api/sg/norms/{cid}", json={"action": "finalise", "finalised_by": RD})
    s = client.get("/api/sg/norms/summary?codes=H003E2").json()["projects"][0]
    assert s["result"] == "Pass"
    assert s["detail"] == "2 lines within ±10%; max deviation -0.4% (DCM)"


def test_norms_summary_pass_detail_uses_the_largest_absolute_deviation_and_cas(client):
    lines = [{"rm_name": "A", "final_norm_kg_per_kg": 1.0, "actual_kg": 1.05, "actual_kg_source": "typed"},
             {"cas_number": "64-17-5", "final_norm_kg_per_kg": 1.0, "actual_kg": 0.93, "actual_kg_source": "typed"}]
    cid = create_norms(client, lines=lines, product_kg=1.0, tolerance_pct=7.5).json()["check_id"]
    client.patch(f"/api/sg/norms/{cid}", json={"action": "finalise", "finalised_by": RD})
    s = client.get("/api/sg/norms/summary?codes=H003E2").json()["projects"][0]
    assert s["detail"] == "2 lines within ±7.5%; max deviation -7.0% (64-17-5)"


def test_norms_summary_detail_cut_at_1000_characters(client):
    lines = [{"rm_name": f"Reagent number {i:03d} with a long name", "final_norm_kg_per_kg": 1.0,
              "actual_kg": 2.0, "actual_kg_source": "typed"} for i in range(40)]
    cid = create_norms(client, lines=lines, product_kg=1.0).json()["check_id"]
    client.patch(f"/api/sg/norms/{cid}", json={"action": "finalise", "finalised_by": RD})
    d = client.get("/api/sg/norms/summary?codes=H003E2").json()["projects"][0]["detail"]
    assert len(d) == 1000 and d.endswith("…")


def test_norms_list_latest_and_history(client):
    a = create_norms(client).json()["check_id"]
    b = create_norms(client).json()["check_id"]
    j = client.get("/api/sg/norms/H003E2").json()
    assert j["latest"]["check_id"] == b and [h["check_id"] for h in j["history"]] == [a]
    assert client.get("/api/sg/norms/O459E7").json() == {"project_code": "O459E7", "latest": None, "history": []}


def test_norms_check_with_typed_inputs_only(client):
    r = create_norms(client, project_code="O459E7", experiment_ids=[], product_kg=2.0, product_kg_source="typed",
                     lines=[{"rm_name": "Typed RM", "final_norm_kg_per_kg": 1.5, "actual_kg": 3.0,
                             "actual_kg_source": "typed"}])
    assert r.status_code == 201 and r.json()["lines"][0]["within_tolerance"] is True


# ── Process data ──────────────────────────────────────────────────────────────
def test_process_data_rows_and_completeness(client):
    j = client.get("/api/sg/process-data/H003E2").json()
    assert [e["exp_number_full"] for e in j["experiments"]] == ["R&D/H003E2/2", "R&D/H003E2/1"]   # newest first
    e1 = j["experiments"][1]
    assert e1["dry_wt_mg"] == 83500 and e1["purified_yield"] == 41.75 and e1["purity"] == 98.5
    assert e1["procedure_steps"] == 3 and e1["max_temperature"] == 30.0           # header row ignored
    assert e1["status"] == "Submitted"                                            # status 2, named as fetch.py
    assert j["completeness"] == {"experiments": 2, "total_experiments": 2, "truncated": False,
                                 "with_dry_weight": 1, "with_yield": 1, "with_purity": 1,
                                 "with_procedure_steps": 1}


def test_process_data_cap_200(client, db):
    db.executemany("INSERT INTO eln_experiments (experiment_id, project_team_id, exp_number_full, created_date) "
                   "VALUES (?,?,?,?)", [(1000 + i, 5, f"R&D/D400E1/{i}", f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}")
                                        for i in range(205)])
    db.commit()
    j = client.get("/api/sg/process-data/D400E1").json()
    assert len(j["experiments"]) == 200
    assert j["completeness"]["total_experiments"] == 205 and j["completeness"]["truncated"] is True
    assert j["experiments"][0]["exp_number_full"] == "R&D/D400E1/204"


def test_process_data_status_names(client, db):
    db.execute("UPDATE eln_experiments SET experiment_status = 6 WHERE experiment_id = 10")
    db.execute("UPDATE eln_experiments SET experiment_status = 9 WHERE experiment_id = 11")
    db.commit()
    st = {e["exp_number_full"]: e["status"] for e in client.get("/api/sg/process-data/H003E2").json()["experiments"]}
    assert st == {"R&D/H003E2/1": "Archived", "R&D/H003E2/2": "9"}   # outside 1-6: the raw value


@pytest.mark.parametrize("texts,expected", [
    (["25-30 °C"], 30.0), (["-10 to 0 °C"], 0.0), (["-10", "-5"], -5.0), (["RT", None, ""], None),
    (["reflux 110"], 110.0), (["65.5 C"], 65.5)])
def test_max_temperature(texts, expected):
    assert sgchecks.max_temperature(texts) == expected


def test_process_data_for_code_without_eln(client):
    j = client.get("/api/sg/process-data/O459E7").json()
    assert j["experiments"] == [] and j["completeness"]["total_experiments"] == 0


# ── Shared ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("url", ["/api/sg/dev-check/h003e2", "/api/sg/norms/X1", "/api/sg/process-data/BAD-CODE",
                                 "/api/sg/dev-check/prefill/ab", "/api/sg/dev-check/summary?codes=A,b1"])
def test_invalid_codes_400(client, url):
    assert client.get(url).status_code == 400


def test_summary_routes_are_not_read_as_codes(client):
    assert client.get("/api/sg/dev-check/summary?codes=H003E2").json()["projects"][0]["project_code"] == "H003E2"
    assert client.get("/api/sg/norms/summary?codes=H003E2").json()["projects"][0]["project_code"] == "H003E2"


def test_summary_more_than_100_codes_400(client):
    codes = ",".join(f"AB{i:04d}" for i in range(101))
    assert client.get(f"/api/sg/norms/summary?codes={codes}").status_code == 400


def test_unit_codes_constant():
    assert sgchecks.UNITS[3][0] == "mass_mg" and sgchecks.UNITS[6][0] == "volume_ul"
    assert str(sgchecks.UNITS[6][1]) == "0.001"


def test_main_includes_the_router():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert re.search(r"^from routers import .*\bsgchecks\b", src, re.M)
    assert "app.include_router(sgchecks.router)" in src


def test_module_needs_no_azure_or_pyodbc_at_import():
    src = (ROOT / "routers" / "sgchecks.py").read_text(encoding="utf-8")
    assert not re.search(r"^(import pyodbc|from azure|import azure)", src, re.M)
    assert "moles" not in src.split('"""', 2)[2]          # ELN moles are never used


def test_sql_script_is_idempotent():
    sql = (ROOT / "sql" / "SG_B8_checks.sql").read_text(encoding="utf-8")
    assert "USE ELNAnalytics;" in sql
    for t in ("sg_dev_check", "sg_norms_check", "sg_norms_line"):
        assert f"IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = '{t}')" in sql
    assert "IX_sg_dev_check_project" in sql and "IX_sg_norms_check_project" in sql
    assert "REFERENCES sg_norms_check (check_id)" in sql and "DEFAULT 10" in sql
