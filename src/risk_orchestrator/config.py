"""Every tunable number in the system, in one file.

Nothing here does I/O. Centralising the knobs means changing a weight is a
one-file diff the eval harness can diff against a golden scorecard, so a tweak
that silently reshuffles the ranking shows up as a number that moved.

Risk model is two pillars:
  * compliance  -- from the supplier's trade-compliance status (deterministic)
  * external    -- a blend of risk signals gathered from the internet at scan time
Both are 0-100, higher = riskier.
"""

# --- Composite risk weights (must sum to 1.0) --------------------------------
# External dominates: compliance status is a coarse binary flag, whereas the
# external blend is the graded signal that actually separates suppliers. The
# 0.20 weight is deliberate — it keeps external able to drive a supplier into
# the high band on its own, so "high risk" isn't reachable only via a compliance
# flag (an approved supplier with severe signals must still be able to top out).
COMPOSITE_WEIGHTS = {
    "compliance": 0.20,
    "external": 0.80,
}

# --- External-signal blend (must sum to 1.0) ---------------------------------
# Each signal is already 0-100, higher = worse, as produced by the scan.
# Financial distress leads because it tends to drag every other signal with it.
EXTERNAL_WEIGHTS = {
    "financial_risk": 0.35,
    "geopolitical_risk": 0.25,
    "logistics_risk": 0.20,
    "news_risk": 0.20,
}

# --- Risk bands (composite thresholds) ---------------------------------------
HIGH_RISK_THRESHOLD = 75   # >= this -> "high", and triggers the deep-dive branch
WATCH_THRESHOLD = 40       # >= this -> "watch"; also the action-plan trigger
# below WATCH_THRESHOLD -> "stable"

# --- Compliance pillar -------------------------------------------------------
APPROVED_STATUS = "approved"
CONDITIONAL_COMPLIANCE_RISK = 50   # risk contributed by any non-approved status

# --- Enrichment --------------------------------------------------------------
NEUTRAL_SIGNAL = 50   # a missing external signal defaults to neutral, not 0 or 100

# --- Guardrail tiers ---------------------------------------------------------
RESOURCING_COST_FACTOR = 0.15   # estimated switching cost = open_po_value * this
ESCALATE_COST_USD = 500_000     # above this, a human never acts alone
AUTONOMOUS_COST_USD = 50_000    # below this (and preconditions met), agent acts alone

# --- Ingest ------------------------------------------------------------------
# A supplier record missing any of these is excluded with a reason, never
# scored on partial data.
REQUIRED_SUPPLIER_FIELDS = (
    "supplier_name",
    "country",
    "compliance_status",
    "has_qualified_alternate",
    "open_po_value_usd",
)


def validate() -> None:
    """Fail loudly if the weights were edited into an invalid state."""
    for name, weights in (("COMPOSITE_WEIGHTS", COMPOSITE_WEIGHTS),
                          ("EXTERNAL_WEIGHTS", EXTERNAL_WEIGHTS)):
        total = sum(weights.values())
        if abs(total - 1.0) > 1e-9:
            raise ValueError(f"{name} must sum to 1.0, got {total}")


validate()
