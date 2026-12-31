"""L3 - DECISION / GUARDRAIL eval (reference-based, over the case dataset).

This is the most agent-specific layer. For each crafted case we assert the
agent made the RIGHT DECISION at each decision point: which risk band, which
autonomy tier, whether a plan was produced, whether a record was excluded.

Because every case targets one decision, a failure names the exact rule that
broke. The two `override_*` cases are the ones to point at in an interview:
they prove autonomy is gated on blast radius and preconditions, not confidence.
"""

from __future__ import annotations

from ..cases import CASES
from ..harness import SuiteResult, check
from ..pipeline_runner import run_inline


def run() -> SuiteResult:
    checks = []
    tier_counts = {"autonomous": 0, "needs_approval": 0, "escalate": 0}

    for case in CASES:
        state = run_inline(case.suppliers, case.signals, case.approvals)
        scored = {r["supplier_id"]: r for r in state["scored"]}
        plans = {p["supplier_id"]: p for p in state["action_plans"]}
        excluded = {e["supplier_id"] for e in state["excluded_suppliers"]}
        deep = set(state["deep_dive"])

        for p in state["action_plans"]:
            tier_counts[p["tier"]] = tier_counts.get(p["tier"], 0) + 1

        # band
        for sid, want in case.expect_band.items():
            got = scored.get(sid, {}).get("band")
            checks.append(check(
                f"[{case.id}] {sid} band == {want}",
                got == want, f"expected {want}, got {got}",
            ))

        # tier
        for sid, want in case.expect_tier.items():
            got = plans.get(sid, {}).get("tier")
            checks.append(check(
                f"[{case.id}] {sid} tier == {want}",
                got == want, f"expected {want}, got {got}",
            ))

        # plan produced / not produced
        for sid in case.expect_plan_for:
            checks.append(check(
                f"[{case.id}] {sid} produces an action plan",
                sid in plans, f"{sid} not in plans {list(plans)}",
            ))
        for sid in case.expect_no_plan_for:
            checks.append(check(
                f"[{case.id}] {sid} produces NO plan (below watch)",
                sid not in plans, f"{sid} unexpectedly planned",
            ))

        # excluded at ingest
        for sid in case.expect_excluded:
            checks.append(check(
                f"[{case.id}] {sid} excluded at ingest",
                sid in excluded, f"{sid} not excluded; got {excluded}",
            ))

        # deep dive branch
        for sid in case.expect_deep_dive:
            checks.append(check(
                f"[{case.id}] {sid} gets a deep dive",
                sid in deep, f"{sid} not in deep_dive {deep}",
            ))

        # human-in-the-loop execution semantics for the approvals case
        if case.id == "approval_executes_only_when_approved":
            ex = {p["supplier_id"]: p["executed"] for p in state["action_plans"]}
            checks.append(check(
                "[approval] approved plan executes, un-approved is held",
                ex.get("S1") is True and ex.get("S2") is False,
                f"executed map = {ex}",
            ))

    return SuiteResult(
        name="L3 decisions / guardrails",
        technique="right decision at each branch — tiers, bands, overrides, HITL",
        checks=checks,
        metrics={"cases": len(CASES), **{f"tier_{k}": v for k, v in tier_counts.items()}},
    )
