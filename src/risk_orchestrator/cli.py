"""Command-line entrypoint.

    python -m risk_orchestrator run                 # offline run; pauses at approval
    python -m risk_orchestrator run --auto-approve   # full non-interactive run + report
    python -m risk_orchestrator run --live           # real Tavily + LLM scan (needs keys)
    python -m risk_orchestrator resume --thread <id> --approve PLAN-001 --reject PLAN-002
    python -m risk_orchestrator show --thread <id>   # inspect a saved run

By default runs persist to a SQLite checkpointer, so a paused run survives
process exit and `resume` can pick it up later. --memory swaps in an in-memory
checkpointer for a single-process run (used by the tests).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import uuid
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from .graph import build_graph, initial_state

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = PROJECT_ROOT / "output" / "runs.sqlite"


# --- env + checkpointer ------------------------------------------------------

def load_env(path: Path = PROJECT_ROOT / ".env") -> None:
    """Minimal .env loader (no dependency). Existing env vars win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if " #" in val:                      # strip an inline " # comment"
            val = val.split(" #", 1)[0].strip()
        os.environ.setdefault(key.strip(), val.strip('"').strip("'"))


class _MemCtx:
    """Make InMemorySaver usable with `async with`, like the SQLite saver."""
    async def __aenter__(self):
        self._cp = InMemorySaver()
        return self._cp

    async def __aexit__(self, *exc):
        return False


def _saver(args):
    if getattr(args, "memory", False):
        return _MemCtx()
    db = Path(getattr(args, "db", None) or DEFAULT_DB)
    db.parent.mkdir(parents=True, exist_ok=True)
    return AsyncSqliteSaver.from_conn_string(str(db))


# --- printing ----------------------------------------------------------------

def _print_pending(pending: list[dict], thread: str) -> None:
    print(f"\n⏸  PAUSED — {len(pending)} plan(s) need approval  (thread: {thread})\n")
    for p in pending:
        print(f"  {p['plan_id']}  {p['supplier_name']:<22} "
              f"composite {p['composite']:<6} est ${p['estimated_cost_usd']:,.0f}")
        print(f"      why: {p['tier_reason']}")
    first = pending[0]["plan_id"]
    rest = " ".join(p["plan_id"] for p in pending[1:])
    hint = f"--approve {first}" + (f" --reject {rest}" if rest else "")
    print(f"\n  Resume, e.g.:\n    python -m risk_orchestrator resume --thread {thread} {hint}")


def _print_summary(out: dict, thread: str) -> None:
    scored = out.get("scored", [])
    bands = {b: sum(1 for r in scored if r["band"] == b) for b in ("high", "watch", "stable")}
    plans = out.get("action_plans", [])
    executed = [p for p in plans if p.get("executed")]
    print(f"\n✅ DONE  (thread: {thread})")
    print(f"   suppliers: {len(scored)}  |  high {bands['high']} · watch {bands['watch']} · stable {bands['stable']}")
    print(f"   excluded:  {len(out.get('excluded_suppliers', []))}")
    print(f"   plans:     {len(plans)}  |  executed {len(executed)} · held {len(plans) - len(executed)}")
    for p in plans:
        mark = "✅" if p.get("executed") else "⏸"
        print(f"     {mark} {p['plan_id']} {p['supplier_name']:<22} {p['tier']}")
    fin = next((e for e in out.get("events", []) if e.get("stage") == "finalize"), None)
    if fin:
        print(f"   report:    {fin['report']}")


def _print_state(state: dict, thread: str, nxt) -> None:
    if not state:
        print(f"no saved run for thread {thread}")
        return
    status = f"paused before {nxt}" if nxt else "completed"
    print(f"thread {thread} — {status}")
    for r in state.get("scored", [])[:5]:
        print(f"  {r['composite']:>6}  {r['band']:<7} {r['supplier_name']}")
    for p in state.get("action_plans", []):
        mark = "✅" if p.get("executed") else "·"
        print(f"  {mark} {p['plan_id']} {p['supplier_name']} [{p['tier']}]")


# --- commands ----------------------------------------------------------------

async def cmd_run(args) -> None:
    thread = args.thread or f"run-{uuid.uuid4().hex[:8]}"
    cfg = {"configurable": {"thread_id": thread}}
    # Live scans write to a throwaway path so they never clobber the committed
    # golden cache that --offline (demo + eval) depends on. Offline uses --cache
    # if given, else the committed default.
    cache_path = (str(PROJECT_ROOT / "output" / "scan_live.json")
                  if args.live else args.cache)
    state = initial_state(thread, offline=not args.live, cache_path=cache_path)
    async with _saver(args) as cp:
        graph = build_graph().compile(checkpointer=cp)
        out = await graph.ainvoke(state, cfg)
        interrupt = out.get("__interrupt__")
        if interrupt:
            pending = interrupt[0].value["pending"]
            if args.auto_approve:
                decisions = {p["plan_id"]: True for p in pending}
                out = await graph.ainvoke(Command(resume=decisions), cfg)
                _print_summary(out, thread)
            else:
                _print_pending(pending, thread)
        else:
            _print_summary(out, thread)


async def cmd_resume(args) -> None:
    cfg = {"configurable": {"thread_id": args.thread}}
    decisions = {pid: True for pid in (args.approve or [])}
    decisions.update({pid: False for pid in (args.reject or [])})
    async with _saver(args) as cp:
        graph = build_graph().compile(checkpointer=cp)
        out = await graph.ainvoke(Command(resume=decisions), cfg)
        _print_summary(out, args.thread)


async def cmd_show(args) -> None:
    cfg = {"configurable": {"thread_id": args.thread}}
    async with _saver(args) as cp:
        graph = build_graph().compile(checkpointer=cp)
        snap = await graph.aget_state(cfg)
        _print_state(snap.values, args.thread, snap.next)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="risk_orchestrator",
                                description="Deterministic supplier-risk orchestrator (LangGraph).")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--memory", action="store_true", help="in-memory checkpointer (no persistence)")
        sp.add_argument("--db", help=f"SQLite checkpointer path (default {DEFAULT_DB})")

    r = sub.add_parser("run", help="run the pipeline")
    r.add_argument("--thread", help="thread id (default: generated)")
    r.add_argument("--live", action="store_true", help="real Tavily + LLM scan (needs keys)")
    r.add_argument("--auto-approve", action="store_true", help="approve all pending plans; full run")
    r.add_argument("--cache", help="offline: replay this scan cache instead of the committed one")
    common(r)

    rs = sub.add_parser("resume", help="resume a paused run with decisions")
    rs.add_argument("--thread", required=True)
    rs.add_argument("--approve", nargs="*", default=[], metavar="PLAN", help="plan ids to approve")
    rs.add_argument("--reject", nargs="*", default=[], metavar="PLAN", help="plan ids to reject")
    common(rs)

    sh = sub.add_parser("show", help="inspect a saved run")
    sh.add_argument("--thread", required=True)
    common(sh)
    return p


def main(argv=None) -> None:
    load_env()
    args = build_parser().parse_args(argv)
    handler = {"run": cmd_run, "resume": cmd_resume, "show": cmd_show}[args.command]
    asyncio.run(handler(args))


if __name__ == "__main__":
    main()
