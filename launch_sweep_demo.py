#!/usr/bin/env python3
"""LAUNCH PAD -- liquidity-sweep fade, running through the REAL decide() brain.

Run:  PYTHONPATH=src python launch_sweep_demo.py

Scenario A = your actual live signal.json  (honest read, whatever it is now).
Scenario B = a crafted 'they shoved it down to buy cheap' sweep day, so you can
watch the new gate actually fire a 1-contract call into the snap-back.

Nothing here submits. decide() stops at the operator-confirm gate by design.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict

from sharpedge_robinhood_bridge.trade_intent import decide

LIVE = os.path.expanduser("~/SharpEdge-System/outputs/signal.json")


def _sweep_day() -> dict:
    """Positive gamma. Price got driven ~0.1% below the 600 put wall on a volume
    spike, then bought right back to 600.9. Magnet (pin) sits at 603 = room to run."""
    return {
        "schema": "sharpedge.signal.v1",
        "symbol": "SPY",
        "gamma_regime": "positive",
        "spot": 600.90,
        "put_wall": 600.0,
        "call_wall": 606.0,
        "session_low": 599.40,   # the sweep: ran the stops under support
        "session_high": 601.80,
        "vol_mult": 2.4,          # the stop-run signature
        "pin": 603.0,
        "max_pain": 603.0,
        "vwap": 600.2,
        "vs_vwap": 0.12,
        "mom15": 0.08,
        "atm_strike": 601.0,
        "atm_iv": 0.12,
        "exp": "2026-12-31",
    }


def _countdown():
    for n in ("3", "2", "1", "IGNITION"):
        print(f"   {n} ...", flush=True)
        time.sleep(0.4)


def _render(title: str, signal: dict):
    print("\n" + "=" * 64)
    print(f"  {title}")
    print("=" * 64)
    print(
        f"  regime={signal.get('gamma_regime')}  spot={signal.get('spot')}  "
        f"put_wall={signal.get('put_wall')}  session_low={signal.get('session_low')}  "
        f"vol={signal.get('vol_mult')}  pin={signal.get('pin')}"
    )
    result = decide(signal)
    action = result["action"].upper()
    flare = " TRADE" if result["action"] == "trade" else " STAND DOWN"
    print(f"\n  {flare}  ->  {result['reason']}")
    intent = result.get("intent")
    if intent is not None:
        d = asdict(intent)
        leg = (d.get("option_legs") or [{}])[0]
        print(f"    side        : {d['side']} {d['quantity']}x {d['asset']}")
        print(f"    contract    : {leg.get('right')} {leg.get('strike')} exp {leg.get('expiry')}")
        print(f"    limit price : {d['limit_price']}")
        print(f"    rationale   : {d['rationale']}")
        print("\n    next stop   : Tier-C operator-confirm gate. No silent submit.")
    print("=" * 64)
    return result


def main():
    print(r"""
   _____ _    _ ___________________ _____  _    _  ______ ___________
  /  ___| |  | |  ___|  ___| ___ \_   _||  \ |  ||  ___|  _  | ___ \ 
  \ `--.| |  | | |__ | |__ | |_/ / | |  |   \|  || |__ | | | | |_/ /
   `--. \ |/\| |  __||  __||  __/  | |  | |\   ||  __|| | | |    /
  /\__/ /\  /\  / |___| |___| |     | |  | | \  || |___\ \_/ / |\ \
  \____/  \/  \/\____/\____/\_|     \_/  \_/  \_/\____/ \___/\_| \_|
        l i q u i d i t y   s w e e p   f a d e   ·   L A U N C H
""")
    _countdown()

    # A: live
    if os.path.exists(LIVE):
        try:
            live = json.load(open(LIVE))
            _render("SCENARIO A  ·  LIVE signal.json", live)
        except Exception as e:  # noqa: BLE001 - demo resilience only
            print(f"\n  (live signal unreadable: {e})")
    else:
        print(f"\n  (no live signal at {LIVE})")

    # B: crafted sweep day -> should fire
    res = _render("SCENARIO B  ·  crafted SWEEP day (drive-down-to-accumulate)", _sweep_day())

    print()
    if res["action"] == "trade":
        print("   Launch confirmed: the engine now SEES the stop-run and fades it.")
    else:
        print(f"    Expected a trade on the sweep day, got: {res['reason']}")


if __name__ == "__main__":
    main()
