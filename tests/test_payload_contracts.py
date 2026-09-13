from __future__ import annotations

import unittest

from sharpedge_robinhood_bridge.payload_contracts import (
    build_account_read_probe_contract,
    build_connector_payload_contracts,
    build_live_positions_refresh_contract,
)


class PayloadContractTests(unittest.TestCase):
    def test_account_read_probe_contract_is_read_only(self) -> None:
        contract = build_account_read_probe_contract()

        self.assertEqual(contract["contract_type"], "account_read_probe")
        self.assertEqual(contract["validation_mode"], "read_only_probe")
        self.assertIn("get_accounts", contract["requested_checks"])
        self.assertIn("place_option_order", contract["write_actions_forbidden"])

    def test_live_positions_refresh_contract_targets_snapshot(self) -> None:
        contract = build_live_positions_refresh_contract("SPY")

        self.assertEqual(contract["contract_type"], "live_positions_refresh")
        self.assertEqual(contract["artifact_target"], "robinhood_live_positions.json")
        self.assertEqual(contract["underlying_symbol"], "SPY")
        self.assertTrue(contract["option_position_filters"]["nonzero"])

    def test_single_step_contracts_include_lookup_review_submit(self) -> None:
        payload = {
            "symbol": "SPY",
            "side": "buy",
            "quantity": 1,
            "order_type": "limit",
            "limit_price": 1.23,
            "position_effect": "open",
            "intent_stage": "entry",
            "option_legs": [
                {
                    "right": "call",
                    "expiry": "2026-06-15",
                    "strike": 501.0,
                    "est_premium": 1.11,
                    "action": "buy_to_open",
                }
            ],
            "contract_selection": {
                "policy_name": "odte_otm_ladder",
                "strike_selection": "candidate_ladder",
                "candidate_strike_offsets": [1, 2, 3, 4],
                "candidate_strikes": [501.0, 502.0, 503.0, 504.0],
                "selected_strike": 501.0,
                "days_to_expiry": 0,
                "target_dte": 0,
            },
        }

        contracts = build_connector_payload_contracts(payload)
        execution = contracts["execution_contracts"][0]
        lookup = execution["lookup_contract"]
        review = execution["review_contract"]
        submit = execution["submit_contract"]

        self.assertEqual(
            contracts["schema"], "sharpedge.connector_payload_contracts.v1"
        )
        self.assertEqual(lookup["tool_sequence"][0]["tool_name"], "get_option_chains")
        self.assertEqual(
            lookup["selection_policy"]["candidate_strikes"],
            [501.0, 502.0, 503.0, 504.0],
        )
        self.assertEqual(review["tool_name"], "review_option_order")
        self.assertEqual(
            review["payload_template"]["legs"][0]["option_id"], "<resolved_option_id>"
        )
        self.assertEqual(submit["tool_name"], "place_option_order")

    def test_multi_step_contracts_preserve_step_identity(self) -> None:
        payload = {
            "symbol": "SPY",
            "steps": [
                {
                    "step_id": "close_1",
                    "step_index": 1,
                    "symbol": "SPY",
                    "side": "sell",
                    "quantity": 1,
                    "order_type": "limit",
                    "limit_price": 2.0,
                    "position_effect": "close",
                    "intent_stage": "close",
                    "option_legs": [{"right": "call", "expiry": "2026-06-15"}],
                    "contract_selection": {
                        "candidate_strike_offsets": [0],
                        "selected_strike": 500.0,
                    },
                },
                {
                    "step_id": "open_2",
                    "step_index": 2,
                    "symbol": "SPY",
                    "side": "buy",
                    "quantity": 1,
                    "order_type": "limit",
                    "limit_price": 1.0,
                    "position_effect": "open",
                    "intent_stage": "entry",
                    "option_legs": [{"right": "put", "expiry": "2026-06-15"}],
                    "contract_selection": {
                        "candidate_strike_offsets": [1, 2, 3, 4],
                        "selected_strike": 499.0,
                    },
                },
            ],
        }

        contracts = build_connector_payload_contracts(payload)

        self.assertEqual(len(contracts["execution_contracts"]), 2)
        self.assertEqual(contracts["execution_contracts"][0]["step_id"], "close_1")
        self.assertEqual(contracts["execution_contracts"][1]["step_id"], "open_2")


if __name__ == "__main__":
    unittest.main()
