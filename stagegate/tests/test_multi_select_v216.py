"""V2-16: Clappia reads a multi-select back as ONE comma-joined string (["a, b"]) although it is written and
stored as a list. Comparisons for multi_select_fields split on "," and ignore order; nothing else changes.
Offline: FakeClappia (which now reads multi-selects back like real Clappia) + the conftest network block."""
import pytest

from stagegate.clappia import ClappiaClient, Config, same_value, split_multi
from stagegate.engine import SettingsError, load_library, multi_select_fields
from stagegate.inject import _changed
from test_charter_v215 import CHARTER, FX1, TEAM, broken_data, fixture_file, inject, kept_lines
from test_inject import ENV, FakeClappia

S1, S2 = "Stage 1 – Lab and sample", "Stage 2 – Pilot"


# ---------------------------------------------------------------- comparison
@pytest.mark.parametrize("stored,wanted,equal", [
    ([f"{S1}, {S2}"], [S1, S2], True),            # as Clappia reads it back
    ([f"{S2}, {S1}"], [S1, S2], True),            # reversed order, joined
    ([S2, S1], [S1, S2], True),                   # reversed order, as a real list
    (f"{S1}, {S2}", [S1, S2], True),              # bare joined string
    ([S1], [S1, S2], False),                      # one option vs two
    ([f"{S1}, {S1}"], [S1, S2], False),           # multiset, not set
    ([f"{S1},, {S2} ,"], [S1, S2], True),         # empties dropped, parts stripped
    (None, [S1], False),
    ([], [], True),
])
def test_same_value_multi(stored, wanted, equal):
    assert same_value(stored, wanted, multi=True) is equal


def test_split_multi():
    assert split_multi([f"{S1}, {S2}"]) == [S1, S2]
    assert split_multi([f"{S1}, {S2}", "x"]) == [S1, S2, "x"]
    assert split_multi(None) == [] and split_multi("") == [] and split_multi([""]) == []


def test_non_multi_fields_unchanged():
    """Not guessed from the value's shape: without the flag a joined string is still one value."""
    assert same_value(["CIF"], "CIF") and same_value("CIF", ["CIF"])
    assert same_value([f"{S1}, {S2}"], [S1, S2]) is False
    existing = {"incoterms": ["CIF"], "stages_in_scope": [f"{S1}, {S2}"], "volume": "1 MT/yr"}
    wanted = {"incoterms": ["CIF"], "stages_in_scope": [S1, S2], "volume": "1 MT/yr"}
    assert _changed(existing, wanted) == {"stages_in_scope": [S1, S2]}  # status's call: no multi fields
    assert _changed(existing, wanted, {"stages_in_scope"}) == {}
    assert _changed({**existing, "incoterms": ["FOB"]}, wanted, {"stages_in_scope"}) == {"incoterms": ["CIF"]}


# ---------------------------------------------------------------- realistic FakeClappia
def test_fake_reads_multi_select_back_joined_but_writes_lists(tmp_path):
    fake = FakeClappia()
    code, _ = inject(fake, fixture_file(tmp_path, **CHARTER, **TEAM))
    assert code == 0
    (pm,) = fake.creates("PM")
    assert pm["data"]["stages_in_scope"] == [S1, S2]                      # write: a list
    assert fake.apps["PM"][0]["submissionFieldValues"]["stages_in_scope"] == [S1, S2]  # stored: a list
    (rec,) = ClappiaClient(Config.from_env(ENV), transport=fake).get_submissions("PM", {"project_code": "FX-1"})
    assert rec["submissionFieldValues"]["stages_in_scope"] == [f"{S1}, {S2}"]  # read: one joined string
    assert rec["submissionFieldValues"]["incoterms"] == ["CIF"]                # other Selects unchanged


def test_existing_record_same_charter_values_kept_zero(tmp_path):
    fake = FakeClappia()
    fake.seed("PM", {**FX1["project"], **CHARTER, **TEAM})
    code, out = inject(fake, fixture_file(tmp_path, **CHARTER, **TEAM))
    assert code == 0 and kept_lines(out) == [] and "kept=0" in out and fake.edits() == []
    assert "unchanged" in out


def test_rerun_after_create_kept_zero(tmp_path):
    fake = FakeClappia()
    path = fixture_file(tmp_path, **CHARTER, **TEAM)
    inject(fake, path)
    code, out = inject(fake, path)
    assert code == 0 and kept_lines(out) == [] and "created=0" in out and "kept=0" in out


def test_existing_record_fewer_stages_still_kept(tmp_path):
    fake = FakeClappia()
    fake.seed("PM", {**FX1["project"], **CHARTER, **TEAM, "stages_in_scope": [S1]})
    code, out = inject(fake, fixture_file(tmp_path, **CHARTER, **TEAM))
    assert code == 0 and kept_lines(out) == ["  kept Clappia value: stages_in_scope"] and "kept=1" in out


# ---------------------------------------------------------------- settings
def test_settings_multi_select_fields():
    s = load_library().settings
    assert s["multi_select_fields"] == {"project_master": ["stages_in_scope"]}
    assert multi_select_fields(s, "project_master") == {"stages_in_scope"}
    assert multi_select_fields(s, "gate_items") == frozenset()


def test_settings_multi_select_not_in_select_fields_fails(tmp_path):
    d = broken_data(tmp_path, "settings.yaml", "project_master: [stages_in_scope]",
                    "project_master: [stages_in_scope, objectives]")
    with pytest.raises(SettingsError,
                       match=r"multi_select_fields.project_master: not in select_fields.project_master: \['objectives'\]"):
        load_library(d)


def test_settings_multi_select_must_be_list(tmp_path):
    d = broken_data(tmp_path, "settings.yaml", "project_master: [stages_in_scope]", "project_master: stages_in_scope")
    with pytest.raises(SettingsError, match=r"multi_select_fields.project_master': required list"):
        load_library(d)
