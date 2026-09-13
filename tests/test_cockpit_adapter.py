from __future__ import annotations

import json
import unittest

from pathlib import Path
from tempfile import TemporaryDirectory

from sharpedge_robinhood_bridge.cockpit_adapter import (
    plan_signal_handoff,
    write_handoff_artifact,
)


def _write_signal(directory: Path, payload: dict) -> Path:
    path = directory / "signal.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_connector_audit(directory: Path, payload: dict) -> Path:
    path = directory / "chatgpt_robinhood_connector_audit.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_live_positions(directory: Path, payload: dict) -> Path:
    path = directory / "robinhood_live_positions.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class CockpitAdapterTests(unittest.TestCase):
    def test_trade_signal_builds_approval_gated_handoff(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "setup_tag": "runner_test",
            "trade_permission": {"trade_gate": "pass", "trade_permission_score": 88},
        }
        with TemporaryDirectory() as temp_dir:
            signal_path = _write_signal(Path(temp_dir), signal)
            handoff = plan_signal_handoff(signal_path, test=True)

        self.assertEqual(handoff["schema"], "sharpedge.robinhood_execution_handoff.v1")
        self.assertEqual(handoff["decision"]["action"], "trade")
        self.assertTrue(handoff["decision"]["test_mode"])
        self.assertEqual(handoff["command_plan"]["route"], "chatgpt_delegate")
        self.assertEqual(
            handoff["command_plan"]["approval_policy"],
            "operator_confirm_required",
        )
        self.assertTrue(handoff["operator_gate"]["required"])
        self.assertEqual(handoff["delegation"]["task_type"], "order_submit")
        self.assertEqual(handoff["delegation"]["broker_payload"]["symbol"], "SPY")
        self.assertEqual(
            handoff["delegation"]["broker_payload"]["payload_contracts"]["schema"],
            "sharpedge.connector_payload_contracts.v1",
        )
        self.assertEqual(handoff["signal_summary"]["trade_gate"], "pass")
        self.assertIsNotNone(handoff["trade_intent"])
        self.assertIsNotNone(handoff["risk"])

    def test_stand_down_signal_keeps_connector_payload_empty(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "positive",
            "call_wall": 510.0,
            "put_wall": 490.0,
            "trade_permission": {"trade_gate": "hold"},
        }
        with TemporaryDirectory() as temp_dir:
            signal_path = _write_signal(Path(temp_dir), signal)
            handoff = plan_signal_handoff(signal_path)

        self.assertEqual(handoff["decision"]["action"], "stand_down")
        self.assertEqual(handoff["command_plan"]["status"], "stand_down")
        self.assertFalse(handoff["operator_gate"]["required"])
        self.assertEqual(handoff["delegation"]["broker_payload"], {})
        self.assertEqual(handoff["delegation"]["task_type"], "other")
        self.assertIsNone(handoff["trade_intent"])
        self.assertIsNone(handoff["risk"])

    def test_edge_token_close_handoff_builds_sell_close_payload(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "trade_permission": {"trade_gate": "pass", "trade_permission_score": 88},
            "edge_token_position": {
                "suggested_action": "close_position",
                "action_reason": "edge token cleared; close the single-contract position.",
                "recommended_actions": ["close_position"],
                "closing_token": {"side": "CALLS", "token_id": "old-call"},
            },
        }
        with TemporaryDirectory() as temp_dir:
            signal_path = _write_signal(Path(temp_dir), signal)
            handoff = plan_signal_handoff(signal_path)

        self.assertEqual(handoff["decision"]["decision_source"], "edge_token_position")
        self.assertEqual(handoff["decision"]["lifecycle_action"], "close")
        self.assertEqual(handoff["command_plan"]["status"], "awaiting_operator_confirm")
        self.assertEqual(handoff["delegation"]["broker_payload"]["side"], "sell")
        self.assertEqual(
            handoff["delegation"]["broker_payload"]["option_legs"][0]["action"],
            "sell_to_close",
        )
        self.assertEqual(
            handoff["workflow_state"]["suggested_state_key"], "order_review"
        )

    def test_edge_token_rotation_handoff_builds_multi_step_payload(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "trade_permission": {
                "trade_gate": "pass",
                "trade_permission_score": 88,
                "setup_conviction": {"setup_gate": "ACTIONABLE"},
            },
            "edge_token_position": {
                "suggested_action": "flip_to_put",
                "action_reason": "rotate the single contract into the new PUTS token.",
                "recommended_actions": ["close_position", "enter_put"],
                "closing_token": {"side": "CALLS", "token_id": "old-call"},
                "current_token": {"side": "PUTS", "token_id": "new-put"},
            },
        }
        with TemporaryDirectory() as temp_dir:
            signal_path = _write_signal(Path(temp_dir), signal)
            handoff = plan_signal_handoff(signal_path)

        payload = handoff["delegation"]["broker_payload"]
        self.assertEqual(handoff["decision"]["lifecycle_action"], "rotate")
        self.assertEqual(payload["execution_mode"], "close_then_open")
        self.assertEqual(len(payload["steps"]), 2)
        self.assertEqual(payload["steps"][0]["position_effect"], "close")
        self.assertEqual(payload["steps"][1]["position_effect"], "open")
        self.assertEqual(
            payload["recommended_actions"], ["close_position", "enter_put"]
        )

    def test_matching_filled_entry_feedback_suppresses_duplicate_entry(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "trade_permission": {"trade_gate": "pass", "trade_permission_score": 88},
            "edge_token_position": {
                "suggested_action": "enter_put",
                "action_reason": "new PUTS edge token is active; buy one contract.",
                "recommended_actions": ["enter_put"],
                "current_token": {"side": "PUTS", "token_id": "new-put"},
            },
        }
        audit = {
            "requested_action": {
                "task_type": "order_submit",
                "symbol": "SPY",
                "broker_payload": {
                    "symbol": "SPY",
                    "asset": "option",
                    "side": "buy",
                    "position_effect": "open",
                    "option_legs": [{"right": "put", "action": "buy_to_open"}],
                },
            },
            "connector_observation": {
                "connector_status": "filled",
                "fill_status": "filled",
                "summary": "Filled the SPY put entry.",
            },
        }
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            signal_path = _write_signal(root, signal)
            _write_connector_audit(root, audit)
            handoff = plan_signal_handoff(signal_path)

        self.assertEqual(handoff["decision"]["decision_source"], "broker_feedback")
        self.assertEqual(handoff["decision"]["lifecycle_action"], "hold")
        self.assertEqual(handoff["command_plan"]["status"], "stand_down")
        self.assertFalse(handoff["operator_gate"]["required"])
        self.assertTrue(handoff["broker_feedback"]["audit_available"])

    def test_submitted_entry_feedback_suppresses_duplicate_reissue(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "trade_permission": {"trade_gate": "pass", "trade_permission_score": 88},
            "edge_token_position": {
                "suggested_action": "enter_call",
                "action_reason": "new CALLS edge token is active; buy one contract.",
                "recommended_actions": ["enter_call"],
                "current_token": {"side": "CALLS", "token_id": "new-call"},
            },
        }
        audit = {
            "requested_action": {
                "task_type": "order_submit",
                "symbol": "SPY",
                "broker_payload": {
                    "symbol": "SPY",
                    "asset": "option",
                    "side": "buy",
                    "position_effect": "open",
                    "option_legs": [{"right": "call", "action": "buy_to_open"}],
                },
            },
            "connector_observation": {
                "connector_status": "submitted",
                "fill_status": "submitted_unfilled",
                "summary": "Order is working.",
            },
        }
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            signal_path = _write_signal(root, signal)
            _write_connector_audit(root, audit)
            handoff = plan_signal_handoff(signal_path)

        self.assertEqual(handoff["decision"]["decision_source"], "broker_feedback")
        self.assertEqual(handoff["decision"]["lifecycle_action"], "await_broker_fill")
        self.assertEqual(handoff["command_plan"]["status"], "stand_down")
        self.assertEqual(handoff["delegation"]["task_type"], "other")

    def test_live_positions_snapshot_suppresses_duplicate_entry_without_audit(
        self,
    ) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "trade_permission": {"trade_gate": "pass", "trade_permission_score": 88},
            "edge_token_position": {
                "suggested_action": "enter_put",
                "action_reason": "new PUTS edge token is active; buy one contract.",
                "recommended_actions": ["enter_put"],
                "current_token": {"side": "PUTS", "token_id": "new-put"},
            },
        }
        positions = {
            "option_positions": [
                {
                    "symbol": "SPY",
                    "right": "put",
                    "quantity": 1,
                    "status": "open",
                }
            ]
        }
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            signal_path = _write_signal(root, signal)
            _write_live_positions(root, positions)
            handoff = plan_signal_handoff(signal_path)

        self.assertEqual(handoff["decision"]["decision_source"], "broker_feedback")
        self.assertEqual(handoff["decision"]["lifecycle_action"], "hold")
        self.assertTrue(handoff["broker_feedback"]["positions_available"])
        self.assertEqual(handoff["broker_feedback"]["open_rights"], ["put"])

    def test_matching_filled_close_feedback_suppresses_duplicate_close(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "trade_permission": {"trade_gate": "pass", "trade_permission_score": 88},
            "edge_token_position": {
                "suggested_action": "close_position",
                "action_reason": "edge token cleared; close the single-contract position.",
                "recommended_actions": ["close_position"],
                "closing_token": {"side": "CALLS", "token_id": "old-call"},
            },
        }
        audit = {
            "requested_action": {
                "task_type": "order_submit",
                "symbol": "SPY",
                "broker_payload": {
                    "symbol": "SPY",
                    "asset": "option",
                    "side": "sell",
                    "position_effect": "close",
                    "option_legs": [{"right": "call", "action": "sell_to_close"}],
                },
            },
            "connector_observation": {
                "connector_status": "filled",
                "fill_status": "filled",
                "summary": "Closed the prior SPY call.",
            },
        }
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            signal_path = _write_signal(root, signal)
            _write_connector_audit(root, audit)
            handoff = plan_signal_handoff(signal_path)

        self.assertEqual(handoff["decision"]["decision_source"], "broker_feedback")
        self.assertEqual(handoff["decision"]["lifecycle_action"], "flat")
        self.assertEqual(handoff["command_plan"]["status"], "stand_down")

    def test_write_handoff_artifact_writes_latest_and_timestamped_copy(self) -> None:
        signal = {
            "symbol": "SPY",
            "spot": 500.0,
            "gamma_regime": "negative",
            "trade_permission": {"trade_gate": "pass"},
        }
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            signal_path = _write_signal(root, signal)
            handoff = plan_signal_handoff(signal_path, test=True)
            latest_path = write_handoff_artifact(handoff, out_dir=root)

            self.assertTrue(latest_path.exists())
            stamped = list(root.glob("robinhood_execution_handoff_*.json"))
            self.assertEqual(len(stamped), 1)
            self.assertNotEqual(stamped[0], latest_path)
            written = json.loads(latest_path.read_text(encoding="utf-8"))
            self.assertEqual(written["schema"], handoff["schema"])


if __name__ == "__main__":
    unittest.main()
