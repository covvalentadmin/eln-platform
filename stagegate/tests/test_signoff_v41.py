"""V4.1: role sign-off model (done by / signer), create-only role fields, ELN chemist + C0-0. Offline."""
import io
import urllib.error
from datetime import date

import pytest

import test_crams as tc
from conftest import SIGNERS
from stagegate import crams, eln
from stagegate.baseline import Context, plan_project, apply_project, run_baseline
from stagegate.clappia import ClappiaClient
from stagegate.engine import Item, build_core_items
from stagegate.inject import EXIT_ERRORS, EXIT_OK
from stagegate.profiles import (BASELINE_ROLE_FILLS, CHECKLIST, CHECKLIST_FIELDS, PROJECT_TRACKER, fill_problems,
                                write_problems)
from stagegate.signoff import (CramsItem, assign_signers, display_name, load_roles, load_signers, record_problems,
                               resolve)
from test_baseline_v4 import project, pt, world  # noqa: F401  (world is a fixture)

D, S, SANCHIT, SUPPLY = ("devendar.vanga@covvalent.com", "sales.crams@covvalent.com",
                         "sanchit.lashkari@covvalent.com", "team.supply@covvalent.com")
RUPALI, ATUL, OUT = "rupali.pawar@covvalent.com", "atul.nipate@covvalent.com", "outsider@covvalent.com"
TODAY = date(2026, 12, 22)
LIB = crams._library()


def signoff(role, **pm):
    return resolve(role, pm, LIB.settings, load_roles(), load_signers())


# ---------------------------------------------------------------- role -> signer
@pytest.mark.parametrize("role,pm,done,signer", [
    # done-by person is a signer: they sign
    ("R&D lead", {"rd_lead_email": D}, D, D),
    ("Sponsor", {"sponsor_email": SANCHIT}, SANCHIT, SANCHIT),
    ("Procurement", {"procurement_email": SUPPLY}, SUPPLY, SUPPLY),
    ("Project Lead", {"project_lead_email": S}, S, S),
    # fallbacks (ticket #4)
    ("Project Lead", {"project_lead_email": RUPALI}, RUPALI, S),
    ("Project Lead", {}, "", S),
    ("Chemist", {"chemist_email": ATUL, "rd_lead_email": D}, ATUL, D),
    ("Chemist", {"rd_lead_email": D}, "", D),
    ("Analytical lead", {"analytical_lead_email": OUT, "rd_lead_email": D}, OUT, D),
    ("Costing", {"rd_lead_email": D, "bd_poc_email": S}, D, D),
    ("Sponsor", {"sponsor_email": OUT, "founder_approver_email": SANCHIT}, OUT, SANCHIT),
    # nobody can sign
    ("Sponsor", {"sponsor_email": OUT}, OUT, ""),
    ("Procurement", {"procurement_email": OUT}, OUT, ""),
    ("R&D lead", {"rd_lead_email": OUT}, OUT, ""),
    ("Chemist", {"chemist_email": ATUL, "rd_lead_email": OUT}, ATUL, ""),
    ("BD POC", {"bd_poc_email": OUT}, OUT, ""),
])
def test_role_signer_and_fallbacks(role, pm, done, signer):
    s = signoff(role, **pm)
    assert (s.done_by, s.signer) == (done, signer)
    assert bool(s.problem()) == (not signer)


def test_costing_resolves_to_rd_lead_not_bd_poc():
    s = signoff("Costing", rd_lead_email=D, bd_poc_email=S)
    assert (s.field, s.done_by, s.signer) == ("rd_lead_email", D, D)
    items = assign_signers(build_core_items({"project_code": "P1", "rd_lead_email": D, "bd_poc_email": S}, LIB, "G2"),
                           {"rd_lead_email": D, "bd_poc_email": S}, LIB)
    l7 = next(i for i in items if i.item_id == "L-7")
    assert l7.owner_email == D and l7.done_by == f"Devendar Vanga {D}"


def test_signers_compare_without_case_and_file_is_the_list():
    assert load_signers() == {a.casefold() for a in SIGNERS}
    assert signoff("R&D lead", rd_lead_email="Devendar.Vanga@Covvalent.com").signer == "Devendar.Vanga@Covvalent.com"


def test_display_name_from_map_or_address():
    roles = load_roles()
    assert display_name(D, roles) == "Devendar Vanga" and display_name("Madhava.Rao@covvalent.com", roles) == "Madhava Rao"


# ---------------------------------------------------------------- items
G2_ROLES = {"project_code": "P1", "project_lead_email": RUPALI, "sponsor_email": SANCHIT, "rd_lead_email": D,
            "chemist_email": ATUL, "analytical_lead_email": D, "procurement_email": SUPPLY}


def test_g2_items_owner_approver_are_signers_done_by_is_the_person():
    items = {i.item_id: i for i in assign_signers(build_core_items(G2_ROLES, LIB, "G2"), G2_ROLES, LIB)}
    assert all(isinstance(i, CramsItem) and not i.problems for i in items.values())
    assert (items["C0-1"].owner_email, items["C0-1"].approver_email) == (S, SANCHIT)
    assert items["C0-1"].done_by == f"Rupali Pawar {RUPALI}"
    assert (items["L-1"].owner_email, items["L-1"].approver_email, items["L-1"].done_by) == (D, D, f"Atul Nipate {ATUL}")
    assert (items["C0-2"].owner_email, items["C0-2"].approver_email) == (D, D)          # Note: approver = Chemist signer
    assert items["L-3"].approver_email == S                                             # Project Lead approves
    assert items["C0-4"].owner_email == SUPPLY
    assert {i.owner_email for i in items.values()} | {i.approver_email for i in items.values()} <= {D, S, SANCHIT,
                                                                                                    SUPPLY, ""}


def test_done_by_is_sent_by_crams_items_only():
    it = Item("P1", "G2", "X", "Core template", "t", "c", "Standard", owner_email=D)
    assert "done_by" not in it.to_clappia()                                  # test profile payloads unchanged
    c = assign_signers([it], {"rd_lead_email": D}, LIB)[0]
    assert set(c.to_clappia()) <= CHECKLIST_FIELDS


def test_done_by_written_on_create_only_finance_sent_never():
    assert write_problems("baseline", "create", CHECKLIST, CHECKLIST_FIELDS) == []
    assert write_problems("engine", "create", CHECKLIST, CHECKLIST_FIELDS) == []
    for mode in ("engine", "baseline"):
        assert write_problems(mode, "edit", CHECKLIST, {"done_by"})               # Checklist is never edited
        assert any("never written" in p for p in write_problems(mode, "create", CHECKLIST, {"item_id", "finance_sent"}))


def test_record_problems_names_non_signers_and_empty_owners():
    recs = [{"idempotency_key": "K1", "owner_email": OUT, "approver_email": "", "item_class": "Standard"},
            {"idempotency_key": "K2", "owner_email": D, "approver_email": "", "item_class": "Critical"},
            {"idempotency_key": "K3", "owner_email": D, "approver_email": "", "item_class": "Standard"}]
    assert record_problems(recs, load_signers()) == [
        f"Checklist item K1: owner_email {OUT} is not on data/clappia_signers.txt",
        "Checklist item K2: approver_email is empty"]


# ---------------------------------------------------------------- create-only role fields
def test_role_fill_is_create_only_and_keeps_existing_values(world):
    fake = world(project("P1", "Lab Sample", roles=False, project_lead_email="kept@covvalent.com",
                         rd_lead_email=D))
    code, out, _ = _run(fake)
    v = pt(fake, "P1")
    assert code == EXIT_OK and v["project_lead_email"] == "kept@covvalent.com" and v["rd_lead_email"] == D
    assert (v["sponsor_email"], v["procurement_email"], v["analytical_lead_email"]) == (SANCHIT, SUPPLY, D)
    edit = fake.edits(PROJECT_TRACKER)[0]["data"]
    assert "project_lead_email" not in edit and "rd_lead_email" not in edit and "chemist_email" not in edit


def test_fill_problems_refuses_an_overwrite():
    assert fill_problems({"sponsor_email": [None]}, {"sponsor_email": SANCHIT}) == []
    assert fill_problems({"sponsor_email": [OUT]}, {"sponsor_email": SANCHIT, "sg_current_gate": ["G2 Sample"]}) == [
        f"Project Tracker sponsor_email already holds {OUT!r}; create-only, not overwritten"]
    assert {"sponsor_email", "chemist_email"} <= BASELINE_ROLE_FILLS


def test_value_set_between_plan_and_write_is_not_overwritten(world):
    fake = world(project("P1", "Campaign", roles=False))
    client = ClappiaClient(tc.crams.load_config(dict(tc.ENV), None), transport=fake)
    p = plan_project(client, "P1", _ctx())
    assert "sponsor_email" in p.fields
    fake.rec(PROJECT_TRACKER, "PT-P1")["submissionFieldValues"]["sponsor_email"] = [OUT]   # someone typed it since
    rows = apply_project(client, p, lambda s: None, io.StringIO())
    assert rows[-1][0] == "error" and "create-only, not overwritten" in rows[-1][2] and fake.edits() == []


# ---------------------------------------------------------------- ELN pick
def rows(*spec):
    """rows(("Atul_N", "2026-12-01"), ...) -> ELN experiment rows."""
    return [{"author": a, "created_date": f"{d}T10:00:00", "project_code": "P1"} for a, d in spec]


AUTHORS = {"Atul_N": ATUL, "Kriti_O": "kriti.ojha@covvalent.com"}


def test_recent_beats_all_time():
    r = rows(*[("Kriti_O", "2026-03-01")] * 5, ("Atul_N", "2026-12-01"), ("Atul_N", "2026-11-20"))
    s, why = eln.pick_chemist(r, TODAY, AUTHORS)
    assert (s.email, s.n, s.recent, s.last, why) == (ATUL, 2, 2, "2026-12-01", "")


def test_all_time_when_nobody_is_recent():
    r = rows(*[("Kriti_O", "2026-03-01")] * 3, ("Atul_N", "2026-06-01"))
    s, _ = eln.pick_chemist(r, TODAY, AUTHORS)
    assert (s.username, s.n, s.recent) == ("Kriti_O", 3, 0)


def test_no_experiments_or_unknown_username_gives_no_suggestion():
    assert eln.pick_chemist([], TODAY, AUTHORS) == (None, "no ELN experiments")
    assert eln.pick_chemist([{"author": None}], TODAY, AUTHORS)[0] is None
    s, why = eln.pick_chemist(rows(("Someone_X", "2026-12-01"), ("Atul_N", "2026-01-01")), TODAY, AUTHORS)
    assert s is None and why == "top ELN author 'Someone_X' (1 experiments) is not in data/eln_authors.yaml"


def test_eln_url_and_api_down():
    seen = []
    c = eln.ElnClient("https://eln.example/", get=lambda url, t: seen.append(url) or [])
    assert c.experiments("P1 X") == [] and seen == ["https://eln.example/api/experiments?project_code=P1+X&limit=1000"]

    def down(url, t):
        raise urllib.error.URLError("timed out")
    with pytest.raises(eln.ElnError, match="ELN unreachable"):
        eln.ElnClient("https://eln.example", get=down).experiments("P1")
    with pytest.raises(eln.ElnError):
        eln.ElnClient("https://eln.example", get=lambda u, t: {"detail": "x"}).experiments("P1")
    assert eln.base_url({}) == eln.DEFAULT_BASE and eln.base_url({"ELN_API_BASE": "https://x/ "}) == "https://x"


# ---------------------------------------------------------------- ELN chemist in baseline + C0-0
class StubEln:
    base = "stub"

    def __init__(self, data=None, fail=False):
        self.data, self.fail, self.asked = data or {}, fail, []

    def experiments(self, code):
        self.asked.append(code)
        if self.fail:
            raise eln.ElnError("ELN unreachable: timed out")
        return self.data.get(code, [])


ATUL_ROWS = rows(("Atul_N", "2026-12-10"), ("Atul_N", "2026-12-01"), ("Kriti_O", "2025-01-01"))


def _ctx(e=None):
    return Context(LIB, load_roles(), load_signers(), e, eln.load_authors(), TODAY)


def _run(fake, live=True, e=None, **kw):
    out = io.StringIO()
    code = run_baseline(live=live, env=dict(tc.ENV), out=out, sleep=lambda s: None, today=TODAY, eln=e or StubEln(),
                        client_factory=lambda cfg: ClappiaClient(cfg, transport=fake), **kw)
    return code, out.getvalue(), None


def test_eln_chemist_filled_and_c0_0_created_once(world):
    fake = world(project("P1", "Lab Sample", roles=False))
    e = StubEln({"P1": ATUL_ROWS})
    code, out, _ = _run(fake, live=False, e=e)
    assert code == EXIT_OK and fake.writes() == []
    assert "chemist: ELN: Atul Nipate atul.nipate@covvalent.com = Atul_N, 2 experiment(s)" in out
    assert "items to create: 18 (C0-1," in out and ", C0-0)" in out
    code, out, _ = _run(fake, e=e)
    assert code == EXIT_OK and pt(fake, "P1")["chemist_email"] == ATUL
    c00 = tc.item(fake, "C0-0")
    assert c00["item_class"] == ["Note"] and c00["approver_email"] == [D] and c00["owner_email"] == [D]
    assert c00["acceptance_criterion"] == ["ELN suggests Atul Nipate (2 experiments, last 2026-12-10). "
                                           "If wrong, change Chemist (email) in Project Tracker."]
    assert c00["done_by"] == [f"Atul Nipate {ATUL}"] and c00["idempotency_key"] == ["P1|G2|C0-0"]
    assert tc.item(fake, "L-1")["done_by"] == [f"Atul Nipate {ATUL}"]
    n = len(fake.writes())
    code, out, _ = _run(fake, e=e)                                   # chemist now set: never overwritten, no new C0-0
    assert code == EXIT_OK and len(fake.writes()) == n and f"chemist: existing ({ATUL})" in out


def test_existing_chemist_is_kept_and_no_prompt(world):
    fake = world(project("P1", "Lab Sample", roles=False, chemist_email="kriti.ojha@covvalent.com"))
    e = StubEln({"P1": ATUL_ROWS})
    _run(fake, e=e)
    assert pt(fake, "P1")["chemist_email"] == "kriti.ojha@covvalent.com" and e.asked == []
    assert not any(c["data"]["item_id"] == "C0-0" for c in fake.creates(CHECKLIST))


@pytest.mark.parametrize("e,why", [(StubEln(), "no ELN experiments"),
                                   (StubEln({"P1": rows(("Nobody_Z", "2026-12-01"))}), "'Nobody_Z'"),
                                   (StubEln(fail=True), "WARNING ELN unreachable: timed out")])
def test_no_suggestion_leaves_chemist_empty_and_run_continues(world, e, why):
    fake = world(project("P1", "Lab Sample", roles=False), project("P2", "Campaign", roles=False))
    code, out, _ = _run(fake, e=e)
    assert code == EXIT_OK and why in out and "tried again next run" in out
    assert pt(fake, "P1")["chemist_email"] == "" and len(fake.creates(CHECKLIST)) == 17
    assert pt(fake, "P2")["sg_current_gate"] == "G3 Pilot"


def test_campaign_gets_gate_and_role_fields_but_no_chemist_and_no_items(world):
    """V5: Campaign (G3 already passed) has no checklist; Pilot Batch gets the G3 template and the ELN chemist."""
    fake = world(project("P1", "Campaign", roles=False))
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    v = pt(fake, "P1")
    assert code == EXIT_OK and fake.creates() == [] and v["chemist_email"] == "" and v["sponsor_email"] == SANCHIT
    assert "not written (Campaign: no checklist to confirm it)" in out and v["sg_current_gate"] == "G3 Pilot"


def test_pilot_batch_gets_g3_items_and_the_eln_chemist(world):
    fake = world(project("P1", "Pilot Batch", roles=False))
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    v = pt(fake, "P1")
    ids = [c["data"]["item_id"] for c in fake.creates()]
    assert code == EXIT_OK and v["chemist_email"] == "atul.nipate@covvalent.com" and v["sg_current_gate"] == "G3 Pilot"
    assert ids == ["P-1", "P-2", "P-3", "P-4", "P-5", "P-6", "P-7", "P-8", "P-9", "P-10", "GATE-2", "C0-0"]


def test_held_items_mean_no_chemist_fill(world):
    fake = world(project("P1", "Lab Sample", roles=False, sponsor_email=OUT))
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_OK and fake.creates() == [] and pt(fake, "P1")["chemist_email"] == ""
    assert "not written while items are held" in out and "HELD: 17 (" in out


def test_dry_run_table_and_totals(world):
    fake = world(project("P1", "Lab Sample", roles=False), project("P2", "Campaign", roles=False))
    code, out, _ = _run(fake, live=False, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_OK and fake.writes() == []
    assert "    Project Lead     rupali.pawar@covvalent.com -> sales.crams@covvalent.com (fallback sales.crams" in out
    lines = {ln.split()[0]: ln.split() for ln in out.splitlines() if ln.startswith(("P1 ", "P2 "))}
    assert lines["P1"][:6] == ["P1", "G2", "18", "yes", "0", "ELN"]
    assert lines["P2"][:6] == ["P2", "G3", "0", "-", "0", "none"]
    assert "C0-0 confirm-chemist items: 1;" in out and "  G2: 1 project(s), 18 item(s) to create, 0 item(s) held" in out


# ---------------------------------------------------------------- resume a half-finished baseline
REJECT = ('HTTP 400: {"error":"Invalid option: \\"Not Applicable\\" is not a valid choice for field '
          '\\"Certification requirements(certificat)\\""}')
EDIT = ("/submissions/edit", PROJECT_TRACKER)


def half_finished(world):
    """As P023E2 / O020E01 on 22 Dec: 18 items created, then Clappia rejected the Project Tracker edit."""
    fake = world(project("P1", "Lab Sample", roles=False, sg_current_gate="G1 Proposal", sg_cleared_stage="Proposal"))
    fake.fail[EDIT] = REJECT
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_ERRORS and len(fake.creates(CHECKLIST)) == 18 and "Not Applicable" in out
    v = pt(fake, "P1")
    assert (v["sg_current_gate"], v["sg_cleared_stage"], v["chemist_email"]) == ("G1 Proposal", "Proposal", "")
    del fake.fail[EDIT]
    return fake


def test_half_finished_baseline_is_resumed(world):
    fake = half_finished(world)
    n, w = len(fake.creates()), len(fake.writes())
    code, out, _ = _run(fake, live=False, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_OK and len(fake.writes()) == w                                   # dry run: no write
    assert "  resume: half-finished baseline: 18 item(s) already there" in out and "items to create: 0\n" in out
    assert "chemist: ELN: Atul Nipate" in out
    assert "[resume: half-finished baseline]" in out
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    v = pt(fake, "P1")
    assert code == EXIT_OK and len(fake.creates()) == n                                  # nothing created twice
    assert (v["sg_current_gate"], v["sg_cleared_stage"], v["sg_blockers"]) == ("G2 Sample", "Lab Sample",
                                                                               "G1: baselined 16 Dec")
    assert v["chemist_email"] == ATUL and v["sponsor_email"] == SANCHIT and v["project_lead_email"] == RUPALI
    m = len(fake.writes())
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))                              # done: nothing more
    assert code == EXIT_OK and len(fake.writes()) == m and "resume" not in out


def test_ticked_no_is_still_untouched(world):
    fake = half_finished(world)
    tc.item(fake, "L-2")["ticked"] = ["No"]
    code, out, _ = _run(fake, live=False, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_OK and "[resume: half-finished baseline]" in out


@pytest.mark.parametrize("item_id,field,val", [
    ("L-2", "ticked", "Yes"), ("L-1", "decision", "Approve"), ("C0-2", "ack_decision", "Taken into account"),
    ("L-4", "evidence_url", "https://files.example/x.pdf"), ("L-5", "item_status", "Done")])
def test_one_item_acted_on_is_skipped(world, item_id, field, val):
    fake = half_finished(world)
    tc.item(fake, item_id)[field] = [val]
    n = len(fake.writes())
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_OK and len(fake.writes()) == n
    assert f"not moved (item P1|G2|{item_id} has been acted on (" in out and "resume" not in out


def test_item_not_in_the_plan_is_skipped(world):
    fake = half_finished(world)
    fake.seed(CHECKLIST, {"project_code": "P1", "gate": "G2", "item_id": "X-9", "item_class": "Standard",
                          "idempotency_key": "P1|G2|X-9"}, "IX9")
    n = len(fake.writes())
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_OK and len(fake.writes()) == n and "item P1|G2|X-9 is not in this run's plan" in out
    code, out, _ = _run(half_finished(world), e=StubEln(fail=True))       # ELN down: the C0-0 there is not planned
    assert "item P1|G2|C0-0 is not in this run's plan" in out and "resume" not in out


@pytest.mark.parametrize("changes", [
    {"sg_blockers": "G1: baselined 16 Dec"},
    {"sg_current_gate": "G2 Sample"},
    {"sg_cleared_stage": "Lab Sample"},
    {"sg_current_gate": ""}])
def test_gate_fields_not_default_is_skipped(world, changes):
    fake = half_finished(world)
    fake.rec(PROJECT_TRACKER, "PT-P1")["submissionFieldValues"].update({k: [v] for k, v in changes.items()})
    n = len(fake.writes())
    code, out, _ = _run(fake, e=StubEln({"P1": ATUL_ROWS}))
    assert code == EXIT_OK and len(fake.writes()) == n and "not moved" in out and "resume" not in out
