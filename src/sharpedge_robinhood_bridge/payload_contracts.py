from __future__ import annotations

from typing import Any


def build_account_read_probe_contract() -> dict[str, Any]:
    return {
        "contract_type": "account_read_probe",
        "task_type": "account_read",
        "validation_mode": "read_only_probe",
        "requested_checks": [
            "get_accounts",
            "get_equity_positions",
            "get_option_positions",
            "get_portfolio",
            "account_status_capability",
        ],
        "required_result_fields": [
            "authenticated_usable_now",
            "read_capabilities_succeeded",
            "read_capabilities_blocked",
            "required_user_action",
            "masked_account_identifiers",
        ],
        "safe_output": "masked_accounts_only",
        "write_actions_forbidden": [
            "place_equity_order",
            "place_option_order",
            "cancel_equity_order",
            "cancel_option_order",
            "add_to_watchlist",
            "add_option_to_watchlist",
        ],
    }


def build_live_positions_refresh_contract(symbol: str = "") -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_type": "live_positions_refresh",
        "task_type": "account_read",
        "refresh_mode": "live_positions_snapshot",
        "requested_checks": [
            "get_accounts",
            "get_equity_positions",
            "get_option_positions",
        ],
        "option_position_filters": {"nonzero": True},
        "safe_output": "masked_accounts_only",
        "artifact_target": "robinhood_live_positions.json",
    }
    symbol_text = str(symbol or "").strip().upper()
    if symbol_text:
        payload["underlying_symbol"] = symbol_text
    return payload


def _stringify(value: Any) -> str:
    return "" if value in (None, "") else str(value)


def _option_lookup_contract(step_payload: dict[str, Any]) -> dict[str, Any]:
    option_legs = step_payload.get("option_legs") or []
    first_leg = option_legs[0] if option_legs else {}
    selection = step_payload.get("contract_selection") or {}
    expiration = _stringify(first_leg.get("expiry") or step_payload.get("expiry"))
    symbol = _stringify(step_payload.get("symbol")).upper()
    return {
        "contract_type": "option_contract_lookup",
        "resolution_required": True,
        "tool_sequence": [
            {
                "tool_name": "get_option_chains",
                "payload": {"underlying_symbol": symbol},
            },
            {
                "tool_name": "get_option_instruments",
                "payload": {
                    "chain_symbol": symbol,
                    "expiration_dates": expiration,
                    "type": _stringify(first_leg.get("right")).lower(),
                },
            },
        ],
        "selection_policy": {
            "policy_name": selection.get("policy_name") or "unknown",
            "strike_selection": selection.get("strike_selection") or "unknown",
            "candidate_strike_offsets": selection.get("candidate_strike_offsets") or [],
            "candidate_strikes": selection.get("candidate_strikes") or [],
            "selected_strike": selection.get("selected_strike")
            or first_leg.get("strike"),
            "days_to_expiry": selection.get("days_to_expiry"),
            "target_dte": selection.get("target_dte"),
            "expiration": expiration,
        },
        "resolution_notes": [
            "Resolve option_id from the lookup results before review/submit.",
            "Prefer the selected_strike first, but preserve the candidate ladder when present.",
        ],
    }


def _review_payload_template(step_payload: dict[str, Any]) -> dict[str, Any]:
    option_legs = step_payload.get("option_legs") or []
    first_leg = option_legs[0] if option_legs else {}
    payload = {
        "account_number": "<required_agentic_allowed_account>",
        "legs": [
            {
                "option_id": "<resolved_option_id>",
                "side": _stringify(step_payload.get("side")).lower(),
                "position_effect": _stringify(
                    step_payload.get("position_effect")
                ).lower(),
            }
        ],
        "type": _stringify(step_payload.get("order_type") or "limit").lower(),
        "quantity": _stringify(step_payload.get("quantity") or 1),
        "time_in_force": "gfd",
        "market_hours": "regular_hours",
        "chain_symbol": _stringify(step_payload.get("symbol")).upper(),
        "underlying_type": "equity",
    }
    limit_price = step_payload.get("limit_price")
    if limit_price not in (None, ""):
        payload["price"] = f"{float(limit_price):.2f}"
    premium = first_leg.get("est_premium")
    if premium not in (None, ""):
        payload["expected_contract_premium"] = f"{float(premium):.2f}"
    return payload


def _review_contract(step_payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "contract_type": "option_review_order",
        "tool_name": "review_option_order",
        "requires_resolved_option_id": True,
        "account_selection_policy": (
            "Use get_accounts and choose an agentic_allowed=true account with option_level_2_or_3."
        ),
        "payload_template": _review_payload_template(step_payload),
    }


def _submit_contract(step_payload: dict[str, Any], command: str) -> dict[str, Any]:
    review_payload = _review_payload_template(step_payload)
    return {
        "contract_type": "option_submit_order",
        "tool_name": "place_option_order",
        "source_command": command,
        "requires_explicit_confirmation": True,
        "requires_resolved_option_id": True,
        "payload_template": review_payload,
    }


def _execution_contract_for_step(
    step_payload: dict[str, Any],
    *,
    command: str,
    step_id: str,
    step_index: int,
) -> dict[str, Any]:
    return {
        "step_id": step_id,
        "step_index": step_index,
        "intent_stage": step_payload.get("intent_stage") or "entry",
        "position_effect": step_payload.get("position_effect") or "open",
        "lookup_contract": _option_lookup_contract(step_payload),
        "review_contract": _review_contract(step_payload),
        "submit_contract": _submit_contract(step_payload, command),
    }


def build_connector_payload_contracts(
    broker_payload: dict[str, Any],
    *,
    command: str = "order_submit",
) -> dict[str, Any]:
    symbol = _stringify(broker_payload.get("symbol")).upper()
    steps = broker_payload.get("steps")
    if isinstance(steps, list) and steps:
        execution_contracts = [
            _execution_contract_for_step(
                step,
                command=command,
                step_id=_stringify(step.get("step_id") or f"step_{index}"),
                step_index=index,
            )
            for index, step in enumerate(steps, start=1)
            if isinstance(step, dict)
        ]
    else:
        execution_contracts = [
            _execution_contract_for_step(
                broker_payload,
                command=command,
                step_id="single_step",
                step_index=1,
            )
        ]

    return {
        "schema": "sharpedge.connector_payload_contracts.v1",
        "task_type": command,
        "read_contracts": {
            "account_read_probe": build_account_read_probe_contract(),
            "live_positions_refresh": build_live_positions_refresh_contract(symbol),
        },
        "execution_contracts": execution_contracts,
    }


__all__ = [
    "build_account_read_probe_contract",
    "build_live_positions_refresh_contract",
    "build_connector_payload_contracts",
]
