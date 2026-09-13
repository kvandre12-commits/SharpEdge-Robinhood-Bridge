from __future__ import annotations

import json
import socket
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from sharpedge_robinhood_bridge import account_snapshot as mod
from sharpedge_robinhood_bridge.account_snapshot import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_EMPTY,
    COMPLETENESS_PARTIAL,
    FRESHNESS_CURRENT,
    FRESHNESS_PARTIALLY_STALE,
    FRESHNESS_STALE,
    FRESHNESS_UNKNOWN,
    SOURCE_ACCOUNT,
    SOURCE_EQUITY_POSITIONS,
    SOURCE_OPTION_POSITIONS,
    SOURCE_ORDERS,
    STATUS_FAILED,
    STATUS_MISSING,
    STATUS_STALE,
    STATUS_VALID_EMPTY,
    STATUS_WITH_DATA,
    SourceInput,
    build_account_snapshot,
    mask_account_identifier,
)

AS_OF = datetime(2024, 1, 2, 15, 30, 0, tzinfo=timezone.utc)
RAW_ACCOUNT = "1AB2C3D4E5"


def _status(snapshot, name):
    return next(s for s in snapshot.sources if s.name == name)


def _full_sources() -> dict[str, SourceInput]:
    fresh = AS_OF.isoformat()
    return {
        SOURCE_ACCOUNT: SourceInput(
            data={
                "account_number": RAW_ACCOUNT,
                "portfolio_value": "12345.67",
                "cash": "2500.50",
                "buying_power": "5000.00",
            },
            observed_at=fresh,
            snapshot_id="acct-snap-1",
        ),
        SOURCE_EQUITY_POSITIONS: SourceInput(
            data=[
                {
                    "symbol": "spy",
                    "quantity": "3",
                    "average_buy_price": "470.10",
                    "market_value": "1410.30",
                }
            ],
            observed_at=fresh,
            snapshot_id="eq-snap-1",
        ),
        SOURCE_OPTION_POSITIONS: SourceInput(
            data=[
                {
                    "symbol": "spy",
                    "right": "CALL",
                    "strike": "475",
                    "expiry": "2024-01-19",
                    "quantity": "1",
                    "average_price": "3.10",
                }
            ],
            observed_at=fresh,
            snapshot_id="opt-snap-1",
        ),
        SOURCE_ORDERS: SourceInput(
            data={
                "pending": [
                    {"id": "RH-PENDING-0xAB", "symbol": "spy", "state": "queued"}
                ],
                "recent": [
                    {"id": "RH-DONE-0xCD", "symbol": "spy", "state": "filled"}
                ],
            },
            observed_at=fresh,
            snapshot_id="ord-snap-1",
        ),
    }


class DecimalPrecisionTests(unittest.TestCase):
    def test_monetary_values_are_exact_decimals_never_float(self) -> None:
        snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)

        self.assertEqual(snapshot.portfolio_value, Decimal("12345.67"))
        self.assertEqual(snapshot.cash, Decimal("2500.50"))
        self.assertEqual(snapshot.buying_power, Decimal("5000.00"))
        for value in (
            snapshot.portfolio_value,
            snapshot.cash,
            snapshot.buying_power,
        ):
            self.assertIsInstance(value, Decimal)
            self.assertNotIsInstance(value, float)

        equity = snapshot.equity_positions[0]
        self.assertEqual(equity["average_buy_price"], Decimal("470.10"))
        self.assertEqual(equity["market_value"], Decimal("1410.30"))
        option = snapshot.option_positions[0]
        self.assertEqual(option["strike"], Decimal("475"))
        self.assertEqual(option["average_price"], Decimal("3.10"))

    def test_float_input_does_not_leak_binary_imprecision(self) -> None:
        sources = {
            SOURCE_ACCOUNT: SourceInput(
                data={"account_number": RAW_ACCOUNT, "cash": 0.1},
                observed_at=AS_OF.isoformat(),
            )
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)
        # Routed through str(), so it is exactly Decimal("0.1").
        self.assertEqual(snapshot.cash, Decimal("0.1"))

    def test_absent_balance_is_none_not_zero(self) -> None:
        sources = {
            SOURCE_ACCOUNT: SourceInput(
                data={"account_number": RAW_ACCOUNT},
                observed_at=AS_OF.isoformat(),
            )
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)
        self.assertIsNone(snapshot.portfolio_value)
        self.assertIsNone(snapshot.cash)
        self.assertIsNone(snapshot.buying_power)


class MaskingTests(unittest.TestCase):
    def test_masking_reveals_only_last_four_and_hides_raw(self) -> None:
        snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)
        self.assertEqual(snapshot.masked_account_id, "******D4E5")

        serialized = snapshot.to_json()
        self.assertNotIn(RAW_ACCOUNT, serialized)
        self.assertNotIn("1AB2C3D4", serialized)

    def test_mask_helper_direct(self) -> None:
        self.assertEqual(mask_account_identifier("1234567890"), "******7890")
        self.assertIsNone(mask_account_identifier(""))
        self.assertIsNone(mask_account_identifier(None))
        self.assertIsNone(mask_account_identifier(123456))

    def test_no_raw_identifier_anywhere_in_native_or_serialized(self) -> None:
        snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)
        blob = json.dumps(snapshot.to_serializable())
        self.assertNotIn(RAW_ACCOUNT, blob)
        self.assertNotIn(RAW_ACCOUNT, str(snapshot.to_dict()))


class MalformedIdentityTests(unittest.TestCase):
    def test_malformed_identity_fails_closed_and_denies_section(self) -> None:
        sources = {
            SOURCE_ACCOUNT: SourceInput(
                data={
                    "account_number": "!!",  # malformed
                    "portfolio_value": "9999.99",
                    "cash": "1000.00",
                },
                observed_at=AS_OF.isoformat(),
            )
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)

        # Fail closed: no masked id, and balances are denied too.
        self.assertIsNone(snapshot.masked_account_id)
        self.assertIsNone(snapshot.portfolio_value)
        self.assertIsNone(snapshot.cash)
        self.assertIsNone(snapshot.buying_power)
        self.assertIn("failed closed", _status(snapshot, SOURCE_ACCOUNT).note)

        # And absolutely no raw value leaks.
        self.assertNotIn("!!", snapshot.to_json())

    def test_absent_identity_is_distinct_from_malformed(self) -> None:
        sources = {
            SOURCE_ACCOUNT: SourceInput(
                data={"cash": "1000.00"},  # no account_number key at all
                observed_at=AS_OF.isoformat(),
            )
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)
        # Absent identity: masked None, but balances still projected.
        self.assertIsNone(snapshot.masked_account_id)
        self.assertEqual(snapshot.cash, Decimal("1000.00"))
        self.assertIn("no account identifier", _status(snapshot, SOURCE_ACCOUNT).note)


class SourceStateTests(unittest.TestCase):
    def test_missing_failed_and_valid_empty_are_distinct(self) -> None:
        sources = {
            SOURCE_ACCOUNT: SourceInput(
                data={"account_number": RAW_ACCOUNT, "cash": "10.00"},
                observed_at=AS_OF.isoformat(),
            ),
            SOURCE_EQUITY_POSITIONS: SourceInput(
                data=[], observed_at=AS_OF.isoformat()
            ),
            SOURCE_OPTION_POSITIONS: SourceInput(
                error="429 rate limited", supplied=True
            ),
            # SOURCE_ORDERS deliberately omitted -> missing.
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)

        self.assertEqual(_status(snapshot, SOURCE_ACCOUNT).status, STATUS_WITH_DATA)
        self.assertEqual(
            _status(snapshot, SOURCE_EQUITY_POSITIONS).status, STATUS_VALID_EMPTY
        )
        self.assertEqual(
            _status(snapshot, SOURCE_OPTION_POSITIONS).status, STATUS_FAILED
        )
        self.assertEqual(_status(snapshot, SOURCE_ORDERS).status, STATUS_MISSING)

        # Valid-empty yields empty projection; failed/missing yield nothing.
        self.assertEqual(snapshot.equity_positions, ())
        self.assertEqual(snapshot.option_positions, ())
        self.assertEqual(snapshot.pending_orders, ())

    def test_failed_source_data_is_not_projected(self) -> None:
        sources = {
            SOURCE_OPTION_POSITIONS: SourceInput(
                data=[{"symbol": "spy", "right": "call", "quantity": "1"}],
                error="stale token",
            )
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)
        self.assertEqual(_status(snapshot, SOURCE_OPTION_POSITIONS).status, STATUS_FAILED)
        # Even though data was supplied, a failed source is never trusted.
        self.assertEqual(snapshot.option_positions, ())


class StaleSourceTests(unittest.TestCase):
    def test_explicit_stale_flag_is_honored_and_not_current(self) -> None:
        sources = {
            SOURCE_ACCOUNT: SourceInput(
                data={"account_number": RAW_ACCOUNT, "cash": "5.00"},
                stale=True,
                observed_at=AS_OF.isoformat(),
            )
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)
        self.assertEqual(_status(snapshot, SOURCE_ACCOUNT).status, STATUS_STALE)
        # Stale account data is not treated as current: balances denied.
        self.assertIsNone(snapshot.cash)
        self.assertIsNone(snapshot.masked_account_id)

    def test_age_based_staleness_from_observed_at(self) -> None:
        old = (AS_OF - timedelta(seconds=600)).isoformat()
        sources = {
            SOURCE_EQUITY_POSITIONS: SourceInput(
                data=[{"symbol": "spy", "quantity": "1"}],
                observed_at=old,
            )
        }
        snapshot = build_account_snapshot(
            sources, as_of=AS_OF, max_age_seconds=120.0
        )
        self.assertEqual(
            _status(snapshot, SOURCE_EQUITY_POSITIONS).status, STATUS_STALE
        )
        self.assertEqual(snapshot.equity_positions, ())

    def test_all_stale_yields_stale_freshness_verdict(self) -> None:
        sources = {
            name: SourceInput(data={"x": 1}, stale=True)
            for name in (SOURCE_ACCOUNT, SOURCE_EQUITY_POSITIONS)
        }
        snapshot = build_account_snapshot(sources, as_of=AS_OF)
        self.assertEqual(snapshot.freshness, FRESHNESS_STALE)


class VerdictTests(unittest.TestCase):
    def test_full_current_snapshot_is_complete_and_current(self) -> None:
        snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)
        self.assertEqual(snapshot.freshness, FRESHNESS_CURRENT)
        self.assertEqual(snapshot.completeness, COMPLETENESS_COMPLETE)
        self.assertEqual(snapshot.notes, ())

    def test_mixed_source_partial_completeness_is_honest(self) -> None:
        sources = _full_sources()
        sources[SOURCE_OPTION_POSITIONS] = SourceInput(error="timeout")
        del sources[SOURCE_ORDERS]  # missing
        snapshot = build_account_snapshot(sources, as_of=AS_OF)

        self.assertEqual(snapshot.completeness, COMPLETENESS_PARTIAL)
        self.assertEqual(snapshot.freshness, FRESHNESS_PARTIALLY_STALE)
        self.assertTrue(any("completeness=partial" in n for n in snapshot.notes))

    def test_no_sources_is_unknown_and_empty(self) -> None:
        snapshot = build_account_snapshot({}, as_of=AS_OF)
        self.assertEqual(snapshot.freshness, FRESHNESS_UNKNOWN)
        self.assertEqual(snapshot.completeness, COMPLETENESS_EMPTY)
        self.assertIsNone(snapshot.masked_account_id)


class SerializationTests(unittest.TestCase):
    def test_serialization_is_deterministic(self) -> None:
        a = build_account_snapshot(_full_sources(), as_of=AS_OF)
        b = build_account_snapshot(_full_sources(), as_of=AS_OF)
        self.assertEqual(a.to_json(), b.to_json())
        # Sorted keys => stable regardless of insertion order.
        self.assertEqual(a.to_json(), json.dumps(json.loads(a.to_json()), sort_keys=True, separators=(",", ":")))

    def test_decimals_serialize_as_strings(self) -> None:
        snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)
        payload = snapshot.to_serializable()
        self.assertEqual(payload["cash"], "2500.50")
        self.assertIsInstance(payload["cash"], str)
        # Round-trips through json without loss.
        reloaded = json.loads(snapshot.to_json())
        self.assertEqual(reloaded["portfolio_value"], "12345.67")

    def test_snapshot_refs_pin_source_evidence(self) -> None:
        snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)
        refs = {r["source"]: r for r in snapshot.source_snapshot_refs}
        self.assertEqual(refs[SOURCE_ACCOUNT]["snapshot_id"], "acct-snap-1")
        self.assertEqual(refs[SOURCE_ORDERS]["snapshot_id"], "ord-snap-1")


class OpaqueOrderIdTests(unittest.TestCase):
    def test_order_ids_preserved_verbatim_as_opaque_strings(self) -> None:
        snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)
        pending_id = snapshot.pending_orders[0]["order_id"]
        recent_id = snapshot.recent_orders[0]["order_id"]
        self.assertEqual(pending_id, "RH-PENDING-0xAB")
        self.assertEqual(recent_id, "RH-DONE-0xCD")
        self.assertIsInstance(pending_id, str)
        self.assertIsInstance(recent_id, str)


class ReaderInterfaceTests(unittest.TestCase):
    def test_injected_reader_is_equivalent_to_mapping(self) -> None:
        payload = _full_sources()

        class _Reader:
            def read_sources(self):
                return payload

        from_reader = build_account_snapshot(_Reader(), as_of=AS_OF)
        from_mapping = build_account_snapshot(payload, as_of=AS_OF)
        self.assertEqual(from_reader.to_json(), from_mapping.to_json())


class SafetyBoundaryTests(unittest.TestCase):
    def test_zero_network_calls_during_build(self) -> None:
        original = socket.socket

        def _boom(*args, **kwargs):  # pragma: no cover - only fires on violation
            raise AssertionError("account_snapshot attempted a network socket")

        socket.socket = _boom  # type: ignore[assignment]
        try:
            snapshot = build_account_snapshot(_full_sources(), as_of=AS_OF)
            snapshot.to_json()
        finally:
            socket.socket = original
        self.assertEqual(snapshot.schema, "sharpedge.account_snapshot.v1")

    def test_module_declares_no_order_or_watchlist_mutations(self) -> None:
        forbidden = (
            "place_equity_order",
            "place_option_order",
            "cancel_equity_order",
            "cancel_option_order",
            "replace_order",
            "add_to_watchlist",
            "add_option_to_watchlist",
            "create_watchlist",
        )
        exported = set(mod.__all__)
        for name in forbidden:
            self.assertNotIn(name, exported)
            self.assertFalse(hasattr(mod, name))

    def test_module_source_has_no_broker_or_network_coupling(self) -> None:
        source = Path(mod.__file__).read_text(encoding="utf-8")
        for token in (
            "import requests",
            "import urllib",
            "import http",
            "robin_stocks",
            "from .executor",
            "from .trade_intent",
            "from .cockpit_adapter",
            "from .router",
            "place_option_order",
            "place_equity_order",
        ):
            self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
