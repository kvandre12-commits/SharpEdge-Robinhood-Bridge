from __future__ import annotations

import unittest

from sharpedge_robinhood_bridge import get_capability_surface, plan_readonly


class CapabilitySurfaceTests(unittest.TestCase):
    def test_surface_is_honest_about_connection_and_execution(self) -> None:
        surface = get_capability_surface()

        self.assertTrue(surface["success"])
        self.assertEqual(surface["schema"], "sharpedge.robinhood_capabilities.v1")
        self.assertFalse(surface["posture"]["broker_execution_available"])
        self.assertFalse(surface["posture"]["autonomous_order_submission"])
        self.assertEqual(
            surface["features"]["public_mcp_reads"]["status"],
            "modeled_not_connected",
        )
        self.assertEqual(
            surface["features"]["level_2_market_depth"]["status"],
            "unavailable",
        )

    def test_surface_projects_catalog_routes(self) -> None:
        surface = get_capability_surface()
        commands = {item["name"]: item for item in surface["commands"]}

        self.assertEqual(commands["robinhood_get_quote"]["route"], "public_mcp_read")
        self.assertEqual(
            commands["order_submit"]["approval_policy"],
            "operator_confirm_required",
        )
        self.assertGreater(surface["routes"]["public_mcp_read"], 0)

    def test_readonly_plan_never_executes_or_delegates(self) -> None:
        plan = plan_readonly("order_submit", {"symbol": "SPY"})

        self.assertTrue(plan["matched"])
        self.assertFalse(plan["executed"])
        self.assertFalse(plan["delegated"])
        self.assertEqual(plan["route"], "chatgpt_delegate")
        self.assertEqual(plan["approval_policy"], "operator_confirm_required")


if __name__ == "__main__":
    unittest.main()
