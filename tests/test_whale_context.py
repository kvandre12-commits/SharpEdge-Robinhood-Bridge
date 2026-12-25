from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from sharpedge_robinhood_bridge.whale_context import WhaleContext, load_whale_context


def _write(tmp: Path, **fields) -> Path:
    p = tmp / "whale_conviction_latest.json"
    base = {
        "ticker": "SPY",
        "conviction_score": 20.0,
        "bias": "bearish",
        "label": "Strong Bearish",
        "generated_at": datetime.now(UTC).isoformat(),
    }
    base.update(fields)
    p.write_text(json.dumps(base), encoding="utf-8")
    return p


class WhaleLoaderTests(unittest.TestCase):
    def test_missing_file_unavailable(self) -> None:
        ctx = load_whale_context(Path("/no/such/whale.json"))
        self.assertFalse(ctx.available)
        self.assertFalse(ctx.fresh)

    def test_wrong_symbol_unavailable(self) -> None:
        with TemporaryDirectory() as d:
            p = _write(Path(d), ticker="WMT")
            ctx = load_whale_context(p, symbol="SPY")
        self.assertFalse(ctx.available)

    def test_fresh_row_parsed(self) -> None:
        with TemporaryDirectory() as d:
            p = _write(Path(d))
            ctx = load_whale_context(p, symbol="SPY", max_age_minutes=30)
        self.assertTrue(ctx.available)
        self.assertTrue(ctx.fresh)
        self.assertEqual(ctx.conviction_score, 20.0)
        self.assertEqual(ctx.bias, "bearish")

    def test_stale_row_not_fresh(self) -> None:
        with TemporaryDirectory() as d:
            old = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
            p = _write(Path(d), generated_at=old)
            ctx = load_whale_context(
                p, symbol="SPY", max_age_minutes=30, now=datetime(2026, 1, 2, tzinfo=UTC)
            )
        self.assertTrue(ctx.available)
        self.assertFalse(ctx.fresh)
        self.assertIn("STALE", ctx.note)

    def test_unreadable_artifact_fails_soft(self) -> None:
        with TemporaryDirectory() as d:
            p = Path(d) / "whale_conviction_latest.json"
            p.write_text("not json", encoding="utf-8")
            ctx = load_whale_context(p, symbol="SPY")
        self.assertFalse(ctx.available)


class StronglyOpposesTests(unittest.TestCase):
    def test_fresh_strong_bearish_opposes_call(self) -> None:
        ctx = WhaleContext(True, True, "fresh", conviction_score=20.0, bias="bearish")
        self.assertTrue(ctx.strongly_opposes("call"))
        self.assertFalse(ctx.strongly_opposes("put"))

    def test_fresh_strong_bullish_opposes_put(self) -> None:
        ctx = WhaleContext(True, True, "fresh", conviction_score=85.0, bias="bullish")
        self.assertTrue(ctx.strongly_opposes("put"))
        self.assertFalse(ctx.strongly_opposes("call"))

    def test_neutral_score_never_opposes(self) -> None:
        ctx = WhaleContext(True, True, "fresh", conviction_score=50.0, bias="neutral")
        self.assertFalse(ctx.strongly_opposes("call"))
        self.assertFalse(ctx.strongly_opposes("put"))

    def test_stale_never_opposes_even_if_strong(self) -> None:
        ctx = WhaleContext(True, False, "stale", conviction_score=10.0, bias="bearish")
        self.assertFalse(ctx.strongly_opposes("call"))

    def test_unavailable_never_opposes(self) -> None:
        ctx = WhaleContext(False, False, "missing")
        self.assertFalse(ctx.strongly_opposes("call"))


if __name__ == "__main__":
    unittest.main()
