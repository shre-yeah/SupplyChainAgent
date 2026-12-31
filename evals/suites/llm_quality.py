"""L5 - LLM QUALITY eval (graded, stochastic). The hard half of agent eval.

Everything in L1-L4 is deterministic and free. This layer evaluates the ONE
stochastic component — the scan stage's LLM call that turns evidence into 0-100
risk numbers — and so it needs a key, costs money, and can vary run to run.
That's exactly why it's gated behind `--online`: cheap deterministic gate in CI,
expensive stochastic eval on demand.

Three techniques, all standard:

  1. TOLERANCE BANDS, not exact match. You can't assert financial_risk == 82.
     You assert it lands in a defensible band given the evidence (distress ->
     high, strength -> low). Bands are wide enough not to be flaky, tight enough
     to catch a model that ignores the evidence.

  2. A CALIBRATION case. Thin/neutral evidence must score NEAR 50, not 0 — the
     "unknown, not safe" rule from the scan system prompt. A model that reads
     "no news" as "no risk" is dangerous; this catches it.

  3. LLM-AS-JUDGE for the free-text rationale, which has no numeric gold. A
     second model grades whether the rationale is GROUNDED in the evidence
     (0..1). CAVEAT you must say out loud in an interview: a judge is itself a
     model and must be validated against human labels before you trust it, and
     it has known biases (verbosity, self-preference). We use it only where a
     cheap deterministic check can't reach, and we keep its threshold lenient.

pass@k: set EVAL_LLM_RUNS>1 to run the scorer K times and require each assertion
to hold in a MAJORITY of runs — the statistical answer to non-determinism.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from risk_orchestrator import cli, llm, scan  # noqa: E402

from ..harness import SuiteResult, check  # noqa: E402


# --- the evidence fixtures ---------------------------------------------------
# Each is a supplier + hand-written "news" evidence with a KNOWN risk direction.
# Expectations are bands on the signals the evidence should move.

_FIXTURES = {
    "DISTRESS": {
        "supplier": {"supplier_name": "Northwind Components", "country": "US"},
        "evidence": [
            "Northwind Components filed for Chapter 11 bankruptcy protection after defaulting on $400M of debt.",
            "The firm missed payments to suppliers and announced it will lay off 30% of staff amid a liquidity crisis.",
        ],
        # distress -> financial & news risk should be HIGH
        "bands": {"financial_risk": (70, 100), "news_risk": (60, 100)},
    },
    "HEALTHY": {
        "supplier": {"supplier_name": "Meridian Precision", "country": "Germany"},
        "evidence": [
            "Meridian Precision reported record annual profit and raised its dividend for the eighth straight year.",
            "Analysts upgraded the debt-free manufacturer, citing a strong balance sheet and expanding order book.",
        ],
        # strength -> financial risk should be LOW
        "bands": {"financial_risk": (0, 35)},
    },
    "THIN": {
        "supplier": {"supplier_name": "Quietco Ltd", "country": "Canada"},
        "evidence": [],   # no coverage at all
        # calibration: thin evidence -> every signal NEAR 50 (unknown, not zero)
        "bands": {k: (35, 65) for k in scan.SIGNAL_KEYS},
    },
}


def _judge_grounded(evidence: list[str], rationale: str, complete_json) -> tuple[float, str]:
    """LLM-as-judge: is the rationale supported ONLY by the evidence? -> 0..1."""
    system = (
        "You grade a supply-chain risk rationale for GROUNDING. Score 0.0 to 1.0: "
        "1.0 = every claim is directly supported by the evidence; 0.0 = it invents "
        "facts not in the evidence. Thin evidence with a hedged rationale ('limited "
        "coverage') is well-grounded. Return ONLY JSON: {\"grounded\": float, \"reason\": str}."
    )
    user = f"EVIDENCE:\n{evidence or '(none provided)'}\n\nRATIONALE:\n{rationale}"
    try:
        out = complete_json(system, user)
        return float(out.get("grounded", 0.0)), str(out.get("reason", ""))[:120]
    except Exception as e:  # judge failures shouldn't crash the suite
        return -1.0, f"judge error: {e}"


def _mock_completer():
    """A stub LLM used to validate L5's OWN grading logic without a key or spend.
    It returns ideal output (signals at each band's midpoint, a grounded judge
    score), so a green mock run proves the plumbing — never model quality. Gate:
    EVAL_LLM_MOCK=1. Metrics flag mock=True so it can't be mistaken for a real run."""
    def complete_json(system: str, user: str, **kw):
        if "GROUNDING" in system:                 # the judge prompt
            return {"grounded": 0.9, "reason": "mock: grounded"}
        out = {}                                   # the scorer prompt
        for fid, f in _FIXTURES.items():
            rec = {k: 50 for k in scan.SIGNAL_KEYS}
            for sigkey, (lo, hi) in f["bands"].items():
                rec[sigkey] = (lo + hi) // 2
            rec["rationale"] = f"mock rationale for {fid}"
            out[fid] = rec
        return out
    return complete_json


def run() -> SuiteResult:
    cli.load_env()  # same .env parsing the app uses (strips inline comments)
    checks = []
    provider = os.getenv("LLM_PROVIDER", "anthropic").strip().lower() or "anthropic"
    mock = os.getenv("EVAL_LLM_MOCK") == "1"
    completer = _mock_completer() if mock else llm.complete_json

    key_env = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
               "groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY"}.get(provider)
    if not mock and key_env and not os.getenv(key_env):
        return SuiteResult(
            name="L5 llm_quality",
            technique="graded eval of the stochastic scan call (tolerance bands + judge)",
            checks=[check(f"{key_env} is set for provider '{provider}'", False,
                          f"no key — set {key_env} in .env, or run with EVAL_LLM_MOCK=1")],
        )

    suppliers = {fid: f["supplier"] for fid, f in _FIXTURES.items()}
    evidence = {fid: f["evidence"] for fid, f in _FIXTURES.items()}

    runs = max(1, int(os.getenv("EVAL_LLM_RUNS", "1")))
    # pass@k: collect each assertion's pass/fail across K scorer runs. A real LLM
    # error (bad key, HTTP 5xx) is reported as a clean suite failure, never a crash.
    band_hits: dict[str, list[bool]] = {}
    last_signals: dict = {}
    try:
        for _ in range(runs):
            signals = scan.structure_signals(suppliers, evidence, completer)  # ONE batched call
            last_signals = signals
            for fid, f in _FIXTURES.items():
                got = signals[fid]
                for sigkey, (lo, hi) in f["bands"].items():
                    band_hits.setdefault(f"{fid}.{sigkey}", []).append(lo <= got[sigkey] <= hi)
    except llm.LLMError as e:
        return SuiteResult(
            name="L5 llm_quality",
            technique="graded eval of the stochastic scan call (tolerance bands + judge)",
            checks=[check("scan LLM call succeeded", False, str(e)[:200])],
            metrics={"provider": provider, "mock": mock},
        )

    # Grade: an assertion passes if it held in a MAJORITY of runs.
    threshold = (runs // 2) + 1
    for fid, f in _FIXTURES.items():
        for sigkey, (lo, hi) in f["bands"].items():
            hits = band_hits[f"{fid}.{sigkey}"]
            n_pass = sum(hits)
            got = last_signals[fid][sigkey]
            checks.append(check(
                f"[{fid}] {sigkey} in [{lo},{hi}]" + (f"  pass@{runs}" if runs > 1 else ""),
                n_pass >= threshold,
                f"last={got}, passed {n_pass}/{runs} runs (need {threshold})",
            ))

    # LLM-as-judge on the rationales that have real evidence.
    judge_scores = []
    for fid in ("DISTRESS", "HEALTHY"):
        score, why = _judge_grounded(
            _FIXTURES[fid]["evidence"], last_signals[fid]["rationale"], completer)
        if score >= 0:
            judge_scores.append(score)
        checks.append(check(
            f"[{fid}] rationale grounded in evidence (judge >= 0.6)",
            score >= 0.6,
            f"judge={score:.2f} ({why})",
        ))

    metrics = {
        "provider": provider, "model": llm._model(provider), "mock": mock,
        "scorer_runs": runs, "llm_calls": runs + 2,  # K scorer + 2 judge
    }
    if judge_scores:
        metrics["avg_judge_grounding"] = round(sum(judge_scores) / len(judge_scores), 2)

    return SuiteResult(
        name="L5 llm_quality",
        technique="graded eval of the stochastic scan call — tolerance bands, calibration, LLM judge",
        checks=checks,
        metrics=metrics,
    )
