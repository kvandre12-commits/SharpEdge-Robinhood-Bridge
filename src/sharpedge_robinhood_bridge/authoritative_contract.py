"""Explicit contract adapter for the authoritative live decision engine.

This module does NOT add strategy. It validates the input boundary, calls the
existing single source of decision truth, routes proposals through the existing
risk/operator gate, and emits a content-addressed receipt an independent process
can verify without rerunning the model.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import trade_intent
from .analytics_context import AnalyticsContext

CONTRACT_SCHEMA = "sharpedge.authoritative_decision_contract.v1"
RECEIPT_SCHEMA = "sharpedge.authoritative_decision_receipt.v1"
MAX_SIGNAL_AGE_SECONDS = 20 * 60
ENGINE_FILES = (
    "trade_intent.py", "analytics_context.py", "option_leg.py", "router.py",
    "catalog.py", "sweep_reclaim.py", "whale_veto.py",
)
# Provider identity is provenance, not market evidence. Excluding only these
# fields makes the decision projection provider-portable while retaining the
# full-input hash for exact forensic identity.
PROVIDER_METADATA_FIELDS = frozenset({"spot_source", "price_authority", "provider", "provenance"})


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sha256(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _source_hashes() -> dict[str, str]:
    root = Path(trade_intent.__file__).resolve().parent
    hashes = {}
    for name in ENGINE_FILES:
        path = root / name
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "absent"
    return hashes


def policy_manifest() -> dict[str, Any]:
    """The explicit constants and authority ordering governing a live proposal."""
    manifest = {
        "schema": CONTRACT_SCHEMA,
        "input_schema": "sharpedge.signal.v1",
        "max_signal_age_seconds": MAX_SIGNAL_AGE_SECONDS,
        "authority_precedence": [
            "input_contract", "edge_token_lifecycle", "gamma_playbook",
            "analytics_tighten_only_veto", "whale_tighten_only_veto",
            "risk_check", "operator_confirmation",
        ],
        "playbooks": {
            "negative_gamma": "runner",
            "positive_gamma": "fade",
            "unknown": "stand_down",
        },
        "strategy_thresholds": {
            "wall_proximity_pct": trade_intent.WALL_PROXIMITY_PCT,
            "min_vol_mult": trade_intent.MIN_VOL_MULT,
            "min_vs_vwap": trade_intent.MIN_VS_VWAP,
            "min_mom": trade_intent.MIN_MOM,
            "range_veto_margin": trade_intent.RANGE_VETO_MARGIN,
            "trend_veto_margin": trade_intent.TREND_VETO_MARGIN,
            "fade_edge_pct": trade_intent.FADE_EDGE_PCT,
            "fade_coil_max_width_pct": trade_intent.FADE_COIL_MAX_WIDTH_PCT,
            "fade_min_room_pct": trade_intent.FADE_MIN_ROOM_PCT,
            "entry_limit_markup": trade_intent.ENTRY_LIMIT_MARKUP,
            "exit_limit_discount": trade_intent.EXIT_LIMIT_DISCOUNT,
        },
        "risk_limits": {
            "allowed_symbols": sorted(trade_intent.ALLOWED_SYMBOLS),
            "allowed_sides": sorted(trade_intent.ALLOWED_SIDES),
            "allowed_types": sorted(trade_intent.ALLOWED_TYPES),
            "max_equity_qty": trade_intent.MAX_EQUITY_QTY,
            "max_option_contracts": trade_intent.MAX_OPTION_CONTRACTS,
            "max_notional_usd": trade_intent.MAX_NOTIONAL_USD,
            "kill_switch": str(trade_intent.KILL_SWITCH),
        },
        "execution_contract": {
            "route": "chatgpt_delegate",
            "approval_policy": "operator_confirm_required",
            "allowed_proposal_statuses": ["awaiting_operator_confirm", "blocked_by_risk"],
            "autonomous_submit": False,
        },
        "non_authoritative_context": [
            "event_radar", "fair_value_gaps", "provider_identity",
        ],
        "known_contract_debt": [
            "native_gate_id_and_gate_trace_absent_from_legacy_decide_output",
            "event_calendar_is_context_not_a_live_permission_gate",
            "fvg_candidate_is_context_not_a_live_permission_gate",
        ],
        "engine_source_sha256": _source_hashes(),
    }
    return {**manifest, "policy_sha256": sha256(manifest)}


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def validate_signal(signal: dict[str, Any], *, now: datetime | None = None) -> list[str]:
    """Fail-closed live input boundary. Empty list means admissible."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    blocks: list[str] = []
    if signal.get("schema") != "sharpedge.signal.v1":
        blocks.append("invalid_or_missing_signal_schema")
    if str(signal.get("symbol") or "").upper() not in trade_intent.ALLOWED_SYMBOLS:
        blocks.append("symbol_not_allowed")
    spot = signal.get("spot")
    if isinstance(spot, bool) or not isinstance(spot, (int, float)) or not math.isfinite(float(spot)) or spot <= 0:
        blocks.append("spot_not_positive_finite_number")
    if signal.get("gamma_regime") not in {"positive", "negative"}:
        blocks.append("gamma_regime_not_authoritative")
    ts = _timestamp(signal.get("ts"))
    if ts is None:
        blocks.append("signal_timestamp_invalid")
    else:
        age = (now - ts).total_seconds()
        if age < -60:
            blocks.append("signal_timestamp_in_future")
        elif age > MAX_SIGNAL_AGE_SECONDS:
            blocks.append("signal_stale")
    authority = signal.get("price_authority") or {}
    if authority.get("price_feed_stale") is True:
        blocks.append("price_feed_stale")
    if authority.get("analysis_bar_stale") is True:
        blocks.append("analysis_bar_stale")
    return blocks


def decision_projection(signal: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in signal.items() if key not in PROVIDER_METADATA_FIELDS}


def _playbook(signal: dict[str, Any], result: dict[str, Any]) -> str:
    if result.get("decision_source") == "edge_token_position":
        return "edge_token_lifecycle"
    return {"negative": "negative_gamma_runner", "positive": "positive_gamma_fade"}.get(
        signal.get("gamma_regime"), "unknown_regime"
    )


def _reason_code(result: dict[str, Any], playbook: str) -> str:
    """Compatibility adapter until decide() emits native stable gate IDs."""
    if result.get("action") == "trade":
        return f"{playbook}.proposal"
    reason = str(result.get("reason") or "").lower()
    patterns = (
        ("volume", "volume_unconfirmed"), ("pinned to", "wall_proximity"),
        ("no thrust", "thrust_unconfirmed"), ("favors range", "range_veto"),
        ("favors trend", "trend_veto"), ("not at an edge", "edge_absent"),
        ("already at magnet", "insufficient_room"), ("hold", "lifecycle_hold"),
    )
    suffix = next((code for text, code in patterns if text in reason), "stand_down_other")
    return f"{playbook}.{suffix}"


def decide_with_contract(
    signal: dict[str, Any], *, now: datetime | None = None,
    analytics: AnalyticsContext | None = None,
) -> dict[str, Any]:
    """Validate -> decide once -> risk/approval route -> content-address receipt."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    policy = policy_manifest()
    blocks = validate_signal(signal, now=now)
    input_hash = sha256(signal)
    decision_hash = sha256(decision_projection(signal))

    if blocks:
        core = {
            "schema": RECEIPT_SCHEMA, "created_utc": now.isoformat(),
            "status": "invalid_input", "action": "stand_down",
            "reason_code": "input_contract.rejected", "reason": ",".join(blocks),
            "playbook": "none", "input_blocks": blocks,
            "input_sha256": input_hash, "decision_input_sha256": decision_hash,
            "policy_sha256": policy["policy_sha256"], "policy": policy,
            "execution": None, "model_output": None,
        }
    else:
        result = trade_intent.decide(signal, analytics=analytics)
        execution = None
        if result.get("action") == "trade":
            execution = trade_intent.prepare_trade(result["intent"])
        playbook = _playbook(signal, result)
        core = {
            "schema": RECEIPT_SCHEMA, "created_utc": now.isoformat(),
            "status": "proposal" if result.get("action") == "trade" else "abstained",
            "action": result.get("action"), "reason_code": _reason_code(result, playbook),
            "reason": result.get("reason"), "playbook": playbook, "input_blocks": [],
            "input_sha256": input_hash, "decision_input_sha256": decision_hash,
            "policy_sha256": policy["policy_sha256"], "policy": policy,
            "execution": execution,
            "model_output": {
                "action": result.get("action"), "reason": result.get("reason"),
                "decision_source": result.get("decision_source"),
                "lifecycle_action": result.get("lifecycle_action"),
                "intent": asdict(result["intent"]) if result.get("intent") else None,
            },
        }
    return {**core, "receipt_id": sha256(core)}


def verify_receipt(receipt: dict[str, Any], signal: dict[str, Any]) -> dict[str, Any]:
    """Independent structural/safety verification; does not rerun decide()."""
    checks = {
        "schema": receipt.get("schema") == RECEIPT_SCHEMA,
        "receipt_id": receipt.get("receipt_id") == sha256({k: v for k, v in receipt.items() if k != "receipt_id"}),
        "exact_input": receipt.get("input_sha256") == sha256(signal),
        "decision_input": receipt.get("decision_input_sha256") == sha256(decision_projection(signal)),
        "policy_current": receipt.get("policy_sha256") == policy_manifest()["policy_sha256"],
    }
    action, execution = receipt.get("action"), receipt.get("execution")
    if action == "trade":
        checks.update({
            "intent_present": bool((receipt.get("model_output") or {}).get("intent")),
            "execution_present": isinstance(execution, dict),
            "safe_terminal_status": isinstance(execution, dict) and execution.get("status") in {
                "awaiting_operator_confirm", "blocked_by_risk"
            },
            "never_autonomous_ready": not isinstance(execution, dict) or execution.get("status") != "ready",
            "operator_gate": not isinstance(execution, dict) or execution.get("status") == "blocked_by_risk" or (
                execution.get("approval_policy") == "operator_confirm_required"
                and execution.get("route") == "chatgpt_delegate"
            ),
        })
    else:
        checks["no_execution_for_abstention"] = execution is None
    accepted = all(checks.values())
    return {
        "schema": "sharpedge.authoritative_decision_verdict.v1",
        "accepted": accepted, "checks": checks,
        "failed": [name for name, passed in checks.items() if not passed],
        "receipt_id": receipt.get("receipt_id"),
    }
