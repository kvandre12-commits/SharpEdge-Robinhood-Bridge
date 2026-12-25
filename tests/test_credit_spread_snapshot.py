from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sharpedge_robinhood_bridge.credit_spread_snapshot import (
    build_spread_universe,
    bucket_credit_spreads,
    snapshot_credit_spreads,
)
from sharpedge_robinhood_bridge.executor import run_command


def _flat(strike: float, right: str, mark: float) -> dict:
    """Option with bid==ask so the midpoint equals ``mark`` exactly."""
    return {"strike": strike, "right": right, "bid": mark, "ask": mark}


def _close_chain() -> dict:
    return {
        "symbol": "SPY",
        "expiration": "2025-06-20",
        "spot": 594.0,
        "options": [
            _flat(593, "put", 1.00),
            _flat(592, "put", 0.60),
            _flat(591, "put", 0.30),
            _flat(590, "put", 0.10),
            _flat(595, "call", 0.90),
            _flat(596, "call", 0.50),
            _flat(597, "call", 0.20),
            _flat(598, "call", 0.05),
        ],
    }


def _open_chain() -> dict:
    return {
        "symbol": "SPY",
        "expiration": "2025-06-20",
        "spot": 594.5,
        "options": [
            _flat(593, "put", 0.22),
            _flat(592, "put", 0.10),
            _flat(591, "put", 0.04),
            _flat(590, "put", 0.01),
            _flat(595, "call", 0.05),
            _flat(596, "call", 0.02),
            _flat(597, "call", 0.01),
            _flat(598, "call", 0.00),
        ],
    }


class BuildSpreadUniverseTests(unittest.TestCase):
    def test_builds_both_sides_with_net_credit_value(self) -> None:
        spreads = build_spread_universe(_close_chain(), width=1.0, otm_range=3.0)
        by_key = {s["key"]: s for s in spreads}

        # Short 593P / long 592P => 1.00 - 0.60.
        self.assertAlmostEqual(by_key["put_593_592"]["value"], 0.40)
        # Short 595C / long 596C => 0.90 - 0.50.
        self.assertAlmostEqual(by_key["call_595_596"]["value"], 0.40)
        # 590 put is beyond otm_range as a short leg but usable as a long leg.
        self.assertNotIn("put_590_589", by_key)
        self.assertIn("put_591_590", by_key)

    def test_midpoint_from_bid_ask(self) -> None:
        chain = {
            "spot": 594.0,
            "options": [
                {"strike": 593, "right": "put", "bid": 0.98, "ask": 1.02},
                {"strike": 592, "right": "put", "bid": 0.58, "ask": 0.62},
            ],
        }
        spreads = build_spread_universe(chain, width=1.0, otm_range=3.0)
        self.assertAlmostEqual(spreads[0]["value"], 0.40)

    def test_rejects_bad_chain(self) -> None:
        with self.assertRaises(ValueError):
            build_spread_universe({"options": []}, width=1.0, otm_range=3.0)
        with self.assertRaises(ValueError):
            build_spread_universe({"spot": 0, "options": [1]}, width=1.0, otm_range=3.0)


class SnapshotAndBucketTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_snapshot_then_bucket_promotes_by_slash(self) -> None:
        snap = snapshot_credit_spreads(
            {"chain": _close_chain(), "width": 1.0, "otm_range": 3.0},
            base_dir=self.base,
        )
        self.assertEqual(snap["status"], "snapshotted")
        self.assertEqual(snap["total_spreads"], 6)
        self.assertEqual(snap["put_credit_spreads"], 3)
        self.assertEqual(snap["call_credit_spreads"], 3)

        result = bucket_credit_spreads(
            {"chain": _open_chain()}, base_dir=self.base
        )
        self.assertEqual(result["status"], "bucketed")
        self.assertEqual(result["scored_spreads"], 6)
        self.assertEqual(result["unbucketed"], 0)

        buckets = result["buckets"]
        keys = {name: {r["key"] for r in recs} for name, recs in buckets.items()}
        self.assertEqual(
            keys["-90"], {"call_595_596", "call_596_597", "call_597_598"}
        )
        self.assertEqual(keys["-75"], {"put_592_591", "put_591_590"})
        self.assertEqual(keys["-45"], {"put_593_592"})

    def test_bucket_reuses_close_params_and_sorts_deepest_first(self) -> None:
        snapshot_credit_spreads(
            {"chain": _close_chain(), "width": 1.0, "otm_range": 3.0},
            base_dir=self.base,
        )
        # No width/otm_range passed -> must reuse the stored close params.
        result = bucket_credit_spreads(
            {"chain": _open_chain(), "label": "2025-06-20"}, base_dir=self.base
        )
        self.assertEqual(result["params"]["width"], 1.0)
        self.assertEqual(result["params"]["otm_range"], 3.0)
        hot = result["buckets"]["-90"]
        slashes = [r["slash_pct"] for r in hot]
        self.assertEqual(slashes, sorted(slashes, reverse=True))

    def test_bucket_without_snapshot_raises(self) -> None:
        with self.assertRaises(ValueError):
            bucket_credit_spreads({"chain": _open_chain()}, base_dir=self.base)

    def test_custom_thresholds_accept_signed_values(self) -> None:
        snapshot_credit_spreads(
            {"chain": _close_chain(), "width": 1.0, "otm_range": 3.0},
            base_dir=self.base,
        )
        result = bucket_credit_spreads(
            {"chain": _open_chain(), "bucket_thresholds": [-95, -50]},
            base_dir=self.base,
        )
        self.assertEqual(set(result["bucket_counts"]), {"-95", "-50"})


class ExecutorWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_run_command_routes_snapshot_and_bucket(self) -> None:
        snap = run_command(
            "snapshot_credit_spreads",
            {"chain": _close_chain(), "width": 1.0, "otm_range": 3.0},
            base_dir=self.base,
        )
        self.assertTrue(snap.executed)
        self.assertEqual(snap.route, "custom_logic_local")
        self.assertEqual(snap.result["status"], "snapshotted")

        bucketed = run_command(
            "credit_spread_buckets",  # alias
            {"chain": _open_chain()},
            base_dir=self.base,
        )
        self.assertTrue(bucketed.executed)
        self.assertEqual(bucketed.result["status"], "bucketed")

        artifact = self.base / "outputs" / "credit_spread_buckets.json"
        payload = json.loads(artifact.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], "credit_spread_buckets.v1")


if __name__ == "__main__":
    unittest.main()
