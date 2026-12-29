"""supply-chain-risk-orchestrator: a deterministic, auditable supplier-risk agent.

Architectural rule for the whole package: business logic never imports a
framework. config, models, scoring, guardrails, stages and report are plain
Python. Only graph.py and cli.py know that LangGraph exists.
"""

__version__ = "0.1.0"
