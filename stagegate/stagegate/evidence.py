"""V5 auto-evidence (ticket #2 G1-09, #7 G3 items) and the Sourcing Readiness summary (addendum A).

Pure functions over raw Clappia records (lists per field, [null] = empty). Each rule returns a Closure:
  closed True   the source shows the item done (Standard: status counts it Done; the script may tick it)
  closed False  the source exists and shows it not done yet
  closed None   no decision from the source: manual (no source, "source not built yet", or a v2 field not
                available yet). Critical items are never closed by a source: evidence only, the approver decides.
A v2 field not available yet (fields.available) is logged once (fields.RUN) and makes the rule manual, never an error.
V5.2: Checklist evidence_url takes only a link (Validation = Url), so each Closure carries `url`, the Clappia link of
its source record; the evidence text is shown in the status output only.
"""
from __future__ import annotations

import dataclasses
from typing import Optional

from stagegate import fields
from stagegate.fields import available, iso_date, parse_date
from stagegate.profiles import (EM_NOT_CAPTURED, GATE2_FIELDS, NORMS_FAIL, NORMS_PASS, P2_UPLOADS, PD_FIELDS, PILOT,
                                PILOT_COA, PILOT_RECOVERY, PILOT_YIELD, PROCESS_DESIGN, PROJECT_TRACKER,
                                PT_PILOT_BUDGET, PT_SAMPLE_BUDGET, RD_NORMS_DATE, RD_NORMS_STATUS, RD_UPDATE, SOURCING,
                                SR_COA, SR_COA_PASS, SR_QC, SR_STAGE, SR_STAGES, SR_SUMMARY, record_url, value)
from stagegate.review_log import DASHBOARD_URL, OLD_API_TEXT, UNREACHABLE_TEXT, Counts
from stagegate.eln_checks import Checks, day

NOT_BUILT = "source not built yet"            # no field ID / source exists yet
NOT_AVAILABLE = "not available yet"           # V6: the field exists in the app's v2, which is not live yet
APPROVED_NORMS = "Approved"
NORMS_NOT_RUN = "ELN norms check not run yet (B8)"
NO_DEMO = "no demo-batch entries in the ELN review log"
NO_FINAL_NORMS = "No final norms check in ELN"


@dataclasses.dataclass
class Closure:
    closed: Optional[bool]
    evidence: str
    ready: bool = False    # Critical items: the source shows it ready for the approver (evidence is then written)
    url: str = ""          # V5.2: the source record's Clappia link, the only value written to evidence_url

    @property
    def manual(self) -> bool:
        return self.closed is None


def _raw(rec: Optional[dict], field: str):
    return (rec or {}).get("submissionFieldValues", {}).get(field)


def _txt(rec: Optional[dict], field: str) -> str:
    return value(_raw(rec, field)).strip()


def _date(rec: Optional[dict], field: str) -> str:
    """A workflow date as YYYY-MM-DD (read in either format, E1); "" if empty or unreadable."""
    d = parse_date(_txt(rec, field)) if field else None
    return iso_date(d) if d else ""


def _lines(raw) -> list:
    """A repeating-section field as one value per copy (None for an empty copy)."""
    if isinstance(raw, list):
        return [None if x in (None, "") else x for x in raw]
    return [] if raw in (None, "") else [raw]


def _missing(label: str, rec: Optional[dict], names, out) -> list:
    """The v2 names (field IDs) not available yet for `rec`; each logged once."""
    gone = [n for n in names if not available(label, rec, n)]
    for n in gone:
        fields.RUN.note(label, n, out)
    return gone


def _url(app: str, rec: Optional[dict]) -> str:
    return record_url(app, (rec or {}).get("submissionId", ""))


def _num(x) -> Optional[float]:
    try:
        return float(str(x).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None


def _short(text: str, n: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def first_chars(text, n: int) -> str:
    """The first n characters of a text, whitespace collapsed (V6: Note and evidence excerpts)."""
    return " ".join(str(text or "").split())[:n]


def one(records: list, label: str):
    """(record, problem): exactly one record expected."""
    if len(records) == 1:
        return records[0], ""
    return None, f"no {label} record" if not records else f"{len(records)} {label} records"


# ---------------------------------------------------------------- G1-09 (ticket #2, addendum B)
def g1_09(pt: dict, rd: list, out=None) -> Closure:
    """G1-09 "Costing done" closes only when 2. R&D Update norms_status = "Approved" AND Project Tracker
    budget_sample_file and pm_sign_sample are filled. Until those fields exist: manual."""
    budget, sign, sign_date = PT_SAMPLE_BUDGET
    if _missing("Project Tracker", pt, (budget, sign), out):
        return Closure(None, NOT_BUILT)
    if rd and _missing("R&D Update", rd[0], (RD_NORMS_STATUS,), out):
        return Closure(None, NOT_BUILT)
    approved = [r for r in rd if _txt(r, RD_NORMS_STATUS) == APPROVED_NORMS]
    if approved:
        d = _date(approved[0], RD_NORMS_DATE)
        norms = f"R&D Update norms_status Approved" + (f" {d}" if d else "")
    elif rd:
        norms = "R&D Update norms_status " + (", ".join(_txt(r, RD_NORMS_STATUS) or "empty" for r in rd))
    else:
        norms = "no R&D Update record"
    has_budget, has_sign = bool(_txt(pt, budget)), bool(_txt(pt, sign))
    d = _date(pt, sign_date)
    ev = (f"{norms}; budget_sample_file {'present' if has_budget else 'missing'}; "
          f"pm_sign_sample {('signed' + (' ' + d if d else '')) if has_sign else 'missing'}")
    return Closure(bool(approved) and has_budget and has_sign, ev, url=_url(RD_UPDATE, approved[0] if approved else None))


# ---------------------------------------------------------------- Sourcing Readiness (addendum A)
@dataclasses.dataclass
class Sourcing:
    summary: str                 # sr_lines_pass, e.g. "Lab 3/3 · Pilot 1/4"
    ready: dict                  # sr_ready_lab / sr_ready_pilot / sr_ready_comm -> "Yes" / "No"

    def wanted(self) -> dict:
        return {SR_SUMMARY: self.summary, **self.ready}


def sourcing(rec: dict, out=None) -> Optional[Sourcing]:
    """Summary per stage over the repeating RM lines: a line passed = rm_coa_status "Pass" AND rm_qc_sign present.
    A stage is ready when it has >= 1 line and all of them passed. None if the line fields are not available."""
    if _missing("Sourcing Readiness", rec, (SR_STAGE, SR_COA, SR_QC), out):
        return None
    stages, coa, qc = (_lines(_raw(rec, f)) for f in (SR_STAGE, SR_COA, SR_QC))
    counts = {key: [0, 0] for key, _, _ in SR_STAGES}       # option -> [passed, lines]
    unknown = 0
    for n, st in enumerate(stages):
        if not st:
            continue
        key = str(st).strip()                               # V5.2: the dropdown options, matched exactly
        if key not in counts:
            unknown += 1
            continue
        passed = (n < len(coa) and str(coa[n] or "").strip() == SR_COA_PASS) and (n < len(qc) and bool(qc[n]))
        counts[key][1] += 1
        counts[key][0] += 1 if passed else 0
    summary = " · ".join([f"{name} {counts[k][0]}/{counts[k][1]}" for k, name, _ in SR_STAGES if counts[k][1]]
                         + ([f"unknown stage {unknown}"] if unknown else []))
    ready = {f: "Yes" if counts[k][1] and counts[k][0] == counts[k][1] else "No" for k, _, f in SR_STAGES}
    return Sourcing(summary or "no RM lines", ready)


# ---------------------------------------------------------------- G3 (ticket #7, addendum B)
def _pd(name: str) -> Optional[str]:
    return PD_FIELDS[name]


def review_problem(review) -> str:
    """Why the review counts cannot decide P-4 / P-5 ("" when they can). review: review_log.Counts, or None when
    the ELN review log is unreachable (or was not read)."""
    if not isinstance(review, Counts):
        return UNREACHABLE_TEXT
    return "" if review.per_source else OLD_API_TEXT


def g3_evidence(pt: dict, pd: list, sr: list, pilot: list, out=None, review: Optional[Counts] = None,
                checks: Optional[Checks] = None) -> dict:
    """item_id -> Closure for the G3 items with a source. P-1 and P-10 have none (manual: not in the result).
    V6: review = the project's ELN review-log counts (review_log.Counts; None = unreachable): P-4 adds the PDR
    queries and is ready only with none open; P-5 is decided by the demo-batch entries.
    V7: checks = the project's ELN checks (eln_checks.Checks; None = unreachable): P-3 is read from the ELN norms
    check; unreachable: the Process Design field rule as before."""
    res = {}
    rec, prob = one(pd, "Process Design")
    pd_url = _url(PROCESS_DESIGN, rec)
    rv_prob = review_problem(review)

    def pd_rule(item, names, closed_fn, text_fn):
        if any(_pd(n) is None for n in names):
            res[item] = Closure(None, NOT_BUILT)
            return
        ids = [_pd(n) for n in names]
        if rec is None:
            res[item] = Closure(False, prob)
            return
        if _missing("Process Design", rec, ids, out):
            res[item] = Closure(None, NOT_AVAILABLE)
            return
        res[item] = Closure(closed_fn(), text_fn(), url=pd_url)

    # P-2: the five §3 uploads (list which are present)
    pd_rule("P-2", P2_UPLOADS, lambda: all(_txt(rec, _pd(n)) for n in P2_UPLOADS),
            lambda: "present: " + (", ".join(n for n in P2_UPLOADS if _txt(rec, _pd(n))) or "none")
            + "; missing: " + (", ".join(n for n in P2_UPLOADS if not _txt(rec, _pd(n))) or "none"))
    # P-3 (V6): the ELN norms check (B8) on Process Design v2: Pass closes it, Fail shows the detail, empty: not run
    def norms_text():
        r = _txt(rec, _pd("norms_result"))
        if r == NORMS_PASS:
            return "ELN norms check Pass"
        if r == NORMS_FAIL:
            detail = first_chars(_txt(rec, _pd("norms_detail")), 200)
            return "ELN norms check Fail" + (f": {detail}" if detail else "")
        return NORMS_NOT_RUN if not r else f"ELN norms check {r!r}"
    if checks is None:   # ELN checks unreachable (or the ELN API predates B8): the Process Design field (V6)
        pd_rule("P-3", ("norms_result", "norms_detail"), lambda: _txt(rec, _pd("norms_result")) == NORMS_PASS,
                norms_text)
    elif checks.norms.result == NORMS_PASS:   # V7: from ELN, whether or not Process Design v2 is live
        n = checks.norms
        res["P-3"] = Closure(True, f"ELN norms check Pass (check {n.check_id}, finalised {day(n.finalised_at)})"
                                   + (f": {n.detail}" if n.detail else ""), url=DASHBOARD_URL)
    elif checks.norms.result == NORMS_FAIL:
        detail = first_chars(checks.norms.detail, 200)
        res["P-3"] = Closure(False, "ELN norms check Fail" + (f": {detail}" if detail else ""), url=DASHBOARD_URL)
    else:
        res["P-3"] = Closure(False, NO_FINAL_NORMS, url=DASHBOARD_URL)
    # P-5 (V6): the demo-batch entries of the ELN review log (works before Process Design v2 is live); the
    # pdr_review_rounds / pdr_open_comments text follows when the record carries those fields
    pd_text = ""
    if rec is not None and all(available("Process Design", rec, _pd(n))
                               for n in ("pdr_review_rounds", "pdr_open_comments")):
        pd_text = (f"; pdr_review_rounds {_txt(rec, 'pdr_review_rounds') or 'empty'}; pdr_open_comments "
                   + (repr(_short(_txt(rec, 'pdr_open_comments'))) if _txt(rec, "pdr_open_comments") else "empty"))
    if rv_prob:
        res["P-5"] = Closure(None, rv_prob + pd_text)
    elif review.open_demo + review.closed_demo == 0:
        res["P-5"] = Closure(False, NO_DEMO + pd_text, url=DASHBOARD_URL)
    else:
        res["P-5"] = Closure(review.open_demo == 0 and review.closed_demo >= 1,
                             f"Demo batch log (ELN): {review.closed_demo} closed, {review.open_demo} open" + pd_text,
                             url=DASHBOARD_URL)
    # P-4 (Critical): pdr_status = Approved; the PDR signatures are listed
    pd_rule("P-4", ("pdr_status", "pdr_approved_date", "pdr_rd_sign", "pdr_pe_sign"),
            lambda: _txt(rec, "pdr_status") == "Approved",
            lambda: (f"pdr_status {_txt(rec, 'pdr_status') or 'empty'}"
                     + (f" {_date(rec, 'pdr_approved_date')}" if _date(rec, "pdr_approved_date") else "")
                     + f"; pdr_rd_sign {'signed' if _txt(rec, 'pdr_rd_sign') else 'missing'}"
                     + f"; pdr_pe_sign {'signed' if _txt(rec, 'pdr_pe_sign') else 'missing'}"))
    # P-6: PFD acknowledged by EM
    pd_rule("P-6", ("pfd_ack_sign", "pfd_ack_date"), lambda: bool(_txt(rec, "pfd_ack_sign")),
            lambda: ("pfd_ack_sign signed" + (f" {_date(rec, 'pfd_ack_date')}" if _date(rec, "pfd_ack_date") else ""))
            if _txt(rec, "pfd_ack_sign") else "pfd_ack_sign missing")
    # GATE-2 (Critical): the two reports and the PE / R&D close signatures; no EM signature field exists
    gate2_text = {"tech_trans_1": "Tech transfer report", "closure_re": "Closure Report",
                  "close_pe_sign": "PE sign-off", "close_rd_sign": "R&D sign-off"}
    pd_rule("GATE-2", GATE2_FIELDS, lambda: all(_txt(rec, _pd(n)) for n in GATE2_FIELDS),
            lambda: "; ".join(f"{n} ({gate2_text[n]}) "
                              + (("signed" if n.endswith("_sign") else "filled") if _txt(rec, _pd(n))
                                 else ("missing" if n.endswith("_sign") else "empty")) for n in GATE2_FIELDS)
            + f"; {EM_NOT_CAPTURED}")
    for item in ("P-4", "GATE-2"):     # Critical: evidence only, the approver decides
        c = res.get(item)
        if c and c.closed is not None:
            res[item] = Closure(None, c.evidence, ready=bool(c.closed), url=c.url)
    # P-4 (V6): the PDR queries of the ELN review log; ready only when pdr_status = Approved AND none is open
    c = res["P-4"]
    if c.evidence not in (NOT_BUILT, NOT_AVAILABLE):
        if rv_prob:
            res["P-4"] = Closure(None, f"{c.evidence}; PDR queries (ELN): {rv_prob}", ready=False, url=c.url)
        else:
            res["P-4"] = Closure(None, f"{c.evidence}; PDR queries (ELN): {review.open_pdr} open, "
                                       f"{review.closed_pdr} closed",
                                 ready=c.ready and review.open_pdr == 0, url=c.url)

    # P-7: pilot budget file + PM signature on Project Tracker
    budget, sign, sign_date = PT_PILOT_BUDGET
    if _missing("Project Tracker", pt, (budget, sign), out):
        res["P-7"] = Closure(None, NOT_BUILT)
    else:
        d = _date(pt, sign_date)
        res["P-7"] = Closure(bool(_txt(pt, budget)) and bool(_txt(pt, sign)),
                             f"budget_pilot_file {'present' if _txt(pt, budget) else 'missing'}; pm_sign_pilot "
                             + (("signed" + (f" {d}" if d else "")) if _txt(pt, sign) else "missing"),
                             url=_url(PROJECT_TRACKER, pt))

    # P-8: the project's Sourcing Readiness record, pilot lines all passed (computed from the lines)
    srec, sprob = one(sr, "Sourcing Readiness")
    if srec is None:
        res["P-8"] = Closure(False, sprob)
    else:
        s = sourcing(srec, out)
        res["P-8"] = (Closure(None, NOT_BUILT) if s is None
                      else Closure(s.ready["sr_ready_pilot"] == "Yes", f"sr_lines_pass {s.summary}; "
                                   f"sr_ready_pilot {s.ready['sr_ready_pilot']}", url=_url(SOURCING, srec)))

    # P-9 (Critical): the repeating batch rows of 4. Pilot (batch_yield, batch_recovery, batch_coa) over all the
    # project's Pilot records; evidence only, fewer than 3 batches flagged. The link: the first record with batch rows.
    if pilot and _missing("Pilot", pilot[0], (PILOT_YIELD, PILOT_RECOVERY, PILOT_COA), out):
        res["P-9"] = Closure(None, NOT_BUILT)
    else:
        n, ys, rs, coa, first = 0, [], [], 0, None
        for r in pilot:
            y_, r_, c_ = (_lines(_raw(r, f)) for f in (PILOT_YIELD, PILOT_RECOVERY, PILOT_COA))
            rows = max(len(y_), len(r_), len(c_))
            rows = sum(1 for i in range(rows) if any(i < len(col) and col[i] is not None for col in (y_, r_, c_)))
            if rows and first is None:
                first = r
            n += rows
            ys += [v for v in map(_num, y_) if v is not None]
            rs += [v for v in map(_num, r_) if v is not None]
            coa += sum(1 for x in c_ if x not in (None, "") and str(x).strip())
        if not n:
            ev = "no pilot batches recorded" + ("" if pilot else " (no Pilot record)")
        else:
            ev = f"{n} batch(es)"
            ev += f", yield {min(ys):g}-{max(ys):g} (spread {max(ys) - min(ys):g})" if ys else ", no yields"
            ev += f", recovery {min(rs):g}-{max(rs):g}" if rs else ", no recoveries"
            ev += f", CoA {coa}/{n} present"
        if n < 3:
            ev += "; FEWER THAN 3 BATCHES"
        res["P-9"] = Closure(None, ev, ready=n >= 3, url=_url(PILOT, first))
    return res
