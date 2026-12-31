"""Run the agent's pipeline offline, end to end, WITHOUT the framework.

Why reimplement the topology here instead of calling the compiled LangGraph?
Two reasons, both pedagogical:

  1. It proves the repo's central claim — the business logic is framework-free.
     We thread the same six stage functions in the same order graph.py wires,
     including the two conditional branches, and get the same result. The graph
     is just glue.
  2. It gives the eval a clean seam. We hand each case its own suppliers file
     and scan cache (written to a temp dir) so a scenario is fully isolated and
     reproducible — no network, no keys, no shared state.

The `events` list the stages append IS the agent's trajectory; L4 asserts on it.

NOTE: this evaluates the *logic path*. A separate end-to-end suite could drive
the real compiled graph (checkpointer, interrupt/resume) to also cover the glue;
that's a deliberate next layer, not an oversight.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

# Make `risk_orchestrator` importable whether or not the package is pip-installed.
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from risk_orchestrator import stages  # noqa: E402

# These three state keys are append-logs (Annotated[..., operator.add] in the
# real RiskState). We replicate the reducer so merging deltas matches the graph.
_APPEND_KEYS = {"events", "excluded_suppliers", "unresolved_supplier_refs"}


def _merge(state: dict, delta: dict) -> dict:
    for k, v in delta.items():
        if k in _APPEND_KEYS:
            state[k] = state.get(k, []) + list(v)
        else:
            state[k] = v
    return state


async def _pipeline(state: dict) -> dict:
    """The topology from graph.py, by hand. Compare to build_graph()."""
    _merge(state, await stages.ingest(state))
    _merge(state, await stages.enrich(state))
    _merge(state, await stages.score(state))

    # conditional edge: deep_dive only if some supplier landed in the high band
    if any(r["band"] == "high" for r in state["scored"]):
        _merge(state, await stages.deep_dive(state))

    _merge(state, await stages.plan(state))

    # conditional edge: the human-in-the-loop gate only runs if something needs it.
    # The real graph interrupt()s here; offline we record the gate as a trajectory
    # event and apply whatever approvals the case supplied, then finalize reads them.
    pending = [p for p in state["action_plans"] if p["tier"] == "needs_approval"]
    if pending:
        approved = sum(1 for p in pending if (state.get("approvals") or {}).get(p["plan_id"]))
        state["events"] = state["events"] + [
            {"stage": "approval_gate", "pending": len(pending), "approved": approved}
        ]

    _merge(state, await stages.finalize(state))
    return state


def _blank_state(**extra) -> dict:
    return {
        "run_id": "eval", "offline": True,
        "suppliers": {}, "external": {}, "scored": [], "deep_dive": {},
        "action_plans": [], "approvals": extra.pop("approvals", None) or {},
        "unresolved_supplier_refs": [], "excluded_suppliers": [], "events": [],
        "suppliers_path": None, "cache_path": None, "output_dir": None,
        **extra,
    }


def run(*, suppliers_path, cache_path, approvals=None, output_dir=None) -> dict:
    """Run the pipeline over existing files (used by the golden suite on real data)."""
    state = _blank_state(
        approvals=approvals,
        suppliers_path=str(suppliers_path),
        cache_path=str(cache_path),
        output_dir=str(output_dir) if output_dir else None,
    )
    return asyncio.run(_pipeline(state))


def run_inline(suppliers: dict, signals: dict, approvals: dict | None = None) -> dict:
    """Run the pipeline over an in-memory scenario. Writes the case to a throwaway
    temp dir so ingest/enrich/finalize exercise their real file I/O in isolation."""
    d = Path(tempfile.mkdtemp(prefix="eval_case_"))
    (d / "suppliers.json").write_text(json.dumps({"suppliers": suppliers}))
    (d / "cache.json").write_text(json.dumps(signals))
    return run(
        suppliers_path=d / "suppliers.json",
        cache_path=d / "cache.json",
        approvals=approvals,
        output_dir=d / "output",
    )
