"""Pure risk scoring. No I/O, no framework, no randomness, no LLM.

Same inputs -> same scores, every time. That determinism is the design: a
supplier ranking has to be auditable and defensible to procurement, so the
score is arithmetic you can trace by hand, not a model's opinion. The LLM lives
only upstream in the scan stage, turning unstructured news into the numbers this
module consumes. All sub-scores are 0-100 where higher = riskier.
"""

from __future__ import annotations

from . import config
from .models import Band, SubScores


def compliance_risk(compliance_status: str) -> float:
    """Trade-compliance exposure.

    Coarse by design: an approved supplier contributes no compliance risk,
    anything else (e.g. 'conditional') contributes a fixed penalty. The status
    itself is the auditable artifact; we don't invent a finer gradation we
    couldn't defend.
    """
    if compliance_status.strip().lower() == config.APPROVED_STATUS:
        return 0.0
    return float(config.CONDITIONAL_COMPLIANCE_RISK)


def external_risk(signals: dict) -> float:
    """Weighted blend of the external signals gathered at scan time. Any missing
    signal falls back to neutral (50), so a partial scan never silently reads as
    zero risk."""
    return sum(
        weight * signals.get(name, config.NEUTRAL_SIGNAL)
        for name, weight in config.EXTERNAL_WEIGHTS.items()
    )


def composite(compliance: float, external: float) -> float:
    w = config.COMPOSITE_WEIGHTS
    return w["compliance"] * compliance + w["external"] * external


def band(composite_score: float) -> Band:
    if composite_score >= config.HIGH_RISK_THRESHOLD:
        return "high"
    if composite_score >= config.WATCH_THRESHOLD:
        return "watch"
    return "stable"


def score_supplier(compliance_status: str, signals: dict | None) -> SubScores:
    """Compose the two sub-scores for one supplier.

    `signals` is None when the scan produced nothing for this supplier, which
    blends to neutral rather than guessing a penalty.
    """
    c = compliance_risk(compliance_status)
    e = external_risk(signals) if signals else float(config.NEUTRAL_SIGNAL)
    comp = composite(c, e)
    return SubScores(
        compliance=round(c, 2),
        external=round(e, 2),
        composite=round(comp, 2),
        band=band(comp),
    )
