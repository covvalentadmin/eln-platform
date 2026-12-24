# Ticket B7: Process review log (ELN API + dashboard)

Repo: `C:\dev\eln-platform` (root, not `stagegate\`). Branch `feature/b7-review-log` from `main` (e229e00).

## Decisions behind this ticket (24 Dec 2026)
- The demo-batch step list comes from the PDR (Process Design Report). Process Design types the steps from the approved PDR into the log.
- The dashboard and API write only to ELNAnalytics. The API never calls Clappia. The stage-gate script (ticket V6, later) reads the counts below and writes them to Process Design. It also raises the follow-ups in Clappia.
- No change to API sign-in in this ticket (no EasyAuth, no MSAL). The new routes behave like `/api/ai/notes`: the dashboard sends the signed-in user's email from `/.auth/me`.

## Purpose
- During process review, Process Design (PD) and Tech Transfer raise queries on the PDR and record demo-batch observations step by step.
- R&D answers each entry and says whether a change to the process is needed.
- An entry is closed when the answer is accepted.
- The open and closed counts feed stage-gate item P-3: the demo batch is closed when Open = 0 and Closed ≥ 1.

## Scope

### 1. SQL: `sql/SG_B7_review_log.sql`
- The script is idempotent (`IF NOT EXISTS`), in the same style as `sql/AIE_406_notes_source_link.sql`.
- It creates table `sg_review_log` with these columns:

| Column | Type | Rule |
|---|---|---|
| review_id | INT IDENTITY | PK |
| project_code | NVARCHAR(20) | NOT NULL |
| source | NVARCHAR(20) | NOT NULL, CHECK IN ('PDR','Demo batch') |
| pdr_revision | INT | NULL |
| step_no | INT | NULL |
| step_text | NVARCHAR(500) | NULL |
| entry | NVARCHAR(MAX) | NOT NULL (the query or the observation) |
| deviation | BIT | NOT NULL DEFAULT 0 |
| comments | NVARCHAR(MAX) | NULL |
| next_step | NVARCHAR(MAX) | NULL |
| rd_change_needed | BIT | NOT NULL DEFAULT 0 |
| rd_response | NVARCHAR(MAX) | NULL |
| change_made | NVARCHAR(MAX) | NULL |
| status | NVARCHAR(10) | NOT NULL DEFAULT 'Open', CHECK IN ('Open','Closed') |
| raised_by | NVARCHAR(200) | NOT NULL |
| answered_by | NVARCHAR(200) | NULL |
| closed_by | NVARCHAR(200) | NULL |
| created_at | DATETIME2 | NOT NULL DEFAULT SYSUTCDATETIME() |
| updated_at | DATETIME2 | NULL |
| closed_at | DATETIME2 | NULL |
| is_deleted | BIT | NOT NULL DEFAULT 0 |

- Index on `(project_code, status)`.
- Applying the script is a separate step after merge: `az webapp ssh` into eln-api-covvalent, then run it with pyodbc, the same way AIE_406 was applied. Do not try to reach the SQL server from this PC.

### 2. API: new `routers/review.py`, included in `main.py`
- Reuse the connection and helper pattern from `routers/report.py`: `_get_conn`, `_rows_to_dicts`, `_clean`.
- SQL is parameterised only: no f-string with request values, fixed table name.
- Pydantic models for every request body.

| Route | Does |
|---|---|
| `GET /api/review/{project_code}` | Entries not deleted, ordered by source, step_no, created_at; plus `counts: {open, closed, rd_change_open}` |
| `POST /api/review` | Create. `source` must be PDR or Demo batch; `entry` and `raised_by` required; `project_code` must match `^[A-Z0-9]{4,12}$` |
| `PATCH /api/review/{review_id}` | Body `action` = `respond` (sets rd_response, change_made, rd_change_needed, answered_by), `close` (needs `closed_by`; sets status Closed, closed_at; refused with 400 if rd_response is empty), or `reopen` (status Open, clears closed_at and closed_by). Always sets updated_at |
| `DELETE /api/review/{review_id}` | Soft delete (is_deleted = 1) |
| `GET /api/review/summary?codes=A,B,C` | One row per code: `project_code, open, closed, rd_change_open, max_pdr_revision, last_updated`. Each code validated against the regex; at most 100 codes; parameterised IN list. Codes with no entries return zeros. The stage-gate script reads this route |

- The `summary` route must be declared before `/{project_code}` so it isn't captured as a project code.

### 3. Dashboard (`dashboard/App.js`)
- New component `ReviewLogPanel({ projectCode, user })`:
  - Counts at the top: "Open n · Closed n · R&D change open n".
  - Two groups: "PDR queries" and "Demo batch", each a table: step no, step text, entry, deviation, next step, R&D change needed, R&D response, status.
  - "Add entry" form: source, PDR revision, step no, step text, entry, deviation, comments, next step.
  - Per open entry: "Respond" (R&D response, change made, R&D change needed) and "Close". Per closed entry: "Reopen".
  - `raised_by`, `answered_by` and `closed_by` = `user.userDetails`.
- Reach it in two ways:
  - (a) a "Review log" button in `ProjectExperimentsView`'s header for the project;
  - (b) a new sidebar item "Stage-gate review" (`view === 'review'`) with a project-code box. This is needed because the test project O459E7 does not exist in ELN.
- Use the existing style constants (`C`, `FONT`) and `apiFetch`. No new npm packages.

### 4. Tests: `tests/test_review.py` (new, root)
- FastAPI `TestClient`, with `routers.review._get_conn` monkeypatched to an in-memory fake. No real SQL.
- Cover: create, list with counts, respond, close refused without rd_response, close, reopen, soft delete, summary for codes with and without entries, invalid source, invalid project code, more than 100 codes.
- The stage-gate suite (`stagegate\`, 787 tests) must stay green.

### 5. Out of scope
- Clappia writes, emails and Task tracker records: these come in ticket V6, in the script.
- EasyAuth, deploy scripts, `prompts/`.

## Process
- Plan first and wait for my "go" before changing any file.
- Implement with tests. Run `py -3 -m pytest -q` in the root and in `stagegate\`.
- Show the verbatim diff (new files via `git add -N`). Stop before commit.
- After my "yes": commit with `git commit -F .git\COMMIT_B7.txt`. No push or merge without my "yes".
- PowerShell 5.1: one command per line, no `&&`.

## Done when
- Tests are green and the diff is approved and committed.
- Later steps, each needing my "yes":
  - push;
  - in Cloud Shell: `git pull origin main`, `chmod +x`, check `git log -1 --oneline`, then `./deploy_api.sh` and `./deploy_dashboard.sh`;
  - apply the SQL;
  - on O459E7, add 2 PDR queries and 3 demo-batch steps, answer and close all. Then `GET /api/review/summary?codes=O459E7` must return open 0, closed 5.
