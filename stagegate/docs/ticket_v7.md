# V7 — stage-gate script reads the B8 ELN checks (24 Dec 2026)

Repo `C:\dev\eln-platform`, package `stagegate\`. Branch `feature/v7-eln-checks` from `899f075`.
Plan first and wait for "go". Show the verbatim diff, run both test suites, stop before commit. Commit with `git commit -F` only after "yes". No push or merge without "yes". PowerShell 5.1, one command per line.
**No Clappia calls and no ELN calls while building:** tests use fakes only. Do not run `status`, `baseline`, `backfill-flags` or `review-summary` against the real services, not even `--dry-run` (the Clappia API budget is spent until about 5 Jan).

## Sources (ELN API, live since B8 / B8.1)
- `GET {ELN_API_BASE}/api/sg/dev-check/summary?codes=A,B` → `{"projects":[{project_code, confirmed_type, confirmed_by, confirmed_at, check_id}]}`. `confirmed_type` is "Development", "Familiarization" or null.
- `GET {ELN_API_BASE}/api/sg/norms/summary?codes=A,B` → `{"projects":[{project_code, result, finalised_at, detail, check_id}]}`. `result` is "Pass", "Fail" or null (null = no Final check: never run, or reopened).
- At most 100 codes per call; every code gets a row.

## 1. New module `stagegate/eln_checks.py` (same pattern as `review_log.py`)
- One `prefetch(codes)` per command: one call per summary per 100 codes, through `eln.counted_get`, so the calls show in "ELN API calls this run".
- ELN unreachable or HTTP error: warn once per run ("ELN checks unreachable"), return None for every code, never stop the run.
- HTTP 404 on these routes (an ELN API older than B8): warn once ("ELN API older than B8: no ELN checks"), treat as no data.
- A module-level `RUN`, reset at the start of every crams status command (as `review_log.reset()`); `status --all` prefetches every code once, next to `review_log.reset().prefetch(codes, out)`.

## 2. Project Tracker `dev_type` (in `v5_pt_fields`)
- Source order: (a) the ELN confirmed type when `confirmed_type` is set; (b) otherwise Project Query `dev_fam` as today ("Not sure" or empty: left as it is).
- When both are set and differ: write the ELN value and add an `info` row: `dev_type: ELN check confirmed <X> (<confirmed_by>, <date>); Project Query dev_fam says <Y>`.
- ELN unreachable: fall back to (b), no change to today's behaviour.
- No new Clappia call: `dev_type` is part of the Project Tracker edit status already makes.

## 3. Process Design `eln_norms_` / `eln_norms__1` (in `write_process_design`)
- Wanted: Final check → `eln_norms_` = "Pass" or "Fail", `eln_norms__1` = `detail` (cut to 1,000 characters).
- No Final check in ELN and the record holds a value in either field → clear both (`""`), row text `ELN norms check not final; cleared`.
- Same record write as the review counts: one edit per record, only fields that changed. A project with no review entries but a norms result is still written (the current "no review-log entries; not written" early return must not block the norms part).
- Same rules as V6: one record per project, the PD_REFIRE safety rule (always on), held while Process Design is not in `V2_LIVE_APPS`.
- Switch: the existing `PD_REVIEW_WRITES_LIVE` covers both parts (no new switch). Update its comment in `data/settings.yaml` to "ELN review-log counts and the ELN norms result". Default stays false.
- Add `PD_FIELDS["norms_result"]` and `PD_FIELDS["norms_detail"]` to `PD_WRITES`.
- ELN unreachable: write only the review part; norms fields untouched; `info` row "ELN checks unreachable; norms not written".

## 4. P-3 evidence from ELN (in `evidence.py`)
P-3 today reads the Process Design field, so it cannot close until Process Design v2 is live and the writes are on. Read it from ELN instead, as P-4 / P-5 do:
- Final Pass → closed: `ELN norms check Pass (check <id>, finalised <date>): <detail>`.
- Final Fail → open: `ELN norms check Fail: <detail, first 200 characters>`.
- No Final check → open: `No final norms check in ELN` with the dashboard URL.
- ELN unreachable → fall back to the Process Design field rule as today (and its "not available yet" text when the field is not on the record).

## 5. Output
- `status`: one line after "review log:", e.g. `eln checks: dev check Familiarization (confirmed 24 Dec); norms Pass`, or `no confirmed dev check; no final norms check`, or `ELN checks unreachable`.
- `review-summary`: two more lines per project, the same text. Still 0 Clappia calls.

## Tests (fakes only)
- Module: batching over 100 codes, one prefetch per run, unreachable warned once, 404 warned once.
- `dev_type`: ELN only; Project Query only; both agree; both differ (ELN wins + info row); ELN unreachable (Project Query used); "Not sure" + no ELN (left as it is).
- Process Design: Pass, Fail, cleared after reopen, unchanged → no write, norms with no review entries, PD_REFIRE skip, switch off → "would update", Process Design not in `V2_LIVE_APPS` → held, ELN unreachable → review part only.
- P-3: Pass closed, Fail open with detail, none open, unreachable → field fallback.
- `status` and `review-summary` lines; the ELN call count includes the two summaries.

## Out of scope
No change to the ELN API, the dashboard or Clappia. No settings change other than the comment. Settings defaults stay off; nothing is switched on.

## After merge
Nothing to deploy (script only). Process Design is read, written and its G3 evidence (P-3/P-4/P-5) computed only for projects at G3. O459E7 is at G1, so after the API reset (~5 Jan):
- `status --project O459E7 --dry-run`: expect the "eln checks:" line (dev check Familiarization; norms Pass) and `dev_type` → Familiarization if the Project Tracker record carries the field (else "not available yet"). No P-3/P-4/P-5 and no Process Design write (not at G3).
- `status --project H003E2 --dry-run` (G3): expect P-3 open "No final norms check in ELN" (its norms check is a Draft), no Process Design norms write (nothing stored, nothing Final), and the review-log lines as V6.
- In the report, say whether `--gate G3` would evaluate O459E7's G3 evidence read-only; if it would, that is the end-to-end check of P-3 Pass and P-5 closed.
