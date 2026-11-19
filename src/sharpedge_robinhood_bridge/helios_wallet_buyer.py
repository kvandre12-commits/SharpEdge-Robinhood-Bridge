"""Convert approved Helios call leads into governed one-contract draft steps."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .trade_intent import ALLOWED_SYMBOLS, OrderIntent, prepare_trade

SCHEMA = "sharpedge.helios_wallet_buyer_handoff.v1"
MAX_WALLET_DOLLARS = 250.0
MAX_LEAD_AGE_MINUTES = 15.0


def _timestamp(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        raise ValueError("lead timestamp must include timezone")
    return parsed.astimezone(UTC)


def _approved_leads(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        lead
        for lead in run.get("leads") or []
        if lead.get("aggregate_decision") == "approve" and lead.get("ladder")
    ]


def _total_debit(leads: list[dict[str, Any]]) -> float:
    return round(
        sum(
            float(item.get("max_debit_dollars") or 0.0)
            for lead in leads
            for item in lead.get("ladder") or []
        ),
        2,
    )


def _validated_thesis(lead: dict[str, Any]) -> dict[str, Any]:
    thesis = dict((lead.get("entry_handoff") or {}).get("entry_thesis_snapshot") or {})
    thesis_id = thesis.pop("thesis_id", None)
    canonical = json.dumps(thesis, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    observed = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if not thesis or thesis.get("schema") != "sharpedge.helios_entry_thesis.v1":
        raise ValueError("immutable Helios entry thesis is missing")
    if thesis_id != observed:
        raise ValueError("Helios entry thesis hash mismatch")
    return {**thesis, "thesis_id": thesis_id}


def _intent(lead: dict[str, Any], rung: dict[str, Any]) -> OrderIntent:
    symbol = str(lead.get("symbol") or "").upper()
    premium = round(float(rung.get("limit_reference") or 0.0), 2)
    thesis = _validated_thesis(lead)
    leg = {
        "right": "call",
        "strike": float(rung["strike"]),
        "expiry": str(rung["expiration"]),
        "action": "buy_to_open",
        "ratio": 1,
        "est_premium": premium,
        "contract_symbol_reference": rung.get("contract_symbol"),
        "selection_context": {
            "policy_name": "helios_nerv_wallet_ladder_v1",
            "strike_selection": "preselected_otm_from_nerv",
            "selected_strike": float(rung["strike"]),
            "candidate_strikes": [float(rung["strike"])],
            "days_to_expiry": int(rung["dte"]),
            "expiration": str(rung["expiration"]),
            "source_contract_symbol": rung.get("contract_symbol"),
        },
    }
    return OrderIntent(
        symbol=symbol,
        side="buy",
        quantity=1,
        order_type="limit",
        limit_price=premium,
        asset="option",
        option_legs=[leg],
        rationale="Helios 12:00-12:30 ET bullish long-call wallet lead.",
        source_signal={"spot": 0, "helios_lead_id": lead.get("lead_id")},
        intent_stage="entry",
        position_effect="open",
        execution_context={
            "helios_lead_id": lead.get("lead_id"),
            "trigger_id": lead.get("lead_id"),
            "wallet_cap_dollars": MAX_WALLET_DOLLARS,
            "seller_handoff_requires_verified_fill": True,
            "entry_thesis_snapshot": thesis,
            "owner_thesis_policy": "context_may_tighten_but_never_loosen_exit_rules",
        },
    )


def build_handoff(run: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    blockers: list[str] = []
    authority = run.get("authority") or {}
    if authority.get("execution_permitted") is not False:
        blockers.append("lead_run_must_be_non_executable")
    if authority.get("broker_action_allowed") is not False:
        blockers.append("lead_run_must_forbid_broker_actions")
    try:
        age_minutes = (now.astimezone(UTC) - _timestamp(run.get("generated_at"))).total_seconds() / 60.0
        if age_minutes < 0 or age_minutes > MAX_LEAD_AGE_MINUTES:
            blockers.append("lead_run_stale_or_future_dated")
    except (TypeError, ValueError):
        blockers.append("lead_run_timestamp_invalid")
        age_minutes = None

    leads = _approved_leads(run)
    debit = _total_debit(leads)
    if not leads:
        blockers.append("no_approved_helios_leads")
    if debit <= 0 or debit > MAX_WALLET_DOLLARS:
        blockers.append("global_wallet_debit_invalid")
    for lead in leads:
        try:
            _validated_thesis(lead)
        except ValueError:
            blockers.append(f"invalid_entry_thesis:{str(lead.get('symbol') or '').upper()}")

    steps: list[dict[str, Any]] = []
    blocked_leads: list[dict[str, Any]] = []
    if not blockers:
        for lead in leads:
            symbol = str(lead.get("symbol") or "").upper()
            if symbol not in ALLOWED_SYMBOLS:
                blocked_leads.append(
                    {
                        "symbol": symbol,
                        "lead_id": lead.get("lead_id"),
                        "reason": "symbol_blocked_by_bridge_allowlist",
                        "allowed_symbols": sorted(ALLOWED_SYMBOLS),
                    }
                )
                continue
            for index, rung in enumerate(lead.get("ladder") or [], start=1):
                result = prepare_trade(_intent(lead, rung), command="create_order_draft")
                steps.append(
                    {
                        "step_id": f"{symbol.lower()}_call_{index}",
                        "symbol": symbol,
                        "lead_id": lead.get("lead_id"),
                        "contract_symbol_reference": rung.get("contract_symbol"),
                        "max_debit_dollars": rung.get("max_debit_dollars"),
                        "status": result["status"],
                        "route": result["route"],
                        "approval_policy": result["approval_policy"],
                        "risk": result["risk"],
                        "delegation_payload": result["delegation_payload"],
                    }
                )

    runnable = bool(steps) and all(step["status"] == "awaiting_operator_confirm" for step in steps)
    return {
        "schema": SCHEMA,
        "created_at": now.astimezone(UTC).isoformat(),
        "source_run_id": run.get("run_id"),
        "source_age_minutes": round(age_minutes, 2) if age_minutes is not None else None,
        "wallet": {
            "cap_dollars": MAX_WALLET_DOLLARS,
            "proposed_debit_dollars": debit,
            "step_count": len(steps),
        },
        "status": "awaiting_operator_confirm" if runnable else "blocked",
        "blockers": blockers,
        "blocked_leads": blocked_leads,
        "draft_steps": steps,
        "operator_gate": {
            "required": True,
            "confirmation_scope": "each_one_contract_draft_step",
            "submit_order_allowed": False,
        },
        "fill_handoff": {
            "next_state": "OPEN_POSITION",
            "requires_verified_fill_receipts": True,
            "seller_may_assume_ownership_before_receipt": False,
            "preserve_entry_thesis_snapshot": True,
            "owner_precedence": [
                "verified_position_facts",
                "hard_risk_expiry_liquidity_rules",
                "broken_thesis_may_accelerate_exit",
                "valid_thesis_cannot_delay_mandatory_exit",
            ],
        },
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lead-run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    run = json.loads(args.lead_run.read_text(encoding="utf-8"))
    payload = build_handoff(run, now=datetime.now(UTC))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(json.dumps({"status": payload["status"], "steps": len(payload["draft_steps"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["build_handoff"]
