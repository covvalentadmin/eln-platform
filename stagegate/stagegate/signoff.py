"""crams sign-off model (V4.1): who does each role ("done by") and who signs it in Clappia ("signer").

Each role has a done-by person (any employee, no Clappia login needed) and a signer (a Clappia user, listed in
data/clappia_signers.txt). Only signers tick or approve in Clappia, so a checklist item carries:
  owner_email    = signer of the item's owner role
  approver_email = signer of its approver role (Critical items and Notes)
  done_by        = "<name> <email>" of the owner role's done-by person (Checklist field, written on create only)

Done by: the Project Tracker field the crams role routing names for the role (Chemist -> chemist_email), or
data/crams_roles.yaml done_by_fields for roles with no field of their own (Costing -> rd_lead_email).
Signer: the done-by person if they are on clappia_signers.txt; else the role's signer_fallbacks entry (an address,
or a Project Tracker field) if THAT is on the list; else nobody, and the item is held (baseline) or the command
refuses (inject / open-gate / carry-forward / status). A done-by person who is not a signer is never by itself a
reason to hold.

Only the crams profile uses this module. The test profile keeps settings.yaml pilot_allowlist, and
engine.Item.to_clappia() is unchanged (CramsItem adds done_by).
"""
from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Optional

import yaml

from stagegate.engine import RECEIVING_POC, Item
from stagegate.pilot import addresses
from stagegate.profiles import read_codes

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SIGNERS_PATH = DATA_DIR / "clappia_signers.txt"
ROLES_PATH = DATA_DIR / "crams_roles.yaml"
SIGNERS_FILE = "data/clappia_signers.txt"

CONFIRM_CHEMIST = "C0-0"
CHEMIST_CHANGED = "C0-0b"                          # V5 (B11): chemist changed after the checklist was built
EXTRA_OWNER_ROLES = {CONFIRM_CHEMIST: "Chemist", CHEMIST_CHANGED: "Chemist"}   # items that are in no core template
DEFAULT_OWNER_ROLE = "BD POC"                        # engine: kickoff / mandatory items are owned by the BD POC
CARRY_SOURCE = "Carry-forward"                       # keeps the owner / approver copied from its parent
# The roles of the G2 core checklist, in the order the dry run shows them.
REPORT_ROLES = ("Project Lead", "Sponsor", "R&D lead", "Chemist", "Analytical lead", "Procurement", "Costing")


# ---------------------------------------------------------------- data files
def load_signers() -> frozenset:
    """The Clappia users who may sign, lower case. A missing file allows nobody."""
    return frozenset(a.casefold() for a in read_codes(SIGNERS_PATH)) if SIGNERS_PATH.is_file() else frozenset()


def load_roles() -> dict:
    """data/crams_roles.yaml. A missing file: no defaults, no fallbacks, no names."""
    if not ROLES_PATH.is_file():
        return {}
    with open(ROLES_PATH, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def first_address(v) -> str:
    a = addresses(v if isinstance(v, str) else "")
    return a[0] if a else ""


def display_name(email: str, roles: dict) -> str:
    """Name for done_by: crams_roles.yaml names, else made from the address (rupali.pawar -> Rupali Pawar)."""
    names = {k.casefold(): v for k, v in (roles.get("names") or {}).items()}
    if email.casefold() in names:
        return names[email.casefold()]
    return " ".join(p.capitalize() for p in re.split(r"[._-]+", email.split("@")[0]) if p)


def done_by_text(email: str, roles: dict) -> str:
    return f"{display_name(email, roles)} {email}" if email else ""


# ---------------------------------------------------------------- role -> done by -> signer
@dataclasses.dataclass(frozen=True)
class Signoff:
    role: str
    field: str          # Project Tracker field of the done-by person
    done_by: str        # address, or "" (field empty)
    signer: str         # address on clappia_signers.txt, or "" (nobody can sign: held)
    via: str = ""       # the fallback used ("" = the done-by person signs)

    def problem(self) -> str:
        """Why nobody can sign this role ("" if someone can)."""
        if self.signer:
            return ""
        who = f"done by {self.done_by} (not a Clappia signer)" if self.done_by else f"{self.field} is empty"
        return f"{self.role}: {who}; " + (f"fallback {self.via} is not a Clappia signer either" if self.via
                                          else "no signer fallback")

    def shown(self) -> str:
        how = "" if not self.signer or not self.via else f" (fallback {self.via})"
        return f"{self.done_by or '(' + self.field + ' empty)'} -> {self.signer or 'NOBODY (held)'}{how}"


def role_field(role: str, settings: dict, roles: dict) -> str:
    """Project Tracker field holding the role's done-by person."""
    own = (roles.get("done_by_fields") or {}).get(role)
    if own:
        return own
    r = (settings.get("role_routing") or {}).get(role)
    if r:
        return r["field"]
    f = (settings.get("role_fields") or {}).get(role)
    return f or (settings.get("role_fallbacks") or {}).get(role) or "founder_approver_email"


def resolve(role: str, pm: dict, settings: dict, roles: dict, signers) -> Signoff:
    field = role_field(role, settings, roles)
    done = first_address(pm.get(field, ""))
    if done and done.casefold() in signers:
        return Signoff(role, field, done, done)
    fb = (roles.get("signer_fallbacks") or {}).get(role) or ""
    cand = fb if "@" in fb else first_address(pm.get(fb, "")) if fb else ""
    return Signoff(role, field, done, cand if cand and cand.casefold() in signers else "", fb)


# ---------------------------------------------------------------- items
@dataclasses.dataclass
class CramsItem(Item):
    """An engine Item as the crams Checklist gets it: + done_by (sent on create). problems is internal."""
    done_by: str = ""
    problems: list = dataclasses.field(default_factory=list)

    def to_clappia(self) -> dict:
        d = super().to_clappia()
        if self.done_by:
            d["done_by"] = self.done_by
        return d


def owner_role(it: Item, lib) -> Optional[str]:
    """The item's owner role; None for carry-forward items (their emails come from the parent)."""
    if it.item_id in EXTRA_OWNER_ROLES:
        return EXTRA_OWNER_ROLES[it.item_id]
    if it.source == CARRY_SOURCE:
        return None
    if it.source == "Core template":
        for core in lib.cores.values():
            for c in core:
                if (c["gate"], c["id"]) == (it.gate, it.item_id):
                    return c["owner_role"]
    return DEFAULT_OWNER_ROLE


def approver_role(it: Item) -> Optional[str]:
    """First approver role of a Critical item or Note (RECEIVING_POC for flag-rule Notes); None for Standard."""
    if it.item_class == "Standard":
        return None
    return (it.approver_roles or [it.approver_role.split(" + ")[0]])[0] or RECEIVING_POC


def record_problems(records, signers) -> list:
    """Owner / approver emails of items or Checklist records that are not Clappia signers (an empty approver is
    fine on a Standard item). records: engine Items or record dicts."""
    out = []
    for r in records:
        d = r if isinstance(r, dict) else {"idempotency_key": r.idempotency_key, "owner_email": r.owner_email,
                                           "approver_email": r.approver_email, "item_class": r.item_class}
        where = f"Checklist item {d.get('idempotency_key') or d.get('item_id', '?')}"
        for f in ("owner_email", "approver_email"):
            a = (d.get(f) or "").strip()
            if a and a.casefold() not in signers:
                out.append(f"{where}: {f} {a} is not on {SIGNERS_FILE}")
            elif not a and (f == "owner_email" or d.get("item_class") in ("Critical", "Note")):
                out.append(f"{where}: {f} is empty")
    return out


def assign_signers(items, pm: dict, lib, roles: Optional[dict] = None, signers=None) -> list:
    """CramsItems with owner_email / approver_email = the signers, done_by = the owner role's done-by person.
    it.problems says why an item cannot be signed (empty: it can)."""
    roles = load_roles() if roles is None else roles
    signers = load_signers() if signers is None else signers
    out = []
    for it in items:
        c = CramsItem(**{f.name: getattr(it, f.name) for f in dataclasses.fields(Item)})
        orole = owner_role(it, lib)
        if orole is None:                       # carry-forward: copied emails must still be signers
            c.problems = [p.split(": ", 1)[1] for p in record_problems([c], signers)]
            out.append(c)
            continue
        own = resolve(orole, pm, lib.settings, roles, signers)
        c.owner_email, c.owner_fallback = own.signer, not own.done_by
        c.done_by = done_by_text(own.done_by, roles)
        c.problems = [own.problem()] if own.problem() else []
        arole = approver_role(it)
        if arole is None:
            c.role_fallback = not own.done_by   # Standard core items: marks the "Owner: <role>" label
        else:
            appr = resolve(arole, pm, lib.settings, roles, signers)
            c.approver_email, c.role_fallback = appr.signer, not appr.done_by
            if appr.problem():
                c.problems.append(appr.problem())
        out.append(c)
    return out


def item_problems(items) -> list:
    """The distinct sign-off problems of `items` (CramsItems), in order."""
    return list(dict.fromkeys(p for it in items for p in getattr(it, "problems", [])))


def confirm_chemist_item(pc: str, gate: str, name: str, n: int, last: str) -> Item:
    """C0-0 (V4.1): the R&D lead confirms or changes the chemist the ELN suggested. A Note: acknowledged by the
    R&D lead's signer; created once (idempotency key <pc>|<gate>|C0-0)."""
    text = (f"ELN suggests {name} ({n} experiments, last {last}). "
            "If wrong, change Chemist (email) in Project Tracker.")
    return Item(pc, gate, CONFIRM_CHEMIST, "Core template", "Confirm chemist", text, "Note",
                approver_role="R&D lead", approver_roles=["R&D lead"], checkpoint="gate")


def chemist_changed_item(pc: str, gate: str, old: str, new: str) -> Item:
    """C0-0b (V5, ticket #4): the chemist changed from `old` (Project Tracker sg_chemist_baseline) to `new`
    (chemist_email). A Note acknowledged by the R&D lead's signer, at the project's current gate; one per change:
    the idempotency key carries both emails (<pc>|<gate>|C0-0b|<old>><new>). status then sets sg_chemist_baseline
    to `new` (V5.1)."""
    return Item(pc, gate, CHEMIST_CHANGED, "Core template", f"Chemist changed from {old} to {new}",
                "Hand over the PHA Level 1 file and executive summary to the new chemist", "Note",
                approver_role="R&D lead", approver_roles=["R&D lead"], checkpoint="gate",
                key_extra=f"{old.casefold()}>{new.casefold()}")


REVIEW_NOTE_PREFIX = "RV-"     # V6 (B5): one Note per open "R&D change needed" entry of the ELN review log


def review_key(pc: str, review_id) -> str:
    return f"{pc}-{REVIEW_NOTE_PREFIX}{review_id}"


def review_change_item(pc: str, gate: str, entry: dict) -> Item:
    """RV-<review_id> (V6, B5): an Open review-log entry with rd_change_needed. A Note at the project's current gate,
    acknowledged by the R&D lead's signer (as C0-0b); idempotency key <code>-RV-<review_id>, so it is created once
    whatever the gate. The script never edits or closes it."""
    rid = entry.get("review_id")
    step = entry.get("step_no")
    step = "—" if step in (None, "") else step
    title = (f"R&D change needed: {entry.get('source') or '?'} step {step}: "
             + " ".join(str(entry.get("entry") or "").split())[:120])
    criterion = ("R&D response: " + " ".join(str(entry.get("rd_response") or "").split())[:200]
                 + f". Close entry #{rid} in the ELN dashboard review log once the change is made.")
    return Item(pc, gate, f"{REVIEW_NOTE_PREFIX}{rid}", "Core template", title, criterion, "Note",
                approver_role="R&D lead", approver_roles=["R&D lead"], checkpoint="gate",
                key_override=review_key(pc, rid))


def refuse_unsigned(cmd: str, problems: list, out) -> None:
    print(f"{cmd} refused: {len(problems)} sign-off problem(s): every item needs a signer on {SIGNERS_FILE}. "
          "Nothing written.", file=out)
    for p in problems:
        print(f"  {p}", file=out)
