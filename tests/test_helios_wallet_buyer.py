from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

from sharpedge_robinhood_bridge.helios_wallet_buyer import build_handoff

NOW = datetime(2026, 11, 19, 17, 5, tzinfo=UTC)


def _rung(symbol, index, cost=90.0):
    premium = cost / 100.0
    return {
        "contract_symbol": f"{symbol}_CALL_{index}",
        "expiration": "2026-11-20",
        "dte": 1,
        "strike": 735 + index,
        "quantity": 1,
        "limit_reference": premium,
        "max_debit_dollars": cost,
    }


def _thesis(symbol="SPY"):
    thesis = {
        "schema": "sharpedge.helios_entry_thesis.v1",
        "captured_at": NOW.isoformat(),
        "symbol": symbol,
        "trigger": {"triggered": True},
        "nearest_refill_target": 739.95,
        "strategy": "long_otm_call_wallet_ladder",
        "seller_policy_at_entry": {"profit_management_starts_pct": 20},
        "source_hashes": {"nerv": "a" * 64},
        "owner_usage": {
            "context_only": True,
            "may_tighten_exit": True,
            "may_loosen_risk_or_expiry_exit": False,
            "may_authorize_add_or_rebuy": False,
        },
    }
    canonical = json.dumps(thesis, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    thesis["thesis_id"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return thesis


def _lead(symbol="SPY", costs=(90.0, 80.0)):
    return {
        "symbol": symbol,
        "lead_id": f"{symbol.lower()}-lead",
        "aggregate_decision": "approve",
        "ladder": [_rung(symbol, index, cost) for index, cost in enumerate(costs)],
        "entry_handoff": {"entry_thesis_snapshot": _thesis(symbol)},
    }


def _run(*leads, generated_at=None):
    return {
        "schema": "sharpedge.helios_call_ladder_run.v1",
        "run_id": "run-1",
        "generated_at": (generated_at or NOW).isoformat(),
        "leads": list(leads or [_lead()]),
        "authority": {
            "authoritative": False,
            "execution_permitted": False,
            "broker_action_allowed": False,
        },
    }


def test_spy_ladder_becomes_sequential_one_contract_confirm_gated_drafts():
    handoff = build_handoff(_run(_lead("SPY")), now=NOW)

    assert handoff["status"] == "awaiting_operator_confirm"
    assert handoff["wallet"]["proposed_debit_dollars"] == 170
    assert len(handoff["draft_steps"]) == 2
    for step in handoff["draft_steps"]:
        assert step["status"] == "awaiting_operator_confirm"
        assert step["approval_policy"] == "operator_confirm_required"
        assert step["delegation_payload"]["quantity"] == 1
        assert step["delegation_payload"]["asset"] == "option"
        assert step["delegation_payload"]["option_legs"][0]["action"] == "buy_to_open"
        thesis = step["delegation_payload"]["execution_context"]["entry_thesis_snapshot"]
        assert thesis["thesis_id"] == _thesis()["thesis_id"]
        assert (
            step["delegation_payload"]["execution_context"]["owner_thesis_policy"]
            == "context_may_tighten_but_never_loosen_exit_rules"
        )
    assert handoff["operator_gate"]["submit_order_allowed"] is False
    assert handoff["fill_handoff"]["requires_verified_fill_receipts"] is True
    assert handoff["fill_handoff"]["preserve_entry_thesis_snapshot"] is True


def test_nvda_is_blocked_by_current_bridge_allowlist():
    handoff = build_handoff(_run(_lead("NVDA")), now=NOW)

    assert handoff["status"] == "blocked"
    assert handoff["draft_steps"] == []
    assert handoff["blocked_leads"][0]["reason"] == "symbol_blocked_by_bridge_allowlist"
    assert handoff["blocked_leads"][0]["allowed_symbols"] == ["SPY"]


def test_shared_wallet_over_250_is_blocked_before_draft_creation():
    handoff = build_handoff(_run(_lead("SPY", costs=(100, 100, 60))), now=NOW)

    assert handoff["status"] == "blocked"
    assert "global_wallet_debit_invalid" in handoff["blockers"]
    assert handoff["draft_steps"] == []


def test_stale_lead_is_blocked():
    handoff = build_handoff(
        _run(_lead("SPY"), generated_at=NOW - timedelta(minutes=16)), now=NOW
    )

    assert handoff["status"] == "blocked"
    assert "lead_run_stale_or_future_dated" in handoff["blockers"]


def test_tampered_thesis_blocks_every_draft():
    lead = _lead("SPY")
    lead["entry_handoff"]["entry_thesis_snapshot"]["nearest_refill_target"] = 999

    handoff = build_handoff(_run(lead), now=NOW)

    assert handoff["status"] == "blocked"
    assert "invalid_entry_thesis:SPY" in handoff["blockers"]
    assert handoff["draft_steps"] == []


def test_unapproved_lead_cannot_create_draft():
    lead = _lead("SPY")
    lead["aggregate_decision"] = "abstain"

    handoff = build_handoff(_run(lead), now=NOW)

    assert handoff["status"] == "blocked"
    assert "no_approved_helios_leads" in handoff["blockers"]
    assert handoff["draft_steps"] == []
