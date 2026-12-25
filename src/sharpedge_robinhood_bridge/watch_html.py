"""Render the live decide() watcher state as a self-refreshing HTML page.

Kept separate from ``watch.py`` so the HTML presentation concern stays isolated
from the watch loop logic. The page meta-refreshes itself so a browser (e.g.
Brave pointed at the cockpit's http server) shows a live decision read.
"""

from __future__ import annotations

from html import escape
from typing import Any

_READ_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("spot", "Spot", ".2f"),
    ("day_chg", "Day %", "+.2f"),
    ("vs_vwap", "vs VWAP %", "+.3f"),
    ("rng_pos", "Range Pos", ".0f"),
    ("mom15", "Mom 15m %", "+.3f"),
    ("vol_mult", "Vol Mult", ".2f"),
    ("gamma_regime", "Gamma", ""),
    ("call_wall", "Call Wall", ".0f"),
    ("put_wall", "Put Wall", ".0f"),
    ("pin", "Pin", ".0f"),
    ("max_pain", "Max Pain", ".0f"),
    ("pcr", "PCR", ".2f"),
    ("atm_iv", "ATM IV", ".3f"),
)


def _fmt(value: Any, spec: str, dash: str = "-") -> str:
    if value is None:
        return dash
    if spec:
        try:
            return format(value, spec)
        except (ValueError, TypeError):
            return str(value)
    return str(value)


def _cards(signal: dict[str, Any]) -> str:
    cells = []
    for key, label, spec in _READ_FIELDS:
        val = escape(_fmt(signal.get(key), spec))
        cells.append(
            f'<div class="card"><div class="k">{escape(label)}</div>'
            f'<div class="v">{val}</div></div>'
        )
    return "\n".join(cells)


def _history_rows(history: list[dict[str, Any]]) -> str:
    rows = []
    for item in reversed(history[-12:]):
        action = escape(str(item.get("action") or "-"))
        age = item.get("age")
        age_txt = f"{age:.0f}s" if isinstance(age, (int, float)) else "-"
        cls = "trade" if action == "trade" else "stand"
        rows.append(
            f"<tr><td>{item.get('cycle')}</td>"
            f'<td class="{cls}">{action.upper()}</td>'
            f"<td>{escape(age_txt)}</td></tr>"
        )
    return "\n".join(rows) or '<tr><td colspan="3">no history yet</td></tr>'


def render_html(
    *,
    signal: dict[str, Any],
    decision: dict[str, Any],
    age: float | None,
    changed: bool,
    cycle: int,
    flips: int,
    history: list[dict[str, Any]],
    refresh_seconds: float,
    stale_after: float,
    updated_at: str,
) -> str:
    """Return a complete self-refreshing HTML document for the current state."""
    action = str(decision.get("action") or "?").upper()
    reason = escape(str(decision.get("reason") or "(no reason)"))
    source = decision.get("decision_source")
    verdict_cls = "trade" if action == "TRADE" else "stand"

    if age is None:
        fresh_txt, fresh_cls = "NO TIMESTAMP", "stale"
    elif age > stale_after:
        fresh_txt, fresh_cls = f"STALE ({age:.0f}s)", "stale"
    else:
        fresh_txt, fresh_cls = f"FRESH ({age:.0f}s)", "fresh"

    flip_badge = '<span class="flip">FLIP</span>' if changed else ""
    src_txt = f'<div class="src">source: {escape(str(source))}</div>' if source else ""
    stale_warn = (
        '<div class="warn">WARNING: signal is stale - verdict may be misleading</div>'
        if age is not None and age > stale_after
        else ""
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="{refresh_seconds:g}">
<title>SharpEdge decide() watch</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ font-family: ui-monospace, Menlo, Consolas, monospace; background:#0d1117;
    color:#e6edf3; margin:0; padding:18px; }}
  h1 {{ font-size:16px; margin:0 0 4px; color:#8b949e; font-weight:600; }}
  .sub {{ font-size:12px; color:#6e7681; margin-bottom:14px; }}
  .badges {{ display:flex; gap:10px; align-items:center; margin-bottom:14px;
    flex-wrap:wrap; }}
  .badge {{ padding:4px 10px; border-radius:6px; font-size:12px; font-weight:700; }}
  .fresh {{ background:#1f6f3f; color:#d3f9d8; }}
  .stale {{ background:#8a3b12; color:#ffd8a8; }}
  .cyc {{ background:#21262d; color:#adbac7; }}
  .flip {{ background:#9e2f00; color:#ffd8a8; padding:2px 8px; border-radius:6px;
    font-size:12px; font-weight:800; animation:pulse 1s infinite; }}
  @keyframes pulse {{ 0%,100%{{opacity:1}} 50%{{opacity:.4}} }}
  .verdict {{ padding:16px; border-radius:10px; margin-bottom:16px; }}
  .verdict.trade {{ background:#12321d; border:1px solid #2ea043; }}
  .verdict.stand {{ background:#2d1618; border:1px solid #b5423a; }}
  .action {{ font-size:28px; font-weight:800; letter-spacing:1px; }}
  .action.trade {{ color:#3fb950; }}
  .action.stand {{ color:#f85149; }}
  .reason {{ font-size:14px; color:#c9d1d9; margin-top:6px; }}
  .src {{ font-size:11px; color:#6e7681; margin-top:4px; }}
  .warn {{ background:#5a1e1e; color:#ffb4a8; padding:8px 12px; border-radius:6px;
    font-size:12px; margin-bottom:14px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(110px,1fr));
    gap:8px; margin-bottom:18px; }}
  .card {{ background:#161b22; border:1px solid #21262d; border-radius:8px;
    padding:8px 10px; }}
  .card .k {{ font-size:11px; color:#6e7681; }}
  .card .v {{ font-size:17px; font-weight:700; margin-top:3px; }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; }}
  th, td {{ text-align:left; padding:5px 8px; border-bottom:1px solid #21262d; }}
  th {{ color:#6e7681; font-weight:600; }}
  td.trade {{ color:#3fb950; font-weight:700; }}
  td.stand {{ color:#f85149; font-weight:700; }}
  .foot {{ margin-top:16px; font-size:11px; color:#484f58; }}
</style>
</head>
<body>
  <h1>SharpEdge &mdash; live decide() watch</h1>
  <div class="sub">interpretation only &middot; no orders submitted here &middot;
    updated {escape(updated_at)}</div>
  <div class="badges">
    <span class="badge {fresh_cls}">{fresh_txt}</span>
    <span class="badge cyc">cycle {cycle}</span>
    <span class="badge cyc">flips {flips}</span>
    {flip_badge}
  </div>
  {stale_warn}
  <div class="verdict {verdict_cls}">
    <div class="action {verdict_cls}">{escape(action)}</div>
    <div class="reason">{reason}</div>
    {src_txt}
  </div>
  <div class="grid">
{_cards(signal)}
  </div>
  <table>
    <tr><th>#</th><th>action</th><th>signal age</th></tr>
{_history_rows(history)}
  </table>
  <div class="foot">auto-refresh every {refresh_seconds:g}s &middot;
    stale threshold {stale_after:g}s</div>
</body>
</html>
"""
