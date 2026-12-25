from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .cockpit_adapter import (
    DEFAULT_COMMAND,
    plan_signal_handoff,
    write_handoff_artifact,
)
from .executor import run_command
from .router import plan_command
from .watch import watch_decide


def _parse_payload(raw_payload: str) -> dict[str, Any]:
    text = (raw_payload or "").strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid JSON payload: {exc}") from exc
    if not isinstance(payload, dict):
        raise SystemExit("Payload must decode to a JSON object.")
    return payload


def _add_signal_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--signal", default="")
    parser.add_argument("--command-name", default=DEFAULT_COMMAND)
    parser.add_argument("--test", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sharpedge-robinhood-bridge")
    subparsers = parser.add_subparsers(dest="command", required=True)

    classify_parser = subparsers.add_parser("classify")
    classify_parser.add_argument("capability")

    plan_parser = subparsers.add_parser("plan")
    plan_parser.add_argument("capability")
    plan_parser.add_argument("--payload", default="")

    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("capability")
    run_parser.add_argument("--payload", default="")

    signal_plan_parser = subparsers.add_parser("signal-plan")
    _add_signal_args(signal_plan_parser)

    signal_handoff_parser = subparsers.add_parser("signal-handoff")
    _add_signal_args(signal_handoff_parser)
    signal_handoff_parser.add_argument("--out-dir", default="")
    signal_handoff_parser.add_argument(
        "--latest-name", default="robinhood_execution_handoff.json"
    )

    watch_parser = subparsers.add_parser(
        "watch",
        help="Live decide() watcher: re-read signal.json and print read + verdict.",
    )
    watch_parser.add_argument("--signal", default="")
    watch_parser.add_argument("--interval", type=float, default=5.0)
    watch_parser.add_argument(
        "--iterations", type=int, default=0, help="0 = loop forever (Ctrl+C to stop)."
    )
    watch_parser.add_argument(
        "--html", default="", help="Write a self-refreshing HTML snapshot to this path."
    )
    return parser


def _resolve_path(value: str) -> Path | None:
    text = (value or "").strip()
    return Path(text).expanduser() if text else None


def main() -> None:
    args = build_parser().parse_args()

    if args.command in {"classify", "plan", "run"}:
        payload = _parse_payload(getattr(args, "payload", ""))
        if args.command == "run":
            result = run_command(args.capability, payload)
            print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
            return

        plan = plan_command(args.capability, payload)
        print(json.dumps(plan.to_dict(), indent=2, sort_keys=True))
        return

    if args.command == "watch":
        try:
            watch_decide(
                signal_path=_resolve_path(getattr(args, "signal", "")),
                interval=args.interval,
                iterations=args.iterations or None,
                html_path=_resolve_path(getattr(args, "html", "")),
            )
        except KeyboardInterrupt:
            print("\nwatcher stopped.")
        return

    signal_path = _resolve_path(getattr(args, "signal", ""))
    handoff = plan_signal_handoff(
        signal_path,
        command=args.command_name,
        test=args.test,
    )
    if args.command == "signal-plan":
        print(json.dumps(handoff, indent=2, sort_keys=True))
        return

    latest_path = write_handoff_artifact(
        handoff,
        out_dir=_resolve_path(getattr(args, "out_dir", "")),
        latest_name=args.latest_name,
    )
    print(
        json.dumps(
            {
                "status": "written",
                "artifact_path": str(latest_path),
                "schema": handoff["schema"],
                "decision": handoff["decision"],
                "command_plan": handoff["command_plan"],
            },
            indent=2,
            sort_keys=True,
        )
    )
