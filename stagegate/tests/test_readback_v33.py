"""V3.3: read-after-write check. Offline: Lagging wraps the fakes and hides writes for N reads, as Clappia's
search index does. No test really sleeps: the waits are recorded."""
import io
import json

import pytest

import test_crams as tc
import test_inject as ti
import test_open_gate_v211 as tog
from stagegate import crams
from stagegate.clappia import ClappiaClient, ClappiaError
from stagegate.inject import EXIT_ERRORS, EXIT_OK, run_inject
from stagegate.opengate import run_open_gate
from stagegate.profiles import CHECKLIST, LAB_SCALE, PROJECT_QUERY, PROJECT_TRACKER
from stagegate.readback import TRIES, WAITS_S, ReadBack
from stagegate.status import run_status

NEVER = 10 ** 6


class Lagging:
    """Transport: after a write to an app, its next `hide` reads return the app as it was before the write
    (new records missing, edited records with their old values). apps=None: every app lags."""

    def __init__(self, fake, hide, apps=None):
        self.fake, self.hide, self.lag_apps, self.old = fake, hide, apps, {}

    def __call__(self, url, headers, body, timeout):
        app = body["appId"]
        if not url.endswith("getSubmissions"):
            before = json.loads(json.dumps(self.fake.apps.get(app, [])))
            res = self.fake(url, headers, body, timeout)
            if self.lag_apps is None or app in self.lag_apps:
                self.old[app] = [self.old[app][0] if app in self.old else before, self.hide]
            return res
        if app in self.old and self.old[app][1] > 0:
            self.old[app][1] -= 1
            real, self.fake.apps[app] = self.fake.apps[app], self.old[app][0]
            try:
                return self.fake(url, headers, body, timeout)
            finally:
                self.fake.apps[app] = real
        self.old.pop(app, None)
        return self.fake(url, headers, body, timeout)


# ---------------------------------------------------------------- one world per command
def g1_passed_world(gate_label="G1 Proposal"):
    fake = tc.world(pt=tc.pt_record(sg_current_gate=gate_label, send_to_rd="Yes"))
    tc.call(crams.run_inject, fake, tc.PC)
    tc.close_gate(fake, "G1")
    v = tc.item(fake, "DF-R5")
    tc.decide(v, "Approve with conditions", signature=tc.SIGNATURE)
    v["conditions"] = ["first condition\nsecond condition"]
    fake.rec(LAB_SCALE, "LS1")["submissionFieldValues"]["ownership_accepted"] = ["Accepted"]
    return fake


def seed_fx_world():
    fake = tc.LiveFake()
    fake.seed(PROJECT_TRACKER, tc.pt_record(**dict.fromkeys(tc.PT_ROLE_FIELDS + tc.PT_RISK_FIELDS)), "PT1")
    return fake


def crams_status_world():
    fake = tc.world()
    tc.call(crams.run_inject, fake, tc.PC)
    return fake


def sg_open_gate_world():
    fake = ti.FakeClappia()
    tog.seed_project(fake)
    return fake


def sg_status_world():
    fake = ti.FakeClappia()
    ti.run(fake)
    return fake


# name: (world, command, positional args, env, records written per read-back batch)
COMMANDS = {
    "crams inject": (tc.world, crams.run_inject, (tc.PC,), tc.ENV, [16]),
    "crams open-gate": (g1_passed_world, crams.run_open_gate, (tc.PC, "G2"), tc.ENV, [19, 1]),
    "crams carry-forward": (lambda: g1_passed_world("G2 Sample"), crams.run_carry_forward, (tc.PC, "G2"), tc.ENV, [2]),
    # V4.1 workflow guard: seed-fx creates no Lab Scale record; V5: status writes Project Tracker and Lab Scale
    "crams seed-fx": (seed_fx_world, crams.run_seed_fx, (str(tc.FX6),), tc.ENV, [1]),
    "crams status": (crams_status_world, crams.run_status, (tc.PC,), tc.ENV, [2]),
    "test inject": (ti.FakeClappia, run_inject, (str(ti.FX / "FX-1.json"),), ti.ENV, [18]),
    "test open-gate": (sg_open_gate_world, run_open_gate, ("FX-1", "G2"), ti.ENV, [18, 1]),
    "test status": (sg_status_world, run_status, (None, "FX-1"), ti.ENV, [2]),
}
each_command = pytest.mark.parametrize("name", COMMANDS)


def run(name, fake, hide, apps=None, **kw):
    _, fn, args, env, _ = COMMANDS[name]
    transport = Lagging(fake, hide, apps)
    out, waits = io.StringIO(), []
    code = fn(*args, env=dict(env), out=out, sleep=waits.append,
              client_factory=lambda cfg: ClappiaClient(cfg, transport=transport), **kw)
    return code, out.getvalue(), waits, transport


def writes(fake):
    return [(p, b["appId"], b["data"]) for p, b in fake.calls if not p.endswith("getSubmissions")]


# ---------------------------------------------------------------- every command
def test_schedule_is_5_tries_2s_to_16s():
    assert TRIES == 5 and WAITS_S == (2, 4, 8, 16)


@each_command
def test_no_lag_no_wait(name):
    fake = COMMANDS[name][0]()
    code, out, waits, _ = run(name, fake, hide=0)
    assert code == EXIT_OK and waits == [] and "read-back:" not in out, out


@each_command
@pytest.mark.parametrize("hide", [1, 2, TRIES - 1])
def test_waits_until_visible_then_rerun_writes_nothing(name, hide):
    fake = COMMANDS[name][0]()
    start = len(writes(fake))
    code, out, waits, transport = run(name, fake, hide)
    batches = COMMANDS[name][4]
    assert code == EXIT_OK and "not visible after" not in out, out
    assert waits == list(WAITS_S[:hide]) * len(batches)
    assert len(writes(fake)) - start == sum(batches)             # waiting never repeats a write
    # the next run, through the same lagging index, sees everything: no duplicates
    n = len(writes(fake))
    _, fn, args, env, _ = COMMANDS[name]
    out = io.StringIO()
    code = fn(*args, env=dict(env), out=out, client_factory=lambda cfg: ClappiaClient(cfg, transport=transport))
    assert code == EXIT_OK and len(writes(fake)) == n, out.getvalue()


@each_command
def test_never_visible_fails_with_every_unseen_id(name):
    fake = COMMANDS[name][0]()
    start = {r["submissionId"] for recs in fake.apps.values() for r in recs}
    code, out, waits, _ = run(name, fake, hide=NEVER)
    assert code == EXIT_ERRORS
    assert waits[:4] == list(WAITS_S) and len(waits) % 4 == 0    # 5 tries per batch, never more
    (line, *_) = [ln for ln in out.splitlines() if "not visible after 5 tries" in ln]
    size = COMMANDS[name][4][0]
    assert f"{size} of {size} written record(s)" in line and "do not re-run until they show" in line
    failed = "\n".join(ln for ln in out.splitlines() if "not visible after 5 tries" in ln)
    for recs in fake.apps.values():
        for r in recs:
            if r["submissionId"] not in start:
                assert f"{r['submissionId']} (not found)" in failed


# ---------------------------------------------------------------- details
@pytest.mark.parametrize("name,items_app,project_app,field", [
    ("crams open-gate", CHECKLIST, PROJECT_TRACKER, "sg_current_gate"),
    ("test open-gate", "GI", "PM", "current_stage")])
def test_open_gate_stage_not_moved_while_items_unseen(name, items_app, project_app, field):
    fake = COMMANDS[name][0]()
    code, out, _, _ = run(name, fake, NEVER, apps={items_app})
    assert code == EXIT_ERRORS and not [w for w in writes(fake) if w[1] == project_app and field in w[2]
                                        and w[0].endswith("/edit")]
    assert f"{field} not changed: written" in out and "once they are" in out


@pytest.mark.parametrize("name,app,sid,field", [
    ("crams status", PROJECT_TRACKER, "PT1", "traffic_light"),
    ("crams seed-fx", PROJECT_TRACKER, "PT1", "risk_evidence")])
def test_stale_edit_is_unseen_and_names_the_fields(name, app, sid, field):
    """The record is found, but with the values from before the edit."""
    fake = COMMANDS[name][0]()
    code, out, _, _ = run(name, fake, NEVER, apps={app})
    (line,) = [ln for ln in out.splitlines() if "not visible after 5 tries" in ln]
    assert code == EXIT_ERRORS and f"{sid} (old values in " in line and field in line


def test_seed_fx_lookup_reads_back_as_label_like_live(monkeypatch):
    """Live 2026-12-16: get_data_f_1 is written as the Project Tracker ID, read as "<name>####<code>".
    (The Lab Scale create path, with the V4.1 workflow guard off.)"""
    from stagegate import profiles
    monkeypatch.setattr(profiles, "WORKFLOW_GUARDED", {})
    monkeypatch.setattr(crams, "WORKFLOW_GUARDED", {})
    fake = seed_fx_world()

    def live(url, headers, body, timeout):
        res = fake(url, headers, body, timeout)
        for s in res.get("submissions", []) if body["appId"] == LAB_SCALE else []:
            v = s["submissionFieldValues"]
            v["@get_data_f_1"], v["get_data_f_1"] = v["get_data_f_1"], [f"TEST molecule####{tc.PC}"]
        return res
    out, waits = io.StringIO(), []
    code = crams.run_seed_fx(str(tc.FX6), env=dict(tc.ENV), out=out, sleep=waits.append,
                             client_factory=lambda cfg: ClappiaClient(cfg, transport=live))
    assert code == EXIT_OK and waits == [], out.getvalue()


def test_status_never_writes_project_tracker_sg_enabled_while_retrying():
    fake = crams_status_world()
    run("crams status", fake, 3)
    assert all("sg_enabled" not in d for _, app, d in writes(fake) if app == PROJECT_TRACKER)


@pytest.mark.parametrize("name", ["crams inject", "crams open-gate", "crams carry-forward", "crams seed-fx",
                                  "crams status", "test open-gate"])
def test_dry_run_has_no_read_back(name):
    fake = COMMANDS[name][0]()
    n = len(writes(fake))
    code, _, waits, _ = run(name, fake, NEVER, dry_run=True)
    assert code == EXIT_OK and waits == [] and len(writes(fake)) == n


def readback(fetch):
    waits, out = [], io.StringIO()
    differs = lambda stored, wanted, multi: {k for k in wanted if stored.get(k) != wanted[k]}  # noqa: E731
    return ReadBack(fetch, differs, waits.append, out), waits


def test_failed_read_uses_a_try_and_is_retried():
    reads = iter([ClappiaError("HTTP 503"), [{"submissionId": "S1", "submissionFieldValues": {"a": "1"}}]])

    def fetch():
        r = next(reads)
        if isinstance(r, Exception):
            raise r
        return r
    rb, waits = readback({"APP": fetch})
    rb.wrote("APP", "Item", "S1", {"a": "1"})
    assert rb.confirm() is None and waits == [2]


def test_only_missing_ids_are_listed_and_batches_are_separate():
    rb, waits = readback({"APP": lambda: [{"submissionId": "S1", "submissionFieldValues": {"a": "1"}}]})
    rb.wrote("APP", "Item", "S1", {"a": "1"})
    rb.wrote("APP", "Item", "S2", {"a": "1"})
    msg = rb.confirm()
    assert "1 of 2 written record(s)" in msg and "Item S2 (not found)" in msg and "S1" not in msg
    assert waits == [2, 4, 8, 16]
    assert rb.confirm() is None and len(waits) == 4              # nothing new written: no read, no wait
