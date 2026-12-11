"""Kickoff risks from the Project Tracker repeating section "Stage-gate: kickoff risks" (V3, crams profile).

Shape (verified 2026-12-11 on PT record YYB57719545, section "Client POC Details", 2 copies; to be re-confirmed
on the risk section by the seed-fx read-back): every field of a repeating section is a parallel list, one
element per copy, index-aligned, e.g.
    risk_rule  ["DF-R5", "DF-G1", "DF-R3"]
    risk_score ["5", "4", "3"]
An unfilled section reads back as one copy of nulls ([null] per field). Copies whose fields are all empty are
dropped. A field empty in every copy may read back as a single [null] next to longer lists: it counts as empty
in every copy. Any other difference in copy counts is refused (RiskShapeError): rows could pair up wrongly.

Each copy becomes one engine sidecar row (schema/kickoff_sidecar.schema.json):
    stage       <- the rule's `stage` in data/flag_rules_g1.yaml (risk_rule); unknown rule -> row skipped
    risk        <- risk_finding        score <- risk_score ("1".."5")      confidence <- risk_confidence
    evidence    <- risk_evidence       learning_id <- risk_learning_id    rule_id <- risk_rule
Skipped rows are reported, never silently dropped.
"""
from __future__ import annotations

from stagegate.profiles import PT_RISK_FIELDS, RISK_MAX_COPIES

SCORES = ("1", "2", "3", "4", "5")
CONFIDENCE = ("High", "Medium", "Low")


class RiskShapeError(ValueError):
    pass


def _cell(x) -> str:
    return "" if x is None else str(x).strip()


def copies(values: dict) -> list:
    """Parallel lists -> one {field: text} per copy (all-empty copies dropped). `values` are the raw
    submissionFieldValues of the Project Tracker record."""
    cols = {}
    for f in PT_RISK_FIELDS:
        v = values.get(f)
        c = [] if v is None else (v if isinstance(v, list) else [v])
        # A field never filled in any copy may read back as a single [null] next to longer lists.
        cols[f] = [] if all(_cell(x) == "" for x in c) else c
    lengths = {f: len(c) for f, c in cols.items() if c}
    if len(set(lengths.values())) > 1:
        raise RiskShapeError(f"risk fields have different copy counts {lengths}; risks not read")
    n = max(lengths.values(), default=0)
    out = []
    for i in range(n):
        row = {f: _cell(cols[f][i]) if cols[f] else "" for f in PT_RISK_FIELDS}
        if any(row.values()):
            out.append(row)
    if len(out) > RISK_MAX_COPIES:
        raise RiskShapeError(f"{len(out)} risk copies; the section allows {RISK_MAX_COPIES}")
    return out


def parse_risks(values: dict, rules: dict) -> tuple:
    """(sidecar rows, problems). `rules`: engine Library.rules (id -> rule with `stage`)."""
    rows, problems = [], []
    for n, c in enumerate(copies(values), start=1):
        rule_id = c["risk_rule"]
        where = f"risk copy {n}" + (f" ({rule_id})" if rule_id else "")
        why = None
        if not c["risk_finding"]:
            why = "no finding"
        elif not rule_id:
            why = "no rule code"
        elif rule_id not in rules:
            why = f"unknown rule code {rule_id!r} (not in flag_rules_g1.yaml)"
        elif c["risk_score"] not in SCORES:
            why = f"score {c['risk_score']!r} is not one of {list(SCORES)}"
        elif c["risk_confidence"] not in CONFIDENCE:
            why = f"confidence {c['risk_confidence']!r} is not one of {list(CONFIDENCE)}"
        if why:
            problems.append(f"{where}: {why}; row skipped")
            continue
        row = {"stage": rules[rule_id]["stage"], "risk": c["risk_finding"], "score": int(c["risk_score"]),
               "confidence": c["risk_confidence"], "rule_id": rule_id}
        if c["risk_evidence"]:
            row["evidence"] = c["risk_evidence"]
        if c["risk_learning_id"]:
            row["learning_id"] = c["risk_learning_id"]
        rows.append(row)
    return rows, problems


def sidecar_from(project_code: str, submission_id: str, values: dict, rules: dict) -> tuple:
    """(engine sidecar, problems) for a Project Tracker record."""
    rows, problems = parse_risks(values, rules)
    return ({"project_code": project_code, "run_id": f"pt-{submission_id}", "run_date": "-", "rows": rows},
            problems)
