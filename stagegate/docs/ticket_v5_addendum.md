# Ticket V5 – addendum (23 Dec 2026, 15:15 IST; sections E updated 24 Dec)

Read with `docs\ticket_v5.md`. Adds what the Clappia v2 builds of 23 Dec need from the script. Same branch (feature/stage-gate-v5), same rules: missing v2 fields = "not available yet" (no error) until the app's live version is switched to v2.

## A. New fields the script WRITES (all read-only in the UI)

| App | Field | Value |
|---|---|---|
| Project Tracker | `dev_type` | "Development" or "Familiarization", copied from 1. Project Query `dev_fam` ("Not sure" → leave empty). Drives `data/g2_familiarization.yaml` (item 3) |
| Project Tracker | `sg_g3_ready` | "Yes" when every G3 Critical item is closed or baselined, else "No". Baselined projects already in Campaign → "Yes" |
| Project Tracker | `sg_chemist_baseline` | Chemist email at baseline (item 4). When chemist_email changes, status creates the C0-0b Note, then sets it to the new email |
| Sourcing Readiness | `sr_lines_pass` | Summary per stage, e.g. "Lab 3/3 · Pilot 1/4", over the repeating RM lines (`rm_stage`; passed = `rm_coa_status` Pass AND `rm_qc_sign` present) |
| Sourcing Readiness | `sr_ready_lab`, `sr_ready_pilot`, `sr_ready_comm` | "Yes" when that stage has ≥ 1 line and all its lines passed, else "No". One Sourcing Readiness record per project (not per stage); `sr_stage` / `sr_ready` are being deleted |

## B. New evidence fields the script READS

| Item | Closes when |
|---|---|
| G1-09 | 2. R&D Update `norms_status` = "Approved" (set by the workflow when Devendar signs `norms_sign`; date in `norms_sign_date`) + Project Tracker `budget_sample_file` + `pm_sign_sample` (date `pm_sign_sample_date`) |
| P-4 PDR approved | Process Design `pdr_status` = "Approved" (date `pdr_approved_date`) |
| P-6 PFD acknowledged | Process Design `pfd_ack_sign` present (date `pfd_ack_date`) |
| P-7 pilot budget signed | Project Tracker `budget_pilot_file` + `pm_sign_pilot` (date `pm_sign_pilot_date`) |
| P-8 pilot RM lines Pass | The project's Sourcing Readiness record has `sr_ready_pilot` = "Yes" |
| P-2 data uploads | Process Design `pd_opt_report`, `pd_stability`, `pd_dsc_rc`, `pd_mass_balance`, `pd_solvent_rec` (list which are present) |
| P-9 reproducibility | 4. Pilot repeating `batch_yield` (≥ 2 batches; report spread) |
| Sample gate, runs | 3. Lab Scale repeating "Sample preparation report": count copies with `sp_date` filled; ≥ 3 required |
| Sample gate, QA release | 3. Lab Scale per batch `qa_decision` = "Released" + `qa_sign` present |
| Hand-over (BD-01…06) | 1. Project Query `ho_scope`, `ho_techpack`, `ho_devfam`, `ho_poc`, `ho_spec`, `ho_price` (Received / Not applicable count as done) and `*_rcvd` dates; target prices `tp_sample`, `tp_pilot`, `tp_comm`, `tp_comm_vol` |
| Change control | Project Tracker repeating `chg_*` log: any entry after baseline without `chg_approval_sign` → open Note |

## C. Pilot start guard (Project Tracker `sg_pilot_start_guard`)
Blocks saving a record where `sg_current_gate` = "G3 Pilot", `pilot_ini_1` is filled and `checkpoint_status` does not start with "Yes". When `open-gate G3` runs on a project whose `pilot_ini_1` is already filled, write `checkpoint_status` = "Yes — pilot already started (baselined)" in the same run, or that project can no longer be saved.

## D. Fire-once-per-round flags – backfill at go-live (one-off command, dry-run first)
One record per project; a record goes round the same sections more than once. Most flags therefore hold a round key, `"v" & <value>` (the workflow writes `CONCATENATE("v",{field}…)`), and a step fires again when the key changes. The backfill must write the same string the workflow would compute, so read the field values back through the API and compare on a test record first (O459E7) before running on real ones.

Run on existing records only:

| App | Flag ← value |
|---|---|
| 3. Lab Scale | `pd_docs_sent` ← "v"&process_wr&rmc_sheet if `send_to_pd` = Yes · `rm_delivery_task` ← "v"&order_plac if filled · `rm_approval_sent` ← "v"&rm_deliver if filled |
| 2. R&D Update | `sg_review_sent` ← "v"&ros_internal if `int_review` = Yes · `sg_process_sent` ← "v"&process_writeup if `process_send` = Yes · `sg_goahead_sent` ← "v"&paper_cost&final_cost_2 if `give_goahe` = Yes · `sg_norms_email_sent` ← "v"&rm_norms_f if filled |
| 1. Project Query | `sg_rd_sent` / `sg_process_sent` / `sg_supp_sent` ← "Yes" if the matching Send to = Yes · `sg_pdb_created` ← "Yes" on every new-project record |
| 4. Pilot | `rm_delivery_key` ← "v"&order_plac if filled |
| Project Tracker | `pm_sign_*_ref` ← "v"&signature if signed (none yet) |
| Process Design | `sg_pdr_file_ref`, `sg_pdr_rd_ref`, `sg_pdr_pe_ref`, `sg_pfd_ack_ref` (none yet) |

If the exact string cannot be matched reliably, skip the backfill and accept that each step fires once more on the record's next save after go-live.

Key formats seen on test records (23 Dec): a file or signature key is "v" + the file reference Clappia hands to formulas, e.g. `vCOV908887-PRO965413-1798015097901-464mda8dn5hi00000000/TEST_O459E7_RM_norms_v1.txt` and `vCOV908887-PRO965413-1798015097901-5f0n9elbk3em00000000/SIG-20261223_172824a2m.jpeg`. A date key is "v" + the date as YYYY-MM-DD (see E2).

Caution: these edits trigger the live edit workflows. Run the backfill only AFTER v2 is live (the v2 conditions then see the flag and stay quiet), in the same maintenance window, and never with the trigger fields changed. Project Query edits still send the "Project Update from BD" email on each save – batch Project Query last and tell Harendra first, or skip Project Query backfill and accept one extra Product Database row per project on its next save.

## E. Changes after v2 testing (23 Dec, 17:00–18:30 IST)

| # | Change | What the script must do |
|---|---|---|
| E1 | All workflow-written dates are now YYYY-MM-DD (`norms_sign_date`, `pdr_approved_date`, `pfd_ack_date`, `pm_sign_sample_date`, `pm_sign_pilot_date`, `*_rcvd` in Project Query). A day-first date shows in the form but is blank in the Submissions table | Read dates as YYYY-MM-DD; also accept DD-MM-YYYY (test record GTR29237387 still has two). Never write a date day-first |
| E2 | Date round keys were broken: `CONCATENATE("v",{date})` gives `v[object Object]` for every date, so a new order or delivery date never re-fired. Now `CONCATENATE("v",TEXT({date},"YYYY-MM-DD"))` in 3. Lab Scale (`rm_delivery_task` ← `order_plac`, `rm_approval_sent` ← `rm_deliver`) and 4. Pilot (`rm_delivery_key` ← `order_plac`, `rm_delivery_task` ← `final_rm_d`), new and edit flows | Backfill date keys as `"v" + YYYY-MM-DD`. Lab Scale test record PNB08329415 holds `v[object Object]`; overwrite it |
| E3 | 2. R&D Update: a go-ahead now sets the record status to "RMC Approval" (status added to live and v2 on 23 Dec; workflows check it against live). The separate go-ahead status steps and the rejected re-arm branch are gone; a go-ahead after "RMC Rejected" re-fires on the next save with go-ahead = Yes | Treat status "RMC Approval" as "RMC sent, awaiting approval". G1-09 still keys on `norms_status` |
| E4 | 2. R&D Update: `norms_sign_ref` holds `"v" + signature`; a new norms file sets `norms_status` back to Pending until Devendar signs again | Backfill `norms_sign_ref` ← "v"&norms_sign where signed |
| E5 | 4. Pilot: the delivery-approval If (empty condition before) now fires once per Final RM Delivery Date (`final_rm_d`): approval to Process Engineering. "Not delivered" clears both the date and `rm_delivery_task`. The field `rm_delivery_task` (label still "System: RM delivery task created") now holds that approval key | Backfill 4. Pilot `rm_delivery_task` ← "v"&YYYY-MM-DD of `final_rm_d` where filled, plus `rm_delivery_key` ← "v"&YYYY-MM-DD of `order_plac` |
| E6 | All stage-gate writes in Project Query and R&D Update happen in one combined step per flow (no lost writes). Process Design and Project Tracker write each pair in one step | Nothing; reads are unchanged |
| E7 | A v2 test save also makes the live edit workflow run once on the same record (Clappia re-runs on the workflow's own edit). Until go-live, never test Project Query, Lab Scale or 4. Pilot triggers on v2 | Nothing; operational note |
| E8 | Backfill sizing (24 Dec, Workflow Manual 14.9): R&D Update 252 of 259 records need flags (240 norms file, 197 go-ahead, 10 process, 1 review); Lab Scale 4 (Send to PD = Yes); Project Query 161 sends + 420 `sg_pdb_created` (optional: live already fires these on every save); 4. Pilot 0 | `backfill-flags` takes `--app rd|labscale|pq|pilot`; one edit per record carrying all its flags; dry run prints the call count before any write; refuses `--live` when the estimated calls exceed a `--max-calls` value (default 300) |

## V5.2 (24 Dec) – field facts from the Clappia designer

- **Checklist `evidence_url`** is single-line text with Validation = Url: only the source record's Clappia link
  (`https://covvalent.clappia.com/app/<APP_ID>/submissions/<submissionId>`) is written; summaries go to the status
  output only.
- **Checklist edit workflow (live)** fires on AND(item_id = "L-7", ticked = "Yes", finance_sent = "") and emails
  Finance once: the script never ticks L-7. `CHECKLIST_EDITS_LIVE` stays false until go-live. "Must close before" now
  has "Before pilot start".
- **Process Design (QPG427984):** P-4 `pdr_status` "Draft" / "In review" / "Approved" (+ pdr_rd_sign, pdr_pe_sign,
  pdr_approved_date); P-5 manual (pdr_open_comments free text, pdr_review_rounds text count; shown only); P-3 manual
  (B8); GATE-2 tech_trans_1, closure_re (files), close_pe_sign, close_rd_sign (signatures), no EM signature field
  ("EM sign-off not captured in Clappia"); P-2 and P-6 unchanged.
- **Sourcing Readiness (CVB534684):** rm_stage "Lab sample" / "Pilot" / "Commercial" (exact); rm_coa_status
  "Pending" / "Pass" / "Fail"; rm_qc_sign signature; sr_ready_lab / sr_ready_pilot / sr_ready_comm "No" / "Yes";
  sr_lines_pass text.
- **4. Pilot (LAB467963):** repeating batch_yield, batch_recovery, batch_coa feed the P-9 summary.
- **Project Tracker:** dev_type "Development" / "Familiarization"; sg_g3_ready "No" / "Yes"; sg_chemist_baseline text.
- **Backfill multi-file keys:** "v" + the inner strings joined with "||". Confirmed 24 Dec on R&D v2 (record
  ZCC64374687); "," and "&" inside a file name stay as they are. Counted as "multi-file"; the dry-run footer names a
  multi-file live-check candidate for the go-live check.
