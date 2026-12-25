from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from sharpedge_robinhood_bridge.watch import (
    STALE_AFTER_SECONDS,
    WatchState,
    render_verdict,
    signal_age_seconds,
    watch_decide,
)


class SignalAgeTests(unittest.TestCase):
    def test_none_when_no_ts(self) -> None:
        self.assertIsNone(signal_age_seconds({}))

    def test_none_when_unparseable(self) -> None:
        self.assertIsNone(signal_age_seconds({"ts": "not-a-date"}))

    def test_age_from_tz_aware_ts(self) -> None:
        fixed = datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC)
        ts = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC).isoformat()
        age = signal_age_seconds({"ts": ts}, now=lambda tz=None: fixed)
        self.assertAlmostEqual(age, 30.0, places=3)


class WatchStateTests(unittest.TestCase):
    def test_first_cycle_never_flips(self) -> None:
        state = WatchState()
        changed = state.observe({"action": "stand_down", "reason": "a"}, age=1.0)
        self.assertFalse(changed)
        self.assertEqual(state.flips, 0)
        self.assertEqual(state.cycle, 1)

    def test_flip_on_reason_change(self) -> None:
        state = WatchState()
        state.observe({"action": "stand_down", "reason": "a"}, age=1.0)
        changed = state.observe({"action": "stand_down", "reason": "b"}, age=1.0)
        self.assertTrue(changed)
        self.assertEqual(state.flips, 1)

    def test_no_flip_when_identical(self) -> None:
        state = WatchState()
        state.observe({"action": "trade", "reason": "go"}, age=1.0)
        changed = state.observe({"action": "trade", "reason": "go"}, age=1.0)
        self.assertFalse(changed)
        self.assertEqual(state.flips, 0)

    def test_history_capped(self) -> None:
        state = WatchState()
        for i in range(60):
            state.observe({"action": "stand_down", "reason": str(i)}, age=1.0)
        self.assertLessEqual(len(state.history), 50)


class RenderTests(unittest.TestCase):
    def test_flip_marker_present_when_changed(self) -> None:
        line = render_verdict({"action": "trade", "reason": "go"}, changed=True)
        self.assertIn("FLIP", line)
        self.assertIn("TRADE", line)

    def test_no_flip_marker_when_unchanged(self) -> None:
        line = render_verdict({"action": "stand_down", "reason": "x"}, changed=False)
        self.assertNotIn("FLIP", line)


class WatchDecideLoopTests(unittest.TestCase):
    def _write_signal(self, path: Path, *, ts: str, extra: dict | None = None) -> None:
        payload = {"symbol": "SPY", "spot": 100.0, "gamma_regime": "positive", "ts": ts}
        payload.update(extra or {})
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_bounded_loop_runs_and_sleeps_between_cycles(self) -> None:
        lines: list[str] = []
        sleeps: list[float] = []
        with TemporaryDirectory() as tmp:
            sig = Path(tmp) / "signal.json"
            self._write_signal(sig, ts=datetime.now(UTC).isoformat())
            state = watch_decide(
                signal_path=sig,
                interval=3.0,
                iterations=3,
                printer=lines.append,
                sleeper=sleeps.append,
            )
        self.assertEqual(state.cycle, 3)
        # sleeps happen between cycles only -> one fewer than iterations.
        self.assertEqual(sleeps, [3.0, 3.0])
        self.assertTrue(any("cycle 3" in ln for ln in lines))

    def test_stale_signal_is_flagged(self) -> None:
        lines: list[str] = []
        old = datetime.now(UTC) - timedelta(seconds=STALE_AFTER_SECONDS + 60)
        with TemporaryDirectory() as tmp:
            sig = Path(tmp) / "signal.json"
            self._write_signal(sig, ts=old.isoformat())
            watch_decide(
                signal_path=sig,
                iterations=1,
                printer=lines.append,
                sleeper=lambda _s: None,
            )
        joined = "\n".join(lines)
        self.assertIn("STALE", joined)
        self.assertIn("stale", joined.lower())


if __name__ == "__main__":
    unittest.main()
