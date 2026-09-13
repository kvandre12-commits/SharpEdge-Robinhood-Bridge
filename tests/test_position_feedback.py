from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from sharpedge_robinhood_bridge.position_feedback import (
    DEFAULT_CONNECTOR_AUDIT_NAME,
    DEFAULT_LIVE_POSITIONS_NAME,
    load_position_feedback,
)


def _write(directory: Path, name: str, payload: object) -> Path:
    path = directory / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_raw(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


class PositionFeedbackTests(unittest.TestCase):
    def test_missing_audit_artifact_is_flagged_not_faked(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write(root, DEFAULT_LIVE_POSITIONS_NAME, {"option_positions": []})
            result = load_position_feedback(root, symbol="SPY")

        # Missing audit must be distinguishable from a present-but-empty one.
        self.assertFalse(result["audit_available"])
        self.assertTrue(result["positions_available"])
        self.assertEqual(result["connector_status"], "unknown")
        self.assertEqual(result["fill_status"], "unknown")
        self.assertEqual(result["broker_order_id"], "")

    def test_missing_positions_artifact_is_flagged_not_faked(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write(
                root,
                DEFAULT_CONNECTOR_AUDIT_NAME,
                {"connector_observation": {"connector_status": "drafted"}},
            )
            result = load_position_feedback(root, symbol="SPY")

        self.assertTrue(result["audit_available"])
        self.assertFalse(result["positions_available"])
        self.assertEqual(result["open_positions"], [])
        self.assertEqual(result["total_open_contracts"], 0)

    def test_valid_empty_positions_distinct_from_missing(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write(root, DEFAULT_LIVE_POSITIONS_NAME, {"option_positions": []})
            result = load_position_feedback(root, symbol="SPY")

        # Present-but-empty: available True, yet zero open positions.
        self.assertTrue(result["positions_available"])
        self.assertEqual(result["open_positions"], [])
        self.assertEqual(result["open_rights"], [])
        self.assertEqual(result["total_open_contracts"], 0)

    def test_valid_open_option_position_is_retained(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write(
                root,
                DEFAULT_LIVE_POSITIONS_NAME,
                {
                    "option_positions": [
                        {
                            "symbol": "SPY",
                            "right": "call",
                            "quantity": 1,
                            "status": "open",
                        }
                    ]
                },
            )
            result = load_position_feedback(root, symbol="SPY")

        self.assertTrue(result["positions_available"])
        self.assertEqual(len(result["open_positions"]), 1)
        position = result["open_positions"][0]
        self.assertEqual(position["symbol"], "SPY")
        self.assertEqual(position["right"], "call")
        self.assertEqual(position["quantity"], 1)
        self.assertEqual(result["open_rights"], ["call"])
        self.assertEqual(result["total_open_contracts"], 1)

    def test_malformed_json_and_non_dict_payload_fail_soft(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write_raw(root, DEFAULT_CONNECTOR_AUDIT_NAME, "{ this is not json")
            _write_raw(root, DEFAULT_LIVE_POSITIONS_NAME, "[]")  # valid JSON, not a dict
            # Must not raise on malformed / non-dict inputs.
            result = load_position_feedback(root, symbol="SPY")

        self.assertFalse(result["audit_available"])
        self.assertFalse(result["positions_available"])
        self.assertEqual(result["open_positions"], [])
        self.assertEqual(result["broker_order_id"], "")

    def test_opaque_broker_order_id_is_preserved_verbatim(self) -> None:
        opaque_id = "RH-8f3c1a2b-OPAQUE-9d7"
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write(
                root,
                DEFAULT_CONNECTOR_AUDIT_NAME,
                {
                    "connector_observation": {
                        "connector_status": "submitted",
                        "fill_status": "filled",
                        "broker_order_id": opaque_id,
                    }
                },
            )
            result = load_position_feedback(root, symbol="SPY")

        # The broker order id is only an opaque reconciliation handle: preserved
        # exactly, never parsed or reformatted.
        self.assertEqual(result["broker_order_id"], opaque_id)
        self.assertIsInstance(result["broker_order_id"], str)
        self.assertEqual(result["connector_status"], "submitted")
        self.assertEqual(result["fill_status"], "filled")


if __name__ == "__main__":
    unittest.main()
