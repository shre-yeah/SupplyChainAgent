"""A tiny local web UI: watch the graph run and approve plans by hand.

Stdlib only — no web framework. It draws the pipeline as a branching graph
(SVG), streams each node's completion via Server-Sent Events as LangGraph runs,
then PAUSES at the approval gate and shows the pending plans with their analysis
so a human can approve or reject each one. Submitting resumes the graph and
writes the report.

    python -m risk_orchestrator.ui          # then open http://localhost:8765
"""

from __future__ import annotations

import asyncio
import json
import math
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .cli import load_env
from .graph import build_graph, initial_state

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPORT_PATH = PROJECT_ROOT / "output" / "report.html"
NODES = ["ingest", "enrich", "score", "deep_dive", "plan", "approval_gate", "finalize"]
PORT = 8765

# One in-memory checkpointer shared across requests, so a run paused for approval
# in the /run request can be resumed in a later /resume request (same process).
SAVER = InMemorySaver()

DESC = {
    "ingest": "Load suppliers; keep complete records, exclude incomplete ones with a reason.",
    "enrich": "Scan the web per supplier and score four external risk signals (offline: cached).",
    "score": "Blend compliance + external into a composite score and band each supplier.",
    "deep_dive": "High-risk suppliers only: rank risk drivers and flag single-source exposure.",
    "plan": "Draft an action plan per at-risk supplier and assign a dollar-tiered guardrail.",
    "approval_gate": "Pause for human approval on plans that aren't autonomous.",
    "finalize": "Apply decisions, mark plans executed or held, write the report.",
}


# --- graph layout (SVG) ------------------------------------------------------

_POS = {
    "ingest": (160, 150), "enrich": (285, 150), "score": (410, 150),
    "deep_dive": (535, 60), "plan": (660, 150), "approval_gate": (785, 60),
    "finalize": (910, 150),
}
_TERM = {"START": (50, 150), "END": (1010, 150)}
_EDGES = [
    ("START", "ingest", None), ("ingest", "enrich", None), ("enrich", "score", None),
    ("score", "deep_dive", "high"), ("score", "plan", "else"),
    ("deep_dive", "plan", None),
    ("plan", "approval_gate", "needs approval"), ("plan", "finalize", "else"),
    ("approval_gate", "finalize", None), ("finalize", "END", None),
]
_LABEL = {"ingest": "ingest", "enrich": "enrich · scan", "score": "score",
          "deep_dive": "deep dive", "plan": "plan", "approval_gate": "approval",
          "finalize": "finalize"}


def _center(name):
    return _POS.get(name) or _TERM[name]


def _trim(a, b, pad_a=56, pad_b=58):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    d = math.hypot(dx, dy) or 1
    ux, uy = dx / d, dy / d
    return ax + ux * pad_a, ay + uy * pad_a, bx - ux * pad_b, by - uy * pad_b


def build_svg() -> str:
    out = ['<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
           'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
           '<path d="M0 0 L10 5 L0 10 z" fill="#9ca3af"/></marker></defs>']
    for s, t, lbl in _EDGES:
        x1, y1, x2, y2 = _trim(_center(s), _center(t))
        out.append(f'<line class="edge" x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" y2="{y2:.0f}"/>')
        if lbl:
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            out.append(f'<text class="elabel" x="{mx:.0f}" y="{my - 4:.0f}">{lbl}</text>')
    for name, (cx, cy) in _TERM.items():
        out.append(f'<rect class="term" x="{cx - 34}" y="{cy - 16}" width="68" height="32" rx="16"/>'
                   f'<text class="tlbl" x="{cx}" y="{cy + 4}">{name}</text>')
    for name, (cx, cy) in _POS.items():
        sy = cy - 30 if cy < 100 else cy + 36
        out.append(f'<rect id="n-{name}" class="box" x="{cx - 50}" y="{cy - 22}" width="100" height="44" rx="10">'
                   f'<title>{DESC[name]}</title></rect>'
                   f'<text class="lbl" x="{cx}" y="{cy + 4}">{_LABEL[name]}</text>'
                   f'<text id="s-{name}" class="sum" x="{cx}" y="{sy}"></text>')
    return "\n".join(out)


# --- run / resume as streams of UI events ------------------------------------

def _short(node: str, update: dict) -> str:
    ev = ((update or {}).get("events") or [{}])[-1]
    g = ev.get
    return {
        "ingest": f"{g('valid', '?')} ok · {g('excluded', 0)} excl",
        "enrich": f"{g('suppliers', '?')} signals",
        "score": f"{g('high', 0)} high",
        "deep_dive": f"{g('analyzed', 0)} analysed",
        "plan": f"{g('plans', 0)} plans",
        "approval_gate": f"{g('approved', 0)}/{g('pending', 0)} approved",
        "finalize": f"{g('executed', 0)} exec · {g('held', 0)} held",
    }.get(node, "")


def _final(values: dict) -> dict:
    scored = values.get("scored", [])
    plans = values.get("action_plans", [])
    executed = sum(1 for p in plans if p.get("executed"))
    return {
        "high": sum(1 for r in scored if r["band"] == "high"),
        "watch": sum(1 for r in scored if r["band"] == "watch"),
        "stable": sum(1 for r in scored if r["band"] == "stable"),
        "plans": len(plans), "executed": executed, "held": len(plans) - executed,
        "excluded": len(values.get("excluded_suppliers", [])),
    }


def _pending_analysis(values: dict) -> list[dict]:
    """The analysis a human sees before approving: plan + score + deep-dive."""
    scored = {r["supplier_id"]: r for r in values.get("scored", [])}
    deep = values.get("deep_dive", {})
    out = []
    for p in values.get("action_plans", []):
        if p["tier"] != "needs_approval":
            continue
        r = scored.get(p["supplier_id"], {})
        sig = r.get("signals") or {}
        dd = deep.get(p["supplier_id"], {})
        out.append({
            "plan_id": p["plan_id"], "supplier": p["supplier_name"],
            "band": r.get("band", "watch"), "composite": p["composite"],
            "tier_reason": p["tier_reason"], "action": p["recommended_action"],
            "cost": p["estimated_cost_usd"],
            "signals": {k: sig.get(k) for k in
                        ("financial_risk", "geopolitical_risk", "logistics_risk", "news_risk")},
            "rationale": sig.get("rationale", ""),
            "drivers": dd.get("top_drivers", []),
            "exposure": dd.get("exposure_note", ""),
        })
    return out


async def run_events(mode: str):
    graph = build_graph().compile(checkpointer=SAVER)
    thread = f"ui-{uuid.uuid4().hex[:8]}"
    cfg = {"configurable": {"thread_id": thread}}
    state = initial_state(thread, offline=(mode != "live"),
                          cache_path=(str(PROJECT_ROOT / "output" / "scan_live.json")
                                      if mode == "live" else None))

    yield {"type": "start", "nodes": NODES, "desc": DESC, "mode": mode, "thread": thread}

    interrupted = False
    async for chunk in graph.astream(state, cfg, stream_mode="updates"):
        for node, update in chunk.items():
            if node.startswith("__"):
                interrupted = interrupted or node == "__interrupt__"
                continue
            yield {"type": "node", "node": node, "summary": _short(node, update)}

    snap = await graph.aget_state(cfg)
    if interrupted:
        yield {"type": "await_approval", "thread": thread, "plans": _pending_analysis(snap.values)}
    else:
        yield {"type": "done", "summary": _final(snap.values), "report": "/report"}


async def resume_events(thread: str, approved: set[str]):
    graph = build_graph().compile(checkpointer=SAVER)
    cfg = {"configurable": {"thread_id": thread}}
    snap0 = await graph.aget_state(cfg)
    pending = [p["plan_id"] for p in snap0.values.get("action_plans", [])
               if p["tier"] == "needs_approval"]
    decisions = {pid: (pid in approved) for pid in pending}

    async for chunk in graph.astream(Command(resume=decisions), cfg, stream_mode="updates"):
        for node, update in chunk.items():
            if node.startswith("__"):
                continue
            yield {"type": "node", "node": node, "summary": _short(node, update)}

    snap = await graph.aget_state(cfg)
    yield {"type": "done", "summary": _final(snap.values), "report": "/report"}


# --- HTTP ---------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        route = urlparse(self.path)
        qs = parse_qs(route.query)
        if route.path == "/":
            self._send(200, "text/html; charset=utf-8", PAGE.encode())
        elif route.path == "/report":
            if REPORT_PATH.exists():
                self._send(200, "text/html; charset=utf-8", REPORT_PATH.read_bytes())
            else:
                self._send(404, "text/plain", b"No report yet - run first.")
        elif route.path == "/run":
            self._stream(lambda: run_events(qs.get("mode", ["offline"])[0]))
        elif route.path == "/resume":
            thread = qs.get("thread", [""])[0]
            approved = {x for x in qs.get("approve", [""])[0].split(",") if x}
            self._stream(lambda: resume_events(thread, approved))
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, code, ctype, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stream(self, agen_factory):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        loop = asyncio.new_event_loop()
        agen = agen_factory()
        try:
            while True:
                event = loop.run_until_complete(agen.__anext__())
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
        except StopAsyncIteration:
            pass
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self.wfile.write(f"data: {json.dumps({'type': 'error', 'msg': str(e)})}\n\n".encode())
                self.wfile.flush()
            except Exception:
                pass
        finally:
            loop.close()


def serve(port: int = PORT) -> None:
    load_env()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://localhost:{port}"
    print(f"Supplier-risk UI running at {url}  (Ctrl+C to stop)")
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Supplier Risk — live run</title>
<style>
  body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1040px;margin:32px auto;padding:0 16px;color:#111}
  h1{margin-bottom:4px}
  .controls{margin:16px 0;display:flex;gap:10px;align-items:center}
  button{background:#111;color:#fff;border:0;border-radius:8px;padding:8px 16px;font-size:14px;cursor:pointer}
  button:disabled{opacity:.5;cursor:default}
  select{padding:7px;border-radius:8px;border:1px solid #ccc}
  svg{width:100%;height:auto;margin:12px 0}
  .edge{stroke:#9ca3af;stroke-width:2;fill:none;marker-end:url(#arrow)}
  .elabel{font:10px system-ui;fill:#6b7280;text-anchor:middle}
  .box{fill:#f9fafb;stroke:#e5e7eb;stroke-width:2;transition:all .25s;cursor:help}
  .box.active{fill:#fffbeb;stroke:#f59e0b}
  .box.done{fill:#f0fdf4;stroke:#16a34a}
  .lbl{font:12px system-ui;fill:#111;text-anchor:middle;font-weight:600;pointer-events:none}
  .sum{font:9.5px system-ui;fill:#6b7280;text-anchor:middle;pointer-events:none}
  .term{fill:#111}
  .tlbl{font:11px system-ui;fill:#fff;text-anchor:middle;pointer-events:none}
  #status{font-size:14px;color:#374151}
  #detail{min-height:20px;font-size:13px;color:#6b7280;margin:2px 0 8px}
  #detail b{color:#111}
  .sumline{margin-top:8px;font-size:13px;color:#444}
  #approval{display:none;margin-top:16px;border-top:1px solid #eee;padding-top:12px}
  .plan{border:1px solid #e5e7eb;border-radius:10px;padding:12px;margin:10px 0}
  .plan .hd{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .chip{color:#fff;padding:2px 8px;border-radius:10px;font-size:12px}
  .why{font-size:13px;color:#555;margin-top:4px}
  .rat{font-size:13px;color:#333;margin-top:4px;font-style:italic}
  .dec{margin-top:8px;display:flex;gap:8px}
  .dec button{background:#fff;color:#111;border:1.5px solid #ccc;padding:5px 14px}
  .dec button.ok{border-color:#16a34a;color:#15803d}
  .dec button.ok.sel{background:#16a34a;color:#fff}
  .dec button.no{border-color:#b91c1c;color:#b91c1c}
  .dec button.no.sel{background:#b91c1c;color:#fff}
  #submit{margin-top:12px;background:#2563eb}
  a.btn{display:inline-block;background:#2563eb;color:#fff;text-decoration:none;padding:8px 16px;border-radius:8px}
  #report{display:none;margin-top:12px}
</style></head>
<body>
<h1>Supplier Risk Orchestrator</h1>
<div style="color:#666">Watch the graph run; approve the plans that need a human.</div>

<div class="controls">
  <select id="mode">
    <option value="offline">offline (cached scan, free)</option>
    <option value="live">live (Tavily + LLM, needs keys)</option>
  </select>
  <button id="run">Run</button>
  <span id="status">idle</span>
</div>

<div id="detail"></div>
<svg viewBox="0 0 1060 220" id="graph">__GRAPH_SVG__</svg>
<div class="sumline" id="sum"></div>

<div id="approval"></div>
<div id="report"><a class="btn" href="/report" target="_blank">Open full report ↗</a></div>

<script>
const NODES = __NODES_JSON__;
const BAND = {high:"#b91c1c", watch:"#b45309", stable:"#15803d"};
let DESC = {}, THREAD = null;
const box=n=>document.getElementById('n-'+n), sub=n=>document.getElementById('s-'+n);
const status=document.getElementById('status'), runBtn=document.getElementById('run');
const detail=document.getElementById('detail'), approval=document.getElementById('approval');
function setState(n,cls){box(n).setAttribute('class','box'+(cls?' '+cls:''));}
function isDone(n){return box(n).getAttribute('class').indexOf('done')>=0;}
function clearActive(){document.querySelectorAll('.box.active').forEach(e=>e.setAttribute('class','box'));}
function reset(){NODES.forEach(n=>{setState(n,'');sub(n).textContent='';});
  approval.style.display='none';approval.innerHTML='';
  document.getElementById('report').style.display='none';document.getElementById('sum').textContent='';detail.innerHTML='';}

function handle(d, es){
  if(d.type==='start'){ DESC=d.desc; THREAD=d.thread; }
  else if(d.type==='node'){
    clearActive(); setState(d.node,'done'); sub(d.node).textContent=d.summary;
    detail.innerHTML='<b>'+d.node+'</b> — '+(DESC[d.node]||'');
    const i=NODES.indexOf(d.node);
    if(i<NODES.length-1 && !isDone(NODES[i+1])) setState(NODES[i+1],'active');
  }
  else if(d.type==='await_approval'){ es.close(); clearActive(); setState('approval_gate','active');
    status.textContent='awaiting your approval'; renderApproval(d.plans); }
  else if(d.type==='done'){
    es.close(); clearActive(); status.textContent='done';
    const s=d.summary; document.getElementById('sum').textContent=
      `${s.high} high · ${s.watch} watch · ${s.stable} stable | ${s.plans} plans (${s.executed} executed, ${s.held} held) | ${s.excluded} excluded`;
    document.getElementById('report').style.display='block'; runBtn.disabled=false;
  }
  else if(d.type==='error'){ es.close(); status.textContent='error: '+d.msg; runBtn.disabled=false; }
}

let decisions={};
function renderApproval(plans){
  decisions={}; let html='<h3>'+plans.length+' plan(s) need approval — review before deciding</h3>';
  plans.forEach(p=>{
    decisions[p.plan_id]=false;
    const sig=p.signals||{};
    html+=`<div class="plan">
      <div class="hd"><b>${p.supplier}</b>
        <span class="chip" style="background:${BAND[p.band]||'#555'}">${p.band}</span>
        <span>composite ${p.composite}</span><span>· est $${Math.round(p.cost).toLocaleString()}</span>
        <code style="color:#888">${p.plan_id}</code></div>
      <div class="why">tier reason: ${p.tier_reason}</div>
      <div class="why">signals — financial ${sig.financial_risk} · geo ${sig.geopolitical_risk} · logistics ${sig.logistics_risk} · news ${sig.news_risk}</div>
      ${p.exposure?'<div class="why">'+p.exposure+'</div>':''}
      ${p.rationale?'<div class="rat">“'+p.rationale+'”</div>':''}
      <div class="why">recommended: ${p.action}</div>
      <div class="dec" data-id="${p.plan_id}">
        <button class="ok" data-v="1">Approve</button>
        <button class="no sel" data-v="0">Reject</button></div>
    </div>`;
  });
  html+='<button id="submit">Submit decisions</button>';
  approval.innerHTML=html; approval.style.display='block';
  approval.querySelectorAll('.dec').forEach(row=>{
    const id=row.getAttribute('data-id');
    row.querySelectorAll('button').forEach(btn=>btn.onclick=()=>{
      decisions[id]=btn.getAttribute('data-v')==='1';
      row.querySelectorAll('button').forEach(b=>b.classList.remove('sel'));
      btn.classList.add('sel');
    });
  });
  document.getElementById('submit').onclick=submitDecisions;
}

function submitDecisions(){
  approval.style.display='none'; status.textContent='resuming…';
  const approved=Object.keys(decisions).filter(k=>decisions[k]);
  const es=new EventSource('/resume?thread='+encodeURIComponent(THREAD)+'&approve='+approved.join(','));
  es.onmessage=(ev)=>handle(JSON.parse(ev.data), es);
  es.onerror=()=>{ runBtn.disabled=false; es.close(); };
}

runBtn.onclick=()=>{
  reset(); runBtn.disabled=true; status.textContent='running…';
  const es=new EventSource('/run?mode='+document.getElementById('mode').value);
  es.onmessage=(ev)=>handle(JSON.parse(ev.data), es);
  es.onerror=()=>{ runBtn.disabled=false; es.close(); };
};
</script>
</body></html>""".replace("__GRAPH_SVG__", build_svg()).replace("__NODES_JSON__", json.dumps(NODES))


if __name__ == "__main__":
    serve()
