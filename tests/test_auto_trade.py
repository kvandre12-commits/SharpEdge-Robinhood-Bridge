from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

# auto_trade.py lives at the repo root (outside the package), so make it
# importable without depending on unittest's top-level-dir heuristics.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import auto_trade  # noqa: E402

TRADE_SIGNAL = {
    "symbol": "SPY",
    "spot": 500.0,
    "gamma_regime": "negative",
    "setup_tag": "auto_trade_test",
}


def _run_main(argv: list[str]) -> str:
    buffer = io.StringIO()
    with mock.patch.object(sys, "argv", argv):
        with redirect_stdout(buffer):
            auto_trade.main()
    return buffer.getvalue()


class AutoTradeEntryTests(unittest.TestCase):
    def test_missing_signal_stands_down_and_writes_nothing(self) -> None:
        with (
            mock.patch.object(auto_trade, "load_signal", return_value={}),
            mock.patch.object(auto_trade, "write_artifact") as mock_write,
        ):
            output = _run_main(["auto_trade.py"])

        self.assertIn("No signal.json found", output)
        mock_write.assert_not_called()

    def test_stand_down_decision_writes_no_artifact(self) -> None:
        with (
            mock.patch.object(
                auto_trade, "load_signal", return_value={"symbol": "SPY", "spot": 0}
            ),
            mock.patch.object(auto_trade, "write_artifact") as mock_write,
        ):
            output = _run_main(["auto_trade.py"])

        self.assertIn("stand down", output.lower())
        mock_write.assert_not_called()

    def test_test_mode_builds_gated_artifact_and_never_submits(self) -> None:
        with (
            mock.patch.object(
                auto_trade, "load_signal", return_value=dict(TRADE_SIGNAL)
            ),
            mock.patch.object(
                auto_trade,
                "write_artifact",
                return_value=Path("/tmp/does-not-matter.json"),
            ) as mock_write,
        ):
            output = _run_main(["auto_trade.py", "--test"])

        mock_write.assert_called_once()
        result = mock_write.call_args.args[0]
        # The entry path stops at the operator gate: gated, never autonomously
        # submitted.
        self.assertEqual(result["status"], "awaiting_operator_confirm")
        self.assertEqual(result["route"], "chatgpt_delegate")
        self.assertEqual(result["approval_policy"], "operator_confirm_required")
        self.assertIn("AWAITING_OPERATOR_CONFIRM", output)


if __name__ == "__main__":
    unittest.main()
