"""Liquidity-sweep / failed-breakout detector (the 'drive-down-to-accumulate' trade).

Nasty idea, stated plainly: some participants shove price *through* a liquidity
line (support or resistance) to run resting stops and fill cheaper, then let it
snap back. Classic failed breakdown / liquidity sweep / stop-hunt.

The existing ``trade_intent._fade_decision`` only fades when spot is *at or just
inside* a wall (``spot >= put_wall`` for the long side). The instant price is
pushed *below* the wall and bought back, that fade goes blind: ``dist_put`` is
``None`` and the engine stands down -- walking past the single highest-conviction
version of its own mean-reversion edge.

This module is the missing eye. It is a PURE, side-effect-free reader that turns
one ``sharpedge.signal.v1`` snapshot into a sweep verdict. It is deliberately NOT
wired into ``decide()`` -- it is additive, reversible, and self-proving via tests.

Why this is detectable from a single snapshot (no bar replay):
    if the session LOW printed *below* the support line but ``spot`` is now back
    *above* it, the tape already recorded "they poked below and it got bought."
    That reclaim-from-below footprint IS the sweep.

Requires ``session_low`` / ``session_high`` in the signal (see note in
``_support_sweep`` / ``_resistance_sweep``). ``write_signal`` currently computes
``lo``/``hi`` but does not emit them; exposing them is the one-line enabler.

Guardrails (mirrors the house style):
    * positive gamma only -- in NEGATIVE gamma a break-through is a real runner,
      not a sweep; fading it is how you donate money. Honest > busy.
    * conviction spike required -- a stop-run has a volume signature.
    * room to the magnet required -- a reversion with nowhere to go is not a trade.
    * interpretation only; any live order still routes through the Tier-C
      operator-confirm gate downstream.
"""

from __future__ import annotations

from typing import Any

# --------------------------------------------------------------------------
# Tunable thresholds. Conservative by default; a sweep is a rare, loud event.
# --------------------------------------------------------------------------
SWEEP_MIN_VOL_MULT = 1.5  # stop-runs are loud: need a real conviction spike
SWEEP_MIN_DEPTH_PCT = 0.02  # low must poke at least this far THROUGH the line
RECLAIM_MIN_PCT = 0.00  # spot must be back on the right side (>= line); >0 = margin
SWEEP_MIN_ROOM_PCT = 0.15  # need this much room spot->magnet for reversion to pay

_NO_SESSION_LOW = (
    "no session_low in signal -- add session_low/session_high to signal.json "
    "(write_signal already computes lo/hi) to enable sweep detection"
)


def _f(signal: dict[str, Any], key: str) -> float | None:
    """Float-or-None accessor that treats empty/garbage as absent (no silent zero)."""
    val = signal.get(key)
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _stand_down(reason: str, **extra: Any) -> dict[str, Any]:
    return {"detected": False, "reason": reason, "intent_hint": None, **extra}


def _regime_ok(signal: dict[str, Any]) -> tuple[bool, str]:
    regime = signal.get("gamma_regime")
    if regime != "positive":
        return False, (
            f"gamma regime '{regime}' -- a break-through here is a real move, "
            "not a sweep to fade"
        )
    return True, ""


def _magnet(signal: dict[str, Any]) -> float | None:
    return _f(signal, "pin") or _f(signal, "max_pain")


def detect_sweep_reclaim(signal: dict[str, Any]) -> dict[str, Any]:
    """Classify a single signal snapshot as a liquidity-sweep reversal (or not).

    Returns a verdict dict::

        {
          "detected": bool,
          "reason": str,                 # always set -- names the gate that fired
          "side": "long" | "short" | None,
          "right": "call" | "put" | None,
          "conviction": "HIGH" | "standard" | None,
          "level": float | None,         # the swept liquidity line
          "swept_to": float | None,      # session extreme beyond the line
          "magnet": float | None,        # reversion target (pin/max_pain)
          "tags": [str, ...],
          "intent_hint": {...} | None,   # what a downstream intent WOULD express
        }

    Pure. No I/O, no side effects. ``detected`` is the common False (a sweep is a
    rare event) and the reason always names why.
    """
    spot = _f(signal, "spot")
    if spot is None or spot <= 0:
        return _stand_down("no spot in signal")

    regime_ok, regime_reason = _regime_ok(signal)
    if not regime_ok:
        return _stand_down(regime_reason)

    # Long side (the butcher's cut): price driven DOWN through support, bought back.
    verdict = _support_sweep(signal, spot)
    if verdict["detected"]:
        return verdict
    # Symmetric mirror: price driven UP through resistance, rejected back. Nearly
    # free given the math is identical reflected -- keeps the edge DRY, not doubled.
    resistance = _resistance_sweep(signal, spot)
    if resistance["detected"]:
        return resistance
    # Report the more informative of the two stand-down reasons.
    return verdict if verdict.get("reason") != _NO_SESSION_LOW else resistance


def _support_sweep(signal: dict[str, Any], spot: float) -> dict[str, Any]:
    """Failed breakdown below support -> long call for the snap-back to the magnet."""
    level = _f(signal, "put_wall") or _f(signal, "balance_low")
    low = _f(signal, "session_low")
    return _evaluate(
        signal,
        spot=spot,
        level=level,
        extreme=low,
        direction="long",
        right="call",
        level_name="put wall" if _f(signal, "put_wall") else "balance low",
    )


def _resistance_sweep(signal: dict[str, Any], spot: float) -> dict[str, Any]:
    """Failed breakout above resistance -> short put for the snap-back to the magnet."""
    level = _f(signal, "call_wall") or _f(signal, "balance_high")
    high = _f(signal, "session_high")
    return _evaluate(
        signal,
        spot=spot,
        level=level,
        extreme=high,
        direction="short",
        right="put",
        level_name="call wall" if _f(signal, "call_wall") else "balance high",
    )


def _evaluate(
    signal: dict[str, Any],
    *,
    spot: float,
    level: float | None,
    extreme: float | None,
    direction: str,
    right: str,
    level_name: str,
) -> dict[str, Any]:
    """Shared sweep logic for both edges (reflected). One rule, two directions."""
    long = direction == "long"
    if level is None:
        return _stand_down(f"no {level_name} reference in signal")
    if extreme is None:
        return _stand_down(_NO_SESSION_LOW)

    # 1) Did the session extreme poke THROUGH the line (the sweep)?
    if long:
        depth_pct = (level - extreme) / level * 100.0  # how far below support
    else:
        depth_pct = (extreme - level) / level * 100.0  # how far above resistance
    if depth_pct < SWEEP_MIN_DEPTH_PCT:
        return _stand_down(
            f"no sweep through {level_name} ${level:g} "
            f"(poke {depth_pct:+.3f}% < {SWEEP_MIN_DEPTH_PCT}%)"
        )

    # 2) Has spot RECLAIMED the line (snapped back to the right side)?
    if long:
        reclaim_pct = (spot - level) / level * 100.0
    else:
        reclaim_pct = (level - spot) / level * 100.0
    if reclaim_pct < RECLAIM_MIN_PCT:
        return _stand_down(
            f"swept {level_name} ${level:g} but not reclaimed "
            f"(spot {reclaim_pct:+.3f}% vs line) -- breakdown still live, do not catch it"
        )

    # 3) Conviction: a stop-run is loud. No spike, no sweep.
    vol = _f(signal, "vol_mult") or 0.0
    if vol < SWEEP_MIN_VOL_MULT:
        return _stand_down(
            f"reclaimed {level_name} but volume {vol:.1f}x < {SWEEP_MIN_VOL_MULT}x "
            "-- no stop-run signature"
        )

    # 4) Room back to the magnet -- a reversion with nowhere to go is not a trade.
    magnet = _magnet(signal)
    room_pct = abs(spot - magnet) / spot * 100.0 if magnet else None
    if room_pct is not None and room_pct < SWEEP_MIN_ROOM_PCT:
        return _stand_down(
            f"swept+reclaimed {level_name} but already at magnet ${magnet:g} "
            f"(room {room_pct:.2f}%) -- nothing to revert into"
        )

    # Conviction grade: a deeper poke bought back harder = cleaner trap.
    conviction = "HIGH" if (depth_pct >= 0.08 and vol >= 2.0) else "standard"

    tags = [
        f"swept {level_name} ${level:g} by {depth_pct:.3f}%",
        f"reclaimed (spot ${spot:g}, {reclaim_pct:+.3f}%)",
        f"vol {vol:.1f}x",
    ]
    if room_pct is not None:
        tags.append(f"room {room_pct:.2f}%->magnet ${magnet:g}")

    return {
        "detected": True,
        "reason": f"liquidity sweep {direction} at {level_name} ({conviction})",
        "side": direction,
        "right": right,
        "conviction": conviction,
        "level": level,
        "swept_to": extreme,
        "magnet": magnet,
        "tags": tags,
        "intent_hint": {
            "right": right,
            "contracts": 1,
            "target": magnet,
            "rationale": (
                f"SWEEP [{conviction}] failed {'breakdown' if long else 'breakout'} "
                f"{level_name} ${level:g} -> revert to magnet. 1 {right.upper()} contract. "
                + "; ".join(tags)
            ),
        },
    }
