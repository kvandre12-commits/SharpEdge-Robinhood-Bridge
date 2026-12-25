"""Live decide() watcher: re-read signal.json and print the current read + verdict.

The cockpit's decision-side twin. It repeatedly loads ``outputs/signal.json``,
runs the authoritative :func:`trade_intent.decide`, and prints a compact
microstructure read next to the verdict. It carries lightweight in-memory
context across cycles so a *changed* decision (a flip) is visible at a glance,
and it is explicit about stale/empty signals rather than guessing.

Interpretation only. Every live order stays operator-confirm gated elsewhere;
this module never submits anything.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .trade_intent import decide, load_signal
from .watch_html import render_html

# Match the cockpit/skill freshness convention.
STALE_AFTER_SECONDS = 120.0

# Microstructure fields we surface each cycle (field, label, format spec).
_READ_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("spot", "spot", ".2f"),
    ("day_chg", "day_chg%", "+.2f"),
    ("vs_vwap", "vs_vwap%", "+.3f"),
    ("rng_pos", "rng_pos", ".0f"),
    ("mom15", "mom15%", "+.3f"),
    ("vol_mult", "vol_mult", ".2f"),
    ("gamma_regime", "gamma", ""),
    ("call_wall", "call_wall", ".0f"),
    ("put_wall", "put_wall", ".0f"),
    ("pin", "pin", ".0f"),
    ("max_pain", "max_pain", ".0f"),
    ("pcr", "pcr", ".2f"),
    ("atm_iv", "atm_iv", ".3f"),
)


def _fmt(value: Any, spec: str, dash: str = "-") -> str:
    """Format a value fail-soft; missing/unformattable values render as ``dash``."""
    if value is None:
        return dash
    if spec:
        try:
            return format(value, spec)
        except (ValueError, TypeError):
            return str(value)
    return str(value)


def signal_age_seconds(
    signal: dict[str, Any], *, now: Callable[..., datetime] = datetime.now
) -> float | None:
    """Age of the signal in seconds from its ``ts`` field, or ``None`` if unknown."""
    ts = signal.get("ts")
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(str(ts))
    except (ValueError, TypeError):
        return None
    current = now(parsed.tzinfo) if parsed.tzinfo else now()
    return (current - parsed).total_seconds()


def _freshness_label(age: float | None) -> str:
    if age is None:
        return "NO-TS"
    if age <= STALE_AFTER_SECONDS:
        return f"FRESH {age:.0f}s"
    return f"STALE {age:.0f}s"


def render_read(signal: dict[str, Any]) -> str:
    """One-line compact microstructure read."""
    if not signal:
        return "  read: (signal.json empty or unreadable)"
    parts = [
        f"{label}={_fmt(signal.get(key), spec)}" for key, label, spec in _READ_FIELDS
    ]
    return "  read: " + " | ".join(parts)


def render_verdict(decision: dict[str, Any], *, changed: bool) -> str:
    """One-line decide() verdict; a leading marker flags a flip from last cycle."""
    action = str(decision.get("action") or "?").upper()
    reason = decision.get("reason") or "(no reason)"
    source = decision.get("decision_source")
    marker = ">> FLIP >>" if changed else "         "
    tail = f" [src={source}]" if source else ""
    return f"{marker} {action}: {reason}{tail}"


@dataclass
class WatchState:
    """In-memory context carried across cycles (the 'carries context' bit)."""

    cycle: int = 0
    last_action: str | None = None
    last_reason: str | None = None
    flips: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)

    def observe(self, decision: dict[str, Any], age: float | None) -> bool:
        """Record a decision; return True if action/reason changed vs last cycle."""
        self.cycle += 1
        action = decision.get("action")
        reason = decision.get("reason")
        changed = self.cycle > 1 and (
            action != self.last_action or reason != self.last_reason
        )
        if changed:
            self.flips += 1
        self.last_action, self.last_reason = action, reason
        self.history.append({"cycle": self.cycle, "action": action, "age": age})
        if len(self.history) > 50:
            self.history.pop(0)
        return changed


def _default_now() -> str:
    return datetime.now().astimezone().strftime("%H:%M:%S")


def _write_html(
    html_path: Path,
    *,
    state: WatchState,
    signal: dict[str, Any],
    decision: dict[str, Any],
    age: float | None,
    changed: bool,
    refresh_seconds: float,
) -> None:
    """Write the HTML snapshot fail-soft; a bad write never kills the loop."""
    try:
        html = render_html(
            signal=signal,
            decision=decision,
            age=age,
            changed=changed,
            cycle=state.cycle,
            flips=state.flips,
            history=state.history,
            refresh_seconds=refresh_seconds,
            stale_after=STALE_AFTER_SECONDS,
            updated_at=_default_now(),
        )
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(html, encoding="utf-8")
    except OSError:
        pass


def watch_once(
    state: WatchState,
    *,
    signal_path: Path | None = None,
    printer: Callable[[str], None] = print,
    now: Callable[..., datetime] = datetime.now,
    html_path: Path | None = None,
    refresh_seconds: float = 5.0,
) -> dict[str, Any]:
    """Run a single watch cycle: load, decide, print. Returns the decision."""
    signal = load_signal(signal_path)
    age = signal_age_seconds(signal, now=now)
    decision = (
        decide(signal)
        if signal
        else {"action": "stand_down", "reason": "no signal loaded"}
    )
    changed = state.observe(decision, age)

    header = (
        f"[{_default_now()}] cycle {state.cycle} | {_freshness_label(age)} "
        f"| flips {state.flips}"
    )
    if age is not None and age > STALE_AFTER_SECONDS:
        header += "  (WARNING: signal is stale - verdict may be misleading)"
    printer(header)
    printer(render_read(signal))
    printer(render_verdict(decision, changed=changed))
    printer("")

    if html_path is not None:
        _write_html(
            html_path,
            state=state,
            signal=signal,
            decision=decision,
            age=age,
            changed=changed,
            refresh_seconds=refresh_seconds,
        )
    return decision


def watch_decide(
    *,
    signal_path: Path | None = None,
    interval: float = 5.0,
    iterations: int | None = None,
    printer: Callable[[str], None] = print,
    sleeper: Callable[[float], None] = time.sleep,
    now: Callable[..., datetime] = datetime.now,
    html_path: Path | None = None,
) -> WatchState:
    """Loop the decide() watcher.

    ``iterations=None`` runs forever (Ctrl+C to stop); a positive integer runs a
    bounded number of cycles (used by tests). ``interval`` is the pause between
    cycles in seconds. All side-effecting collaborators are injectable so the
    loop stays unit-testable.
    """
    state = WatchState()
    printer(
        f"SharpEdge live decide() watcher | interval={interval:g}s | "
        f"source={signal_path or '~/SharpEdge-System/outputs/signal.json'}"
    )
    printer("interpretation only - no orders are submitted here. Ctrl+C to stop.\n")
    if html_path is not None:
        printer(f"writing live HTML snapshot to {html_path}")
    count = 0
    while iterations is None or count < iterations:
        watch_once(
            state,
            signal_path=signal_path,
            printer=printer,
            now=now,
            html_path=html_path,
            refresh_seconds=interval,
        )
        count += 1
        if iterations is not None and count >= iterations:
            break
        sleeper(interval)
    return state
