"""Bridge from WhaleSignal's Unusual Whales conviction score into live execution.

Reads the published `whale_conviction_latest.json` artifact (written by the
`uw-challenge` WhaleSignal CLI/service via `whalesignal.artifact`) and exposes a
small, freshness-guarded context. Same design rule as `analytics_context.py`:

    Whale-flow conviction may TIGHTEN execution (veto a directional trade the
    flow strongly disagrees with) but never LOOSEN it, and stale data is
    IGNORED WITH A NOTE rather than silently trusted.

Options flow moves fast, so freshness here is MINUTES, not days.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(os.getenv("WHALE_CONTEXT_PATH") or os.path.expanduser("~/uw-challenge/outputs/whale_conviction_latest.json"))
DEFAULT_MAX_AGE_MINUTES = 30.0

# Only a STRONG, unambiguous whale read may veto a directional trade. These
# mirror WhaleSignal's own "Strong Bullish"/"Strong Bearish" bands
# (whalesignal/signals.py::_label) so the veto threshold can't drift out of
# sync with what the score actually means.
STRONG_BULLISH = 72.0
STRONG_BEARISH = 28.0


@dataclass
class WhaleContext:
    available: bool
    fresh: bool
    note: str
    symbol: str = "SPY"
    generated_at: str | None = None
    age_minutes: float | None = None
    conviction_score: float | None = None
    bias: str | None = None  # bullish | bearish | neutral
    label: str | None = None
    demo: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def strongly_opposes(self, right: str) -> bool:
        """True if a fresh, strong whale read disagrees with a call/put bet."""
        if not (self.fresh and self.conviction_score is not None):
            return False
        if right == "call":
            return self.conviction_score <= STRONG_BEARISH
        if right == "put":
            return self.conviction_score >= STRONG_BULLISH
        return False


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def load_whale_context(
    path: Path | None = None,
    *,
    symbol: str = "SPY",
    max_age_minutes: float = DEFAULT_MAX_AGE_MINUTES,
    now: datetime | None = None,
) -> WhaleContext:
    """Load the latest WhaleSignal conviction snapshot for ``symbol``.

    Always returns a WhaleContext. ``available`` is False if the artifact is
    missing/unreadable/for a different symbol; ``fresh`` is False if older
    than ``max_age_minutes``. Never raises (fail-soft) -- a broken or absent
    WhaleSignal feed must never take down the bridge.
    """
    path = path or DEFAULT_PATH
    now = now or datetime.now(UTC)
    symbol = symbol.upper()

    if not path.exists():
        return WhaleContext(False, False, f"no whale conviction artifact at {path}", symbol)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return WhaleContext(False, False, f"unreadable whale artifact: {exc}", symbol)

    if not isinstance(data, dict) or (data.get("ticker") or "").upper() != symbol:
        return WhaleContext(False, False, f"no {symbol} conviction in whale artifact", symbol)

    generated = _parse_timestamp(data.get("generated_at"))
    age_minutes = (now - generated).total_seconds() / 60 if generated else None
    fresh = age_minutes is not None and age_minutes <= max_age_minutes
    note = (
        f"whale conviction fresh (age {age_minutes:.1f}m)"
        if fresh
        else f"whale conviction STALE (age {age_minutes:.1f}m > {max_age_minutes}m) - not used as confirmation"
        if age_minutes is not None
        else "whale conviction artifact has no usable generated_at"
    )

    return WhaleContext(
        available=True,
        fresh=fresh,
        note=note,
        symbol=symbol,
        generated_at=data.get("generated_at"),
        age_minutes=age_minutes,
        conviction_score=data.get("conviction_score"),
        bias=data.get("bias"),
        label=data.get("label"),
        demo=bool(data.get("demo", False)),
    )
