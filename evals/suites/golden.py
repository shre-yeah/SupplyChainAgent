"""L2 - GOLDEN / REGRESSION snapshot (reference-based, on the REAL dataset).

The config file says: "changing a weight is a one-file diff the eval harness can
diff against a golden scorecard, so a tweak that silently reshuffles the ranking
shows up as a number that moved." This suite is that scorecard.

We run the pipeline over the committed real suppliers + scan cache, project the
result down to its stable, decision-bearing fields (ranking + tiers), and diff
against a golden file checked into the repo. Regenerate it deliberately with
`python -m evals --update-golden` — a golden you can't explain is worthless, so
review the diff before you accept a new one.

Why project instead of diffing whole output files? You want the eval to break on
MEANINGFUL change (a supplier moved in the ranking, a tier flipped), not on noise
(a timestamp, a rationale reworded). Choosing what to snapshot is the skill.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from ..harness import SuiteResult, check
from ..pipeline_runner import run

_REPO = Path(__file__).resolve().parents[2]
_DATA = _REPO / "src" / "risk_orchestrator" / "data"
GOLDEN_PATH = _REPO / "evals" / "golden" / "scorecard.json"


def _snapshot() -> dict:
    """Run real data through the pipeline and project to the stable fields."""
    out = Path(tempfile.mkdtemp(prefix="eval_golden_")) / "output"
    state = run(
        suppliers_path=_DATA / "suppliers.json",
        cache_path=_DATA / "scan_cache.json",
        approvals={},
        output_dir=out,
    )
    return {
        "ranking": [
            {"supplier_id": r["supplier_id"], "composite": r["composite"], "band": r["band"]}
            for r in state["scored"]
        ],
        "plans": [
            {"plan_id": p["plan_id"], "supplier_id": p["supplier_id"],
             "tier": p["tier"], "tier_reason": p["tier_reason"]}
            for p in state["action_plans"]
        ],
        "excluded": sorted(e["supplier_id"] for e in state["excluded_suppliers"]),
        "deep_dive": sorted(state["deep_dive"]),
    }


def update_golden() -> dict:
    snap = _snapshot()
    GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN_PATH.write_text(json.dumps(snap, indent=2))
    return snap


def run_suite() -> SuiteResult:
    checks = []
    snap = _snapshot()

    if not GOLDEN_PATH.exists():
        checks.append(check(
            "golden scorecard exists",
            False, "no golden on disk — run `python -m evals --update-golden`",
        ))
        return SuiteResult("L2 golden", "snapshot regression on real data", checks)

    golden = json.loads(GOLDEN_PATH.read_text())

    # Whole-ranking equality first (the headline), then granular diffs so a
    # failure tells you exactly which supplier or plan moved.
    checks.append(check(
        "ranking matches golden (order + composite + band)",
        snap["ranking"] == golden.get("ranking"),
        _first_diff("ranking", snap["ranking"], golden.get("ranking", [])),
    ))
    checks.append(check(
        "action-plan tiers match golden",
        snap["plans"] == golden.get("plans"),
        _first_diff("plans", snap["plans"], golden.get("plans", [])),
    ))
    checks.append(check(
        "excluded suppliers match golden",
        snap["excluded"] == golden.get("excluded"),
        f"got {snap['excluded']} vs {golden.get('excluded')}",
    ))
    checks.append(check(
        "deep-dive set matches golden",
        snap["deep_dive"] == golden.get("deep_dive"),
        f"got {snap['deep_dive']} vs {golden.get('deep_dive')}",
    ))

    return SuiteResult(
        name="L2 golden",
        technique="snapshot regression — catches silent ranking/tier drift from a config tweak",
        checks=checks,
        metrics={"suppliers_ranked": len(snap["ranking"]), "plans": len(snap["plans"])},
    )


def _first_diff(label: str, got: list, want: list) -> str:
    for i, (g, w) in enumerate(zip(got, want)):
        if g != w:
            return f"{label}[{i}] got {g} want {w}"
    if len(got) != len(want):
        return f"{label} length {len(got)} != golden {len(want)}"
    return ""
