# Ticket V4.1 — crams: role sign-off model, ELN chemist, 17-project scope, costing notice
Base: main @ 336e56d · branch feature/stage-gate-v4-1. Rules: plan first; verbatim diff; stop before commit; git commit -F .git\COMMIT_V4_1.txt after "yes"; no push/merge without "yes"; PowerShell 5.1, one command per line; never --live.

## Decisions (22 Dec 2026)
- Scope: 17 Ongoing projects. G2 = O031C00, H000E02, P124E2, P023E2, H231E0, O110E0, P426D5, P124E3, C123E00, P010E09, H002E01, O020E01. G3 = H002E00, H003E2, O424E00, H001E09, H000E03.
- Sign-off model: each role has a "done by" person (any employee, no Clappia login needed) and a "signer" (must be a Clappia user). Only signers tick/approve in Clappia.
- Clappia users (signers), all @covvalent.com: devendar.vanga, sales.crams (shared BD login), sanchit.lashkari, team.supply, finance, akash.shelke, sharad.surase, harendra.thakur, process.engineering, aqeedat.kaur.sandhu.
- R&D lead = Devendar (done by + signer). Analytical lead = Devendar for all projects.
- Chemist: done by = top ELN author; signer = Devendar. Devendar is prompted to confirm/change; once set, never overwritten.
- Project lead: done by per project (below); signer = sales.crams@.
- Sponsor = sanchit.lashkari@ (done by + signer). Procurement = team.supply@ (done by + signer).
- Costing (L-7): signer = Devendar (drop the BD POC fallback). Finance email is a Clappia workflow, not code.
- Project leads: rupali.pawar@ → O031C00, P023E2, H231E0, P010E09, P426D5, C123E00, H002E01 · harendra.thakur@ → H000E02, P124E2 · anshul.joshi@ → P124E3, O020E01 · siddharth.madhwal@ → O110E0.

## Changes
1. data/sg_allowlist.txt → the 17 codes above only.
2. New data/crams_roles.yaml: defaults rd_lead_email=devendar.vanga@, analytical_lead_email=devendar.vanga@, sponsor_email=sanchit.lashkari@, procurement_email=team.supply@, process_lead_email=process.engineering@; per-project project_lead_email from the list above.
3. New data/clappia_signers.txt (the 10 addresses). Replaces pilot_allowlist for crams: hold an item only when its signer can't be resolved to an address on this list. Test profile keeps pilot_allowlist.
4. Role → signer: if the role's done-by email is on clappia_signers it signs; else fallback: project_lead → sales.crams@; chemist, analytical_lead, costing → rd_lead_email; procurement → procurement_email; sponsor → founder_approver_email. Costing resolves to rd_lead_email for crams.
5. Checklist STA077565 writes: owner_email = signer of owner role; approver_email = signer of approver role; new field done_by = "<name> <email>" of the owner role's done-by person (field added via connector before any live run; dry run just shows it).
6. baseline fills EMPTY Project Tracker role fields from crams_roles.yaml, create-only (never overwrite a non-empty value). Add sponsor_email, project_lead_email, rd_lead_email, chemist_email, analytical_lead_email, procurement_email, process_lead_email to the baseline write allowlist as create-only.
7. ELN chemist: GET {ELN_API_BASE}/api/experiments?project_code=<code>&limit=1000 (ELN_API_BASE in .env, default https://eln-api-covvalent-asfhf0abbvh2bphd.southindia-01.azurewebsites.net). Pick the author with most experiments in the last 60 days, else most overall. Map username via new data/eln_authors.yaml: Atul_N → atul.nipate@, Debashis_M → debashis.majee@, Kamlesh_S → kamlesh.singh@, Kriti_O → kriti.ojha@, Madhava_R → Madhava.Rao@. Unknown username or no experiments → leave chemist_email empty, report, retry next run. ELN unreachable → warn and continue.
8. Chemist prompt: when the script fills chemist_email, create one Note item for that project: item_id C0-0 "Confirm chemist", acknowledger = rd_lead signer, note_text "ELN suggests <name> (<n> experiments, last <date>). If wrong, change Chemist (email) in Project Tracker." Created once (idempotency key).
9. Dry run adds: done-by and signer per role, chemist source (ELN / existing / none), role fields it would fill, items held (expect 0).
10. Never write sg_enabled, send_to_*, task_for_*, current_st_2/3. Test profile and FX-1..FX-5 unchanged.

## Tests
Role → signer for every role incl. fallbacks; costing → rd_lead; non-signer done-by never held; create-only role fill keeps existing values; ELN pick (recent beats all-time, none, unknown username, API down); C0-0 created once; allow-list = 17; test profile unchanged; all existing tests green.

## Expected dry run
12 G2 projects: 17 core items each + C0-0 for the 7 with ELN authors (O031C00, H000E02, P124E2, P023E2, C123E00, P010E09, O020E01); 0 held. 5 G3 projects: gate + role fields only, no items.
