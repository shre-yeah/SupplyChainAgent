"""Agent-evaluation harness for the supply-chain risk orchestrator.

This package is a *teaching* harness as much as a CI gate. Each suite in
`evals/suites/` demonstrates one standard technique for evaluating an agent:

    L1 invariants  - properties that must hold for ANY input (reference-free)
    L2 golden      - snapshot regression on the real dataset (reference-based)
    L3 decisions   - crafted cases hit every guardrail tier + the override
    L4 trajectory  - assert the STEP SEQUENCE, not just the final answer
    L5 llm_quality - graded scoring of the one stochastic call (needs keys)

Run it with:  python -m evals            (offline: L1-L4)
              python -m evals --online   (adds L5, needs an LLM key)
              python -m evals --update-golden
"""
