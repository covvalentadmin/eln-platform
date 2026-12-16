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
| Projects record | Project Tracker PRO634792 | sg_current_gate, traffic_light, open_critical, open_standard, unacked_notes, sg_blockers, checkpoint_status, sg_g1_ready, sg_g2_ready, sg_cleared_stage, last_engine_run |
| Checklist items | Stage-Gate Checklist STA077565 | creates items (same fields and idempotency key as SG-TEST Gate Items) |
| G1 hand-over + G2 checks | 3. Lab Scale Development VEN417614 | sg_enabled, checkpoint_status, sg_l8_ok |
| Status category guard | 1. Project Query PRO348491 | sg_enabled, sg_cleared_stage |

```
python -m stagegate.cli seed-fx fixtures\FX-6.json --profile crams          # TEST ONLY, SG_TEST_CODES only
python -m stagegate.cli inject --project O459E6 --profile crams
python -m stagegate.cli status --project O459E6 --profile crams
python -m stagegate.cli open-gate --project O459E6 --gate G2 --profile crams
```
crams always takes `--project` (Clappia is the source of truth; no fixture). `--dry-run` reads but writes nothing.
Guards: `SG_ENABLED=true`; the code must be in `SG_TEST_CODES` unless `--allow-live` (refused before any API
call); the Project Tracker record must have sg_enabled = Yes; pilot allowlist on the 11 role fields and every item
owner/approver. Never creates or deletes Project Tracker / Lab Scale / Project Query records (seed-fx's one Lab
Scale create excepted), never writes end_applic_1, Project Tracker sg_enabled or any Send to / Send for field.
Kickoff risks come from the Project Tracker repeating section (`stagegate/risks.py`); the row's stage is the
rule's `stage` in `data/flag_rules_g1.yaml`, unknown rules are skipped and reported.
G1 Green = all G1 items closed + send_to_rd = Yes + Lab Scale ownership_accepted = Accepted;
G2 Green = all G2 items closed + send_to_pilot = Yes. sg_cleared_stage never moves backwards.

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
