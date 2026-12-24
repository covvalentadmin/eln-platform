"""Shared test setup. The network block applies to EVERY test file: any real HTTP call fails the test.

The only transport in stagegate is urllib.request.urlopen (stagegate.clappia.urllib_transport).
A test that needs to exercise that transport monkeypatches urlopen itself, which overrides this block
for that test only.
"""
import urllib.request

import pytest

from stagegate import eln, profiles, signoff

# V4.1 test copies of the crams data files (the shipped files are live policy and may change).
SIGNERS = ["aqeedat.kaur.sandhu@covvalent.com", "sales.crams@covvalent.com", "devendar.vanga@covvalent.com",
           "sanchit.lashkari@covvalent.com", "team.supply@covvalent.com", "process.engineering@covvalent.com"]
ROLES_YAML = """\
version: 1
defaults:
  rd_lead_email: devendar.vanga@covvalent.com
  analytical_lead_email: devendar.vanga@covvalent.com
  sponsor_email: sanchit.lashkari@covvalent.com
  procurement_email: team.supply@covvalent.com
  process_lead_email: process.engineering@covvalent.com
project_lead:
  P1: rupali.pawar@covvalent.com
done_by_fields: {Costing: rd_lead_email, Costing owner: rd_lead_email, Receiving POC: rd_lead_email}
signer_fallbacks:
  Project Lead: sales.crams@covvalent.com
  Chemist: rd_lead_email
  Analytical lead: rd_lead_email
  Costing: rd_lead_email
  Procurement: procurement_email
  Sponsor: founder_approver_email
  Pilot coordination: process_lead_email
names:
  devendar.vanga@covvalent.com: Devendar Vanga
  atul.nipate@covvalent.com: Atul Nipate
"""
AUTHORS_YAML = "authors:\n  Atul_N: atul.nipate@covvalent.com\n  Kriti_O: kriti.ojha@covvalent.com\n"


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


@pytest.fixture(autouse=True)
def crams_data(monkeypatch, tmp_path_factory):
    """V4.1: test copies of clappia_signers.txt, crams_roles.yaml and eln_authors.yaml; the ELN returns no
    experiments unless a test passes its own ELN client to run_baseline."""
    d = tmp_path_factory.mktemp("crams_data")
    (d / "clappia_signers.txt").write_text("\n".join(SIGNERS) + "\n", encoding="utf-8")
    (d / "crams_roles.yaml").write_text(ROLES_YAML, encoding="utf-8")
    (d / "eln_authors.yaml").write_text(AUTHORS_YAML, encoding="utf-8")
    monkeypatch.setattr(signoff, "SIGNERS_PATH", d / "clappia_signers.txt")
    monkeypatch.setattr(signoff, "ROLES_PATH", d / "crams_roles.yaml")
    monkeypatch.setattr(eln, "AUTHORS_PATH", d / "eln_authors.yaml")
    monkeypatch.setattr(eln, "http_get_json", fake_eln_get)
    return d


def zero_review_row(code):
    return {"project_code": code, "open": 0, "closed": 0, "rd_change_open": 0, "open_pdr": 0, "closed_pdr": 0,
            "open_demo": 0, "closed_demo": 0, "max_pdr_revision": None, "last_updated": None}


def fake_eln_get(url, timeout):
    """The default ELN for every test: no experiments, (V6) a review log with no entries for any project, and (V7)
    no confirmed development check and no Final norms check for any project."""
    import urllib.parse
    parts = urllib.parse.urlparse(url)
    if parts.path.endswith(("/api/sg/dev-check/summary", "/api/sg/norms/summary")):
        codes = urllib.parse.parse_qs(parts.query).get("codes", [""])[0].split(",")
        return {"projects": [{"project_code": c} for c in codes if c]}
    if parts.path.endswith("/api/review/summary"):
        codes = urllib.parse.parse_qs(parts.query).get("codes", [""])[0].split(",")
        return {"projects": [zero_review_row(c) for c in codes if c]}
    if "/api/review/" in parts.path:
        return {"entries": [], "counts": {"open": 0, "closed": 0, "rd_change_open": 0}}
    return []
