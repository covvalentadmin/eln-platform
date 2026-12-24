# Ticket V5 — stage-gate script for the complete v0.3 tool (Claude Code)

Repo `C:\dev\eln-platform\stagegate`, branch `feature/stage-gate-v5` from `main` (f2b1a25). Workflow Manual §14 is the plan; this ticket is builds V4.2 + B9a + B9b. Read with `docs\ticket_v5_addendum.md` (sections A–E), which adds what the Clappia v2 builds of 23 Dec need.
Rules: plan first and wait for "go" · implement with tests · `python -m pytest -q` green · verbatim diff (new files via `git add -N`) · stop before commit · `git commit -F .git\COMMIT_V5.txt` after "yes" · no push or merge without "yes" · PowerShell 5.1, one command per line · never pass `--live` in a dry run.

## Context
- Profile `crams`, 17 enabled projects (12 at G2, 5 at G3), allow-list `data/sg_allowlist.txt`. Add `O459E7` (test project, created 23 Dec).
- Clappia API budget: ~930 of 1,000 calls used this month (resets ~5 Jan). Every live command prints its call count; keep bulk reads.
- New Clappia fields come from the v2 builds (B2, B3, B6, B10, B11, B13). They exist only in each app's v2 version until go-live: the script must treat a missing field as "not available yet" (log once, no error) so it runs against v1 and v2.

## Changes

| # | Change | Detail |
|---|---|---|
| 1 | Write 3. Lab Scale (V4.2) | For each enabled project with a Lab Scale record (`project_fo` = code): write only `sg_enabled`, `checkpoint_status`, `sg_l8_ok`, and only when the value changed. `sg_l8_ok` = "Yes" when L-8's decision is Approve or Approve with conditions, else "No". Safety rule until Lab Scale v2 (fire-once flags `pd_docs_sent`, `rm_delivery_task`, `rm_approval_sent`) is live: write a record only if `send_to_pd` <> "Yes" AND `order_plac` is empty AND `rm_deliver` is empty; otherwise skip with reason "Lab Scale workflow would re-fire". Setting `LABSCALE_FIRE_ONCE_LIVE=true` in settings drops the safety rule. Project Query stays never-written. |
| 2 | G1-09 rule (B9a) | G1-09 "Costing done" closes only when 2. R&D Update (PRO965413, matched on `project_co`) `norms_status` = "Approved" AND Project Tracker `budget_sample_file` and `pm_sign_sample` are non-empty. Until those fields exist, G1-09 stays a manual item. |
| 3 | Familiarization variant | New `data/g2_familiarization.yaml` = list of G2 item IDs to drop. Default list: empty (decision #8 open). When Project Tracker `dev_type` = "Familiarization", `open-gate G2` and `baseline` skip those items. Tests with a non-empty fixture list. |
| 4 | Chemist change Note (B11) | Project Tracker `sg_chemist_baseline` (new, script-written) holds the chemist the checklist was built for. When `chemist_email` differs on a status run, create Note item `C0-0b` "Chemist changed from X to Y: hand over the PHA Level 1 file and executive summary", acknowledger = R&D lead, at the project's current gate, then update `sg_chemist_baseline`. One Note per change (idempotency key includes the new email). First run on a project only fills `sg_chemist_baseline`. |
| 5 | L-1 per process step | Not built (decision #6 open). L-1 criterion text gains: "List the PHA Level 1 file of every process step in the evidence." Template text change only. |
| 6 | G3 template (B9b) | New `data/g3_core.yaml` (items below). `open-gate --gate G3`, `status --gate G3`, `baseline` opens G3 for the 5 G3 projects (H000E03, H001E09, H002E00, H003E2, O424E00). `sg_cleared_stage` may move to Campaign when G3 is Green. Gate decision = Project Tracker `send_to_comm` with new guard field `sg_g3_ready` (B13). Write list adds `sg_g3_ready`. |
| 7 | Auto-evidence for G3 items | Where the source field exists, the script sets the item's evidence and ticks it (Standard) or leaves the decision to the approver (Critical) — see "Source" column. Items without a source stay manual. |
| 8 | Docs | Update README command table; print new skip reasons in the dry-run table. |

## G3 core template — `data/g3_core.yaml` (11 items)

| item_id | Title | Class | Owner role | Approver | Checkpoint | Source for auto-evidence |
|---|---|---|---|---|---|---|
| P-1 | PHA stage-2 (Level 2) done and approved before the pilot starts; owner = Process Design engineer if no SPR, Safety engineer if SPR exists | Critical, hard stop | Process engineer | R&D lead (until named) | Before pilot start | — (manual; file link) |
| P-2 | Optimised process, CPPs, impurity fate, stability, safety (DSC / RC), mass balance, effluent and solvent recovery data uploaded | Standard | R&D lead | — | Before gate decision | Process Design §3 uploads non-empty |
| P-3 | Final RM norms verified against actual consumption (tolerance ±10% default) | Standard | R&D lead | — | Before gate decision | Process Design "Final RM norms to Supply" result (B8) |
| P-4 | PDR approved by PD and QA with every review query closed | Critical | R&D lead | Process engineer | Before gate decision | Process Design PD + QA signatures non-empty AND Open review entries = 0 |
| P-5 | Demo batch complete: every step closed in the review log | Standard | Process engineer | — | Before gate decision | Process Design Open review entries = 0 (demo source) |
| P-6 | PFD circulated and acknowledged by engineering (EM) | Standard | Process engineer | — | Before pilot start | Process Design EM acknowledgement non-empty |
| P-7 | Pilot budget at actual price uploaded and signed by the PM | Standard | Project Lead | — | Before pilot start | Project Tracker `budget_pilot_file` + `pm_sign_pilot` non-empty |
| P-8 | All pilot RM lines received with CoA = Pass | Standard | Procurement | — | Before pilot start | Sourcing Readiness lines for code + stage Pilot: none Pending/Fail |
| P-9 | Reproducibility: 3 pilot batches within spec; yield, recovery and RMC confirmed at scale | Critical | Pilot coordination | Sponsor | Before gate decision | 4. Pilot batch rows (B12) |
| P-10 | Scale-up readiness assessment written | Standard | Process engineer | — | Before gate decision | — (manual) |
| GATE-2 | Process tech-transfer report signed by PD, R&D and EM (TT-1); Sponsor approves commercial | Critical | Process engineer | Sponsor | Before gate decision | Process Design closing-report signatures non-empty |

Hard stop P-1 keeps G3 Red; "Pilot may start" (new `checkpoint_status` text at G3) = Yes only when P-1, P-6, P-7, P-8 are closed.

## Tests
- Lab Scale write: changed → written; unchanged → no call; safety rule skip; flag on → no skip; field missing → logged once.
- G1-09: each of the 3 conditions false → open; all true → closed.
- Familiarization: drop list honoured; empty list = full G2.
- Chemist change: first run fills baseline only; change → one Note; re-run → no duplicate.
- G3: preview/dry-run counts (11 items, 5 Critical incl. 1 hard stop), open-gate idempotent, status light, `sg_cleared_stage` → Campaign only on Green, never backwards.
- All 633 existing tests stay green.

## Run order after merge
1. `python -m stagegate baseline --profile crams --codes data/sg_allowlist.txt` (dry run) → review G3 rows.
2. `python -m stagegate status --profile crams --all --dry-run` → check Lab Scale skip reasons. (status writes unless `--dry-run` is given; it has no `--live` flag.)
3. Live only after Aqeedat's "yes"; then `python -m stagegate status --profile crams --all`.
