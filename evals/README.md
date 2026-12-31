# Eval harness — and a crash course in evaluating agents

Run it:

```bash
python -m evals                 # offline suites L1–L4 (no keys, deterministic)
python -m evals --update-golden # regenerate the golden snapshot, then run
python -m evals --online        # also run L5 LLM-quality (needs an LLM key) — TODO
```

Exit code is nonzero on any failure, so this is a CI gate as-is.

---

## The one idea

**Evaluate deterministic parts with exact checks; evaluate stochastic parts with
graded/statistical checks.** This system quarantines *all* randomness into a
single LLM call in the scan stage and makes everything else pure arithmetic.
That boundary is why almost the entire agent can be evaluated exactly, offline,
with no keys — and it's the first thing to point at in an interview.

## The layers (each file teaches one technique)

| Layer | File | Technique | Reference? | What breaks it |
|---|---|---|---|---|
| **L1** | `suites/invariants.py` | **Property / invariant** — must hold for *any* input | reference-free | an *invalid* config (weights don't sum to 1), a reordered threshold, an unsafe autonomy rule |
| **L2** | `suites/golden.py` | **Golden / regression snapshot** on real data | reference-based | a *valid-but-wrong* change that silently reshuffles the ranking or flips a tier |
| **L3** | `suites/decisions.py` | **Decision / guardrail** eval over crafted cases | reference-based | wrong band, wrong tier, a broken override, broken human-in-the-loop |
| **L4** | `suites/trajectory.py` | **Trajectory / process** — the *path*, not just the answer | reference-free-ish | wrong step order, a branch firing when it shouldn't, cost blowing up |
| **L5** | `suites/llm_quality.py` *(TODO)* | **LLM-as-judge / graded** on the one stochastic call | tolerance bands + rubric | the model scoring evidence badly |

### Why both L1 and L2/L3 exist (the key insight)

The mutation test in this repo's history makes it concrete: reweighting the
composite to `0.50 / 0.50` **passes L1** (it still sums to 1 — a *valid* config)
but **fails L2 and L3** (it's the *wrong* config — the ranking moves and tiers
flip). Invariants catch *invalid* states; golden and decision cases catch
*valid-but-wrong* states. You need both.

## Vocabulary for the interview

- **Outcome vs trajectory eval.** Did it reach the right answer vs did it get
  there by the right path? A correct answer via a wasteful/unsafe path still
  fails. L1–L3 are outcome; L4 is trajectory (asserted on the `events` log,
  which is a recorded trajectory).
- **Reference-based vs reference-free.** With a gold label you do exact match /
  tolerance (L2, L3). Without one you assert properties or constraints (L1, L4) —
  the fallback when ground truth is expensive.
- **Decision-point / routing eval.** Agents branch; you evaluate each branch
  decision (here: deep-dive routing, tier assignment, the approval gate).
- **Guardrail / safety eval.** Does it refuse / escalate when it must? The
  "cost over the escalate limit is NEVER autonomous" invariant is proven by
  exhausting the decision inputs, not by eyeballing the rule.
- **Cost & efficiency as first-class metrics.** L4 asserts offline makes exactly
  one scan and zero LLM calls — token/$/call budgets are eval targets too.
- **Offline vs online.** Offline = fixed dataset in CI (the `--offline` scan
  cache makes this reproducible). Online = monitoring live traffic.
- **The eval dataset is the product.** `cases.py` is hand-built so each case
  targets exactly one decision; a failure names the broken rule. A harness is
  only as good as its cases.

## The hard problem: non-determinism

Four standard mitigations, and where each shows up:

1. **`temperature=0`** — the LLM call already uses it (`llm.complete`).
2. **Replay a frozen cache** — `--offline` replays `scan_cache.json`, so L1–L4
   are bit-for-bit reproducible.
3. **Run N times, threshold a pass rate** — the plan for L5 (pass@k).
4. **Tolerance bands instead of exact values** — `harness.approx`, and L5 will
   assert each signal lands *in a band*, not on a number.

## L5, still to build (the stochastic layer)

Feed fixed evidence fixtures (a bullish supplier, a distressed one, thin
evidence) to the real scan LLM and grade:
- each 0–100 signal lands in an expected **band** (tolerance, not exact);
- thin evidence scores **near 50** (the "unknown, not zero" rule);
- the rationale is **grounded** in the evidence — scored by an **LLM judge**,
  which must itself be validated against a few human labels before you trust it.

It's gated behind `--online` because it needs a key and is nondeterministic —
that separation (cheap deterministic gate in CI, expensive stochastic eval on
demand) is itself the lesson.
