# stagegate — Stage-gate MVP v0.1 (G1 only)

TEST — not a gate decision. Builds G1 checklists from the kickoff register and writes them to the `SG-TEST ·` Clappia apps.
Branch: `feature/stage-gate`. No Azure, no ELN, no SharePoint integration in v0.1.

## Layout
| Path | What |
|---|---|
| `data/g1_core.yaml` | G1-01..G1-13, verbatim from spec |
| `data/flag_rules_g1.yaml` | 15 G1 flag rules (DF-S1/S2/S5, R1/R2/R3/R5/R11, G1/G2/G6/G7, L2/L5/L7) |
| `data/learning_map_deferred.yaml` | Learning IDs for G2–G4 rules not loaded yet; rows land at the right gate, never dropped |
| `data/settings.yaml` | Role → Project Master field map, fallbacks, G1-11 class (open decision #3) |
| `schema/kickoff_sidecar.schema.json` | Sidecar contract (5 register fields **assumed**: risk, score, confidence, evidence, learning_id) |
| `stagegate/engine.py` | Pure classifier: `build_checklist(project, sidecar, lib) -> (items, log)` |
| `stagegate/readiness.py` | Traffic light + gate-ready from Gate Items records |
| `stagegate/cli.py` | `preview`, `inject`; `status` (Day 4) |
| `stagegate/clappia.py` | Thin stdlib client: create / edit / getSubmissions (`x-api-key` auth), tiny `.env` loader |
| `stagegate/readback.py` | Read-after-write check: waits until written records are visible (V3.3) |
| `stagegate/baseline.py` | crams `baseline`: start point of projects already running (V4) |
| `data/sg_allowlist.txt` | The only project codes the crams profile may write to (V4; 17 codes since V4.1) |
| `stagegate/signoff.py` | crams role sign-off: done-by person and Clappia signer per role (V4.1) |
| `stagegate/eln.py` | crams chemist suggestion from the ELN API, read only (V4.1) |
| `data/clappia_signers.txt` | The Clappia users who may sign crams checklist items (V4.1) |
| `data/crams_roles.yaml` | crams role defaults, project leads, signer fallbacks, display names (V4.1) |
| `data/eln_authors.yaml` | ELN username → email for the Chemist role (V4.1) |
| `data/g3_core.yaml` | G3 (pilot) core template, P-1..P-10 + GATE-2 (V5) |
| `data/g2_familiarization.yaml` | G2 items a Familiarization project skips (V5; empty = full G2) |
| `stagegate/evidence.py` | V5 auto-evidence (G1-09, G3 items) and the Sourcing Readiness summary, read only |
| `stagegate/fields.py` | V5 date reading (YYYY-MM-DD and DD-MM-YYYY; writes YYYY-MM-DD) and v2 "not available yet" |
| `stagegate/backfill.py` | crams `backfill-flags`: fire-once flags of existing records at v2 go-live (V5) |
| `stagegate/inject.py` | Idempotent write: Project Master upsert → missing Gate Items → G1 Gate Decision |
| `fixtures/FX-{1,2,3}.json` | Clean / hazardous / blocked; role holders = pilot users |

## Run
```
pip install -r requirements.txt
python -m pytest -q
python -m stagegate.cli preview fixtures/FX-2.json
python -m stagegate.cli inject fixtures/FX-1.json --dry-run   # no API calls at all
```

`inject` exits unless `SG_ENABLED=true`, and refuses non-`FX-` project codes without `--allow-live`.
A live run needs `CLAPPIA_API_KEY` and `CLAPPIA_USER_EMAIL` in `.env`. Re-runs are safe: Gate Items
are matched on `idempotency_key`, and the Gate Decision on `project_code` + `gate`.

## Profiles (V3)

`--profile test` (default) is everything above: the SG-TEST apps from `.env`, fixtures FX-1..FX-5, unchanged.
`--profile crams` runs against the live CRAMS apps (workplace COV908887); apps, field maps and the hard-coded
write allowlists are in `stagegate/profiles.py`, the commands in `stagegate/crams.py`.

| Role | App | Script writes |
|---|---|---|
| Projects record | Project Tracker PRO634792 | sg_current_gate, traffic_light, open_critical, open_standard, unacked_notes, sg_blockers, checkpoint_status, sg_g1_ready, sg_g2_ready, sg_g3_ready, sg_cleared_stage, last_engine_run; V5: dev_type, sg_chemist_baseline (once, never overwritten) |
| Checklist items | Stage-Gate Checklist STA077565 | creates items (same fields and idempotency key as SG-TEST Gate Items); V5: evidence_url / ticked on template items (`CHECKLIST_EDITS_LIVE`) |
| G1 hand-over + G2 checks | 3. Lab Scale Development VEN417614 | V5: sg_enabled, checkpoint_status, sg_l8_ok (changed values only; safety rule below) |
| Status category guard | 1. Project Query PRO348491 | read only (V4.1 workflow guard) |
| RM lines | Sourcing Readiness CVB534684 | V5: sr_lines_pass, sr_ready_lab / _pilot / _comm (`SOURCING_WRITES_LIVE`) |
| Costing norms (G1-09) | 2. R&D Update PRO965413 | read only (status); flags via `backfill-flags --app rd` |
| G3 evidence | Process Design QPG427984, 4. Pilot LAB467963 | read only (status); Pilot flags via `backfill-flags --app pilot` |

V4.1 workflow guard: Project Query runs its edit workflow on every save and acts on the record's current values
(emails, RM-norms tasks, duplicate Project Tracker records and a Product Database record on every edit). No command
writes its fields (`profiles.WORKFLOW_GUARDED`): `status` reads it and shows "not written (workflow guard)" as info;
`seed-fx` still creates no Lab Scale record.

V5 Lab Scale safety rule: `status` writes Lab Scale again, only the values that changed, and skips a record whose
edit workflow would re-fire (send_to_pd = Yes, or order_plac or rm_deliver filled): "Lab Scale workflow would re-fire
(...); not written". Set `LABSCALE_FIRE_ONCE_LIVE: true` in `data/settings.yaml` once Lab Scale v2 (fire-once flags)
is live. V5.1: a record with send_to_su = Yes is always skipped, also with that switch on ("Lab Scale workflow would
re-fire (Send to Supply = Yes)"): branches if / if_6 create, or archive and recreate, the Supply task and email
team.supply on every edit, and v2 has no fire-once flag for them.

V5 switches in `data/settings.yaml`, all `false` until checked live; off, a live run lists the edits as "would ..."
and makes none of them:

| Switch | Covers |
|---|---|
| `LABSCALE_FIRE_ONCE_LIVE` | lifts the Lab Scale safety rule |
| `CHECKLIST_EDITS_LIVE` | Checklist evidence_url / ticked edits from auto-evidence |
| `SOURCING_WRITES_LIVE` | Sourcing Readiness summary fields |

V5 v2 fields: a field that exists only in an app's v2 version is "not available yet": skipped, noted once per run,
never an error. Dates are read as YYYY-MM-DD or DD-MM-YYYY and written YYYY-MM-DD only. R&D Update status
"RMC Approval" is shown as "RMC sent, awaiting approval".

```
python -m stagegate.cli seed-fx fixtures\FX-6.json --profile crams          # TEST ONLY, SG_TEST_CODES only
python -m stagegate.cli inject --project O459E6 --profile crams
python -m stagegate.cli status --project O459E6 --profile crams --dry-run
python -m stagegate.cli status --all --profile crams --dry-run              # every allow-listed project
python -m stagegate.cli open-gate --project O459E6 --gate G2 --profile crams
```
crams always takes `--project` (Clappia is the source of truth; no fixture). `--dry-run` reads but writes nothing.
**`status` writes unless `--dry-run` is given** (it has no `--live` flag); `baseline` and `backfill-flags` are dry
runs unless `--live`.
Guards: `SG_ENABLED=true`; the code must be in `data/sg_allowlist.txt` (`--allow-live` does not override it; refused
before any API call; `seed-fx` uses `SG_TEST_CODES` instead, so test data never reaches a real project); the Project Tracker record must have sg_enabled = Yes; every item
owner/approver is on `data/clappia_signers.txt` (V4.1; `seed-fx` keeps `pilot_allowlist`). Never creates or deletes Project Tracker / Lab Scale / Project Query records (seed-fx's one Lab
Scale create excepted, and blocked by the workflow guard), never writes end_applic_1, Project Tracker sg_enabled, any Send to / Send for field,
task_for_r_1 / task_for_p, current_st_2 / current_st_3 or Checklist finance_sent.
Kickoff risks come from the Project Tracker repeating section (`stagegate/risks.py`); the row's stage is the
rule's `stage` in `data/flag_rules_g1.yaml`, unknown rules are skipped and reported.
G1 Green = all G1 items closed + send_to_rd = Yes + Lab Scale ownership_accepted = Accepted;
G2 Green = all G2 items closed + send_to_pilot = Yes; V5: G3 Green = all G3 items closed + send_to_comm = Yes, and
sg_cleared_stage then reaches Campaign. sg_cleared_stage never moves backwards.
V5 at G3, checkpoint_status says whether the pilot may start: Yes only when every "Before pilot start" item (P-1, P-6,
P-7, P-8) is closed; once the pilot has started (pilot_ini_1 filled) it always starts with "Yes — pilot already
started" (addendum C). V5 auto-evidence: G1-09 closes only when R&D Update norms_status = Approved, budget_sample_file
and pm_sign_sample are filled; G3 items get evidence from Process Design, Project Tracker, Sourcing Readiness and
4. Pilot (Critical items: evidence only, the approver decides; a field without an ID yet: "source not built yet").
A change of chemist_email from sg_chemist_baseline creates one `C0-0b` Note "Chemist changed from <previous> to
<new>" (hand over the PHA Level 1 file; key = previous + new email); once it exists, status sets sg_chemist_baseline
to the new email (V5.1). A failed Note leaves the baseline, so the next run tries again.

## Baseline (V4)

Puts projects that were already running at the gate their `current_st_2` implies. Dry run unless `--live`.
```
python -m stagegate baseline --profile crams                             # dry run, every code in data/sg_allowlist.txt
python -m stagegate baseline --profile crams --codes codes.txt --live    # write, only these codes
```
| current_st_2 (any case) | Current gate | Stage cleared | Baselined | Checklist created |
|---|---|---|---|---|
| Proposal | G1 | Proposal | none | G1 |
| Lab Sample, Sample | G2 | Lab Sample | G1 | G2 |
| Pilot Batch | G3 | Pilot Batch | G1, G2 | G3 (V5) |
| Campaign | G3 | Campaign | G1, G2 | none |
| anything else | skipped | | | |

- Writes only sg_current_gate, sg_cleared_stage, sg_blockers, sg_g1_ready, sg_g2_ready and new checklist items.
  sg_enabled is shown, not required: baseline a project before switching it on. Every other command still needs sg_enabled = Yes.
- Baselined gates are named at the start of sg_blockers (`G1: baselined 16 Dec | ...`); `status` keeps that text, and
  `inject` / `open-gate` refuse to create items for such a gate.
- A baselined gate counts as ready (sg_g1_ready / sg_g2_ready = Yes) in `baseline` and `status`, so Clappia does not
  block its hand-off toggle. The current gate stays No until its items are closed.
- Items are held (gate and role fields only) while nobody on `data/clappia_signers.txt` can sign one of their roles
  (V4.1). Run it again once fixed: the missing items are created.

### Roles and sign-off (V4.1)

Each role has a **done-by** person (any employee) and a **signer** (a Clappia user on `data/clappia_signers.txt`).
Items get `owner_email` / `approver_email` = the signer, and `done_by` = "<name> <email>" of the person who does the
work (Checklist field, written on create only). Signer = the done-by person if they are a Clappia user, else:

| Role | Signer fallback |
|---|---|
| Project Lead | sales.crams@covvalent.com |
| Chemist, Analytical lead, Costing | rd_lead_email |
| Procurement | procurement_email |
| Sponsor | founder_approver_email |

Costing (L-7) is done and signed by the R&D lead (no BD POC fallback); the finance email is a Clappia workflow.
- Empty role fields (sponsor, project lead, R&D lead, analytical lead, procurement, process lead) are filled from
  `data/crams_roles.yaml`. Create-only: a field that holds a value is never overwritten (re-checked just before the edit).
- An empty chemist_email gets the ELN author with the most experiments on the project in the last 60 days (else the
  most overall), mapped by `data/eln_authors.yaml`; `ELN_API_BASE` in `.env` (default: the Azure ELN API). When the
  script fills it, a `C0-0` "Confirm chemist" Note asks the R&D lead to confirm or change it (created once). No
  experiments or an unknown author: left empty and reported; ELN down: a warning, the run continues. Campaign projects
  have no checklist for that Note, so their suggestion is shown, not written.
- The dry run shows done-by → signer per role, the chemist source, the role fields it would fill and a one-line-per-project table.
- Re-runs create nothing twice and never move a project that has already moved on.
- V5: a G2 Familiarization project (Project Query dev_fam) skips the items in `data/g2_familiarization.yaml`;
  baseline also writes dev_type, sg_g3_ready, sg_chemist_baseline (while empty) and, at G3 with the pilot started,
  checkpoint_status "Yes — pilot already started (baselined)". A "Before pilot start" item rejected because the
  Checklist dropdown lacks that option stops the run with a clear message.

## Backfill flags (V5)

At v2 go-live each workflow step fires once per round and keeps a key in a flag field; records that went round before
v2 have no key. `backfill-flags` writes the key the workflow would compute, so the steps stay quiet.
```
python -m stagegate backfill-flags --profile crams --app rd                      # dry run: every record, both scopes
python -m stagegate backfill-flags --profile crams --app rd --record ZCC64374687 --live
python -m stagegate backfill-flags --profile crams --app labscale --all-records --branches-off --live
```
- `--app rd | labscale | pq | pilot`. Reads the app once; one edit per record, flag fields only (addendum D/E),
  never a trigger field; one read-back.
- Scope of `--live`: allow-listed projects (default), every record (`--all-records`), or one record (`--record
  <submissionId>`, allow-listed or not). The dry run shows the counts and API calls for both scopes. `--live` is
  refused when the estimate for the chosen scope exceeds `--max-calls` (300).
- Keys: file / signature = "v" + the file item exactly as the API returns it (the inner string of the list inside a
  list), when it matches `COV<digits>-<app code>-[<timestamp>-]<id>/<name>`; two-file keys (pd_docs_sent,
  sg_goahead_sent) join both, an empty file adds ""; a field with several files gives its inner strings joined with
  "||" (V5.2, confirmed 24 Dec); date = "v" + YYYY-MM-DD; Project Query = "Yes". Skipped and named in the table: a "%" in any file name,
  any other shape. A flag holding "v[object Object]" is overwritten; any other value is left as it is.
- New-shape keys (with the timestamp) are confirmed on O459E7; old-shape keys (no timestamp, other app codes) are
  counted apart and stay unconfirmed until go-live. When any exist, the footer lists up to 3 old-shape records that
  run no side-effect branch (and have no multi-file key), as candidates for a one-record live check before
  `--all-records --live`. Multi-file keys are counted as "multi-file" and listed; the footer adds the
  first multi-file record that runs no side-effect branch as a "multi-file candidate".
- R&D records with give_goahe = Yes and status "RMC Rejected" are skipped whole: "go-ahead would re-fire (RMC Rejected)".
- Side effects: every edit also runs the app's existing edit branches; the table lists them per record (`runs:`) and
  the summary counts them. `--live` is refused while a record in scope would run R&D Update approval_1 (status = RMC
  Approved) or if_3 / if_4 (send_to_supply = Yes with a Supply task), or Lab Scale if / if_6 (send_to_su = Yes), unless
  `--branches-off` confirms those steps are switched off in the Clappia designer. Lab Scale if_5 (sample_dis_1 filled)
  is listed only.
- Run `--live` only after the app's v2 is live: the edits trigger the edit workflows.

## V5.2 (24 Dec)

Field facts read in the Clappia designer (v2 versions; Checklist is live):
- Checklist `evidence_url` is a text field with Validation = Url. The script writes only the Clappia link of the source
  record (`https://covvalent.clappia.com/app/<APP_ID>/submissions/<submissionId>`); the evidence summary (files,
  batches, yields) stays in the status output. The writer refuses any other value.
- The live Checklist edit workflow emails Finance once on L-7 ticked = Yes with finance_sent empty: the script never
  ticks L-7 (evidence link only). `CHECKLIST_EDITS_LIVE` stays false until the go-live window. "Must close before" has
  "Before pilot start".
- Process Design: P-4 ready when `pdr_status` = "Approved" (options Draft / In review / Approved; pdr_rd_sign,
  pdr_pe_sign, pdr_approved_date listed). P-5 manual: pdr_review_rounds and pdr_open_comments shown in status only.
  P-3 manual (B8). GATE-2 ready when tech_trans_1, closure_re, close_pe_sign and close_rd_sign are all filled; "EM
  sign-off not captured in Clappia". P-4, P-9 and GATE-2 are Critical: evidence only.
- Sourcing Readiness: rm_stage matched exactly ("Lab sample" / "Pilot" / "Commercial"; any other value is counted as
  "unknown stage"); a line passes with rm_coa_status "Pass" and rm_qc_sign signed; sr_ready_* are "No" / "Yes".
- 4. Pilot: P-9 = batches over all Pilot records (batch_yield, batch_recovery, batch_coa: "N batch(es), yield min-max
  (spread), recovery min-max, CoA k/N present", fewer than 3 flagged); the link is the first record with batch rows.
- Project Tracker: dev_type "Development" / "Familiarization", sg_g3_ready "No" / "Yes", sg_chemist_baseline text.
- Backfill: several files in one field give "v" + the inner strings joined with "||" (confirmed 24 Dec on R&D v2,
  record ZCC64374687; "," and "&" inside a file name stay as they are).

## Read-after-write check (V3.3)

Clappia's search index lags behind writes. After each write batch, every command (both profiles) re-reads the
project's records by project code and matches them on submission ID until each one shows the values written:
5 tries, waiting 2, 4, 8 and 16 s in between (`stagegate/readback.py`). If a record is still missing or stale,
the run ends with exit code 1 and a `Read-back` error listing the submission IDs. Clappia accepted those writes,
so check the IDs there and do not re-run until they show. `open-gate` moves the stage only once its new items are
visible.

## Classification (spec)
| Input | Class | Gate |
|---|---|---|
| Score 5 | Critical, hard stop | Always G1 |
| Score 4 | Critical | Rule's target gate |
| Score 3 | Note | Rule's target gate |
| Score 1–2 | Skipped (logged) | — |
| learning_match | Raises Note → Critical | — |
| Mandatory breach / info | Critical / Note | Rule's gate |
| No rule match | Generic item, class by score | G1 (or deferred rule's gate) |

Merges on `(gate, item_id)` raise class only; nothing lowers a class.
