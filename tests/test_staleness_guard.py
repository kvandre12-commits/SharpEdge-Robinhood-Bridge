"""Staleness guard: pipeline tables lagging bars_daily demote, never confirm.

Built 2026-12-24 after the stale-signal demotion pass: features_daily was
10d stale and execution_state_daily 84d stale while bars_daily was current,
and the legacy trade-card script silently served the old session via
MAX(features_daily). The guard must fail soft (never raise), only ever
tighten (available->False / fresh->False), and surface the lag in the note.
"""
from __future__ import annotations

import csv
import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from sharpedge_robinhood_bridge.analytics_context import (
    assess_pipeline_freshness,
    load_bars_latest_date,
    load_execution_state,
    load_features_latest_date,
)

TODAY = date(2026, 12, 24)


def _dec_sessions(last: str) -> list[str]:
    """Weekday sessions 2026-12-01..``last`` -- a realistic bars calendar.

    Lag is counted in sessions present in bars_daily, so fixtures need the
    full calendar (Dec 1-23 = 16 sessions: 2026-12-25 is a Friday holiday
    and weekends are excluded), not a single anchor row.
    """
    out, d = [], date(2026, 12, 1)
    end = date.fromisoformat(last)
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _make_db(path: Path, bars_dates, feature_dates) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute(
            "CREATE TABLE bars_daily (date TEXT, symbol TEXT, close REAL)"
        )
        con.execute(
            "CREATE TABLE features_daily (date TEXT, symbol TEXT, ret_1d REAL)"
        )
        con.executemany(
            "INSERT INTO bars_daily VALUES (?, 'SPY', 740.0)",
            [(d,) for d in bars_dates],
        )
        con.executemany(
            "INSERT INTO features_daily VALUES (?, 'SPY', 0.001)",
            [(d,) for d in feature_dates],
        )
        con.commit()
    finally:
        con.close()


def _make_exec_csv(path: Path, session_date: str) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            ["session_date", "symbol", "prob_trend_fused", "prob_range_fused",
             "final_bias", "dealer_state_hint", "execution_score"]
        )
        w.writerow([session_date, "SPY", "0.6", "0.4", "WHIP_WAIT", "DEFENSIVE", "54"])


class PipelineFreshnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.db = Path(self._tmp.name) / "spy_truth.db"
        self.csv = Path(self._tmp.name) / "execution_state_daily.csv"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_current_tables_are_fresh(self) -> None:
        _make_db(self.db, ["2026-12-23"], ["2026-12-23"])
        _make_exec_csv(self.csv, "2026-12-23")
        r = assess_pipeline_freshness(db_path=self.db, exec_csv=self.csv, today=TODAY)
        self.assertTrue(r["pipeline_fresh"])
        self.assertFalse(r["demoted"])
        self.assertEqual(r["features_lag_trading_days"], 0)

    def test_features_lag_10d_demotes(self) -> None:
        # The exact 2026-12-24 incident shape: bars Dec 23, features Dec 14.
        _make_db(self.db, _dec_sessions("2026-12-23"), _dec_sessions("2026-12-14"))
        _make_exec_csv(self.csv, "2026-12-23")
        r = assess_pipeline_freshness(db_path=self.db, exec_csv=self.csv, today=TODAY)
        self.assertFalse(r["pipeline_fresh"])
        self.assertTrue(r["demoted"])
        self.assertEqual(r["authority_status"], "demoted_pending_calibration")
        self.assertIn("features_daily", r["demotion_reason"])

    def test_execution_state_84d_lag_demotes(self) -> None:
        # Exec CSV is 2026-10-01 while bars run to Dec 23 on a full calendar:
        # even without Oct sessions in the fixture, calendar age demotes via
        # the unverifiable/lag path once bars extend past the CSV date --
        # build bars Oct 1..Dec 23 weekdays too for a true session count.
        days, d, end = [], date(2026, 10, 1), date(2026, 12, 23)
        while d <= end:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        _make_db(self.db, days, days)
        _make_exec_csv(self.csv, "2026-10-01")  # 84 days before Dec 24
        r = assess_pipeline_freshness(db_path=self.db, exec_csv=self.csv, today=TODAY)
        self.assertTrue(r["demoted"])
        self.assertIn("execution_state_daily", " ".join(r["demoted_tables"]))

    def test_load_execution_state_never_fresh_when_pipeline_lags(self) -> None:
        # Even a fresh-looking CSV row must not confirm when features lag bars.
        _make_db(self.db, _dec_sessions("2026-12-23"), _dec_sessions("2026-12-14"))
        _make_exec_csv(self.csv, "2026-12-23")
        ctx = load_execution_state(
            self.csv, today=TODAY, db_path=self.db, bars_symbol="SPY"
        )
        self.assertTrue(ctx.available)
        self.assertFalse(ctx.fresh)
        self.assertIn("DEMOTED", ctx.note)

    def test_load_execution_state_fresh_when_pipeline_current(self) -> None:
        _make_db(self.db, ["2026-12-23"], ["2026-12-23"])
        _make_exec_csv(self.csv, "2026-12-23")
        ctx = load_execution_state(
            self.csv, today=TODAY, db_path=self.db, bars_symbol="SPY"
        )
        self.assertTrue(ctx.fresh)

    def test_missing_db_fails_soft_not_fresh(self) -> None:
        _make_exec_csv(self.csv, "2026-12-23")
        ctx = load_execution_state(
            self.csv, today=TODAY,
            db_path=Path(self._tmp.name) / "nope.db", bars_symbol="SPY",
        )
        self.assertFalse(ctx.fresh)  # unverifiable => not fresh, never raises
        self.assertIn("unverifiable", ctx.note)

    def test_missing_tables_fail_soft(self) -> None:
        empty = Path(self._tmp.name) / "empty.db"
        sqlite3.connect(empty).close()
        self.assertIsNone(load_bars_latest_date(empty))
        self.assertIsNone(load_features_latest_date(empty))
        r = assess_pipeline_freshness(db_path=empty, exec_csv=self.csv, today=TODAY)
        self.assertTrue(r["demoted"])  # cannot verify => demoted, fail-closed

    def test_weekend_calendar_lag_does_not_false_positive(self) -> None:
        # Monday session: bars/features both at Friday count as current.
        monday = date(2026, 12, 28)
        _make_db(self.db, ["2026-12-24"], ["2026-12-24"])
        _make_exec_csv(self.csv, "2026-12-24")
        r = assess_pipeline_freshness(db_path=self.db, exec_csv=self.csv, today=monday)
        self.assertTrue(r["pipeline_fresh"])

    def test_future_dates_fail_soft(self) -> None:
        _make_db(self.db, ["2027-01-05"], ["2027-01-05"])
        _make_exec_csv(self.csv, "2027-01-05")
        r = assess_pipeline_freshness(db_path=self.db, exec_csv=self.csv, today=TODAY)
        self.assertTrue(r["demoted"])  # nonsense clock => demote, never crash


if __name__ == "__main__":
    unittest.main()
