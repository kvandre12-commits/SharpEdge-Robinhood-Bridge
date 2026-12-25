"""Portable path resolution for the Bridge (same env names as SE cockpit)."""
from __future__ import annotations

import os
from pathlib import Path


def sharpedge_home() -> Path:
    override = os.getenv("SHARPEDGE_HOME")
    if override:
        return Path(override).expanduser().resolve()
    derived = Path(__file__).resolve().parents[2].parent / "SharpEdge-System"
    if derived.exists():
        return derived
    return Path.home() / "SharpEdge-System"


def outputs_dir() -> Path:
    return sharpedge_home() / "outputs"


def signal_path() -> Path:
    return outputs_dir() / "signal.json"


def db_path() -> Path:
    return Path(os.getenv("SPY_DB_PATH") or (sharpedge_home() / "data" / "spy_truth.db")).expanduser()


def execution_state_csv() -> Path:
    return outputs_dir() / "execution_state_daily.csv"
