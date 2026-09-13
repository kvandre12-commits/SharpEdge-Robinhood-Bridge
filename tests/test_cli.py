from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from sharpedge_robinhood_bridge.cli import main

TRADE_SIGNAL = {
    "symbol": "SPY",
    "spot": 500.0,
    "gamma_regime": "negative",
    "setup_tag": "cli_test",
}
STAND_DOWN_SIGNAL = {"symbol": "SPY", "spot": 0}


def _write_signal(directory: Path, payload: dict) -> Path:
    path = directory / "signal.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _run_cli(argv: list[str]) -> dict:
    buffer = io.StringIO()
    with mock.patch("sys.argv", ["sharpedge-robinhood-bridge", *argv]):
        with redirect_stdout(buffer):
            main()
    return json.loads(buffer.getvalue())


class SignalPlanCliTests(unittest.TestCase):
    def test_signal_plan_test_mode_prints_gated_handoff(self) -> None:
        with TemporaryDirectory() as temp_dir:
            signal_path = _write_signal(Path(temp_dir), TRADE_SIGNAL)
            payload = _run_cli(["signal-plan", "--signal", str(signal_path), "--test"])

        self.assertEqual(
            payload["schema"], "sharpedge.robinhood_execution_handoff.v1"
        )
        self.assertEqual(payload["decision"]["action"], "trade")
        self.assertTrue(payload["decision"]["test_mode"])
        self.assertEqual(payload["command_plan"]["route"], "chatgpt_delegate")
        self.assertEqual(
            payload["command_plan"]["approval_policy"],
            "operator_confirm_required",
        )
        self.assertTrue(payload["operator_gate"]["required"])

    def test_signal_plan_stand_down_keeps_connector_payload_empty(self) -> None:
        with TemporaryDirectory() as temp_dir:
            signal_path = _write_signal(Path(temp_dir), STAND_DOWN_SIGNAL)
            payload = _run_cli(["signal-plan", "--signal", str(signal_path)])

        self.assertEqual(payload["decision"]["action"], "stand_down")
        self.assertFalse(payload["operator_gate"]["required"])
        self.assertEqual(payload["delegation"]["broker_payload"], {})


class SignalHandoffCliTests(unittest.TestCase):
    def test_signal_handoff_writes_artifact_under_out_dir(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            signal_path = _write_signal(root, TRADE_SIGNAL)
            out_dir = root / "artifacts"
            payload = _run_cli(
                [
                    "signal-handoff",
                    "--signal",
                    str(signal_path),
                    "--out-dir",
                    str(out_dir),
                    "--test",
                ]
            )
            artifact_path = Path(payload["artifact_path"])

            self.assertEqual(payload["status"], "written")
            self.assertEqual(
                payload["schema"], "sharpedge.robinhood_execution_handoff.v1"
            )
            # Artifact must land under the caller-provided out-dir, never a
            # default user path.
            self.assertEqual(artifact_path.parent, out_dir)
            self.assertTrue(artifact_path.is_file())


if __name__ == "__main__":
    unittest.main()
