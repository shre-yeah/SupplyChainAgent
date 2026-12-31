"""The harness entrypoint — run the suites, print a scorecard, set the exit code.

    python -m evals                 # offline suites L1-L4
    python -m evals --update-golden # regenerate the golden snapshot, then run
    python -m evals --online        # also run L5 (needs an LLM key); not yet built

Exit code is nonzero if any check failed, so this drops straight into CI.
"""

from __future__ import annotations

import argparse
import sys

from .harness import SuiteResult, render
from .suites import decisions, golden, invariants, trajectory


def main() -> int:
    ap = argparse.ArgumentParser(prog="evals", description="agent eval harness")
    ap.add_argument("--update-golden", action="store_true",
                    help="regenerate evals/golden/scorecard.json from current output")
    ap.add_argument("--online", action="store_true",
                    help="also run the LLM-quality suite (L5, needs an LLM key)")
    args = ap.parse_args()

    if args.update_golden:
        snap = golden.update_golden()
        print(f"golden updated: {len(snap['ranking'])} suppliers, {len(snap['plans'])} plans "
              f"-> {golden.GOLDEN_PATH}")

    results: list[SuiteResult] = [
        invariants.run(),
        golden.run_suite(),
        decisions.run(),
        trajectory.run(),
    ]

    if args.online:
        try:
            from .suites import llm_quality
            results.append(llm_quality.run())
        except ImportError:
            print("(L5 llm_quality not available yet — skipping)")

    print(render(results))
    return 0 if all(s.ok for s in results) else 1


if __name__ == "__main__":
    sys.exit(main())
