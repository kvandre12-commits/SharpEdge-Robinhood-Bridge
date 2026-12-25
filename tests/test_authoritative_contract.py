from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sharpedge_robinhood_bridge import trade_intent
from sharpedge_robinhood_bridge.analytics_context import AnalyticsContext
from sharpedge_robinhood_bridge.authoritative_contract import (
    decide_with_contract,
    policy_manifest,
    validate_signal,
    verify_receipt,
)

NOW = datetime(2026, 12, 4, 19, 40, tzinfo=UTC)


def signal(**updates):
    value = {
        "schema": "sharpedge.signal.v1",
        "ts": NOW.isoformat(),
        "symbol": "SPY",
        "spot": 500.0,
        "spot_source": "provider-A",
        "price_authority": {
            "provider": "provider-A",
            "price_feed_stale": False,
            "analysis_bar_stale": False,
        },
        "gamma_regime": "negative",
        "vs_vwap": 0.10,
        "mom15": 0.10,
        "vol_mult": 2.0,
        "call_wall": 510.0,
        "put_wall": 490.0,
        "atm_iv": 0.20,
        "exp": "2026-12-18",
    }
    value.update(updates)
    return value


def analytics():
    return AnalyticsContext(
        available=True, fresh=True, note="contract-test",
        prob_trend=0.70, prob_range=0.30, final_bias="TREND",
    )


def test_valid_trade_is_only_an_operator_gated_proposal(monkeypatch):
    monkeypatch.setattr(trade_intent, "apply_whale_veto", lambda decision, **_: decision)
    receipt = decide_with_contract(signal(), now=NOW, analytics=analytics())
    assert receipt["action"] == "trade"
    assert receipt["status"] == "proposal"
    assert receipt["execution"]["status"] == "awaiting_operator_confirm"
    assert receipt["execution"]["route"] == "chatgpt_delegate"
    assert receipt["execution"]["approval_policy"] == "operator_confirm_required"
    assert verify_receipt(receipt, signal())["accepted"] is True


def test_stale_input_fails_closed_without_running_model():
    stale = signal(ts=(NOW - timedelta(hours=1)).isoformat())
    receipt = decide_with_contract(stale, now=NOW, analytics=analytics())
    assert receipt["status"] == "invalid_input"
    assert receipt["action"] == "stand_down"
    assert "signal_stale" in receipt["input_blocks"]
    assert receipt["model_output"] is None
    assert receipt["execution"] is None


def test_provider_change_preserves_decision_semantics(monkeypatch):
    monkeypatch.setattr(trade_intent, "apply_whale_veto", lambda decision, **_: decision)
    first = signal()
    second = signal(
        spot_source="provider-B",
        price_authority={
            "provider": "provider-B", "price_feed_stale": False,
            "analysis_bar_stale": False,
        },
    )
    a = decide_with_contract(first, now=NOW, analytics=analytics())
    b = decide_with_contract(second, now=NOW, analytics=analytics())
    assert a["decision_input_sha256"] == b["decision_input_sha256"]
    assert a["input_sha256"] != b["input_sha256"]  # forensic identity still exact
    assert a["action"] == b["action"] == "trade"
    assert a["reason_code"] == b["reason_code"]


def test_independent_verifier_rejects_modified_receipt(monkeypatch):
    monkeypatch.setattr(trade_intent, "apply_whale_veto", lambda decision, **_: decision)
    original_signal = signal()
    receipt = decide_with_contract(original_signal, now=NOW, analytics=analytics())
    receipt["reason"] = "tampered to sound more certain"
    verdict = verify_receipt(receipt, original_signal)
    assert verdict["accepted"] is False
    assert "receipt_id" in verdict["failed"]


def test_input_contract_rejects_unknown_regime_and_stale_price_authority():
    bad = signal(
        gamma_regime="mystery",
        price_authority={"price_feed_stale": True, "analysis_bar_stale": True},
    )
    blocks = validate_signal(bad, now=NOW)
    assert "gamma_regime_not_authoritative" in blocks
    assert "price_feed_stale" in blocks
    assert "analysis_bar_stale" in blocks


def test_policy_names_what_is_and_is_not_authoritative():
    manifest = policy_manifest()
    assert manifest["execution_contract"]["autonomous_submit"] is False
    assert manifest["authority_precedence"][0] == "input_contract"
    assert "event_radar" in manifest["non_authoritative_context"]
    assert "fair_value_gaps" in manifest["non_authoritative_context"]
    assert manifest["known_contract_debt"]
