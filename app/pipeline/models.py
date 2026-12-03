"""The unit of explainability: a Check.

Every rule the process applies produces exactly one Check with a status
(pass / warn / fail / skip), an *effect* on the decision (none / note / hold /
reject), the owner it routes to, and the money it protects. The final decision is
a pure function of the list of Checks — so every decision can be explained by
pointing at the checks that caused it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

EFFECT_RANK = {"none": 0, "note": 1, "hold": 2, "reject": 3}

# Who owns which kind of exception (ordered by escalation priority).
ROUTES = {
    "fraud": "Treasury & Fraud Desk",
    "duplicate": "AP Lead (duplicate review)",
    "vendor_mgmt": "Vendor Management",
    "procurement": "Procurement (PO owner)",
    "receiving": "Receiving / Stores",
    "controller": "Finance Controller",
    "ap": "AP Team",
    "tax": "Tax & Compliance",
    "vendor": "Vendor (return for correction)",
}
ROUTE_PRIORITY = ["fraud", "duplicate", "vendor_mgmt", "vendor", "tax", "procurement", "receiving", "controller", "ap"]


@dataclass
class Check:
    id: str
    stage: str
    title: str
    status: str = "pass"          # pass | warn | fail | skip
    effect: str = "none"          # none | note | hold | reject
    message: str = ""
    route: str | None = None      # key into ROUTES
    value_at_risk: float = 0.0
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["route_label"] = ROUTES.get(self.route) if self.route else None
        return d


def passed(id, stage, title, message, **data) -> Check:
    return Check(id, stage, title, "pass", "none", message, data=data)


def note(id, stage, title, message, **data) -> Check:
    return Check(id, stage, title, "warn", "note", message, data=data)


def hold(id, stage, title, message, route, value_at_risk=0.0, **data) -> Check:
    return Check(id, stage, title, "fail", "hold", message, route, value_at_risk, data)


def reject(id, stage, title, message, route, value_at_risk=0.0, **data) -> Check:
    return Check(id, stage, title, "fail", "reject", message, route, value_at_risk, data)


def skipped(id, stage, title, message, **data) -> Check:
    return Check(id, stage, title, "skip", "none", message, data=data)
