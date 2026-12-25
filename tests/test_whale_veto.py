from __future__ import annotations

import unittest

from sharpedge_robinhood_bridge.whale_context import WhaleContext
from sharpedge_robinhood_bridge.whale_veto import apply_whale_veto


class WhaleVetoTests(unittest.TestCase):
    def test_stand_down_passes_through_untouched(self) -> None:
        decision = {"action": "stand_down", "reason": "nothing to see", "intent": None}
        whale = WhaleContext(True, True, "fresh", conviction_score=5.0, bias="bearish")
        result = apply_whale_veto(
            decision, right="call", signal={"symbol": "SPY"}, whale=whale
        )
        self.assertEqual(result, decision)

    def test_trade_vetoed_when_whale_strongly_opposes(self) -> None:
        decision = {"action": "trade", "reason": "confirmed bullish runner", "intent": {}}
        whale = WhaleContext(
            True, True, "fresh", conviction_score=15.0, bias="bearish", label="Strong Bearish"
        )
        result = apply_whale_veto(
            decision, right="call", signal={"symbol": "SPY"}, whale=whale
        )
        self.assertEqual(result["action"], "stand_down")
        self.assertIsNone(result["intent"])
        self.assertIn("whale flow strongly opposes", result["reason"])
        self.assertIn("whale_context", result)

    def test_trade_survives_when_whale_agrees(self) -> None:
        decision = {"action": "trade", "reason": "confirmed bullish runner", "intent": {}}
        whale = WhaleContext(True, True, "fresh", conviction_score=80.0, bias="bullish")
        result = apply_whale_veto(
            decision, right="call", signal={"symbol": "SPY"}, whale=whale
        )
        self.assertEqual(result, decision)

    def test_trade_survives_when_whale_unavailable(self) -> None:
        decision = {"action": "trade", "reason": "confirmed bullish runner", "intent": {}}
        whale = WhaleContext(False, False, "no artifact")
        result = apply_whale_veto(
            decision, right="call", signal={"symbol": "SPY"}, whale=whale
        )
        self.assertEqual(result, decision)

    def test_trade_survives_when_whale_stale(self) -> None:
        decision = {"action": "trade", "reason": "confirmed bullish runner", "intent": {}}
        whale = WhaleContext(True, False, "stale", conviction_score=5.0, bias="bearish")
        result = apply_whale_veto(
            decision, right="call", signal={"symbol": "SPY"}, whale=whale
        )
        self.assertEqual(result, decision)


if __name__ == "__main__":
    unittest.main()
