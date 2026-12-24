# Ticket B8: ELN checks for stage-gate (development check, norms check, process data)

Repo: `C:\dev\eln-platform` (root: API + dashboard). Branch `feature/b8-eln-checks` from `main` (5a3e899).
The stage-gate script part (writing `dev_type` to Project Tracker and `eln_norms_` / `eln_norms__1` to Process Design) is a separate ticket, V7, after B8 is deployed.

## Decisions (24 Dec 2026)
- The dashboard and API write only to ELNAnalytics; the script writes Clappia (as B7).
- Norms check (G3 item P-3): R&D picks the final-condition ELN experiments and types the final norms. The dashboard pulls RM quantities and product weights from ELN, and asks for anything missing (product weight, solvent density). **Every value stays editable** until the check is finalised. Tolerance ±10% (decision 9).
- Development check: suggest **Familiarization** when the same product was made before. Also show **same or similar chemistry** as evidence (shared starting materials, same reaction type). The R&D lead confirms the type.
- Process data summary: yes. Charter page: dropped (the charter comes from the Excel and lives in Clappia).

## What ELN holds (sampled 24 Dec, live API)
- 6 of the 17 stage-gate codes have no ELN experiments (H002E01, H231E0, P426D5, O110E0, P124E3, O424E00). Every check must work from typed inputs too.
- `eln_experiment_products.dry_wt` and yields are mostly empty; `eln_experiment_procedure` is mostly empty.
- `eln_experiment_materials.unit` is a code: 3 looks like mg (4-PBN 500000 at 2.79 mol), 6 looks like mL (solvents). **Confirm both from the data or the Atlas lookup before relying on them**; unknown codes are shown as "unit n" and need a typed value.

## 1. SQL: `sql/SG_B8_checks.sql` (idempotent, same style as SG_B7)
- `sg_dev_check`: check_id PK; project_code; product_name; cas_number; key_cas (NVARCHAR(MAX), comma list); reaction_terms (NVARCHAR(MAX)); route_text (NVARCHAR(MAX)); suggestion ('Development'/'Familiarization'); evidence_json (NVARCHAR(MAX)); confirmed_type ('Development'/'Familiarization', NULL until confirmed); confirmed_by; confirmed_at; note; created_by; created_at; is_deleted.
- `sg_norms_check`: check_id PK; project_code; experiment_ids (comma list); tolerance_pct DECIMAL(5,2) DEFAULT 10; status ('Draft'/'Final'); result ('Pass'/'Fail', NULL while Draft); product_kg DECIMAL(18,6); product_kg_source ('ELN'/'typed'); created_by; created_at; updated_at; finalised_by; finalised_at; is_deleted.
- `sg_norms_line`: line_id PK; check_id FK; rm_name; cas_number; final_norm_kg_per_kg DECIMAL(18,6); eln_mass_mg DECIMAL(18,4); eln_volume_ml DECIMAL(18,4); density_g_per_ml DECIMAL(10,4); actual_kg DECIMAL(18,6); actual_kg_source ('ELN'/'typed'); actual_kg_per_kg; deviation_pct; within_tolerance BIT.
- Index on project_code for the two header tables.
- Create them with a **temporary** `POST /api/dev/migrate/sg-b8?confirm=yes` (B7 pattern), removed in a follow-up commit after use.

## 2. API: new `routers/sgchecks.py`, included in `main.py`
Reuse the B7 conventions: local `_get_conn`, parameterised SQL only, Pydantic bodies, `project_code` regex `^[A-Z0-9]{4,12}$`, `/summary` routes declared before `/{project_code}`.

### Development check
- `POST /api/sg/dev-check/run` — body: project_code, product_name, cas_number, key_cas[], reaction_terms[], route_text. **Reads only; saves nothing.** Returns three evidence layers, each excluding the project's own code:
  1. **Same product:** projects/experiments whose `eln_projects.cas_number` equals the CAS, or whose project title / generic name / `eln_experiment_products.product_name` contains the product name (reuse the logic of `routers/fetch.py` CAS and product-name modes).
  2. **Shared starting materials:** other projects' experiments that use any of `key_cas` in `eln_experiment_materials.cas_number` (count per project, first 5 experiment numbers).
  3. **Same reaction type:** (a) keyword hits for each reaction term in objective / conclusion / procedure observations / material names (reuse `fetch.py` chemistry mode); (b) semantic hits from the AI Search index (`routers/search.py` client) on `route_text + reaction terms`, top 10, with reranker score; ≥ 2.3 marked "strong".
  - `suggestion` = Familiarization if layer 1 has any hit, else Development. Also returns `similar_chemistry` = number of distinct projects in layers 2 and 3 (strong hits only for 3b).
  - Prefill helper `GET /api/sg/dev-check/prefill/{project_code}`: product name and CAS from `eln_projects`, and the CAS of the limiting agents used in the project's experiments, when the code exists in ELN; empty otherwise.
- `POST /api/sg/dev-check`: saves a check with the inputs, the suggestion and the evidence. `PATCH /api/sg/dev-check/{check_id}` action `confirm` (confirmed_type + confirmed_by + note) or `reopen`.
- `GET /api/sg/dev-check/{project_code}`: latest check (and history). `GET /api/sg/dev-check/summary?codes=...`: per code, the latest **confirmed** type, confirmed_by, confirmed_at (null when none). The V7 script reads this.

### Norms check
- `GET /api/sg/norms/candidates/{project_code}?experiments=id1,id2`: for the chosen experiments, one row per RM (grouped by CAS, else name): total ELN mass (mg) and volume (mL) by unit code, plus the summed product dry weight. Missing values come back null, not 0.
- `POST /api/sg/norms`: create a Draft with lines. `PUT /api/sg/norms/{check_id}`: replace the lines and header values while Draft. Every value is editable; `actual_kg_source` / `product_kg_source` record whether a number came from ELN or was typed.
- The server computes, on every save: actual_kg = mass/1e6, or volume × density / 1000 (needs a density), unless typed; actual_kg_per_kg = actual_kg / product_kg; deviation_pct = (actual − norm) / norm × 100; within_tolerance = |deviation| ≤ tolerance. A line missing any input is "incomplete".
- `PATCH /api/sg/norms/{check_id}` action `finalise` (refused while any line is incomplete or product_kg is missing; sets result Pass when every line is within tolerance, else Fail) or `reopen` (back to Draft, result cleared).
- `GET /api/sg/norms/{project_code}`: latest check with lines. `GET /api/sg/norms/summary?codes=...`: per code, the latest **Final** check: result, finalised_at, and a detail text `RM: norm x, actual y, dev z% (out)` for lines out of tolerance, max 1,000 characters. The V7 script writes this to `eln_norms_` / `eln_norms__1`.

### Process data summary
- `GET /api/sg/process-data/{project_code}`: one row per experiment (newest first, at most 200): experiment number, date, status, product name, dry weight, crude and purified yield, purity, E-factor, atom economy, number of procedure steps, max procedure temperature when parseable. Plus completeness counts: experiments with dry weight, with yield, with purity, with procedure steps, out of total.

## 3. Dashboard (`dashboard/App.js`, no new packages)
- Rename the sidebar item to **Stage-gate** (sub "Review, checks, process data") and give its page four tabs for the chosen project code: **Review log** (existing panel), **Development check**, **Norms check**, **Process data**. The project view's "Review log" button opens the same tabs.
- Development check tab: inputs prefilled from the prefill route and editable; "Run check" shows the three layers (counts, experiment numbers, reranker scores) and the suggestion; "Save"; then the R&D lead "Confirm as Development / Familiarization" with a note; history below.
- Norms check tab: pick experiments (list from `/api/experiments?project_code=`), "Load from ELN", then an editable table (RM, CAS, final norm kg/kg, ELN mass, ELN volume, density, actual kg, actual kg/kg, deviation %, within ±10%) with incomplete cells highlighted; product kg editable; Save draft; Finalise; Reopen. Shows Pass / Fail.
- Process data tab: the completeness line on top ("dry weight in n of m experiments", etc.), then the table.
- Signed-in user email (`user.userDetails`) for created_by / confirmed_by / finalised_by.

## 4. Tests (`tests/test_sgchecks.py`)
- In-memory SQLite fake as in B7, plus a fake search client.
- Dev check: each layer, own project excluded, suggestion rule, prefill for a code with and without ELN data, confirm / reopen, summary returns only confirmed.
- Norms: mg and mL conversion, missing density → incomplete, typed overrides win, deviation and tolerance edge (exactly 10% is within), finalise refused when incomplete, Pass / Fail, reopen clears result, summary only Final, detail cut at 1,000 characters.
- Process data: completeness counts, 200 cap.
- Root suite and stagegate suite green; esbuild parse check of App.js.

## Rules
- Plan first and wait for my "go". Show the verbatim diff, stop before committing, `git commit -F` after my "yes". No push, merge or deploy without my "yes". PowerShell 5.1, one command per line.
- No Clappia calls. No stagegate status / baseline / backfill runs.

## Done when
- Tests green, diff approved, committed, merged and pushed on my "yes".
- Deployed (API + dashboard); tables created with the temporary endpoint, which is then removed (404).
- On the dashboard: a development check run and confirmed for one real project (e.g. H003E2) and for O459E7 with typed inputs; a norms check drafted, finalised and reopened on a project with ELN masses; process data shown for H003E2 with its completeness line.
