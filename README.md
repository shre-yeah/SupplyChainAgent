# Supply-Chain Risk Orchestrator

A supplier-risk agent built on [LangGraph](https://github.com/langchain-ai/langgraph).
Procurement teams need to rank suppliers by risk, decide what to do about the
risky ones, and act — but some actions (re-sourcing a $3M supplier) are too
consequential to take without a human. This agent scores every supplier
**deterministically**, drafts an action plan for the risky ones, assigns each a
**dollar-tiered guardrail**, and **pauses for human approval** before anything
consequential executes. The only non-deterministic step is gathering external
signals from the internet — and that is the one place an LLM is used.

> **The one design stance:** the *decision path is deterministic and auditable*.
> Scoring, tiering, and the execute/hold decision are plain arithmetic you can
> trace by hand. The LLM is used **only at the edge**, to turn unstructured news
> into structured numbers — never to make the risk or the action decision.

---

## Architecture

Business logic lives in plain `async` functions that **import no framework**.
LangGraph only *wraps* them as nodes. Swapping LangGraph for Temporal would
touch two files (`graph.py`, `cli.py`); `scoring.py`, `guardrails.py`,
`stages.py`, `scan.py`, `report.py` would not change.

```mermaid
flowchart LR
  START --> ingest --> enrich --> score
  score -->|any high?| deep_dive --> plan
  score --> plan
  plan -->|needs approval?| approval_gate --> finalize
  plan --> finalize
  finalize --> END
  approval_gate -.->|interrupt: pause<br/>resume with decisions| approval_gate
```

| Stage | Does | LLM? |
|---|---|---|
| `ingest` | Load suppliers; exclude incomplete records **with a reason** (never silently drop) | no |
| `enrich` | Scan the web per supplier → four external risk signals | **yes, 1 call** |
| `score` | Compliance + external → composite + risk band | no |
| `deep_dive` | High-risk only: rank drivers, flag single-source exposure | no |
| `plan` | Draft a plan per at-risk supplier, assign a guardrail tier | no |
| `approval_gate` | `interrupt()` — pause for human decisions on non-autonomous plans | no |
| `finalize` | Apply decisions, mark executed/held, write JSON + HTML report | no |

---

## Quickstart (offline, ~30s, no keys)

```bash
uv sync
uv run python -m risk_orchestrator run --auto-approve   # full run + report
open output/report.html
```

This replays a committed scan cache, so it runs free, offline, and identically
every time. For the visual version:

```bash
uv run python -m risk_orchestrator.ui                    # http://localhost:8765
```

Watch the graph light up node by node, then approve/reject each plan by hand
with its analysis in front of you.

### The human-in-the-loop flow (CLI)

```bash
uv run python -m risk_orchestrator run --thread today            # pauses, prints pending plans
uv run python -m risk_orchestrator resume --thread today \
    --approve PLAN-001 --reject PLAN-002 PLAN-003 PLAN-005 PLAN-006
uv run python -m risk_orchestrator show --thread today           # inspect a saved run
```

The pause is durable (SQLite checkpointer in `output/runs.sqlite`) — resume in
another terminal or tomorrow.

### Live scan (real internet)

```bash
cp .env.example .env            # set TAVILY_API_KEY + one LLM key
uv run python -m risk_orchestrator run --live --auto-approve
```

Live mode does one Tavily search per supplier + **one batched LLM call**, writes
`output/scan_live.json`, then scores deterministically. Provider is swappable by
env (`LLM_PROVIDER=anthropic|openai|groq|gemini|ollama`); no vendor SDK is used.

---

## How risk is scored

All sub-scores are `0–100`, higher = riskier.

- **Compliance** (weight `0.20`): `approved → 0`, anything else → `50`.
- **External** (weight `0.80`): weighted blend of four signals gathered by the
  scan — `financial 0.35 · geopolitical 0.25 · logistics 0.20 · news 0.20`.
- **Composite** = `0.20·compliance + 0.80·external`.
  Bands: `≥75 high` · `≥40 watch` · else `stable`. An action plan is drafted at
  `≥40`.

## Guardrail tiers (the autonomy decision)

Estimated action cost = `open_po_value × 0.15` (re-sourcing switching cost).
Rules are checked **in order**, and the rule that fired is recorded as
`tier_reason`:

1. cost `> $500k` → **escalate**
2. not approved, **or** no qualified alternate → **needs_approval** *(regardless of cost)*
3. cost `< $50k` → **autonomous**
4. otherwise → **needs_approval**

Rule 2 is the point: autonomy is tied to **blast radius and preconditions**, not
to how confident a model is. A cheap plan with no fallback supplier is still not
autonomous.

---

## Design decisions

**Deterministic scoring, not an LLM judge.** A supplier ranking has to be
defensible to procurement. Deterministic arithmetic is reproducible and
auditable; an LLM judge would add non-determinism to a decision that has no
unstructured input to justify it. The LLM earns its place only where the input
*is* unstructured — reading news — and even there its output is numbers that the
deterministic layer consumes.

**One LLM call per run.** The scan batches every supplier's evidence into a
single structured call rather than one call per supplier. Fewer calls, lower
cost, and the model calibrates suppliers against each other in one pass.

**Guardrails tiered by dollars, not confidence.** Tying autonomy to estimated
blast radius (plus hard preconditions) is something you can put in a policy
document and audit. "The model was 92% sure" is not.

**Business logic imports no framework.** Every stage is a plain
`async def(dict) -> dict`. This bought portability (the same functions could be
Temporal activities), testability (no graph needed to unit-test scoring), and a
clean seam — the framework does orchestration, nothing else.

**LangGraph here, Temporal in the sibling repo.** LangGraph fits an in-process
pipeline with branching and a human-in-the-loop pause. A long-running,
crash-surviving workflow (e.g. a multi-step reflection agent) is a better fit
for Temporal's durable execution. The no-framework rule is what makes the same
core runnable under either.

**At 10,000 suppliers**, I'd: run the Tavily searches concurrently and keep the
single batched (or chunked) LLM call; cache signals with a TTL so re-runs don't
re-scan; move the checkpointer from SQLite to Postgres; and paginate the report.
Scoring and guardrails are already O(n) arithmetic and wouldn't be the
bottleneck — the network scan would be.

---

## Data & disclaimer

The `data/suppliers.json` company names and countries are **real**, so the live
internet scan returns genuine results. **All relationship data** (spend,
compliance status, qualified alternates) is **fictional** and describes no real
commercial relationship. External risk scores are **illustrative**, derived from
public news at scan time, and are **not an authoritative rating** of any company.

## Project layout

```
src/risk_orchestrator/
  config.py        weights, thresholds, guardrail limits   (no framework)
  models.py        RiskState + typed records               (no framework)
  scoring.py       pure risk arithmetic                     (no framework)
  guardrails.py    dollar-tiered autonomy + override        (no framework)
  scan.py          Tavily + 1 LLM call → signals; offline cache
  llm.py           5 providers over raw REST, env-switched  (no vendor SDK)
  tavily.py        thin web-search client
  stages.py        the 6 pipeline stages                    (no framework)
  report.py        self-contained HTML report               (no framework)
  graph.py         LangGraph wiring + interrupt gate         <-- framework
  cli.py           run / resume / show                       <-- framework
  ui.py            stdlib web UI: watch + approve            (no web framework)
  data/            suppliers.json, scan_cache.json
```

## Limitations

- **Compliance is coarse** — a binary approved/other flag, because that's all the
  input carries. A richer status feed would make it a graded sub-score.
- **Live branch coverage isn't guaranteed** — real companies may all come back
  low-risk; the offline cache is hand-tuned to exercise every branch for the demo.
- **Scan quality depends on the LLM + search freshness** — the deterministic core
  is stable, but the signals feeding it are only as good as that one call.
- **Tests and an eval harness are planned** — `tests/` (unit + the pause/resume
  graph test) and `evals/` (golden-case scorecard) are the next additions.
