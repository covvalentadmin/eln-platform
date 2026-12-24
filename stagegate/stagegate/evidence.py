"""V5 auto-evidence (ticket #2 G1-09, #7 G3 items) and the Sourcing Readiness summary (addendum A).

Pure functions over raw Clappia records (lists per field, [null] = empty). Each rule returns a Closure:
  closed True   the source shows the item done (Standard: status counts it Done; the script may tick it)
  closed False  the source exists and shows it not done yet
  closed None   no decision from the source: manual (no source, "source not built yet", or a v2 field not
                available yet). Critical items are never closed by a source: evidence only, the approver decides.
A v2 field not available yet (fields.available) is logged once (fields.RUN) and makes the rule manual, never an error.
"""
from __future__ import annotations

import dataclasses
from typing import Optional

from stagegate import fields
from stagegate.fields import available, iso_date, parse_date
from stagegate.profiles import (P2_UPLOADS, PD_FIELDS, PILOT_YIELD, PT_PILOT_BUDGET, PT_SAMPLE_BUDGET, RD_NORMS_DATE,
                                RD_NORMS_STATUS, SR_COA, SR_QC, SR_STAGE, SR_STAGES, SR_SUMMARY, value)

NOT_BUILT = "source not built yet"
APPROVED_NORMS = "Approved"


@dataclasses.dataclass
class Closure:
    closed: Optional[bool]
    evidence: str
    ready: bool = False    # Critical items: the source shows it ready for the approver (evidence is then written)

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
    return Closure(bool(approved) and has_budget and has_sign, ev)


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
    counts = {key: [0, 0] for key, _, _ in SR_STAGES}       # key -> [passed, lines]
    for n, st in enumerate(stages):
        if not st:
            continue
        key = next((k for k, _, _ in SR_STAGES if str(st).strip().casefold().startswith(k)), None)
        if key is None:
            continue
        passed = (n < len(coa) and str(coa[n] or "").strip() == "Pass") and (n < len(qc) and bool(qc[n]))
        counts[key][1] += 1
        counts[key][0] += 1 if passed else 0
    summary = " · ".join(f"{name} {counts[k][0]}/{counts[k][1]}" for k, name, _ in SR_STAGES if counts[k][1])
    ready = {f: "Yes" if counts[k][1] and counts[k][0] == counts[k][1] else "No" for k, _, f in SR_STAGES}
    return Sourcing(summary or "no RM lines", ready)


# ---------------------------------------------------------------- G3 (ticket #7, addendum B)
def _pd(name: str) -> Optional[str]:
    return PD_FIELDS[name]


def g3_evidence(pt: dict, pd: list, sr: list, pilot: list, out=None) -> dict:
    """item_id -> Closure for the G3 items with a source. P-1 and P-10 have none (manual: not in the result)."""
    res = {}
    rec, prob = one(pd, "Process Design")

    def pd_rule(item, names, closed_fn, text_fn):
        if any(_pd(n) is None for n in names):
            res[item] = Closure(None, NOT_BUILT)
            return
        ids = [_pd(n) for n in names]
        if rec is None:
            res[item] = Closure(False, prob)
            return
        if _missing("Process Design", rec, ids, out):
            res[item] = Closure(None, NOT_BUILT)
            return
        res[item] = Closure(closed_fn(), text_fn())

    # P-2: the five §3 uploads (list which are present)
    pd_rule("P-2", P2_UPLOADS, lambda: all(_txt(rec, _pd(n)) for n in P2_UPLOADS),
            lambda: "present: " + (", ".join(n for n in P2_UPLOADS if _txt(rec, _pd(n))) or "none")
            + "; missing: " + (", ".join(n for n in P2_UPLOADS if not _txt(rec, _pd(n))) or "none"))
    # P-3: Final RM norms to Supply result (B8); P-5: open review entries (B7)
    pd_rule("P-3", ("norms_result",), lambda: None, lambda: "")
    pd_rule("P-5", ("open_review_entries",), lambda: None, lambda: "")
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
    # GATE-2 (Critical): the tech-transfer signatures once they exist; until then which reports are filled
    tt = ("tt_sign_pd", "tt_sign_rd", "tt_sign_em")
    if all(_pd(n) for n in tt):
        pd_rule("GATE-2", tt, lambda: all(_txt(rec, _pd(n)) for n in tt),
                lambda: "; ".join(f"{_pd(n)} {'signed' if _txt(rec, _pd(n)) else 'missing'}" for n in tt))
    else:
        pd_rule("GATE-2", ("tech_trans_1", "closure_re"),
                lambda: bool(_txt(rec, "tech_trans_1")) and bool(_txt(rec, "closure_re")),
                lambda: (f"tech_trans_1 (Tech transfer report) {'filled' if _txt(rec, 'tech_trans_1') else 'empty'}"
                         f"; closure_re (Closure Report) {'filled' if _txt(rec, 'closure_re') else 'empty'}"))
    for item in ("P-4", "GATE-2"):     # Critical: evidence only, the approver decides
        c = res.get(item)
        if c and c.closed is not None:
            res[item] = Closure(None, c.evidence, ready=bool(c.closed))

    # P-7: pilot budget file + PM signature on Project Tracker
    budget, sign, sign_date = PT_PILOT_BUDGET
    if _missing("Project Tracker", pt, (budget, sign), out):
        res["P-7"] = Closure(None, NOT_BUILT)
    else:
        d = _date(pt, sign_date)
        res["P-7"] = Closure(bool(_txt(pt, budget)) and bool(_txt(pt, sign)),
                             f"budget_pilot_file {'present' if _txt(pt, budget) else 'missing'}; pm_sign_pilot "
                             + (("signed" + (f" {d}" if d else "")) if _txt(pt, sign) else "missing"))

    # P-8: the project's Sourcing Readiness record, pilot lines all passed (computed from the lines)
    srec, sprob = one(sr, "Sourcing Readiness")
    if srec is None:
        res["P-8"] = Closure(False, sprob)
    else:
        s = sourcing(srec, out)
        res["P-8"] = (Closure(None, NOT_BUILT) if s is None
                      else Closure(s.ready["sr_ready_pilot"] == "Yes", f"sr_lines_pass {s.summary}; "
                                   f"sr_ready_pilot {s.ready['sr_ready_pilot']}"))

    # P-9 (Critical): batch yields from 4. Pilot; evidence only, fewer than 3 batches flagged
    if pilot and _missing("Pilot", pilot[0], (PILOT_YIELD,), out):
        res["P-9"] = Closure(None, NOT_BUILT)
    else:
        ys = []
        for r in pilot:
            for x in _lines(_raw(r, PILOT_YIELD)):
                try:
                    ys.append(float(x))
                except (TypeError, ValueError):
                    pass
        if not ys:
            ev = "no pilot batch yields recorded" + ("" if pilot else " (no Pilot record)")
        else:
            lo, hi = min(ys), max(ys)
            ev = f"{len(ys)} batch(es), yield {lo:g}-{hi:g}, spread {hi - lo:g}"
        if len(ys) < 3:
            ev += "; FEWER THAN 3 BATCHES"
        res["P-9"] = Closure(None, ev, ready=len(ys) >= 3)
    return res
