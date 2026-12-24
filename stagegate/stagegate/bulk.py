"""Bulk reads for multi-project crams runs (V4.1): every app is read once per run, not once per project.

The workplace has a per-cycle API quota. `baseline` and `status --all` read each app they need ONCE, with an OR
filter on the run's project codes (one EQ condition per code and key field), and answer the per-project reads the
commands already make (get_submissions(app, {key: code})) from memory. Writes still go to the real client.
Read-back re-reads each written app once per try (reload), for all projects together.

All four OR filters checked live through the Clappia connector on 22 Dec 2026: Project Tracker code_proj (17 codes,
17 records), Checklist project_code (211 items in one 1000-record page), Lab Scale project_fo, Project Query
project_co.

Safety net: the client re-checks every server filter (ClappiaClient.get_submissions), and the commands still check
the allow-list and sg_enabled themselves. More than OR_MAX codes: the app is read unfiltered instead (a filter that
long buys nothing; the page count is then the app's size / PAGE_SIZE).
"""
from __future__ import annotations

from stagegate.clappia import fv, norm_value
from stagegate.profiles import (CHECKLIST, LAB_SCALE, LS_KEY, PD_KEY, PILOT, PILOT_KEY, PQ_KEY, PROCESS_DESIGN,
                                PROJECT_QUERY, PROJECT_TRACKER, PT_KEY, PT_KEY_FALLBACK, RD_KEY, RD_UPDATE, SOURCING,
                                SR_KEY)

# The fields each app is read by, as the per-project reads use them (Project Tracker: code_proj, else project_co).
# V5: the four new apps' OR filters are not yet checked live (the client re-checks every filter on its side).
KEYS = {PROJECT_TRACKER: (PT_KEY, PT_KEY_FALLBACK), CHECKLIST: ("project_code",), LAB_SCALE: (LS_KEY,),
        PROJECT_QUERY: (PQ_KEY,), SOURCING: (SR_KEY,), RD_UPDATE: (RD_KEY,), PROCESS_DESIGN: (PD_KEY,),
        PILOT: (PILOT_KEY,)}
OR_MAX = 100   # conditions in one OR filter; beyond that, read the app unfiltered


class Snapshot:
    """The read side of one run. get_submissions(app, equals) answers from one bulk read of the app."""

    def __init__(self, client, codes):
        self.client, self.codes, self.data = client, list(dict.fromkeys(codes)), {}

    def any_of(self, app: str) -> list:
        """The OR filter for app: (key, code) for every key field and code; [] = unfiltered."""
        pairs = [(k, c) for k in KEYS[app] for c in self.codes]
        return pairs if len(pairs) <= OR_MAX else []

    def reload(self, app: str) -> list:
        """Read app now (paged, one OR filter) and keep it; ClappiaError propagates and keeps the old copy.
        No codes: nothing to read, and no call (an empty filter would read the whole app)."""
        self.data[app] = self.client.get_submissions(app, any_of=self.any_of(app) or None) if self.codes else []
        return self.data[app]

    def load(self, *apps: str) -> None:
        """Read each app not read yet."""
        for app in apps:
            if app not in self.data:
                self.reload(app)

    def get_submissions(self, app: str, equals: dict = None) -> list:
        """As ClappiaClient.get_submissions, from memory (the app is read on first use)."""
        self.load(app)
        return [s for s in self.data[app] if all(fv(s).get(k, "") == norm_value(v) for k, v in (equals or {}).items())]
