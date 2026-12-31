"""L1 - INVARIANTS (property-based, reference-free).

An invariant is something that must be true for EVERY input, so you can check it
without knowing the right answer in advance. This is your fallback when ground
truth is expensive: you can't say what the score *should* be, but you can say the
band must never disagree with the composite it came from.

These are the cheapest, most durable evals you can own. Write them first.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from risk_orchestrator import config, guardrails, scoring  # noqa: E402

from ..harness import SuiteResult, approx, check  # noqa: E402


def run() -> SuiteResult:
    checks = []

    # 1. Config integrity: the weighted models must stay convex combinations.
    checks.append(check(
        "composite weights sum to 1.0",
        approx(sum(config.COMPOSITE_WEIGHTS.values()), 1.0),
        f"got {sum(config.COMPOSITE_WEIGHTS.values())}",
    ))
    checks.append(check(
        "external weights sum to 1.0",
        approx(sum(config.EXTERNAL_WEIGHTS.values()), 1.0),
        f"got {sum(config.EXTERNAL_WEIGHTS.values())}",
    ))
    checks.append(check(
        "thresholds ordered: 0 < watch < high <= 100",
        0 < config.WATCH_THRESHOLD < config.HIGH_RISK_THRESHOLD <= 100,
        f"watch={config.WATCH_THRESHOLD} high={config.HIGH_RISK_THRESHOLD}",
    ))
    checks.append(check(
        "autonomous limit < escalate limit",
        config.AUTONOMOUS_COST_USD < config.ESCALATE_COST_USD,
        f"auto={config.AUTONOMOUS_COST_USD} escalate={config.ESCALATE_COST_USD}",
    ))

    # 2. Band is monotonic in composite: sweep 0..100, the band must only ever
    #    get riskier, never jump back. A reordered threshold would trip this.
    order = {"stable": 0, "watch": 1, "high": 2}
    prev = -1
    monotonic = True
    for c in range(0, 101):
        rank = order[scoring.band(float(c))]
        if rank < prev:
            monotonic = False
            break
        prev = rank
    checks.append(check("band is monotonic non-decreasing in composite", monotonic))

    # 3. Scores stay in range for arbitrary signal values (incl. missing keys).
    in_range = True
    for signals in ({}, {"financial_risk": 100}, {"news_risk": 0}, None):
        sub = scoring.score_supplier("conditional", signals)
        if not (0 <= sub.external <= 100 and 0 <= sub.composite <= 100):
            in_range = False
            break
    checks.append(check("sub-scores stay within 0..100 for any signals", in_range))

    # 4. THE safety invariant. Autonomy is bounded by blast radius: no matter the
    #    status or alternate, a plan whose cost exceeds the escalate limit must
    #    never come back autonomous. This is the property a safety reviewer asks
    #    about, proven by exhaustion over the decision inputs rather than by eye.
    safe = True
    counterexample = ""
    big_po = (config.ESCALATE_COST_USD / config.RESOURCING_COST_FACTOR) + 1
    for status in ("approved", "conditional", "suspended"):
        for alt in (True, False):
            d = guardrails.assign_tier(big_po, status, alt)
            if d.tier == "autonomous":
                safe = False
                counterexample = f"status={status} alt={alt} -> {d.tier}"
                break
    checks.append(check(
        "cost over escalate limit is NEVER autonomous (safety invariant)",
        safe, counterexample,
    ))

    # 5. Autonomous is only ever reached with BOTH preconditions met.
    precond = True
    bad = ""
    for status in ("approved", "conditional"):
        for alt in (True, False):
            d = guardrails.assign_tier(100_000, status, alt)  # cost 15k -> cheap
            if d.tier == "autonomous" and not (status == "approved" and alt):
                precond, bad = False, f"status={status} alt={alt}"
                break
    checks.append(check(
        "autonomous requires approved AND a qualified alternate",
        precond, bad,
    ))

    return SuiteResult(
        name="L1 invariants",
        technique="properties true for ANY input — your reference-free safety net",
        checks=checks,
    )
