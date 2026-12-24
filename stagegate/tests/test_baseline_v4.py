"""V4: crams `baseline` and the project allow-list. Offline: LiveFake (test_crams) + the conftest network block."""
import io
import re
from pathlib import Path

import pytest

import test_crams as tc
from stagegate import crams, profiles
from stagegate.baseline import run_baseline, start_point
from stagegate.clappia import ClappiaClient, ClappiaError
from stagegate.cli import main as cli_main
from stagegate.inject import EXIT_ERRORS, EXIT_OK, EXIT_REFUSED
from stagegate.profiles import (CHECKLIST, LAB_SCALE, PROJECT_QUERY, PROJECT_TRACKER, PT_ROLE_FIELDS, load_allowlist,
                                read_codes, split_baselined, write_problems)
from stagegate.readback import WAITS_S
from test_readback_v33 import NEVER, Lagging

REAL_ALLOWLIST = Path(__file__).resolve().parent.parent / "data" / "sg_allowlist.txt"
G1_TEXT, G2_TEXT = "G1: baselined 16 Dec", "G1: baselined 16 Dec | G2: baselined 16 Dec"
FORBIDDEN = {"sg_enabled", "send_to_rd", "task_for_r_1", "task_for_p", "send_to_pilot", "current_st_2", "current_st_3"}


def project(pc, category, roles=True, **changes):
    """A Project Tracker record as the 43 read live on 17 Dec: every stage-gate field empty."""
    d = {"code_proj": pc, "project_co": pc, "current_st_2": category, "current_st_3": "x", "sg_enabled": None,
         "sg_current_gate": None, "sg_cleared_stage": None, "sg_blockers": None, "send_to_rd": None,
         **{f: (tc.A if roles else None) for f in PT_ROLE_FIELDS}}
    d.update(changes)
    return d


@pytest.fixture
def world(allowlist):
    """world(*records): a fake with those Project Tracker records (ID "PT-<code>"), all on the allow-list."""
    def make(*records, allow=None):
        fake = tc.LiveFake()
        for r in records:
            fake.seed(PROJECT_TRACKER, r, f"PT-{r['code_proj']}")
        codes = [r["code_proj"] for r in records] if allow is None else allow
        allowlist.write_text("\n".join(codes), encoding="utf-8")
        return fake
    return make


def run(fake, live=True, transport=None, **kw):
    out, waits = io.StringIO(), []
    code = run_baseline(live=live, env=dict(tc.ENV), out=out, sleep=waits.append,
                        client_factory=lambda cfg: ClappiaClient(cfg, transport=transport or fake), **kw)
    return code, out.getvalue(), waits


def pt(fake, pc):
    return tc.rfv(fake.rec(PROJECT_TRACKER, f"PT-{pc}"))


def gates(fake):
    return [c["data"]["gate"][0] for c in fake.creates(CHECKLIST)]


# ---------------------------------------------------------------- start points
@pytest.mark.parametrize("category,gate,cleared,blockers,item_gate,count", [
    ("Proposal", "G1 Proposal", "Proposal", "", "G1", 13),
    ("Lab Sample", "G2 Sample", "Lab Sample", G1_TEXT, "G2", 17),
    ("Sample", "G2 Sample", "Lab Sample", G1_TEXT, "G2", 17),
    ("  lab SAMPLE ", "G2 Sample", "Lab Sample", G1_TEXT, "G2", 17),
    ("Pilot Batch", "G3 Pilot", "Pilot Batch", G2_TEXT, "G3", 11),   # V5: G3 template
    ("Campaign", "G3 Pilot", "Campaign", G2_TEXT, None, 0),          # G3 already passed: no items
])
def test_category_sets_gate_stage_baselined_and_checklist(world, category, gate, cleared, blockers, item_gate, count):
    fake = world(project("P1", category))
    code, out, _ = run(fake)
    v = pt(fake, "P1")
    assert code == EXIT_OK, out
    assert (v["sg_current_gate"], v["sg_cleared_stage"], v["sg_blockers"]) == (gate, cleared, blockers)
    assert gates(fake) == [item_gate] * count
    assert "sg_enabled=(blank)" in out


def test_sample_is_lab_sample():
    assert start_point("Sample") == start_point("Lab Sample")


@pytest.mark.parametrize("category", ["Self-development", None, "Closed", "Lab Sample 2"])
def test_unknown_or_blank_category_is_skipped_and_listed(world, category):
    fake = world(project("P1", category))
    for live in (False, True):
        code, out, _ = run(fake, live=live)
        assert code == EXIT_OK and fake.writes() == []
        assert "skip: no start point for category" in out and "skipped: 1 (P1)" in out


# ---------------------------------------------------------------- dry run and report
def test_dry_run_is_the_default_and_writes_nothing(world):
    fake = world(project("P1", "Proposal"), project("P2", "Lab Sample"), project("P3", "Campaign"),
                 project("P4", "Lab Sample", roles=False), project("P5", None))
    out = io.StringIO()
    code = run_baseline(env=dict(tc.ENV), out=out, client_factory=lambda cfg: ClappiaClient(cfg, transport=fake))
    text = out.getvalue()
    assert code == EXIT_OK and fake.writes() == [] and "DRY RUN: nothing written" in text
    assert "items to create: 13 (G1-01, G1-02," in text and "items to create: 17 (C0-1, C0-2," in text
    assert "  G1: 1 project(s), 13 item(s) to create, 0 item(s) held in 0 project(s)" in text
    # V4.1: P4's empty roles are filled from crams_roles.yaml and every G2 role has a signer: nothing held
    assert "  G2: 2 project(s), 34 item(s) to create, 0 item(s) held in 0 project(s)" in text
    assert "  G3: 1 project(s), 0 item(s) to create" in text


# ---------------------------------------------------------------- allow-list
def test_code_not_on_allowlist_is_never_read_or_written(world, tmp_path):
    fake = world(project("P1", "Proposal"), project("P2", "Proposal"), allow=["P1"])
    codes = tmp_path / "codes.txt"
    codes.write_text("P2\n", encoding="utf-8")
    code, out, _ = run(fake, codes_file=str(codes))
    assert code == EXIT_OK and fake.calls == [] and "skip: not in data/sg_allowlist.txt" in out
    run(fake)                                                # whole allow-list: P1 only
    assert pt(fake, "P1")["sg_current_gate"] == "G1 Proposal" and pt(fake, "P2")["sg_current_gate"] == ""
    assert {c["data"]["project_code"] for c in fake.creates()} == {"P1"}


def test_codes_file_limits_the_run(world, tmp_path):
    fake = world(project("P1", "Proposal"), project("P2", "Proposal"))
    codes = tmp_path / "codes.txt"
    codes.write_text("P2\n", encoding="utf-16")              # as PowerShell 5.1 may write it
    run(fake, codes_file=str(codes))
    assert {c["data"]["project_code"] for c in fake.creates()} == {"P2"}


@pytest.mark.parametrize("content", [None, "", "# only a comment\n"])
def test_missing_or_empty_allowlist_allows_nothing(world, allowlist, content):
    fake = world(project("P1", "Proposal"))
    allowlist.unlink() if content is None else allowlist.write_text(content, encoding="utf-8")
    assert run(fake)[0] == EXIT_REFUSED
    for fn, args in ((crams.run_inject, ("P1",)), (crams.run_status, ("P1",)), (crams.run_open_gate, ("P1", "G2")),
                     (crams.run_carry_forward, ("P1", "G2"))):
        code, out = tc.call(fn, fake, *args, allow_live=True)
        assert code == EXIT_REFUSED and "(missing or empty)" in out
    assert fake.calls == []


def test_unreadable_or_empty_codes_file_is_refused(world, tmp_path):
    fake = world(project("P1", "Proposal"))
    empty = tmp_path / "empty.txt"
    empty.write_text("\n", encoding="utf-8")
    for f in (tmp_path / "none.txt", empty):
        assert run(fake, codes_file=str(f))[0] == EXIT_REFUSED
    assert fake.calls == []


def test_read_codes_comments_duplicates_and_exact_case(tmp_path):
    f = tmp_path / "c.txt"
    f.write_text("﻿# list\nP1\n\n p2 # note\nP1\n", encoding="utf-8")
    assert read_codes(f) == ["P1", "p2"]


V41_G2 = ["O031C00", "H000E02", "P124E2", "P023E2", "H231E0", "O110E0", "P426D5", "P124E3", "C123E00", "P010E09",
          "H002E01", "O020E01"]
V41_G3 = ["H002E00", "H003E2", "O424E00", "H001E09", "H000E03"]


def test_shipped_allowlist_has_the_17_codes_and_the_test_project(monkeypatch):
    """V4.1 scope (22 Dec 2026): 12 G2 + 5 G3 Ongoing projects; V5: + test project O459E7 (23 Dec)."""
    monkeypatch.setattr(profiles, "ALLOWLIST_PATH", REAL_ALLOWLIST)
    codes = load_allowlist()
    assert codes == V41_G2 + V41_G3 + ["O459E7"] and len(set(codes)) == 18


def test_seed_fx_is_not_opened_up_by_the_allowlist(world):
    fake = world(allow=[tc.PC])
    code, out = tc.call(crams.run_seed_fx, fake, str(tc.FX6), env={**tc.ENV, "SG_TEST_CODES": ""})
    assert code == EXIT_REFUSED and "SG_TEST_CODES" in out and fake.calls == []


def test_other_commands_still_need_sg_enabled_yes(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    n = len(fake.writes())
    for fn, args in ((crams.run_inject, ("P1",)), (crams.run_status, ("P1",)), (crams.run_open_gate, ("P1", "G2")),
                     (crams.run_carry_forward, ("P1", "G2"))):
        code, out = tc.call(fn, fake, *args)
        assert code == EXIT_REFUSED and "does not have sg_enabled = Yes" in out
    assert len(fake.writes()) == n


# ---------------------------------------------------------------- held items
OUTSIDER = "outsider@covvalent.com"


@pytest.mark.parametrize("category,label,count,changes,role", [
    ("Proposal", "G1 Proposal", 13, {}, "BD POC: bd_poc_email is empty; no signer fallback"),
    ("Lab Sample", "G2 Sample", 17, {"sponsor_email": OUTSIDER},
     f"Sponsor: done by {OUTSIDER} (not a Clappia signer); fallback founder_approver_email is not a Clappia signer "
     "either")])
def test_unsignable_roles_hold_items_then_rerun_creates_them(world, category, label, count, changes, role):
    """V4.1: held only when nobody on clappia_signers.txt can sign a role."""
    fake = world(project("P1", category, roles=False, **changes))
    code, out, _ = run(fake)
    assert code == EXIT_OK and fake.creates() == [] and pt(fake, "P1")["sg_current_gate"] == label
    assert f"items to create: 0; HELD: {count} (" in out and "held: no Clappia signer for " in out and role in out
    assert f"{count} item(s) held in 1 project(s)" in out
    n = len(fake.writes())
    run(fake)                                                # still held: nothing new
    assert len(fake.writes()) == n
    fake.rec(PROJECT_TRACKER, "PT-P1")["submissionFieldValues"].update({f: [tc.A] for f in PT_ROLE_FIELDS})
    code, out, _ = run(fake)
    assert code == EXIT_OK and len(fake.creates(CHECKLIST)) == count and len(fake.edits()) == 1
    assert all(c["data"]["owner_email"] == tc.A for c in fake.creates())


def test_done_by_outside_the_signers_is_not_held(world):
    """V4.1: a done-by person need not be a Clappia user; the role's signer signs instead."""
    fake = world(project("P1", "Lab Sample", sponsor_email=OUTSIDER, project_lead_email="rupali.pawar@covvalent.com"))
    code, out, _ = run(fake)
    assert code == EXIT_OK and len(fake.creates(CHECKLIST)) == 17 and "HELD" not in out
    gate1 = tc.item(fake, "GATE-1")
    assert gate1["approver_email"] == [tc.A] and gate1["owner_email"] == ["sales.crams@covvalent.com"]
    assert gate1["done_by"] == ["Rupali Pawar rupali.pawar@covvalent.com"]


def test_status_on_a_held_project_points_to_baseline(world):
    fake = world(project("P1", "Lab Sample", roles=False, sponsor_email=OUTSIDER))
    run(fake)
    enabled(fake, "P1")
    code, out = tc.call(crams.run_status, fake, "P1")
    assert code == EXIT_ERRORS and "no checklist items found; run baseline first" in out


# ---------------------------------------------------------------- re-runs
@pytest.mark.parametrize("category", ["Proposal", "Lab Sample", "Pilot Batch", "Campaign"])
def test_second_run_writes_nothing(world, category):
    fake = world(project("P1", category))
    run(fake)
    n = len(fake.writes())
    code, out, _ = run(fake)
    assert code == EXIT_OK and len(fake.writes()) == n and "gate fields: no change" in out


def test_partial_checklist_is_completed_without_duplicates(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    del fake.apps[CHECKLIST][5:8]
    run(fake)
    keys = [r["submissionFieldValues"]["idempotency_key"][0] for r in fake.apps[CHECKLIST]]
    assert len(keys) == len(set(keys)) == 17


@pytest.mark.parametrize("category,label,cleared", [
    ("Proposal", "G1 Proposal", "Lab Sample"),       # G1 passed since
    ("Proposal", "G2 Sample", "Lab Sample"),
    ("Lab Sample", "G3 Pilot", "Pilot Batch"),
    ("Lab Sample", "Closed", "Campaign")])
def test_project_that_moved_on_is_not_moved_back(world, category, label, cleared):
    fake = world(project("P1", category, sg_current_gate=label, sg_cleared_stage=cleared))
    code, out, _ = run(fake)
    assert code == EXIT_OK and fake.writes() == [] and f"already in stage-gate at {label}" in out


def test_clappia_defaults_count_as_not_started_unless_items_exist(world):
    fake = world(project("P1", "Lab Sample", sg_current_gate="G1 Proposal", sg_cleared_stage="Proposal"))
    run(fake)
    assert pt(fake, "P1")["sg_current_gate"] == "G2 Sample"
    fake = world(project("P1", "Lab Sample", sg_current_gate="G1 Proposal", sg_cleared_stage="Proposal"))
    fake.seed(CHECKLIST, {"project_code": "P1", "gate": "G1", "item_id": "G1-01", "item_class": "Standard",
                          "idempotency_key": "P1|G1|G1-01"}, "I1")
    code, out, _ = run(fake)
    assert fake.writes() == [] and "with checklist items; not moved" in out


# ---------------------------------------------------------------- failures
def test_one_failing_project_does_not_stop_the_others(world):
    fake = world(project("P1", "Proposal"), project("P2", "Campaign"), project("P3", "Proposal"))
    fake.seed(PROJECT_TRACKER, project("P1", "Proposal"), "DUP")

    def transport(url, headers, body, timeout):
        if url.endswith("/edit") and body["submissionId"] == "PT-P2":
            raise ClappiaError("HTTP 500")
        return fake(url, headers, body, timeout)
    code, out, _ = run(fake, transport=transport)
    assert code == EXIT_ERRORS and "2 Project Tracker records with code_proj P1" in out and "HTTP 500" in out
    assert pt(fake, "P3")["sg_current_gate"] == "G1 Proposal"
    assert {c["data"]["project_code"] for c in fake.creates()} == {"P3"}


def test_failed_item_keeps_the_gate_fields_unset(world):
    fake = world(project("P1", "Lab Sample"))
    fake.fail[("/submissions/create", CHECKLIST)] = "HTTP 500"
    code, out, _ = run(fake)
    assert code == EXIT_ERRORS and fake.edits() == [] and "gate fields not set" in out


def test_sg_enabled_env_switch_off_refuses(world):
    fake = world(project("P1", "Proposal"))
    out = io.StringIO()
    assert run_baseline(live=True, env={**tc.ENV, "SG_ENABLED": "false"}, out=out) == EXIT_REFUSED
    assert fake.calls == []


# ---------------------------------------------------------------- read-back (V3.3)
def test_baseline_waits_for_the_index_and_repeats_nothing(world):
    fake = world(project("P1", "Lab Sample"))
    code, out, waits = run(fake, transport=Lagging(fake, 2))
    assert code == EXIT_OK and waits == list(WAITS_S[:2]) * 2, out     # items, then the gate fields
    assert len(fake.creates()) == 17 and len(fake.edits()) == 1


def test_unseen_items_fail_and_keep_the_gate_fields_unset(world):
    fake = world(project("P1", "Lab Sample"))
    code, out, _ = run(fake, transport=Lagging(fake, NEVER, {CHECKLIST}))
    assert code == EXIT_ERRORS and "17 of 17 written record(s) not visible after 5 tries" in out
    assert fake.edits() == [] and "gate fields not set" in out


def test_unseen_gate_fields_fail(world):
    fake = world(project("P1", "Campaign"))
    code, out, _ = run(fake, transport=Lagging(fake, NEVER, {PROJECT_TRACKER}))
    assert code == EXIT_ERRORS and "PT-P1 (old values in sg_blockers, sg_cleared_stage, sg_current_gate, " in out


# ---------------------------------------------------------------- write limits
def test_baseline_writes_only_its_own_fields_and_items(world):
    fake = world(*(project(f"P{n}", c) for n, c in enumerate(("Proposal", "Sample", "Pilot Batch", "Campaign"))))
    run(fake)
    assert {b["appId"] for _, b in fake.writes()} == {PROJECT_TRACKER, CHECKLIST}
    assert fake.creates(PROJECT_TRACKER) == []
    for e in fake.edits():
        assert set(e["data"]) <= {"sg_current_gate", "sg_cleared_stage", "sg_blockers", "sg_g1_ready", "sg_g2_ready"
                                  } | profiles.BASELINE_ROLE_FILLS
    assert not any(FORBIDDEN & set(b["data"]) for _, b in fake.writes())


@pytest.mark.parametrize("field", sorted(FORBIDDEN | {"traffic_light"}))
def test_baseline_writer_refuses_other_fields(field):
    assert write_problems("baseline", "edit", PROJECT_TRACKER, {field})
    for app in (LAB_SCALE, PROJECT_QUERY):
        assert write_problems("baseline", "edit", app, {"sg_enabled"})


# ---------------------------------------------------------------- later commands keep the baseline
def enabled(fake, pc, **values):
    fake.rec(PROJECT_TRACKER, f"PT-{pc}")["submissionFieldValues"].update(
        {"sg_enabled": ["Yes"], **{k: [v] for k, v in values.items()}})


def test_status_keeps_the_baselined_text_through_red_and_green(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    enabled(fake, "P1")
    code, out = tc.call(crams.run_status, fake, "P1")
    v = pt(fake, "P1")
    assert code == EXIT_OK and v["traffic_light"] == "Red" and v["sg_cleared_stage"] == "Lab Sample"
    assert v["sg_blockers"].startswith(G1_TEXT + " | HARD STOP: L-8")
    n = len(fake.writes())
    tc.call(crams.run_status, fake, "P1")
    assert len(fake.writes()) == n                           # the text is not added twice
    tc.close_gate(fake, "G2")
    enabled(fake, "P1", send_to_pilot="Yes")
    tc.call(crams.run_status, fake, "P1")
    v = pt(fake, "P1")
    assert v["traffic_light"] == "Green" and v["sg_blockers"] == f"{G1_TEXT} | {crams.PASSED_BLOCKERS}"
    assert run(fake)[0] == EXIT_OK and pt(fake, "P1")["sg_cleared_stage"] == "Pilot Batch"   # not moved back


# ---------------------------------------------------------------- ready flags
def ready(fake, pc="P1"):
    v = pt(fake, pc)
    return v.get("sg_g1_ready", ""), v.get("sg_g2_ready", "")


@pytest.mark.parametrize("roles", [True, False])             # items open, items held
@pytest.mark.parametrize("category,expected", [
    ("Proposal", ("No", "")), ("Lab Sample", ("Yes", "No")), ("Sample", ("Yes", "No")),
    ("Pilot Batch", ("Yes", "Yes")), ("Campaign", ("Yes", "Yes"))])
def test_baselined_gates_are_ready_current_gate_is_not(world, category, expected, roles):
    fake = world(project("P1", category, roles=roles))
    _, out, _ = run(fake, live=False)
    assert f"g1_ready={expected[0]} | g2_ready={expected[1] or '(blank)'}" in out and fake.writes() == []
    run(fake)
    assert ready(fake) == expected


def test_status_never_sets_a_baselined_gate_back_to_no(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    enabled(fake, "P1")
    code, out = tc.call(crams.run_status, fake, "P1")        # G2 items open
    assert code == EXIT_OK and ready(fake) == ("Yes", "No") and "  G1: baselined; passed" in out
    tc.close_gate(fake, "G2")
    tc.call(crams.run_status, fake, "P1")                    # G2 items closed: the normal rule
    assert ready(fake) == ("Yes", "Yes")
    tc.item(fake, "L-2")["item_status"] = ["Open"]
    tc.call(crams.run_status, fake, "P1")                    # reopened: only the current gate goes back
    assert ready(fake) == ("Yes", "No")
    assert all(e["data"].get("sg_g1_ready") != ["No"] for e in fake.edits(PROJECT_TRACKER))


def test_status_repairs_a_baselined_gate_that_reads_no(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    enabled(fake, "P1", sg_g1_ready="No")
    tc.call(crams.run_status, fake, "P1")
    assert ready(fake) == ("Yes", "No")


def test_baseline_rerun_keeps_a_current_gate_that_status_found_ready(world):
    fake = world(project("P1", "Lab Sample"))
    run(fake)
    enabled(fake, "P1")
    tc.close_gate(fake, "G2")
    tc.call(crams.run_status, fake, "P1")
    n = len(fake.writes())
    run(fake)
    assert ready(fake) == ("Yes", "Yes") and len(fake.writes()) == n


def test_inject_and_open_gate_refuse_baselined_gates(world):
    fake = world(project("P1", "Lab Sample"), project("P2", "Pilot Batch"), project("P3", "Campaign"))
    run(fake)
    for pc in ("P1", "P2", "P3"):
        enabled(fake, pc)
    n = len(fake.writes())
    for fn, args, gate in ((crams.run_inject, ("P1",), "G1"), (crams.run_inject, ("P2",), "G1"),
                           (crams.run_open_gate, ("P2", "G2"), "G2")):
        code, out = tc.call(fn, fake, *args)
        assert code == EXIT_REFUSED and f"{gate} is baselined" in out
    code, out = tc.call(crams.run_status, fake, "P3")        # Campaign: G3 passed, no G3 items (info, exit 0)
    assert code == EXIT_OK and "info         Project Tracker PT-P3  -- G3: baselined, no G3 items yet" in out
    assert len(fake.writes()) == n
    code, out = tc.call(crams.run_status, fake, "P2")        # V5: Pilot Batch got the G3 template; P-1 keeps it Red
    assert code == EXIT_OK and "status P2 G3 (crams): Red" in out and "HARD STOP: P-1" in out


@pytest.mark.parametrize("text,expected", [
    ("", ([], "")), ("Standard: L-2", ([], "")), (G1_TEXT, (["G1"], G1_TEXT)),
    (G2_TEXT + " | Standard: L-2", (["G1", "G2"], G2_TEXT)),
    ("Standard: L-2 | " + G1_TEXT, ([], ""))])               # only at the start
def test_split_baselined(text, expected):
    assert split_baselined(text) == expected


# ---------------------------------------------------------------- CLI
@pytest.mark.parametrize("argv,msg", [
    (["baseline"], "baseline is for the crams profile only"),
    (["baseline", "--profile", "crams", "--live", "--dry-run"], "not allowed with argument")])
def test_cli_errors(argv, msg, capsys):
    with pytest.raises(SystemExit):
        cli_main(argv)
    assert re.search(msg, capsys.readouterr().err)


@pytest.mark.parametrize("flags,live", [([], False), (["--dry-run"], False), (["--live"], True)])
def test_cli_writes_only_with_live(monkeypatch, flags, live):
    seen = {}
    monkeypatch.setattr("stagegate.baseline.run_baseline", lambda **kw: seen.update(kw) or 0)
    assert cli_main(["baseline", "--profile", "crams", *flags]) == 0
    assert seen == {"live": live, "codes_file": None}
