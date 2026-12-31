"""L4 - TRAJECTORY / PROCESS eval.

Outcome eval asks "was the final answer right?". Trajectory eval asks "did it
get there by the right PATH?" — the step sequence, the branches taken, the tools
called, the cost. An agent that reaches a correct answer through a wasteful or
unsafe path has still failed, and only a trajectory eval catches it.

The `events` list each stage appends is a recorded trajectory. We assert on it:
  * stages ran in the fixed order ingest -> enrich -> score -> ... -> finalize
  * the conditional branches fired only when they should (deep_dive, approval)
  * cost is bounded: offline does exactly one scan event and zero LLM calls
"""

from __future__ import annotations

from ..cases import CASES
from ..harness import SuiteResult, check
from ..pipeline_runner import run_inline


def _stage_order(events: list[dict]) -> list[str]:
    return [e["stage"] for e in events if "stage" in e]


def run() -> SuiteResult:
    checks = []
    max_llm_calls = 0

    for case in CASES:
        state = run_inline(case.suppliers, case.signals, case.approvals)
        order = _stage_order(state["events"])

        # 1. The spine always runs in this order. NOTE the vocabulary gap worth
        #    knowing: the `enrich` NODE emits its event labeled "scan" (it
        #    delegates to scan_suppliers). Trajectory evals assert on the emitted
        #    labels, not the node names — so the real spine is ingest -> scan ->
        #    score -> plan -> finalize. Mismatches like this are exactly why you
        #    eval the trajectory instead of trusting the wiring diagram.
        spine = [s for s in order if s in
                 {"ingest", "scan", "score", "plan", "finalize"}]
        checks.append(check(
            f"[{case.id}] spine order ingest->scan->score->plan->finalize",
            spine == ["ingest", "scan", "score", "plan", "finalize"],
            f"got {spine}",
        ))

        # 2. deep_dive appears IFF some supplier is high-band (conditional edge).
        has_high = any(r["band"] == "high" for r in state["scored"])
        did_deep = "deep_dive" in order
        checks.append(check(
            f"[{case.id}] deep_dive runs iff a high-band supplier exists",
            did_deep == has_high,
            f"high={has_high} but deep_dive_ran={did_deep}",
        ))
        # ...and when it runs it sits between score and plan.
        if did_deep:
            checks.append(check(
                f"[{case.id}] deep_dive is ordered after score, before plan",
                order.index("score") < order.index("deep_dive") < order.index("plan"),
                f"order={order}",
            ))

        # 3. approval_gate appears IFF some plan needs approval.
        needs = any(p["tier"] == "needs_approval" for p in state["action_plans"])
        gated = "approval_gate" in order
        checks.append(check(
            f"[{case.id}] approval_gate runs iff a plan needs approval",
            gated == needs, f"needs={needs} gated={gated}",
        ))

        # 4. COST bound: offline must make zero LLM calls and exactly one scan.
        scan_events = [e for e in state["events"]
                       if e.get("stage") == "scan" and "mode" in e]
        llm_calls = sum(e.get("llm_calls", 0) for e in state["events"])
        max_llm_calls = max(max_llm_calls, llm_calls)
        checks.append(check(
            f"[{case.id}] exactly one offline scan, zero LLM calls",
            len(scan_events) == 1 and scan_events[0]["mode"] == "offline" and llm_calls == 0,
            f"scans={scan_events} llm_calls={llm_calls}",
        ))

    return SuiteResult(
        name="L4 trajectory",
        technique="right PATH, not just right answer — step order, branches, cost",
        checks=checks,
        metrics={"cases": len(CASES), "max_llm_calls_offline": max_llm_calls},
    )
