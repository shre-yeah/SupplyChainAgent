"""The tiny grading framework every suite is written against.

Deliberately minimal — an eval harness is just: run something, make claims about
the result, aggregate pass/fail, and report. The interesting part is never the
framework; it's the *claims*. So this file is small on purpose.

Vocabulary (worth knowing for interviews):
  * check      - one assertion with a human-readable name -> a CheckResult
  * suite      - a named group of checks (one evaluation technique)
  * scorecard  - the aggregate: pass rate + surfaced metrics + exit code

A metric is a NUMBER we want to track over time even when it isn't pass/fail
(e.g. "llm_calls = 1", "plans = 7"). Tracking metrics, not just assertions, is
what separates an eval harness from a test suite.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""          # why it failed (or context when it passed)


@dataclass
class SuiteResult:
    name: str
    technique: str            # the one-line "what this teaches"
    checks: list[CheckResult] = field(default_factory=list)
    metrics: dict[str, float | int | str] = field(default_factory=dict)

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.passed)

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if not c.passed)

    @property
    def ok(self) -> bool:
        return self.failed == 0


def check(name: str, condition: bool, detail: str = "") -> CheckResult:
    """One assertion. `detail` should explain the failure (expected vs got)."""
    return CheckResult(name, bool(condition), detail)


def approx(a: float, b: float, tol: float = 1e-6) -> bool:
    """Numeric equality with tolerance — the right default for any float score,
    and the deterministic cousin of the tolerance BANDS we use on LLM output."""
    return abs(a - b) <= tol


# --- reporting ---------------------------------------------------------------

_GREEN, _RED, _DIM, _BOLD, _RESET = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"


def render(results: list[SuiteResult]) -> str:
    lines: list[str] = []
    total_pass = total_fail = 0
    for s in results:
        total_pass += s.passed
        total_fail += s.failed
        status = f"{_GREEN}PASS{_RESET}" if s.ok else f"{_RED}FAIL{_RESET}"
        lines.append(f"\n{_BOLD}{s.name}{_RESET}  [{status}]  {_DIM}{s.technique}{_RESET}")
        for c in s.checks:
            mark = f"{_GREEN}\u2713{_RESET}" if c.passed else f"{_RED}\u2717{_RESET}"
            line = f"  {mark} {c.name}"
            if c.detail and not c.passed:
                line += f"\n      {_RED}{c.detail}{_RESET}"
            elif c.detail:
                line += f"  {_DIM}({c.detail}){_RESET}"
            lines.append(line)
        if s.metrics:
            kv = "  ".join(f"{k}={v}" for k, v in s.metrics.items())
            lines.append(f"  {_DIM}metrics: {kv}{_RESET}")

    total = total_pass + total_fail
    verdict = f"{_GREEN}ALL PASS{_RESET}" if total_fail == 0 else f"{_RED}{total_fail} FAILED{_RESET}"
    lines.append(f"\n{_BOLD}scorecard:{_RESET} {total_pass}/{total} checks passed  \u2014  {verdict}\n")
    return "\n".join(lines)
