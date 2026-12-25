"""Bridge from SharpEdge's daily analytics layer into live execution.

Reads the published `execution_state_daily.csv` artifact and exposes a small,
freshness-guarded context dict. Design rule (see sharpedge skill stack):

    Analytics may TIGHTEN execution (veto / annotate / confidence) but never
    LOOSEN it, and stale data is IGNORED WITH A NOTE rather than silently
    trusted. This surfaces pipeline-freshness problems instead of hiding them.

The daily state's `final_bias` has historically been non-directional
(WHIP_WAIT / BALANCED_SMALL), so its real value to execution is the
trend-vs-range probability split and a freshness/agreement check — not a
"go" signal.
"""

from __future__ import annotations

import csv
import os
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(
    os.path.expanduser("~/SharpEdge-System/outputs/execution_state_daily.csv")
)
# A daily artifact older than this is not trusted as live confirmation.
DEFAULT_MAX_AGE_DAYS = 5
DEFAULT_DB_PATH = Path(os.path.expanduser("~/SharpEdge-System/data/spy_truth.db"))
# Pipeline tables may trail bars_daily by at most this many trading sessions
# before the whole daily-analytics lane is demoted (see
# assess_pipeline_freshness). 1 absorbs a normal ingest-ordering delay.
DEFAULT_MAX_PIPELINE_LAG_SESSIONS = 1
DEMOTED_STATUS = "demoted_pending_calibration"


@dataclass
class AnalyticsContext:
    available: bool
    fresh: bool
    note: str
    symbol: str = "SPY"
    session_date: str | None = None
    age_days: int | None = None
    prob_trend: float | None = None
    prob_range: float | None = None
    final_bias: str | None = None
    dealer_state: str | None = None
    execution_score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _as_float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def load_execution_state(
    path: Path | None = None,
    *,
    symbol: str = "SPY",
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    today: date | None = None,
    db_path: Path | None = None,
    bars_symbol: str | None = None,
) -> AnalyticsContext:
    """Load the latest daily execution-state row for ``symbol``.

    Always returns an AnalyticsContext. ``available`` is False if the artifact
    is missing/empty/has no matching symbol; ``fresh`` is False if it is older
    than ``max_age_days``. Never raises on bad data (fail-soft).
    """
    path = path or DEFAULT_PATH
    today = today or date.today()

    if not path.exists():
        return AnalyticsContext(False, False, f"no analytics artifact at {path}")

    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            rows = [
                r
                for r in csv.DictReader(handle)
                if (r.get("symbol") or "").upper() == symbol.upper()
            ]
    except (OSError, csv.Error) as exc:
        return AnalyticsContext(False, False, f"unreadable analytics artifact: {exc}")

    if not rows:
        return AnalyticsContext(False, False, f"no {symbol} rows in analytics artifact")

    row = rows[-1]
    sdate = _parse_date(row.get("session_date"))
    age = (today - sdate).days if sdate else None
    fresh = age is not None and age <= max_age_days
    note = (
        f"daily analytics fresh (age {age}d)"
        if fresh
        else f"daily analytics STALE (age {age}d > {max_age_days}d) - not used as confirmation"
        if age is not None
        else "daily analytics has no usable session_date"
    )

    # Pipeline guard: even a calendar-fresh CSV row must not confirm when
    # derived tables trail bars_daily (2026-12-24 incident). Tighten-only:
    # this can flip fresh True->False, never False->True. Pass db_path=None
    # explicitly ONLY in legacy unit fixtures that predate the guard.
    guard_note = ""
    if bars_symbol is not None:
        assessment = assess_pipeline_freshness(
            db_path=db_path, exec_csv=path, symbol=bars_symbol, today=today
        )
        if assessment["demoted"]:
            fresh = False
            guard_note = (
                f" DEMOTED ({DEMOTED_STATUS}): {assessment['demotion_reason']}"
                " - pipeline unverifiable vs bars_daily."
            )
    elif db_path is not None:
        guard_note = " pipeline guard unverifiable (no bars_symbol)"

    return AnalyticsContext(
        available=True,
        fresh=fresh,
        note=note + guard_note,
        symbol=symbol.upper(),
        session_date=row.get("session_date"),
        age_days=age,
        prob_trend=_as_float(row.get("prob_trend_fused")),
        prob_range=_as_float(row.get("prob_range_fused")),
        final_bias=row.get("final_bias"),
        dealer_state=row.get("dealer_state_hint"),
        execution_score=_as_float(row.get("execution_score")),
    )


def _latest_table_date(db_path: Path, table: str, symbol: str) -> date | None:
    """Latest session date in ``table`` for ``symbol``; None on any problem.

    Fail-soft by contract: missing DB/table/symbol, bad SQL, or nonsense
    (future) dates all return None so callers demote instead of crashing.
    Table names are internal constants only -- never caller input.
    """
    try:
        if not Path(db_path).exists():
            return None
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            if "date" not in cols or "symbol" not in cols:
                return None
            row = con.execute(
                f"SELECT MAX(date) FROM {table} WHERE symbol = ?", (symbol.upper(),)
            ).fetchone()
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return None
    return _parse_date(row[0]) if row else None


def load_bars_latest_date(db_path: Path | None = None, *, symbol: str = "SPY") -> date | None:
    """Latest ``bars_daily`` session for ``symbol`` (the freshness anchor)."""
    return _latest_table_date(db_path or DEFAULT_DB_PATH, "bars_daily", symbol)


def load_features_latest_date(db_path: Path | None = None, *, symbol: str = "SPY") -> date | None:
    """Latest ``features_daily`` session for ``symbol``."""
    return _latest_table_date(db_path or DEFAULT_DB_PATH, "features_daily", symbol)


def _session_lag(
    db_path: Path, anchor: date, table_date: date | None, *, symbol: str
) -> int | None:
    """Trading sessions ``table_date`` trails ``anchor``, counted on bars_daily.

    Counting sessions (not calendar days) keeps weekends/holidays from
    false-positive demotions. None means unverifiable -> caller demotes.
    """
    if table_date is None or table_date > anchor:
        return None
    if table_date == anchor:
        return 0
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            n = con.execute(
                "SELECT COUNT(*) FROM bars_daily "
                "WHERE symbol = ? AND date > ? AND date <= ?",
                (symbol.upper(), table_date.isoformat(), anchor.isoformat()),
            ).fetchone()[0]
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return None
    return int(n)


def assess_pipeline_freshness(
    *,
    db_path: Path | None = None,
    exec_csv: Path | None = None,
    symbol: str = "SPY",
    today: date | None = None,
    max_pipeline_lag_sessions: int = DEFAULT_MAX_PIPELINE_LAG_SESSIONS,
) -> dict[str, Any]:
    """Compare derived tables against ``bars_daily``; demote on lag.

    Origin (2026-12-24 demotion pass): features_daily trailed bars_daily by
    10 days and execution_state_daily by 84 days while the legacy trade-card
    script silently served the stale session. This guard makes that state
    explicit BEFORE any card/decide() consumer can treat old rows as live.

    Tighten-only + fail-soft: it can only mark the pipeline demoted, never
    fresh-by-fiat, and never raises. Unverifiable (missing/future-dated
    data) demotes -- fail-closed on authority, fail-open on visibility.
    """
    db_path = db_path or DEFAULT_DB_PATH
    today = today or date.today()
    bars_latest = load_bars_latest_date(db_path, symbol=symbol)
    features_latest = load_features_latest_date(db_path, symbol=symbol)

    exec_latest: date | None = None
    exec_path = exec_csv or DEFAULT_PATH
    try:
        if exec_path.exists():
            with exec_path.open("r", encoding="utf-8", newline="") as handle:
                dates = [
                    _parse_date(r.get("session_date"))
                    for r in csv.DictReader(handle)
                    if (r.get("symbol") or "").upper() == symbol.upper()
                ]
            dates = [d for d in dates if d is not None]
            exec_latest = max(dates) if dates else None
    except (OSError, csv.Error):
        exec_latest = None

    demoted_tables: list[str] = []
    reasons: list[str] = []
    lags: dict[str, int | None] = {}
    if bars_latest is None or bars_latest > today:
        demoted_tables.append("bars_daily(unverifiable)")
        reasons.append("bars_daily anchor missing/future-dated - pipeline unverifiable")
    else:
        for name, table_date in (
            ("features_daily", features_latest),
            ("execution_state_daily", exec_latest),
        ):
            lag = _session_lag(db_path, bars_latest, table_date, symbol=symbol)
            lags[f"{name}_lag_trading_days"] = lag
            if lag is None:
                demoted_tables.append(name)
                reasons.append(f"{name} unverifiable (missing/future-dated) vs bars_daily")
            elif lag > max_pipeline_lag_sessions:
                demoted_tables.append(name)
                reasons.append(
                    f"{name} trails bars_daily by {lag} trading session(s) "
                    f"(max {max_pipeline_lag_sessions})"
                )
    demoted = bool(demoted_tables)
    return {
        "schema": "sharpedge.pipeline_freshness.v1",
        "symbol": symbol.upper(),
        "bars_latest": bars_latest.isoformat() if bars_latest else None,
        "features_latest": features_latest.isoformat() if features_latest else None,
        "execution_state_latest": exec_latest.isoformat() if exec_latest else None,
        "features_lag_trading_days": lags.get("features_daily_lag_trading_days"),
        "execution_state_lag_trading_days": lags.get(
            "execution_state_daily_lag_trading_days"
        ),
        "max_pipeline_lag_sessions": max_pipeline_lag_sessions,
        "demoted_tables": demoted_tables,
        "demoted": demoted,
        "pipeline_fresh": not demoted,
        "authority_status": DEMOTED_STATUS if demoted else "current",
        "demotion_reason": "; ".join(reasons) if demoted else "",
        "policy": (
            "Demoted = readable for history/levels, no execution authority. "
            "Final authority remains approval_decision_plus_operator."
        ),
    }
