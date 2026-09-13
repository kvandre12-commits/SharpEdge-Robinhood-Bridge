from __future__ import annotations

from datetime import date, datetime
from typing import Any

ODTE_STRIKE_OFFSET_STEPS = 4
ATM_STRIKE_OFFSET_STEPS = 0
SWING_DTE_TARGET = 21
SWING_DTE_TOLERANCE = 3


def _coerce_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_expiry(signal: dict[str, Any]) -> date | None:
    expiry_text = str(signal.get("exp") or "").strip()
    if not expiry_text:
        return None
    try:
        return datetime.strptime(expiry_text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _days_to_expiry(signal: dict[str, Any], now: datetime | None = None) -> int | None:
    explicit = _coerce_float(
        signal.get("contract_dte")
        or signal.get("target_dte")
        or signal.get("dte")
        or signal.get("days_to_expiry")
    )
    if explicit is not None:
        return int(round(explicit))
    expiry = _parse_expiry(signal)
    if expiry is None:
        return None
    anchor = (now or datetime.now()).date()
    return (expiry - anchor).days


def resolve_contract_selection(
    signal: dict[str, Any],
    right: str,
    *,
    now: datetime | None = None,
    strike_offset_override: int | None = None,
) -> dict[str, Any]:
    """Resolve the setup-core contract-selection policy for a leg."""
    if strike_offset_override is not None:
        offset = int(strike_offset_override)
        return {
            "policy_name": "manual_override",
            "policy_family": "custom",
            "days_to_expiry": _days_to_expiry(signal, now),
            "target_dte": None,
            "strike_offset_steps": offset,
            "candidate_strike_offsets": [offset],
            "strike_selection": "custom",
            "right": right.lower(),
            "rationale": "Explicit strike offset override supplied by caller.",
        }

    days_to_expiry = _days_to_expiry(signal, now)
    if days_to_expiry == 0:
        return {
            "policy_name": "odte_otm_ladder",
            "policy_family": "intraday_execution",
            "days_to_expiry": 0,
            "target_dte": 0,
            "strike_offset_steps": 1,
            "candidate_strike_offsets": list(range(1, ODTE_STRIKE_OFFSET_STEPS + 1)),
            "strike_selection": "candidate_ladder",
            "right": right.lower(),
            "rationale": "0DTE setup carries the first four OTM strikes as the candidate ladder for intraday execution.",
        }
    if (
        days_to_expiry is not None
        and abs(days_to_expiry - SWING_DTE_TARGET) <= SWING_DTE_TOLERANCE
    ):
        return {
            "policy_name": "swing_21dte_atm",
            "policy_family": "swing_execution",
            "days_to_expiry": days_to_expiry,
            "target_dte": SWING_DTE_TARGET,
            "strike_offset_steps": ATM_STRIKE_OFFSET_STEPS,
            "candidate_strike_offsets": [ATM_STRIKE_OFFSET_STEPS],
            "strike_selection": "atm",
            "right": right.lower(),
            "rationale": "~21DTE setup stays ATM for the swing-contract baseline.",
        }
    return {
        "policy_name": "default_atm",
        "policy_family": "fallback",
        "days_to_expiry": days_to_expiry,
        "target_dte": None,
        "strike_offset_steps": ATM_STRIKE_OFFSET_STEPS,
        "candidate_strike_offsets": [ATM_STRIKE_OFFSET_STEPS],
        "strike_selection": "atm",
        "right": right.lower(),
        "rationale": "No specialized setup horizon matched; using ATM fallback.",
    }


__all__ = ["resolve_contract_selection"]
