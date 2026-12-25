"""1DTE credit-spread snapshot + overnight slash bucketing.

The play: at the cash close, snapshot SPY's 1DTE option chain and build every
call-credit and put-credit vertical in a configurable OTM range. A credit
spread's value is the net credit / cost-to-close::

    value = short_leg_mark - long_leg_mark

You *sold* that spread for ``value`` at the close. When tomorrow opens you read
the chain again and see what it now costs to buy the spread back. The overnight
"slash" is how much cheaper it got::

    slash_pct = (close_value - open_value) / close_value * 100

A spread that decayed to 10% of what you sold it for slashed ~90% -- pure
theta/IV-crush profit for the credit seller. Those get promoted into buckets
keyed on how hard they got slashed (default 90 / 75 / 45).

This module owns pure snapshot/valuation/diff logic. It does NOT fetch the chain
-- feed it whatever chain JSON the MCP read (or a manual dump) produces. See the
``CHAIN_SHAPE`` docstring below for the expected input.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STORE_DIR = "outputs"
SNAPSHOT_STORE = "credit_spread_snapshots.json"
BUCKET_STORE = "credit_spread_buckets.json"
SNAPSHOT_SCHEMA = "credit_spread_snapshots.v1"
BUCKET_SCHEMA = "credit_spread_buckets.v1"

DEFAULT_WIDTH = 1.0
DEFAULT_OTM_RANGE = 10.0
# Slash tiers as positive percentages: value dropped >= threshold overnight.
DEFAULT_BUCKET_THRESHOLDS = (90.0, 75.0, 45.0)

# Expected chain payload shape (a "snapshot" of one expiration):
#   {
#     "symbol": "SPY",
#     "expiration": "2025-06-20",   # the 1DTE expiry
#     "spot": 594.12,
#     "captured_at": "2025-06-19T20:00:00Z",   # optional ISO timestamp
#     "options": [
#       {"strike": 593, "right": "put",  "bid": 1.20, "ask": 1.24},
#       {"strike": 596, "right": "call", "bid": 0.90, "ask": 0.94},
#       ...
#     ]
#   }
# Each option may supply "bid"/"ask" (mark = midpoint) or a direct "mark"/"price".
CHAIN_SHAPE = "sharpedge.credit_spread.chain.v1"


# --------------------------------------------------------------------------- #
# store helpers
# --------------------------------------------------------------------------- #
def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _store_path(name: str, base_dir: Path | None = None) -> Path:
    root = Path(base_dir) if base_dir is not None else Path.cwd()
    return root / STORE_DIR / name


def _load_snapshots(base_dir: Path | None = None) -> dict[str, Any]:
    path = _store_path(SNAPSHOT_STORE, base_dir)
    default = {"schema_version": SNAPSHOT_SCHEMA, "snapshots": {}}
    if not path.exists():
        return default
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default
    if not isinstance(payload, dict) or not isinstance(
        payload.get("snapshots"), dict
    ):
        return default
    return {
        "schema_version": payload.get("schema_version", SNAPSHOT_SCHEMA),
        "snapshots": payload["snapshots"],
    }


def _save_json(payload: dict[str, Any], name: str, base_dir: Path | None = None) -> Path:
    path = _store_path(name, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# chain parsing + valuation
# --------------------------------------------------------------------------- #
def _coerce_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _option_mark(option: dict[str, Any]) -> float | None:
    """Midpoint of bid/ask, else an explicit mark/price. None if unusable."""
    bid = _coerce_float(option.get("bid"))
    ask = _coerce_float(option.get("ask"))
    if bid is not None and ask is not None and bid >= 0 and ask >= 0:
        return round((bid + ask) / 2.0, 4)
    direct = _coerce_float(option.get("mark"))
    if direct is None:
        direct = _coerce_float(option.get("price"))
    if direct is not None and direct >= 0:
        return round(direct, 4)
    return None


def _index_chain(options: list[Any]) -> dict[tuple[str, float], float]:
    """Map (right, strike) -> mark for every priced contract in the chain."""
    index: dict[tuple[str, float], float] = {}
    for option in options:
        if not isinstance(option, dict):
            continue
        right = str(option.get("right") or option.get("type") or "").strip().lower()
        if right in ("c", "calls"):
            right = "call"
        elif right in ("p", "puts"):
            right = "put"
        if right not in ("call", "put"):
            continue
        strike = _coerce_float(option.get("strike"))
        mark = _option_mark(option)
        if strike is None or mark is None:
            continue
        index[(right, round(strike, 4))] = mark
    return index


def _spread_key(right: str, short_strike: float, long_strike: float) -> str:
    return f"{right}_{short_strike:g}_{long_strike:g}"


def build_spread_universe(
    chain: dict[str, Any],
    *,
    width: float = DEFAULT_WIDTH,
    otm_range: float = DEFAULT_OTM_RANGE,
) -> list[dict[str, Any]]:
    """Build every OTM call/put credit vertical from a single chain snapshot.

    A put credit spread sells an OTM put and buys the put ``width`` lower.
    A call credit spread sells an OTM call and buys the call ``width`` higher.
    Only spreads with both legs priced in the chain are returned.
    """
    spot = _coerce_float(chain.get("spot"))
    if spot is None or spot <= 0:
        raise ValueError("chain requires a positive numeric 'spot'")
    if width <= 0:
        raise ValueError("width must be positive")
    if otm_range <= 0:
        raise ValueError("otm_range must be positive")

    options = chain.get("options")
    if not isinstance(options, list) or not options:
        raise ValueError("chain requires a non-empty 'options' list")

    index = _index_chain(options)
    spreads: list[dict[str, Any]] = []

    for (right, strike), short_mark in index.items():
        if right == "put":
            distance = spot - strike  # OTM puts sit below spot
            long_strike = round(strike - width, 4)
        else:
            distance = strike - spot  # OTM calls sit above spot
            long_strike = round(strike + width, 4)
        if distance <= 0 or distance > otm_range:
            continue
        long_mark = index.get((right, long_strike))
        if long_mark is None:
            continue
        value = round(short_mark - long_mark, 4)
        spreads.append(
            {
                "key": _spread_key(right, strike, long_strike),
                "right": right,
                "short_strike": strike,
                "long_strike": long_strike,
                "width": round(width, 4),
                "short_mark": short_mark,
                "long_mark": long_mark,
                "value": value,
                "otm_distance": round(distance, 4),
            }
        )

    spreads.sort(key=lambda s: (s["right"], s["short_strike"]))
    return spreads


def _resolve_chain(payload: dict[str, Any]) -> dict[str, Any]:
    chain = payload.get("chain")
    if isinstance(chain, dict):
        return chain
    if isinstance(payload.get("options"), list):
        return payload
    raise ValueError("payload requires a 'chain' object or top-level 'options' list")


def _resolve_label(chain: dict[str, Any], payload: dict[str, Any]) -> str:
    label = str(payload.get("label") or chain.get("expiration") or "").strip()
    if not label:
        raise ValueError("payload requires 'label' or chain 'expiration' to key the snapshot")
    return label


# --------------------------------------------------------------------------- #
# handlers (bridge custom-logic entry points)
# --------------------------------------------------------------------------- #
def snapshot_credit_spreads(
    payload: dict[str, Any], *, base_dir: Path | None = None
) -> dict[str, Any]:
    """Capture the close-side 1DTE credit-spread universe and store it."""
    chain = _resolve_chain(payload)
    width = float(payload.get("width") or DEFAULT_WIDTH)
    otm_range = float(payload.get("otm_range") or DEFAULT_OTM_RANGE)
    label = _resolve_label(chain, payload)

    spreads = build_spread_universe(chain, width=width, otm_range=otm_range)

    store = _load_snapshots(base_dir)
    snapshot = {
        "label": label,
        "symbol": str(chain.get("symbol") or "").upper(),
        "expiration": chain.get("expiration"),
        "spot": _coerce_float(chain.get("spot")),
        "captured_at": str(chain.get("captured_at") or _utc_now()),
        "stored_at": _utc_now(),
        "params": {"width": round(width, 4), "otm_range": round(otm_range, 4)},
        "spreads": spreads,
    }
    store["snapshots"][label] = snapshot
    path = _save_json(store, SNAPSHOT_STORE, base_dir)

    return {
        "status": "snapshotted",
        "storage_path": str(path),
        "label": label,
        "total_spreads": len(spreads),
        "put_credit_spreads": sum(1 for s in spreads if s["right"] == "put"),
        "call_credit_spreads": sum(1 for s in spreads if s["right"] == "call"),
        "notes": [
            "Stored the close-side credit-spread universe keyed by label.",
            "Spread value is short_mark - long_mark (net credit / cost-to-close).",
            "Re-run 'bucket_credit_spreads' with the open chain to score the overnight slash.",
        ],
    }


def _normalize_thresholds(raw: Any) -> tuple[float, ...]:
    if raw is None:
        return DEFAULT_BUCKET_THRESHOLDS
    if not isinstance(raw, (list, tuple)):
        raise ValueError("bucket_thresholds must be a list of percentages")
    values: list[float] = []
    for item in raw:
        number = _coerce_float(item)
        if number is None:
            raise ValueError("bucket_thresholds entries must be numeric")
        values.append(abs(number))  # accept -90 or 90; slash magnitude
    if not values:
        return DEFAULT_BUCKET_THRESHOLDS
    return tuple(sorted(set(values), reverse=True))


def _assign_bucket(slash_pct: float, thresholds: tuple[float, ...]) -> str | None:
    for threshold in thresholds:  # already sorted deepest-first
        if slash_pct >= threshold:
            return f"-{threshold:g}"
    return None


def bucket_credit_spreads(
    payload: dict[str, Any], *, base_dir: Path | None = None
) -> dict[str, Any]:
    """Score the open chain against a stored close snapshot and bucket the slashers."""
    chain = _resolve_chain(payload)
    label = _resolve_label(chain, payload)
    thresholds = _normalize_thresholds(payload.get("bucket_thresholds"))

    store = _load_snapshots(base_dir)
    close_snapshot = store["snapshots"].get(label)
    if close_snapshot is None:
        raise ValueError(
            f"no stored close snapshot for label '{label}'. "
            "Run 'snapshot_credit_spreads' at the close first."
        )

    options = chain.get("options")
    if not isinstance(options, list) or not options:
        raise ValueError("chain requires a non-empty 'options' list")
    # Re-price the EXACT spreads captured at close from the open marks. We never
    # re-filter by OTM range here -- an overnight spot drift must not make a
    # snapshotted spread silently disappear from the scoring.
    open_index = _index_chain(options)
    params = close_snapshot.get("params") or {}

    buckets: dict[str, list[dict[str, Any]]] = {f"-{t:g}": [] for t in thresholds}
    unbucketed = 0
    scored: list[dict[str, Any]] = []

    for close_spread in close_snapshot.get("spreads", []):
        right = str(close_spread.get("right") or "")
        short_strike = _coerce_float(close_spread.get("short_strike"))
        long_strike = _coerce_float(close_spread.get("long_strike"))
        close_value = _coerce_float(close_spread.get("value"))
        if short_strike is None or long_strike is None:
            continue
        short_mark = open_index.get((right, round(short_strike, 4)))
        long_mark = open_index.get((right, round(long_strike, 4)))
        if short_mark is None or long_mark is None:
            continue  # a leg is unpriced at open; cannot score it
        open_value = round(short_mark - long_mark, 4)
        key = close_spread.get("key")
        if close_value is None or close_value <= 0:
            continue
        slash_pct = round((close_value - open_value) / close_value * 100.0, 2)
        record = {
            "key": key,
            "right": close_spread.get("right"),
            "short_strike": close_spread.get("short_strike"),
            "long_strike": close_spread.get("long_strike"),
            "close_value": round(close_value, 4),
            "open_value": round(open_value, 4),
            "slash_pct": slash_pct,
        }
        scored.append(record)
        bucket = _assign_bucket(slash_pct, thresholds)
        if bucket is None:
            unbucketed += 1
        else:
            buckets[bucket].append(record)

    for records in buckets.values():
        records.sort(key=lambda r: r["slash_pct"], reverse=True)

    artifact = {
        "schema_version": BUCKET_SCHEMA,
        "label": label,
        "symbol": close_snapshot.get("symbol"),
        "expiration": close_snapshot.get("expiration"),
        "close_spot": close_snapshot.get("spot"),
        "open_spot": _coerce_float(chain.get("spot")),
        "scored_at": _utc_now(),
        "params": params,
        "thresholds": [f"-{t:g}" for t in thresholds],
        "buckets": buckets,
    }
    path = _save_json(artifact, BUCKET_STORE, base_dir)

    return {
        "status": "bucketed",
        "storage_path": str(path),
        "label": label,
        "params": params,
        "scored_spreads": len(scored),
        "bucket_counts": {name: len(records) for name, records in buckets.items()},
        "unbucketed": unbucketed,
        "buckets": buckets,
        "notes": [
            "Slash % = (close_value - open_value) / close_value * 100.",
            "A deeper slash means the credit spread got cheaper to buy back overnight.",
            "Buckets hold the promoted spreads sorted by slash magnitude.",
        ],
    }


__all__ = [
    "build_spread_universe",
    "snapshot_credit_spreads",
    "bucket_credit_spreads",
]
