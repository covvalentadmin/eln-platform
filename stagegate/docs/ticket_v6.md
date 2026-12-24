# Ticket V6: review-log evidence in the stage-gate script (plus B7.1)

Repo: `C:\dev\eln-platform`. Branch `feature/v6-review-evidence` from `main` (72527b0).
Part A changes the ELN API and dashboard (root). Part B changes the stage-gate script (`stagegate\`).

## Correction to the B7 ticket
The B7 ticket said the review counts feed item P-3. `data/g3_core.yaml` says otherwise:

| Item | Class | Meaning | Source after this ticket |
|---|---|---|---|
| P-3 | Standard | Final RM norms verified against actual consumption (±10%) | Process Design v2 `eln_norms_` (filled later by B8) |
| P-4 | Critical | PDR approved by PD and QA with every review query closed | `pdr_status` (as now) + PDR queries open = 0 (ELN review log) |
| P-5 | Standard | Demo batch complete: every step closed in the review log | Demo-batch entries open = 0 and closed ≥ 1 (ELN review log) |

## Process Design v2 fields (added 24 Dec, live version still Initial Version)
| Field ID | Label | Type | Section |
|---|---|---|---|
| `open_revie` | Open review entries (ELN) | number | Process Design Report (PDR) review |
| `closed_rev` | Closed review entries (ELN) | number | Process Design Report (PDR) review |
| `eln_norms_` | ELN norms check (within 10%) | dropdown Pass / Fail | Final RM norms to Supply |
| `eln_norms__1` | ELN norms check detail | multi-line | Final RM norms to Supply |

## Part A: ELN API and dashboard (B7.1)
1. `GET /api/review/summary`: add per-source counts `open_pdr`, `closed_pdr`, `open_demo`, `closed_demo` to each row. Keep every existing key and its meaning. Deleted rows are still never counted.
2. Wording: in `routers/review.py` (docstring) and `dashboard/App.js` (ReviewView subtitle and the panel comment), replace "stage-gate item P-3" with "stage-gate items P-4 (PDR queries) and P-5 (demo batch)".
3. Tests in `tests/test_review.py` for the new keys, including a project with entries of only one source.

## Part B: stage-gate script (crams profile)

### B1. ELN review reader (new `stagegate/review_log.py`, read only)
- `summary(codes)` → `{code: counts}` via `GET {ELN_API_BASE}/api/review/summary?codes=...`, at most 100 codes per call. Reuse `ELN_API_BASE` and `http_get_json` from `stagegate/eln.py`.
- `entries(code)` → the entries via `GET {ELN_API_BASE}/api/review/{code}`.
- ELN unreachable or an HTTP error: warn once per run; the items that need it stay manual with "ELN review log unreachable". Never an exception that stops the run.
- These are ELN API calls, not Clappia calls. Count them separately and print `ELN API calls this run: n` next to the Clappia line.

### B2. Field map
- `profiles.PD_FIELDS`: add `review_open: "open_revie"`, `review_closed: "closed_rev"`, `norms_detail: "eln_norms__1"`; set `norms_result: "eln_norms_"`.
- These are Process Design v2 fields, so they are "not available yet" until Process Design is in `V2_LIVE_APPS`.

### B3. Evidence (`evidence.g3_evidence` gets the project's review counts)
- **P-5 (Standard):** closed when `open_demo == 0` and `closed_demo >= 1`. Evidence: `Demo batch log (ELN): n closed, m open`, then the existing `pdr_review_rounds` / `pdr_open_comments` text. No demo-batch entries: open, "no demo-batch entries in the ELN review log". The source is the ELN API, so P-5 works before Process Design v2 is live. URL: the dashboard, `https://zealous-field-085c0ae00.7.azurestaticapps.net`.
- **P-4 (Critical, evidence only, unchanged rule that the approver decides):** add `; PDR queries (ELN): n open, m closed` to the evidence. `ready` only when `pdr_status = Approved` and `open_pdr == 0`.
- **P-3 (Standard):** `eln_norms_ = Pass` → closed; `Fail` → open, with the first 200 characters of `eln_norms__1`; empty → open, "ELN norms check not run yet (B8)". Before Process Design v2 is live: "not available yet", as for the other v2 fields.

### B4. Write the two counts to Process Design (the script's first Process Design write)
- `open_revie = open_pdr + open_demo`, `closed_rev = closed_pdr + closed_demo`. Only these two fields. One edit per record, and only when a value differs from the record.
- Skip projects with no review entries (no 0/0 writes), unless the record already holds a value.
- Written only when Process Design is in `V2_LIVE_APPS` **and** the new switch `PD_REVIEW_WRITES_LIVE` (settings.yaml, default `false`) is true. While false, list them as "would write".
- **Safety rule, always on (as `LS_SEND_TO_SUPPLY`):** the Process Design edit workflow has branches that run on every edit. Skip the record, with the reason in the row, when any of these hold: `equipment_ = Yes`, `send_final = Yes`, `send_mappi = Yes`, `send_mappi_1 = Yes`, `send_to_bd = Yes`, `overheads__2 = Yes`, or `project_ca = Solvent Recovery`.

### B5. Note for each open "R&D change needed" entry
- For projects with `rd_change_open > 0`, read `entries(code)`. For each Open entry with `rd_change_needed = true`, create one Checklist Note through the existing Note path (as for C0-0b):
  - gate = the project's current gate; item_id `RV-<review_id>`; class Note; acknowledger = the R&D lead signer, as for other Notes;
  - idempotency_key `<code>-RV-<review_id>`, so it is created once;
  - text: `R&D change needed (review log #<id>, <source> step <n>): <entry, 200 chars>. R&D response: <rd_response, 200 chars>. Close the entry in the ELN dashboard review log once the change is made.`
- The script never edits or closes these Notes.

### B6. New read-only command
- `python -m stagegate review-summary --profile crams (--project <code> | --codes <file>)`: prints code, PDR open/closed, demo open/closed, R&D change open. **No Clappia calls**, so it can run before the API reset.

### B7. Status output
- One line per project: `review log: PDR o/c, demo o/c, R&D change open k` (or "unreachable" / "no entries").

### B8. Tests
- Mocked ELN responses, no network: P-3 (Pass / Fail / empty / v2 not live), P-4 ready rule, P-5 (none / open / all closed / only PDR entries), B4 (switch off, v2 not live, unchanged values, each safety field, Solvent Recovery, no entries), B5 (created once, only Open + rd_change_needed, text cut to 200), reader errors, the >100 code split, `review-summary` makes zero Clappia calls.
- Root suite (44 + new) and stage-gate suite (787 + new) green.

## Rules
- Do not run `status`, `baseline` or `backfill-flags`, not even with `--dry-run`: about 10 Clappia API calls are left until the reset around 5 Jan. `review-summary` (ELN only) is allowed.
- Plan first and wait for my "go". Then implement with tests, show the verbatim diff (git add -N for new files) and stop before committing. Commit with `git commit -F` after my "yes". No push or merge without my "yes". PowerShell 5.1, one command per line.

## Done when
- Both suites green; diff approved and committed.
- After deploy of Part A: `python -m stagegate review-summary --profile crams --project O459E7` prints PDR 0 open / 2 closed, demo 0 open / 3 closed, R&D change open 0 (entries from the 24 Dec B7 test).
- After the API reset (with my "yes"): `status --project O459E7 --dry-run` shows P-5 closed from the ELN log, the P-4 evidence line, and P-3 "not available yet".
