"""Tests for the liquidity-sweep / failed-breakout detector.

Each test pins one gate so a failure names exactly what broke.
"""

from __future__ import annotations

import pytest

from sharpedge_robinhood_bridge.sweep_reclaim import (
    RECLAIM_MIN_PCT,
    SWEEP_MIN_VOL_MULT,
    detect_sweep_reclaim,
)


def _base_long() -> dict:
    """A clean support sweep: poked below the 600 put wall, bought back to 600.9."""
    return {
        "gamma_regime": "positive",
        "spot": 600.90,
        "put_wall": 600.0,
        "call_wall": 606.0,
        "session_low": 599.4,  # swept ~0.1% below support
        "session_high": 601.5,
        "vol_mult": 2.3,
        "pin": 603.0,  # ~0.35% of room to revert into
        "max_pain": 603.0,
    }


# ---- the happy path -------------------------------------------------------


def test_clean_support_sweep_is_detected_long():
    v = detect_sweep_reclaim(_base_long())
    assert v["detected"] is True
    assert v["side"] == "long"
    assert v["right"] == "call"
    assert v["level"] == 600.0
    assert v["magnet"] == 603.0
    assert v["intent_hint"]["right"] == "call"
    assert v["intent_hint"]["contracts"] == 1


def test_deep_poke_plus_big_volume_is_high_conviction():
    s = _base_long()
    s["session_low"] = 599.4  # 0.1% below -> >= 0.08 depth gate
    s["vol_mult"] = 2.5  # >= 2.0
    assert detect_sweep_reclaim(s)["conviction"] == "HIGH"


def test_shallow_poke_is_standard_conviction():
    s = _base_long()
    s["session_low"] = 599.85  # ~0.025% below -> passes sweep, below HIGH depth
    s["vol_mult"] = 1.6
    v = detect_sweep_reclaim(s)
    assert v["detected"] is True
    assert v["conviction"] == "standard"


# ---- the mirror -----------------------------------------------------------


def test_clean_resistance_sweep_is_detected_short():
    s = _base_long()
    # flip it: poke ABOVE the call wall and get rejected back under it
    s["spot"] = 605.1
    s["session_high"] = 606.6  # swept above 606 call wall
    s["session_low"] = 604.0
    s["pin"] = 603.0
    s["max_pain"] = 603.0
    v = detect_sweep_reclaim(s)
    assert v["detected"] is True
    assert v["side"] == "short"
    assert v["right"] == "put"
    assert v["level"] == 606.0


# ---- every guardrail that must stand it down ------------------------------


def test_negative_gamma_is_rejected_its_a_real_move():
    s = _base_long()
    s["gamma_regime"] = "negative"
    v = detect_sweep_reclaim(s)
    assert v["detected"] is False
    assert "regime" in v["reason"]


def test_no_sweep_when_low_never_broke_support():
    s = _base_long()
    s["session_low"] = 600.5  # never went below the wall
    v = detect_sweep_reclaim(s)
    assert v["detected"] is False
    assert "no sweep" in v["reason"]


def test_not_reclaimed_breakdown_still_live():
    s = _base_long()
    s["spot"] = 599.2  # swept and STILL below -> do not catch the knife
    v = detect_sweep_reclaim(s)
    assert v["detected"] is False
    assert "not reclaimed" in v["reason"] or "do not catch" in v["reason"]


def test_volume_below_threshold_is_not_a_stop_run():
    s = _base_long()
    s["vol_mult"] = SWEEP_MIN_VOL_MULT - 0.1
    v = detect_sweep_reclaim(s)
    assert v["detected"] is False
    assert "no stop-run signature" in v["reason"]


def test_no_room_to_magnet_is_not_a_trade():
    s = _base_long()
    s["pin"] = 600.95  # magnet basically at spot -> nothing to revert into
    s["max_pain"] = 600.95
    v = detect_sweep_reclaim(s)
    assert v["detected"] is False
    assert "nothing to revert" in v["reason"]


def test_missing_session_low_is_honest_not_silent():
    s = _base_long()
    del s["session_low"]
    del s["session_high"]
    v = detect_sweep_reclaim(s)
    assert v["detected"] is False
    assert "session_low" in v["reason"]  # tells us the exact enabler to add


def test_missing_spot_stands_down():
    s = _base_long()
    s["spot"] = 0
    assert detect_sweep_reclaim(s)["detected"] is False


def test_garbage_fields_do_not_crash_or_silently_zero():
    s = _base_long()
    s["vol_mult"] = "banana"  # must not become 0.0 silently in a way that trades
    v = detect_sweep_reclaim(s)
    assert v["detected"] is False  # garbage vol -> treated as 0 -> fails vol gate


def test_falls_back_to_balance_low_when_no_put_wall():
    s = _base_long()
    del s["put_wall"]
    s["balance_low"] = 600.0
    v = detect_sweep_reclaim(s)
    assert v["detected"] is True
    assert "balance low" in v["reason"]


@pytest.mark.parametrize("reclaim_margin", [0.0])
def test_reclaim_threshold_constant_is_wired(reclaim_margin):
    # guards against someone silently changing the reclaim gate meaning
    assert RECLAIM_MIN_PCT == reclaim_margin
