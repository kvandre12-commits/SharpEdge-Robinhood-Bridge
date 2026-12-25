from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from sharpedge_robinhood_bridge.watch import watch_decide
from sharpedge_robinhood_bridge.watch_html import render_html


class RenderHtmlTests(unittest.TestCase):
    def _base_kwargs(self) -> dict:
        return {
            "signal": {"spot": 100.0, "gamma_regime": "negative", "vol_mult": 2.0},
            "decision": {"action": "trade", "reason": "confirmed bullish runner"},
            "age": 12.0,
            "changed": True,
            "cycle": 3,
            "flips": 1,
            "history": [{"cycle": 3, "action": "trade", "age": 12.0}],
            "refresh_seconds": 5.0,
            "stale_after": 120.0,
            "updated_at": "11:22:33",
        }

    def test_contains_verdict_and_refresh(self) -> None:
        html = render_html(**self._base_kwargs())
        self.assertIn("<!doctype html>", html)
        self.assertIn('http-equiv="refresh"', html)
        self.assertIn("TRADE", html)
        self.assertIn("confirmed bullish runner", html)
        self.assertIn("FLIP", html)

    def test_stale_warning_shown(self) -> None:
        kwargs = self._base_kwargs()
        kwargs["age"] = 500.0
        html = render_html(**kwargs)
        self.assertIn("STALE", html)
        self.assertIn("stale", html.lower())

    def test_reason_is_html_escaped(self) -> None:
        kwargs = self._base_kwargs()
        kwargs["decision"] = {"action": "stand_down", "reason": "a < b & c"}
        html = render_html(**kwargs)
        self.assertIn("a &lt; b &amp; c", html)
        self.assertNotIn("a < b & c", html)


class WatchWritesHtmlTests(unittest.TestCase):
    def test_html_file_written_each_cycle(self) -> None:
        with TemporaryDirectory() as tmp:
            sig = Path(tmp) / "signal.json"
            sig.write_text(
                json.dumps(
                    {
                        "symbol": "SPY",
                        "spot": 100.0,
                        "gamma_regime": "positive",
                        "ts": datetime.now(UTC).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            html_out = Path(tmp) / "sub" / "decide_watch.html"
            watch_decide(
                signal_path=sig,
                iterations=1,
                printer=lambda _s: None,
                sleeper=lambda _s: None,
                html_path=html_out,
            )
            self.assertTrue(html_out.exists())
            self.assertIn("decide()", html_out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
