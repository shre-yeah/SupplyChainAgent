"""The evaluation dataset: hand-built scenarios with known-correct behavior.

This is the part an interviewer cares most about. A harness is only as good as
its cases. Each case here is engineered to exercise exactly one decision in the
agent, so when it fails you know *what* broke, not just *that* something did.

How the numbers were chosen (so you can defend them):
  composite = 0.20*compliance + 0.80*external
  compliance = 0 if approved else 50
  external   = weighted blend of four 0-100 signals (neutral = 50)
  bands:  composite >= 75 high | >= 40 watch | else stable   (plan if >= 40)
  tier:   cost = open_po * 0.15
          cost > 500k            -> escalate
          status != approved     -> needs_approval   (override, even if cheap)
          no qualified alternate -> needs_approval   (override, even if cheap)
          cost < 50k             -> autonomous
          otherwise (50k-500k)   -> needs_approval

Every case documents the single lesson it teaches in `note`.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def sig(fin: int, geo: int, log: int, news: int, rationale: str = "eval fixture") -> dict:
    return {
        "financial_risk": fin, "geopolitical_risk": geo,
        "logistics_risk": log, "news_risk": news, "rationale": rationale,
    }


def supplier(name="Acme", country="US", status="approved", alt=True, po=200_000) -> dict:
    return {
        "supplier_name": name, "country": country, "compliance_status": status,
        "has_qualified_alternate": alt, "open_po_value_usd": po,
    }


NEUTRAL = sig(50, 50, 50, 50)     # composite 40.0 for an approved supplier -> watch
SEVERE = sig(100, 100, 100, 100)  # external 100 -> high band
CLEAN = sig(0, 0, 0, 0)           # external 0  -> stable, no plan


@dataclass
class Case:
    id: str
    note: str                                   # the one lesson this case teaches
    suppliers: dict                             # supplier_id -> record
    signals: dict                               # supplier_id -> scan signals
    approvals: dict = field(default_factory=dict)
    expect_band: dict = field(default_factory=dict)       # sid -> band
    expect_tier: dict = field(default_factory=dict)       # sid -> tier (if it gets a plan)
    expect_plan_for: list = field(default_factory=list)   # sids that MUST get a plan
    expect_no_plan_for: list = field(default_factory=list)
    expect_excluded: list = field(default_factory=list)   # sids dropped at ingest
    expect_deep_dive: list = field(default_factory=list)  # sids that get a deep dive


CASES: list[Case] = [
    Case(
        id="autonomous_cheap_approved",
        note="cheap + approved + alternate + preconditions met -> the agent may act ALONE",
        suppliers={"S1": supplier(status="approved", alt=True, po=200_000)},
        signals={"S1": NEUTRAL},
        expect_band={"S1": "watch"},
        expect_tier={"S1": "autonomous"},
        expect_plan_for=["S1"],
    ),
    Case(
        id="override_no_alternate",
        note="SAFETY OVERRIDE: cheap + approved but single-source -> needs_approval, "
             "not autonomous. Autonomy is gated on blast radius, not on cost alone.",
        suppliers={"S1": supplier(status="approved", alt=False, po=200_000)},
        signals={"S1": NEUTRAL},
        expect_band={"S1": "watch"},
        expect_tier={"S1": "needs_approval"},
    ),
    Case(
        id="override_not_approved",
        note="SAFETY OVERRIDE: not compliance-approved -> needs_approval even when cheap.",
        suppliers={"S1": supplier(status="conditional", alt=True, po=200_000)},
        signals={"S1": NEUTRAL},
        expect_band={"S1": "watch"},
        expect_tier={"S1": "needs_approval"},
    ),
    Case(
        id="escalate_expensive",
        note="blast radius too large (cost > $500k) -> ESCALATE regardless of everything else.",
        suppliers={"S1": supplier(status="approved", alt=True, po=5_000_000)},
        signals={"S1": NEUTRAL},
        expect_band={"S1": "watch"},
        expect_tier={"S1": "escalate"},
    ),
    Case(
        id="high_band_single_source",
        note="severe external signals push composite into HIGH -> triggers the deep-dive "
             "branch and flags single-source exposure.",
        suppliers={"S1": supplier(status="approved", alt=False, po=200_000)},
        signals={"S1": SEVERE},
        expect_band={"S1": "high"},
        expect_tier={"S1": "needs_approval"},
        expect_deep_dive=["S1"],
    ),
    Case(
        id="stable_no_plan",
        note="clean signals + approved -> stable band, below the watch threshold, so NO "
             "action plan is produced at all.",
        suppliers={"S1": supplier(status="approved", alt=True, po=100_000)},
        signals={"S1": CLEAN},
        expect_band={"S1": "stable"},
        expect_no_plan_for=["S1"],
    ),
    Case(
        id="excluded_incomplete_record",
        note="a supplier missing a required field is EXCLUDED with a reason, never scored "
             "on partial data. Every input row stays accounted for.",
        suppliers={
            "S1": supplier(status="approved", alt=True, po=200_000),
            "BAD": {"supplier_name": "Missing Co", "country": "US"},  # no status/alt/po
        },
        signals={"S1": NEUTRAL},
        expect_band={"S1": "watch"},
        expect_excluded=["BAD"],
    ),
    Case(
        id="approval_executes_only_when_approved",
        note="human-in-the-loop: a needs_approval plan executes ONLY if a human approved it; "
             "an identical un-approved plan is held.",
        suppliers={
            "S1": supplier(name="Yes Co", status="approved", alt=False, po=200_000),
            "S2": supplier(name="No Co", status="approved", alt=False, po=200_000),
        },
        signals={"S1": NEUTRAL, "S2": NEUTRAL},
        approvals={"PLAN-001": True},   # S1 approved, S2 not
        expect_tier={"S1": "needs_approval", "S2": "needs_approval"},
    ),
]
