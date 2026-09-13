from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .payload_contracts import build_connector_payload_contracts
from .position_feedback import extract_broker_steps, load_position_feedback
from .trade_intent import decide, prepare_trade

DEFAULT_SIGNAL_PATH = Path(os.path.expanduser("~/SharpEdge-System/outputs/signal.json"))
DEFAULT_OUTPUT_DIR = Path(os.path.expanduser("~/SharpEdge-System/outputs"))
DEFAULT_COMMAND = "order_submit"
DEFAULT_LATEST_NAME = "robinhood_execution_handoff.json"
HANDOFF_SCHEMA = "sharpedge.robinhood_execution_handoff.v1"

_WORKFLOW_LABELS = {
    "research": "Research",
    "candidate": "Candidate",
    "high_conviction": "High Conviction",
    "execution_queue": "Execution Queue",
    "order_review": "Order Review",
    "order_placement": "Order Placement",
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _load_signal_or_raise(signal_path: Path) -> dict[str, Any]:
    if not signal_path.exists():
        raise FileNotFoundError(f"signal.json not found at {signal_path}")
    try:
        signal = json.loads(signal_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"signal.json is not valid JSON: {exc}") from exc
    if not isinstance(signal, dict) or not signal:
        raise ValueError("signal.json must decode to a non-empty JSON object")
    return signal


def _signal_summary(signal: dict[str, Any]) -> dict[str, Any]:
    trade_permission = signal.get("trade_permission") or {}
    edge_token = signal.get("edge_token_position") or {}
    return {
        "symbol": signal.get("symbol"),
        "spot": signal.get("spot"),
        "gamma_regime": signal.get("gamma_regime"),
        "setup_tag": signal.get("setup_tag"),
        "trade_gate": trade_permission.get("trade_gate"),
        "trade_permission_score": trade_permission.get("trade_permission_score"),
        "edge_token_action": edge_token.get("suggested_action"),
    }


def _build_trade_delegation(
    trade_result: dict[str, Any], command: str
) -> dict[str, Any]:
    broker_payload = trade_result.get("delegation_payload") or {}
    return {
        "task_type": command,
        "broker_payload": {
            **broker_payload,
            "payload_contracts": build_connector_payload_contracts(
                broker_payload,
                command=command,
            ),
        },
        "constraints": "Do not execute without explicit operator confirmation.",
        "risk_notes": (
            "Tiny-size SPY-only bridge path. Respect risk blocks and the approval gate."
        ),
        "required_result": (
            "Return the exact order draft, any blockers, and wait for confirmation before "
            "submit, replace, or cancel."
        ),
    }


def _build_stand_down_delegation() -> dict[str, Any]:
    return {
        "task_type": "other",
        "broker_payload": {},
        "constraints": "No broker action is requested for this handoff.",
        "risk_notes": "Stand down. Do not create a live-order request from this packet.",
        "required_result": "No connector action required.",
    }


def _decision_intents(decision: dict[str, Any]) -> list[Any]:
    intents = [
        intent for intent in (decision.get("intents") or []) if intent is not None
    ]
    if intents:
        return intents
    intent = decision.get("intent")
    return [intent] if intent is not None else []


def _combine_status(step_results: list[dict[str, Any]]) -> str:
    statuses = [str(step.get("status") or "unknown") for step in step_results]
    if any(status == "blocked_by_risk" for status in statuses):
        return "blocked_by_risk"
    if any(status == "blocked_unmodeled_command" for status in statuses):
        return "blocked_unmodeled_command"
    if statuses and all(status == "awaiting_operator_confirm" for status in statuses):
        return "awaiting_operator_confirm"
    if statuses and all(status == "ready" for status in statuses):
        return "ready"
    return statuses[0] if statuses else "unknown"


def _combine_risk(step_results: list[dict[str, Any]]) -> dict[str, Any]:
    blocks: list[str] = []
    notes: list[str] = []
    for index, step in enumerate(step_results, start=1):
        risk = step.get("risk") or {}
        stage = (step.get("intent") or {}).get("intent_stage") or f"step_{index}"
        for block in risk.get("blocks") or []:
            item = f"{stage}: {block}"
            if item not in blocks:
                blocks.append(item)
        for note in risk.get("notes") or []:
            item = f"{stage}: {note}"
            if item not in notes:
                notes.append(item)
    return {"ok": not blocks, "blocks": blocks, "notes": notes}


def _composite_delegation_payload(
    signal: dict[str, Any],
    decision: dict[str, Any],
    step_results: list[dict[str, Any]],
) -> dict[str, Any]:
    edge_token = signal.get("edge_token_position") or {}
    steps: list[dict[str, Any]] = []
    for index, step in enumerate(step_results, start=1):
        intent = step.get("intent") or {}
        payload = step.get("delegation_payload") or {}
        steps.append(
            {
                "step_id": f"{intent.get('intent_stage') or 'step'}_{index}",
                "step_index": index,
                "intent_stage": intent.get("intent_stage"),
                "position_effect": intent.get("position_effect"),
                **payload,
            }
        )
    return {
        "symbol": signal.get("symbol"),
        "asset": "option",
        "execution_mode": "close_then_open" if len(steps) > 1 else "single_step",
        "lifecycle_action": decision.get("lifecycle_action") or "entry",
        "recommended_actions": edge_token.get("recommended_actions") or [],
        "edge_token_position": edge_token,
        "steps": steps,
    }


def _augment_single_step_trade_result(
    trade_result: dict[str, Any],
    decision: dict[str, Any],
    signal: dict[str, Any],
) -> dict[str, Any]:
    notes = list(trade_result.get("notes") or [])
    source = decision.get("decision_source")
    if source == "edge_token_position":
        notes.append(
            "Execution intent came from signal.edge_token_position lifecycle logic."
        )
    recommended_actions = (signal.get("edge_token_position") or {}).get(
        "recommended_actions"
    ) or []
    if recommended_actions:
        notes.append(
            "Recommended actions: "
            + ", ".join(str(item) for item in recommended_actions)
        )
    return {
        **trade_result,
        "notes": notes,
    }


def _build_composite_trade_result(
    signal: dict[str, Any],
    decision: dict[str, Any],
    step_results: list[dict[str, Any]],
    command: str,
) -> dict[str, Any]:
    first = step_results[0]
    notes = list(first.get("notes") or [])
    notes.append("Composite position-management plan built from edge-token lifecycle.")
    return {
        "schema": "sharpedge.trade_intent.v1",
        "created_utc": _utc_now(),
        "status": _combine_status(step_results),
        "command": first.get("command") or command,
        "route": first.get("route") or "unknown",
        "approval_policy": first.get("approval_policy") or "unknown",
        "risk": _combine_risk(step_results),
        "intent": {
            "symbol": signal.get("symbol"),
            "asset": "option",
            "lifecycle_action": decision.get("lifecycle_action") or "rotate",
            "step_count": len(step_results),
            "steps": [step.get("intent") for step in step_results],
        },
        "delegation_payload": _composite_delegation_payload(
            signal, decision, step_results
        ),
        "rationale": decision.get("reason") or "edge-token lifecycle action",
        "operator_action": (
            "TAP CONFIRM to release this multi-step position-management request to the "
            "ChatGPT Robinhood connector."
        ),
        "notes": notes,
    }


def _prepare_trade_result(
    signal: dict[str, Any],
    decision: dict[str, Any],
    command: str,
) -> dict[str, Any] | None:
    intents = _decision_intents(decision)
    if not intents:
        return None
    if len(intents) == 1:
        return _augment_single_step_trade_result(
            prepare_trade(intents[0], command=command),
            decision,
            signal,
        )
    step_results = [prepare_trade(intent, command=command) for intent in intents]
    return _build_composite_trade_result(signal, decision, step_results, command)


def _steps_by_effect(steps: list[dict[str, Any]], effect: str) -> list[dict[str, Any]]:
    return [step for step in steps if step.get("position_effect") == effect]


def _steps_compatible(
    current_steps: list[dict[str, Any]], prior_steps: list[dict[str, Any]]
) -> bool:
    if not current_steps or not prior_steps or len(current_steps) != len(prior_steps):
        return False
    for current, prior in zip(current_steps, prior_steps, strict=False):
        if current.get("symbol") and prior.get("symbol"):
            if current["symbol"] != prior["symbol"]:
                return False
        if current.get("right") and prior.get("right"):
            if current["right"] != prior["right"]:
                return False
        if current.get("position_effect") and prior.get("position_effect"):
            if current["position_effect"] != prior["position_effect"]:
                return False
    return True


def _feedback_override(
    decision: dict[str, Any],
    *,
    reason: str,
    lifecycle_action: str,
) -> dict[str, Any]:
    return {
        **decision,
        "action": "stand_down",
        "reason": reason,
        "intent": None,
        "intents": [],
        "decision_source": "broker_feedback",
        "lifecycle_action": lifecycle_action,
    }


def _reconcile_trade_result_with_feedback(
    signal: dict[str, Any],
    decision: dict[str, Any],
    trade_result: dict[str, Any] | None,
    feedback: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    if trade_result is None:
        return decision, trade_result

    current_payload = trade_result.get("delegation_payload") or {}
    current_steps = extract_broker_steps(current_payload)
    if not current_steps:
        return decision, trade_result

    prior_steps = feedback.get("requested_steps") or []
    connector_status = str(feedback.get("connector_status") or "unknown")
    fill_status = str(feedback.get("fill_status") or "unknown")
    open_rights = set(feedback.get("open_rights") or [])
    compatible_prior = _steps_compatible(current_steps, prior_steps)

    open_steps = _steps_by_effect(current_steps, "open")
    close_steps = _steps_by_effect(current_steps, "close")
    desired_open_rights = {
        step.get("right") for step in open_steps if step.get("right")
    }
    desired_close_rights = {
        step.get("right") for step in close_steps if step.get("right")
    }
    has_matching_open_position = bool(desired_open_rights & open_rights)
    has_position_to_close = bool(desired_close_rights & open_rights)

    if fill_status == "partial_fill":
        return (
            _feedback_override(
                decision,
                reason=(
                    "Broker feedback shows a partial fill or incomplete position transition; "
                    "reconcile live position state before issuing another order."
                ),
                lifecycle_action="broker_reconcile",
            ),
            None,
        )

    if compatible_prior and connector_status == "drafted":
        return (
            _feedback_override(
                decision,
                reason=(
                    "A matching broker draft already exists; review the existing draft instead "
                    "of issuing a duplicate order request."
                ),
                lifecycle_action="review_existing_draft",
            ),
            None,
        )

    if compatible_prior and connector_status in {"submitted", "replaced"}:
        return (
            _feedback_override(
                decision,
                reason=(
                    "A matching broker order is already working; wait for fill or cancellation "
                    "before issuing another action."
                ),
                lifecycle_action="await_broker_fill",
            ),
            None,
        )

    if open_steps and (
        has_matching_open_position
        or (compatible_prior and connector_status == "filled")
    ):
        return (
            _feedback_override(
                decision,
                reason=(
                    "Broker feedback indicates the intended position is already open; hold the "
                    "live position instead of duplicating the entry."
                ),
                lifecycle_action="hold",
            ),
            None,
        )

    if (
        close_steps
        and (not has_position_to_close)
        and compatible_prior
        and connector_status == "filled"
    ):
        return (
            _feedback_override(
                decision,
                reason=(
                    "Broker feedback indicates the prior close already filled; stay flat instead "
                    "of issuing another close request."
                ),
                lifecycle_action="flat",
            ),
            None,
        )

    notes = list(trade_result.get("notes") or [])
    if feedback.get("audit_available"):
        notes.append(
            f"Broker feedback: {connector_status} / {fill_status}"
            + (f" ({feedback.get('summary')})" if feedback.get("summary") else "")
        )
    if feedback.get("positions_available"):
        notes.append(
            "Live positions snapshot open rights: "
            + ", ".join(feedback.get("open_rights") or ["none"])
        )
    return {
        **decision,
    }, {
        **trade_result,
        "notes": notes,
    }


def _workflow_state_guidance(
    signal: dict[str, Any],
    decision: dict[str, Any],
    trade_result: dict[str, Any] | None,
) -> dict[str, Any]:
    permission = signal.get("trade_permission") or {}
    setup_conviction = permission.get("setup_conviction") or {}
    edge_token = signal.get("edge_token_position") or {}
    lifecycle_action = str(
        decision.get("lifecycle_action") or edge_token.get("suggested_action") or ""
    ).lower()

    if trade_result is not None:
        key = "order_review"
        rationale = "A broker-side action exists and remains approval-gated pending operator review."
    elif lifecycle_action == "hold":
        key = "order_placement"
        rationale = "A position is already live; keep it in the management lane instead of reopening it."
    elif str(setup_conviction.get("setup_gate") or "").upper() == "ACTIONABLE":
        key = "high_conviction"
        rationale = (
            "The setup is actionable but no broker-side action is being requested yet."
        )
    elif signal.get("setup_tag"):
        key = "candidate"
        rationale = (
            "A setup exists, so the symbol belongs in a tracked watchlist state."
        )
    else:
        key = "research"
        rationale = "No actionable setup or broker action is present right now."

    return {
        "suggested_state_key": key,
        "suggested_state": _WORKFLOW_LABELS[key],
        "rationale": rationale,
        "edge_token_action": edge_token.get("suggested_action") or "stand_down",
    }


def build_handoff_packet(
    *,
    signal: dict[str, Any],
    signal_path: Path,
    decision: dict[str, Any],
    trade_result: dict[str, Any] | None,
    broker_feedback: dict[str, Any],
    command: str,
    test: bool,
) -> dict[str, Any]:
    if trade_result is None:
        command_plan = {
            "command": command,
            "route": "not_applicable",
            "approval_policy": "not_applicable",
            "status": "stand_down",
        }
        trade_intent = None
        risk = None
        delegation = _build_stand_down_delegation()
        operator_required = False
        notes: list[str] = []
    else:
        command_plan = {
            "command": trade_result.get("command") or command,
            "route": trade_result.get("route") or "unknown",
            "approval_policy": trade_result.get("approval_policy") or "unknown",
            "status": trade_result.get("status") or "unknown",
        }
        trade_intent = trade_result.get("intent")
        risk = trade_result.get("risk")
        delegation = _build_trade_delegation(trade_result, command_plan["command"])
        operator_required = command_plan["status"] == "awaiting_operator_confirm"
        notes = list(trade_result.get("notes") or [])

    return {
        "schema": HANDOFF_SCHEMA,
        "generated_at": _utc_now(),
        "source": {
            "product": "SharpEdge System",
            "signal_path": str(signal_path),
        },
        "signal_summary": _signal_summary(signal),
        "decision": {
            "action": decision.get("action"),
            "reason": decision.get("reason"),
            "test_mode": test,
            "decision_source": decision.get("decision_source") or "gamma_playbook",
            "lifecycle_action": decision.get("lifecycle_action") or "",
        },
        "command_plan": command_plan,
        "trade_intent": trade_intent,
        "risk": risk,
        "delegation": delegation,
        "workflow_state": _workflow_state_guidance(signal, decision, trade_result),
        "position_management": {
            "edge_token_position": signal.get("edge_token_position") or {},
            "recommended_actions": (signal.get("edge_token_position") or {}).get(
                "recommended_actions"
            )
            or [],
            "lifecycle_action": decision.get("lifecycle_action") or "",
        },
        "broker_feedback": broker_feedback,
        "operator_gate": {
            "required": operator_required,
            "next_step": (
                "Pass this handoff into code_puppy chatgpt_robinhood_delegate packaging, "
                "then confirm in ChatGPT."
                if operator_required
                else "No broker handoff needed."
            ),
        },
        "notes": notes,
    }


def plan_signal_handoff(
    signal_path: Path | None = None,
    *,
    command: str = DEFAULT_COMMAND,
    test: bool = False,
) -> dict[str, Any]:
    resolved_signal_path = (
        Path(signal_path) if signal_path is not None else DEFAULT_SIGNAL_PATH
    )
    signal = _load_signal_or_raise(resolved_signal_path)
    decision = decide(signal, test=test)
    broker_feedback = load_position_feedback(
        resolved_signal_path.parent,
        symbol=str(signal.get("symbol") or ""),
    )
    trade_result = None
    if decision.get("action") == "trade":
        trade_result = _prepare_trade_result(signal, decision, command)
    decision, trade_result = _reconcile_trade_result_with_feedback(
        signal,
        decision,
        trade_result,
        broker_feedback,
    )
    return build_handoff_packet(
        signal=signal,
        signal_path=resolved_signal_path,
        decision=decision,
        trade_result=trade_result,
        broker_feedback=broker_feedback,
        command=command,
        test=test,
    )


def write_handoff_artifact(
    handoff: dict[str, Any],
    out_dir: Path | None = None,
    *,
    latest_name: str = DEFAULT_LATEST_NAME,
) -> Path:
    target_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUTPUT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    latest_path = target_dir / latest_name
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    timestamped_name = latest_name.removesuffix(".json") + f"_{stamp}.json"
    timestamped_path = target_dir / timestamped_name

    payload = json.dumps(handoff, indent=2, sort_keys=True)
    latest_path.write_text(payload + "\n", encoding="utf-8")
    timestamped_path.write_text(payload + "\n", encoding="utf-8")
    return latest_path
