"""Tier-2 governed account-snapshot projection.

Transport-independent and strictly read-only. This module converts
caller-supplied Robinhood source payloads (or errors) into a deterministic,
masked agent-context projection. It NEVER authenticates, contacts Robinhood,
places/reviews/cancels/replaces orders, mutates watchlists, or invokes any
execution connector.

Design rules (see the SharpEdge skill stack and ``analytics_context`` /
``position_feedback`` conventions):

    * Money is always ``Decimal``, never ``float``.
    * Absent data is never translated into a zero balance.
    * Stale and failed sources may be represented and explained, but must never
      be treated as current.
    * Every source is honestly classified: with-data, valid-empty, missing,
      failed, or stale.
    * The raw account identifier is never exposed; identity is masked, and
      malformed identity fails closed.

Architecture boundary: this is only the Tier-2 operational projection. It does
not implement the Tier-1 raw observation cache, cache cleanup, or Tier-3
governance receipts. It records per-source snapshot references so a future
receipt layer can pin the evidence, but it does not couple to ``trade_intent``,
cockpit submission, or any connector execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Protocol, runtime_checkable

SCHEMA = "sharpedge.account_snapshot.v1"

# --- Source classification states -------------------------------------------
STATUS_WITH_DATA = "with_data"
STATUS_VALID_EMPTY = "valid_empty"
STATUS_MISSING = "missing"
STATUS_FAILED = "failed"
STATUS_STALE = "stale"

# A source whose payload we can trust as current context.
_CURRENT_STATES = frozenset({STATUS_WITH_DATA, STATUS_VALID_EMPTY})

# --- Canonical source names --------------------------------------------------
SOURCE_ACCOUNT = "account"
SOURCE_EQUITY_POSITIONS = "equity_positions"
SOURCE_OPTION_POSITIONS = "option_positions"
SOURCE_ORDERS = "orders"
EXPECTED_SOURCES: tuple[str, ...] = (
    SOURCE_ACCOUNT,
    SOURCE_EQUITY_POSITIONS,
    SOURCE_OPTION_POSITIONS,
    SOURCE_ORDERS,
)

# --- Overall verdicts --------------------------------------------------------
FRESHNESS_CURRENT = "current"
FRESHNESS_PARTIALLY_STALE = "partially_stale"
FRESHNESS_STALE = "stale"
FRESHNESS_UNKNOWN = "unknown"

COMPLETENESS_COMPLETE = "complete"
COMPLETENESS_PARTIAL = "partial"
COMPLETENESS_EMPTY = "empty"

# A source observed more than this many seconds before ``as_of`` is stale.
DEFAULT_MAX_AGE_SECONDS = 120.0


@dataclass(frozen=True)
class SourceInput:
    """A single caller-supplied source observation.

    The caller performs any real broker/network read elsewhere and hands the
    already-fetched ``data`` (or ``error``) to this projection. Omitting a
    source from the input mapping is equivalent to ``supplied=False``.
    """

    data: Any = None
    error: str = ""
    supplied: bool = True
    stale: bool = False
    observed_at: str | None = None
    snapshot_id: str | None = None


@runtime_checkable
class SourceReader(Protocol):
    """Injected read interface equivalent to an explicit source mapping."""

    def read_sources(self) -> Mapping[str, SourceInput]:
        ...


@dataclass(frozen=True)
class SourceStatus:
    """Honest per-source classification and provenance."""

    name: str
    status: str
    observed_at: str | None
    snapshot_id: str | None
    note: str

    @property
    def is_current(self) -> bool:
        return self.status in _CURRENT_STATES


@dataclass(frozen=True)
class AccountSnapshot:
    """Deterministic, masked, read-only projection of account context."""

    schema: str
    as_of: str
    masked_account_id: str | None
    portfolio_value: Decimal | None
    cash: Decimal | None
    buying_power: Decimal | None
    equity_positions: tuple[dict[str, Any], ...]
    option_positions: tuple[dict[str, Any], ...]
    pending_orders: tuple[dict[str, Any], ...]
    recent_orders: tuple[dict[str, Any], ...]
    sources: tuple[SourceStatus, ...]
    source_snapshot_refs: tuple[dict[str, Any], ...]
    freshness: str
    completeness: str
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Native mapping; monetary values remain ``Decimal``."""
        return _to_native(self)

    def to_serializable(self) -> dict[str, Any]:
        """JSON-safe mapping; ``Decimal`` becomes a string, tuples become lists."""
        return _to_serializable(self)

    def to_json(self) -> str:
        """Deterministic JSON: sorted keys, stringified decimals."""
        import json

        return json.dumps(
            self.to_serializable(), sort_keys=True, separators=(",", ":")
        )


# --- Value coercion helpers --------------------------------------------------
def _to_decimal(value: Any) -> Decimal | None:
    """Coerce a monetary value to ``Decimal`` without ever using ``float``.

    Absent values return ``None`` (never a zero balance). Floats are routed
    through ``str`` so we never inherit binary-float imprecision.
    """
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):  # bool is an int subclass; reject it explicitly
        return None
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return None
    try:
        return Decimal(value.strip())
    except (InvalidOperation, ValueError):
        return None


def _opaque_str(value: Any) -> str:
    """Preserve broker identifiers as opaque strings; never reformat them."""
    return "" if value is None else str(value)


def _clean_str(value: Any) -> str:
    return "" if value is None else str(value).strip()


# --- Identity masking --------------------------------------------------------
_ID_ALLOWED_EXTRA = frozenset("-_")


def _validate_account_id(value: Any) -> str | None:
    """Return a cleaned identifier if well-formed, else ``None``.

    Well-formed means a non-empty string of alphanumerics (plus ``-``/``_``)
    at least four characters long. Anything else is malformed and callers must
    fail closed rather than guess.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) < 4:
        return None
    if not all(ch.isalnum() or ch in _ID_ALLOWED_EXTRA for ch in text):
        return None
    return text


def mask_account_identifier(value: Any) -> str | None:
    """Mask a raw account identifier, revealing only the last four characters.

    Returns ``None`` for malformed input. The raw identifier is never returned
    and never embedded in the masked value beyond its final four characters.
    """
    cleaned = _validate_account_id(value)
    if cleaned is None:
        return None
    return "*" * (len(cleaned) - 4) + cleaned[-4:]


# --- Freshness ---------------------------------------------------------------
def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_age_stale(
    observed_at: str | None,
    as_of: datetime,
    max_age_seconds: float | None,
) -> bool:
    if max_age_seconds is None:
        return False
    observed = _parse_iso(observed_at)
    if observed is None:
        return False
    age = (as_of - observed).total_seconds()
    return age > max_age_seconds


# --- Source classification ---------------------------------------------------
def _is_empty_payload(data: Any) -> bool:
    if data is None:
        return True
    if isinstance(data, (list, tuple, set, dict, str)):
        return len(data) == 0
    return False


def _classify(
    src: SourceInput,
    *,
    as_of: datetime,
    max_age_seconds: float | None,
    is_empty: bool,
) -> tuple[str, str]:
    """Return ``(status, note)`` for one source. Precedence is fixed."""
    if not src.supplied:
        return STATUS_MISSING, "source not supplied"
    if src.error:
        return STATUS_FAILED, f"source failed: {src.error}"
    if src.stale or _is_age_stale(src.observed_at, as_of, max_age_seconds):
        return STATUS_STALE, "source is stale - not treated as current"
    if is_empty:
        return STATUS_VALID_EMPTY, "source successful but empty"
    return STATUS_WITH_DATA, "source successful with data"


# --- Section projections -----------------------------------------------------
def _project_equity_positions(rows: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(rows, (list, tuple)):
        return ()
    projected: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        projected.append(
            {
                "symbol": _clean_str(row.get("symbol")).upper(),
                "quantity": _to_decimal(row.get("quantity")),
                "average_buy_price": _to_decimal(row.get("average_buy_price")),
                "market_value": _to_decimal(row.get("market_value")),
            }
        )
    return tuple(projected)


def _project_option_positions(rows: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(rows, (list, tuple)):
        return ()
    projected: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        projected.append(
            {
                "symbol": _clean_str(row.get("symbol")).upper(),
                "right": _clean_str(row.get("right")).lower(),
                "strike": _to_decimal(row.get("strike")),
                "expiry": _clean_str(row.get("expiry")),
                "quantity": _to_decimal(row.get("quantity")),
                "average_price": _to_decimal(row.get("average_price")),
            }
        )
    return tuple(projected)


def _project_orders(rows: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(rows, (list, tuple)):
        return ()
    projected: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        projected.append(
            {
                "order_id": _opaque_str(row.get("id") or row.get("order_id")),
                "symbol": _clean_str(row.get("symbol")).upper(),
                "asset_type": _clean_str(row.get("asset_type")).lower(),
                "side": _clean_str(row.get("side")).lower(),
                "type": _clean_str(row.get("type")).lower(),
                "state": _clean_str(row.get("state")).lower(),
                "quantity": _to_decimal(row.get("quantity")),
                "price": _to_decimal(row.get("price")),
                "created_at": _clean_str(row.get("created_at")) or None,
            }
        )
    return tuple(projected)


def _account_fields(
    status: str, data: Any
) -> tuple[str | None, Decimal | None, Decimal | None, Decimal | None, str]:
    """Project the account identity/balances, failing closed on bad identity.

    Returns ``(masked_id, portfolio_value, cash, buying_power, note)``. When the
    identity is malformed, the whole section is denied (all ``None``) so no
    snapshot is ever tied to an unverified account.
    """
    if status not in _CURRENT_STATES or not isinstance(data, dict):
        return None, None, None, None, ""

    if "account_number" in data:
        masked = mask_account_identifier(data.get("account_number"))
        if masked is None:
            # Present-but-malformed identity: fail closed, leak nothing.
            return None, None, None, None, "identity malformed - failed closed"
    else:
        masked = None

    portfolio_value = _to_decimal(data.get("portfolio_value"))
    cash = _to_decimal(data.get("cash"))
    buying_power = _to_decimal(data.get("buying_power"))
    note = "" if masked is not None else "no account identifier supplied"
    return masked, portfolio_value, cash, buying_power, note


# --- Verdicts ----------------------------------------------------------------
def _freshness_verdict(statuses: tuple[SourceStatus, ...]) -> str:
    supplied = [s for s in statuses if s.status != STATUS_MISSING]
    if not supplied:
        return FRESHNESS_UNKNOWN
    current = [s for s in supplied if s.is_current]
    stale_or_failed = [
        s for s in supplied if s.status in (STATUS_STALE, STATUS_FAILED)
    ]
    if not stale_or_failed:
        return FRESHNESS_CURRENT
    if current:
        return FRESHNESS_PARTIALLY_STALE
    return FRESHNESS_STALE


def _completeness_verdict(statuses: Mapping[str, SourceStatus]) -> str:
    expected = [statuses.get(name) for name in EXPECTED_SOURCES]
    current = [s for s in expected if s is not None and s.is_current]
    if len(current) == len(EXPECTED_SOURCES):
        return COMPLETENESS_COMPLETE
    if current:
        return COMPLETENESS_PARTIAL
    return COMPLETENESS_EMPTY


# --- Serialization helpers ---------------------------------------------------
def _to_native(value: Any) -> Any:
    if isinstance(value, (AccountSnapshot, SourceStatus)):
        return {k: _to_native(v) for k, v in vars(value).items()}
    if isinstance(value, dict):
        return {k: _to_native(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_native(v) for v in value]
    return value


def _to_serializable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (AccountSnapshot, SourceStatus)):
        return {k: _to_serializable(v) for k, v in vars(value).items()}
    if isinstance(value, dict):
        return {k: _to_serializable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_serializable(v) for v in value]
    return value


# --- Public builder ----------------------------------------------------------
def _resolve_sources(
    sources: Mapping[str, SourceInput] | SourceReader,
) -> Mapping[str, SourceInput]:
    if isinstance(sources, SourceReader) and not isinstance(sources, Mapping):
        return sources.read_sources()
    return sources  # type: ignore[return-value]


def build_account_snapshot(
    sources: Mapping[str, SourceInput] | SourceReader,
    *,
    as_of: datetime | None = None,
    max_age_seconds: float | None = DEFAULT_MAX_AGE_SECONDS,
) -> AccountSnapshot:
    """Project caller-supplied source observations into an account snapshot.

    ``sources`` is either an explicit ``{source_name: SourceInput}`` mapping or
    an injected :class:`SourceReader`. No network or broker I/O is performed
    here; absent sources are honestly reported as missing.
    """
    resolved = _resolve_sources(sources)
    now = as_of or datetime.now(timezone.utc)
    as_of_iso = now.isoformat()

    # Classify every expected source plus any extra caller-supplied source.
    ordered_names = list(EXPECTED_SOURCES) + sorted(
        name for name in resolved if name not in EXPECTED_SOURCES
    )

    status_list: list[SourceStatus] = []
    status_by_name: dict[str, SourceStatus] = {}
    refs: list[dict[str, Any]] = []
    inputs: dict[str, SourceInput] = {}

    for name in ordered_names:
        src = resolved.get(name, SourceInput(supplied=False))
        inputs[name] = src
        status, note = _classify(
            src,
            as_of=now,
            max_age_seconds=max_age_seconds,
            is_empty=_is_empty_payload(src.data),
        )
        source_status = SourceStatus(
            name=name,
            status=status,
            observed_at=src.observed_at,
            snapshot_id=src.snapshot_id,
            note=note,
        )
        status_list.append(source_status)
        status_by_name[name] = source_status
        refs.append(
            {
                "source": name,
                "snapshot_id": src.snapshot_id,
                "observed_at": src.observed_at,
                "status": status,
            }
        )

    # Project each typed section only from current (trusted) sources.
    account_status = status_by_name[SOURCE_ACCOUNT]
    masked_id, portfolio_value, cash, buying_power, account_note = _account_fields(
        account_status.status, inputs[SOURCE_ACCOUNT].data
    )
    if account_note:
        # Fold identity outcome into the account source note without losing the
        # original classification note.
        merged = f"{account_status.note}; {account_note}"
        replacement = SourceStatus(
            name=account_status.name,
            status=account_status.status,
            observed_at=account_status.observed_at,
            snapshot_id=account_status.snapshot_id,
            note=merged,
        )
        status_by_name[SOURCE_ACCOUNT] = replacement
        status_list = [replacement if s.name == SOURCE_ACCOUNT else s for s in status_list]

    equity_positions = (
        _project_equity_positions(inputs[SOURCE_EQUITY_POSITIONS].data)
        if status_by_name[SOURCE_EQUITY_POSITIONS].is_current
        else ()
    )
    option_positions = (
        _project_option_positions(inputs[SOURCE_OPTION_POSITIONS].data)
        if status_by_name[SOURCE_OPTION_POSITIONS].is_current
        else ()
    )

    pending_orders: tuple[dict[str, Any], ...] = ()
    recent_orders: tuple[dict[str, Any], ...] = ()
    if status_by_name[SOURCE_ORDERS].is_current:
        orders_data = inputs[SOURCE_ORDERS].data
        if isinstance(orders_data, dict):
            pending_orders = _project_orders(orders_data.get("pending"))
            recent_orders = _project_orders(orders_data.get("recent"))

    statuses = tuple(status_list)
    freshness = _freshness_verdict(statuses)
    completeness = _completeness_verdict(status_by_name)

    notes: list[str] = []
    if freshness != FRESHNESS_CURRENT:
        notes.append(f"freshness={freshness}: not all sources are current")
    if completeness != COMPLETENESS_COMPLETE:
        notes.append(
            f"completeness={completeness}: snapshot is partial or empty"
        )

    return AccountSnapshot(
        schema=SCHEMA,
        as_of=as_of_iso,
        masked_account_id=masked_id,
        portfolio_value=portfolio_value,
        cash=cash,
        buying_power=buying_power,
        equity_positions=equity_positions,
        option_positions=option_positions,
        pending_orders=pending_orders,
        recent_orders=recent_orders,
        sources=statuses,
        source_snapshot_refs=tuple(refs),
        freshness=freshness,
        completeness=completeness,
        notes=tuple(notes),
    )


__all__ = [
    "SCHEMA",
    "STATUS_WITH_DATA",
    "STATUS_VALID_EMPTY",
    "STATUS_MISSING",
    "STATUS_FAILED",
    "STATUS_STALE",
    "SOURCE_ACCOUNT",
    "SOURCE_EQUITY_POSITIONS",
    "SOURCE_OPTION_POSITIONS",
    "SOURCE_ORDERS",
    "EXPECTED_SOURCES",
    "FRESHNESS_CURRENT",
    "FRESHNESS_PARTIALLY_STALE",
    "FRESHNESS_STALE",
    "FRESHNESS_UNKNOWN",
    "COMPLETENESS_COMPLETE",
    "COMPLETENESS_PARTIAL",
    "COMPLETENESS_EMPTY",
    "DEFAULT_MAX_AGE_SECONDS",
    "SourceInput",
    "SourceReader",
    "SourceStatus",
    "AccountSnapshot",
    "mask_account_identifier",
    "build_account_snapshot",
]
