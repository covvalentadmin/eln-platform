"""Shared test setup. The network block applies to EVERY test file: any real HTTP call fails the test.

The only transport in stagegate is urllib.request.urlopen (stagegate.clappia.urllib_transport).
A test that needs to exercise that transport monkeypatches urlopen itself, which overrides this block
for that test only.
"""
import urllib.request

import pytest

from stagegate import profiles


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("real network call attempted in tests")
    monkeypatch.setattr(urllib.request, "urlopen", boom)


@pytest.fixture(autouse=True)
def allowlist(monkeypatch, tmp_path_factory):
    """No test depends on the real data/sg_allowlist.txt: this one holds the codes the crams tests use."""
    path = tmp_path_factory.mktemp("allowlist") / "sg_allowlist.txt"
    path.write_text("O459E6\nX1\n", encoding="utf-8")
    monkeypatch.setattr(profiles, "ALLOWLIST_PATH", path)
    return path
