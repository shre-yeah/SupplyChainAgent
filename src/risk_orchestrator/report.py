"""Self-contained HTML report. No framework, no external assets — one string of
HTML with inline CSS, so the file opens anywhere straight from a clone.

Pure rendering: it reads the final state and returns a string. It makes no
decisions and does no I/O (finalize writes the file).
"""

from __future__ import annotations

import html
from datetime import datetime, timezone

_BAND_COLOR = {"high": "#b91c1c", "watch": "#b45309", "stable": "#15803d"}
_TIER_COLOR = {"escalate": "#7c3aed", "needs_approval": "#b45309", "autonomous": "#15803d"}

_DISCLAIMER = (
    "Company names and countries are real so the scan returns genuine results. "
    "All relationship data (spend, compliance status, alternates) is fictional. "
    "External risk scores are illustrative, derived from public news at scan time, "
    "and are not an authoritative rating of any company."
)


def _esc(x) -> str:
    return html.escape(str(x))


def _chip(text: str, color: str) -> str:
    return (f'<span style="background:{color};color:#fff;padding:2px 8px;'
            f'border-radius:10px;font-size:12px;white-space:nowrap">{_esc(text)}</span>')


def render(state: dict, plans: list[dict]) -> str:
    scored = state.get("scored", [])
    deep = state.get("deep_dive", {})
    excluded = state.get("excluded_suppliers", [])
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    counts = {b: sum(1 for r in scored if r["band"] == b) for b in ("high", "watch", "stable")}

    # ranking rows
    rank_rows = "".join(
        f"<tr><td>{i}</td><td><b>{_esc(r['supplier_name'])}</b><br>"
        f"<span style='color:#666;font-size:12px'>{_esc(r['country'])} · {_esc(r['supplier_id'])}</span></td>"
        f"<td style='text-align:right'>{r['composite']}</td>"
        f"<td>{_chip(r['band'], _BAND_COLOR[r['band']])}</td>"
        f"<td style='text-align:right'>{r['compliance']}</td>"
        f"<td style='text-align:right'>{r['external']}</td>"
        f"<td style='text-align:right'>${r['open_po_value_usd']:,.0f}</td></tr>"
        for i, r in enumerate(scored, 1)
    )

    # action-plan rows
    plan_rows = "".join(
        f"<tr><td>{_esc(p['plan_id'])}</td><td><b>{_esc(p['supplier_name'])}</b></td>"
        f"<td>{_chip(p['tier'], _TIER_COLOR.get(p['tier'], '#555'))}</td>"
        f"<td>{'✅ executed' if p.get('executed') else '⏸ held'}</td>"
        f"<td style='text-align:right'>${p['estimated_cost_usd']:,.0f}</td>"
        f"<td style='font-size:13px'>{_esc(p['recommended_action'])}<br>"
        f"<span style='color:#666;font-size:12px'>tier reason: {_esc(p['tier_reason'])}</span></td></tr>"
        for p in plans
    ) or "<tr><td colspan=6 style='color:#666'>No action plans triggered.</td></tr>"

    # deep-dive cards
    dd_cards = "".join(
        f"<div style='border:1px solid #eee;border-radius:8px;padding:12px;margin:8px 0'>"
        f"<b>{_esc(d['supplier_name'])}</b> — {_esc(d['exposure_note'])}<br>"
        f"<span style='color:#444;font-size:13px'>drivers: "
        + ", ".join(f"{_esc(x['signal'])} {x['score']}" for x in d["top_drivers"])
        + (f"<br><i style='color:#666'>{_esc(d['rationale'])}</i>" if d.get("rationale") else "")
        + "</span></div>"
        for d in deep.values()
    ) or "<p style='color:#666'>No high-risk suppliers this run.</p>"

    excluded_html = ("".join(
        f"<li>{_esc(e['supplier_id'])} — {_esc(e['supplier_name'])}: {_esc(e['reason'])}</li>"
        for e in excluded) or "<li style='color:#666'>None.</li>")

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Supplier Risk Report</title></head>
<body style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#111">
<h1 style="margin-bottom:0">Supplier Risk Report</h1>
<p style="color:#666;margin-top:4px">Run {_esc(state.get('run_id','-'))} · {ts}</p>
<p style="background:#fef3c7;border:1px solid #fde68a;border-radius:8px;padding:10px;font-size:13px">
<b>Disclaimer.</b> {_esc(_DISCLAIMER)}</p>

<p>{_chip(f"{counts['high']} high", _BAND_COLOR['high'])}
   {_chip(f"{counts['watch']} watch", _BAND_COLOR['watch'])}
   {_chip(f"{counts['stable']} stable", _BAND_COLOR['stable'])}
   &nbsp; {len(plans)} action plan(s)</p>

<h2>Supplier ranking</h2>
<table style="width:100%;border-collapse:collapse" cellpadding="8">
<thead><tr style="text-align:left;border-bottom:2px solid #111">
<th>#</th><th>Supplier</th><th style="text-align:right">Composite</th><th>Band</th>
<th style="text-align:right">Compliance</th><th style="text-align:right">External</th>
<th style="text-align:right">Open PO</th></tr></thead>
<tbody>{rank_rows}</tbody></table>

<h2>Action plans &amp; guardrail tiers</h2>
<table style="width:100%;border-collapse:collapse" cellpadding="8">
<thead><tr style="text-align:left;border-bottom:2px solid #111">
<th>Plan</th><th>Supplier</th><th>Tier</th><th>Status</th>
<th style="text-align:right">Est. cost</th><th>Action</th></tr></thead>
<tbody>{plan_rows}</tbody></table>

<h2>Deep dive (high risk)</h2>
{dd_cards}

<h2>Excluded suppliers</h2>
<ul>{excluded_html}</ul>
</body></html>"""
