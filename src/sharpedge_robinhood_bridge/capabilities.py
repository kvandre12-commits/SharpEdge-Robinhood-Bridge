"""Read-only capability projections for agent and MCP consumers."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .catalog import COMMAND_SPECS
from .router import plan_command


def get_capability_surface() -> dict[str, Any]:
    """Describe the bridge honestly without executing broker commands."""
    commands = [
        {
            "name": spec.name,
            "aliases": list(spec.aliases),
            "category": spec.category,
            "support_tier": spec.support_tier,
            "route": spec.route,
            "approval_policy": spec.approval_policy,
            "summary": spec.summary,
            "implemented_locally": bool(spec.handler_name),
        }
        for spec in COMMAND_SPECS
    ]
    route_counts = Counter(item["route"] for item in commands)
    return {
        "success": True,
        "schema": "sharpedge.robinhood_capabilities.v1",
        "service": "SharpEdge Robinhood Bridge",
        "posture": {
            "broker_execution_available": False,
            "autonomous_order_submission": False,
            "order_writes_require_operator_confirmation": True,
            "surface_is_planning_and_discovery_only": True,
        },
        "features": {
            "command_catalog": {"status": "available", "read_only": True},
            "command_planning": {"status": "available", "read_only": True},
            "public_mcp_reads": {
                "status": "modeled_not_connected",
                "reason": "Catalog routes are known, but this service has no direct Robinhood connector session.",
            },
            "chatgpt_connector_handoff": {
                "status": "available_out_of_process",
                "reason": "Code Puppy can prepare approval-gated handoff artifacts for a connector-enabled ChatGPT session.",
            },
            "level_2_market_depth": {
                "status": "unavailable",
                "source_verified": False,
                "reason": "No structured Robinhood Level II/order-book source is connected or modeled yet.",
                "next_contract": "sharpedge.depth_snapshot.v1",
            },
        },
        "routes": dict(sorted(route_counts.items())),
        "commands": commands,
        "agent_guidance": [
            "Plan commands before delegation; exact catalog matches only.",
            "Treat modeled public MCP reads as routing knowledge, not an active connector.",
            "Never infer Level II data from a quote or fabricate unavailable depth.",
            "Treat awaiting_operator_confirm as the correct terminal state for order writes.",
        ],
    }


def plan_readonly(
    candidate: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Return a command plan without executing or delegating it."""
    plan = plan_command(candidate, payload)
    result = plan.to_dict()
    result.update(
        {
            "success": True,
            "schema": "sharpedge.robinhood_command_plan.v1",
            "executed": False,
            "delegated": False,
        }
    )
    return result
