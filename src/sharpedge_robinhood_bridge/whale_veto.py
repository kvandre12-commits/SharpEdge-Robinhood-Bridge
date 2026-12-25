"""Veto-only seam between WhaleSignal conviction and the trade-intent pipeline.

Mirrors the `analytics_context.py` design rule: whale flow can TIGHTEN a
directional trade (veto it) but never LOOSEN it (create one from nothing).
Loading is fail-soft -- a missing/stale/broken WhaleSignal artifact must never
take down the bridge; it just means "no opinion, proceed as planned."
"""

from __future__ import annotations

from typing import Any

from .whale_context import WhaleContext, load_whale_context


def apply_whale_veto(
    decision: dict[str, Any],
    *,
    right: str,
    signal: dict[str, Any],
    whale: WhaleContext | None = None,
) -> dict[str, Any]:
    """Downgrade a `trade` decision to `stand_down` if whale flow strongly disagrees.

    Only fires when the WhaleSignal conviction snapshot is fresh AND strongly
    opposed to the ``right`` (call/put) already decided by strategy + daily
    analytics. Never used to manufacture a trade on its own.
    """
    if decision.get("action") != "trade":
        return decision
    whale = whale or load_whale_context(symbol=signal.get("symbol", "SPY"))
    if not whale.strongly_opposes(right):
        return decision
    return {
        "action": "stand_down",
        "reason": (
            f"whale flow strongly opposes ({whale.label}, "
            f"score {whale.conviction_score:.1f}) - {right} vetoed [{whale.note}]"
        ),
        "intent": None,
        "whale_context": whale.to_dict(),
    }
