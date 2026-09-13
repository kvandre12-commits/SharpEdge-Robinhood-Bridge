from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_CONNECTOR_AUDIT_NAME = "chatgpt_robinhood_connector_audit.json"
DEFAULT_LIVE_POSITIONS_NAME = "robinhood_live_positions.json"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _normalize_right(value: Any) -> str:
    text = str(value or "").strip().lower()
    if "call" in text:
        return "call"
    if "put" in text:
        return "put"
    return ""


def _normalize_position_effect(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in {"open", "close"}:
        return text
    if "open" in text:
        return "open"
    if "close" in text:
        return "close"
    return ""


def _extract_steps(payload: dict[str, Any]) -> list[dict[str, Any]]:
    steps_payload = payload.get("steps")
    if isinstance(steps_payload, list) and steps_payload:
        return [step for step in steps_payload if isinstance(step, dict)]
    return [payload] if payload else []


def extract_broker_steps(payload: dict[str, Any]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for index, step in enumerate(_extract_steps(payload), start=1):
        legs = step.get("option_legs") or []
        first_leg = legs[0] if isinstance(legs, list) and legs else {}
        steps.append(
            {
                "step_index": index,
                "symbol": str(
                    step.get("symbol") or payload.get("symbol") or ""
                ).upper(),
                "right": _normalize_right(
                    first_leg.get("right")
                    or step.get("right")
                    or step.get("option_side")
                    or step.get("side")
                ),
                "position_effect": _normalize_position_effect(
                    step.get("position_effect")
                ),
                "intent_stage": str(step.get("intent_stage") or "").lower(),
            }
        )
    return steps


def _position_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("option_positions", "positions", "results", "items"):
        rows = payload.get(key)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


def _position_symbol(row: dict[str, Any]) -> str:
    return str(
        row.get("symbol")
        or row.get("underlying_symbol")
        or row.get("ticker")
        or row.get("instrument_symbol")
        or ""
    ).upper()


def _position_quantity(row: dict[str, Any]) -> int:
    for key in ("quantity", "contracts", "contracts_held", "open_quantity"):
        value = row.get(key)
        try:
            if value in (None, ""):
                continue
            qty = int(float(value))
            if qty >= 0:
                return qty
        except (TypeError, ValueError):
            continue
    return 0


def _position_status(row: dict[str, Any]) -> str:
    return str(row.get("status") or row.get("state") or "open").strip().lower()


def _normalize_open_positions(
    payload: dict[str, Any], symbol: str
) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for row in _position_rows(payload):
        row_symbol = _position_symbol(row)
        if symbol and row_symbol != symbol.upper():
            continue
        qty = _position_quantity(row)
        status = _position_status(row)
        if qty <= 0 or status in {"closed", "canceled", "cancelled"}:
            continue
        matches.append(
            {
                "symbol": row_symbol,
                "right": _normalize_right(
                    row.get("right") or row.get("option_type") or row.get("side")
                ),
                "quantity": qty,
                "status": status,
                "raw": row,
            }
        )
    return matches


def load_position_feedback(
    outputs_dir: Path,
    *,
    symbol: str = "",
    connector_audit_name: str = DEFAULT_CONNECTOR_AUDIT_NAME,
    live_positions_name: str = DEFAULT_LIVE_POSITIONS_NAME,
) -> dict[str, Any]:
    audit_path = outputs_dir / connector_audit_name
    positions_path = outputs_dir / live_positions_name
    audit = _read_json(audit_path)
    positions = _read_json(positions_path)

    connector = audit.get("connector_observation") or {}
    requested = audit.get("requested_action") or {}
    requested_payload = requested.get("broker_payload") or {}
    open_positions = _normalize_open_positions(positions, symbol)

    return {
        "audit_available": bool(audit),
        "positions_available": bool(positions),
        "source_paths": {
            "connector_audit": str(audit_path),
            "live_positions": str(positions_path),
        },
        "connector_status": str(connector.get("connector_status") or "unknown"),
        "fill_status": str(connector.get("fill_status") or "unknown"),
        "broker_order_id": str(connector.get("broker_order_id") or ""),
        "summary": str(connector.get("summary") or "").strip(),
        "requested_task_type": str(requested.get("task_type") or "other"),
        "requested_symbol": str(requested.get("symbol") or "").upper(),
        "requested_steps": extract_broker_steps(requested_payload),
        "open_positions": open_positions,
        "open_rights": sorted(
            {
                position["right"]
                for position in open_positions
                if position.get("right") in {"call", "put"}
            }
        ),
        "total_open_contracts": sum(
            int(position.get("quantity") or 0) for position in open_positions
        ),
    }


__all__ = [
    "DEFAULT_CONNECTOR_AUDIT_NAME",
    "DEFAULT_LIVE_POSITIONS_NAME",
    "extract_broker_steps",
    "load_position_feedback",
]
