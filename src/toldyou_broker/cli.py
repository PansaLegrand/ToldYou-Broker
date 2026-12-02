"""Layer 9: ``toldyou-broker`` command-line entry point."""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from toldyou_broker import __version__
from toldyou_broker.config import fingerprint, load_config
from toldyou_broker.core import BrokerError, ConfigError
from toldyou_broker.storage import AuditLogger, StateStore, resolve_broker_dir


def _cmd_version(_: argparse.Namespace) -> int:
    print(__version__)
    return 0


def _cmd_config_validate(args: argparse.Namespace) -> int:
    failed = False
    for path in args.paths:
        try:
            cfg = load_config(path)
        except ConfigError as exc:
            print(f"FAIL {exc}", file=sys.stderr)
            failed = True
            continue
        meta = cfg.broker
        print(
            f"OK   {path} ({meta.name} {meta.version}, mode={meta.mode.value}, "
            f"port={cfg.ibkr.port}, profile={cfg.brain.expected_profile}) {fingerprint(cfg)}"
        )
    return 1 if failed else 0


def _cmd_config_show(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.path)
    except ConfigError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    payload = {"fingerprint": fingerprint(cfg), **cfg.model_dump(mode="json")}
    print(json.dumps(payload, indent=2))
    return 0


def _cmd_config_fingerprint(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.path)
    except ConfigError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    print(fingerprint(cfg))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    try:
        bdir = resolve_broker_dir(args.data_dir)
        store = StateStore(bdir)
        acct = store.get_account_state()
        positions = store.list_positions_meta()
        active_orders = store.list_orders(active_only=True)
        active_stops = store.list_protective_stops(active_only=True)
        payload = {
            "broker_dir": str(bdir),
            "kill_switch_file_present": store.has_kill_switch_file(),
            "account_state": acct.model_dump(mode="json") if acct is not None else None,
            "tracked_positions_count": len(positions),
            "active_orders_count": len(active_orders),
            "active_protective_stops_count": len(active_stops),
            "positions": [p.model_dump(mode="json") for p in positions],
            "active_protective_stops": [s.model_dump(mode="json") for s in active_stops],
        }
    except BrokerError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, indent=2))
    return 0


def _cmd_audit_tail(args: argparse.Namespace) -> int:
    try:
        bdir = resolve_broker_dir(args.data_dir)
        day = date.fromisoformat(args.date) if args.date is not None else None
        events = AuditLogger(bdir).tail(limit=args.limit, day=day)
    except (BrokerError, ValueError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1

    for ev in events:
        print(ev.model_dump_json())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="toldyou-broker",
        description="ToldYou-Broker: fail-closed Interactive Brokers execution daemon.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    ver = commands.add_parser("version", help="print the package version")
    ver.set_defaults(handler=_cmd_version)

    cfg = commands.add_parser("config", help="validate and inspect execution profiles")
    cfg_sub = cfg.add_subparsers(dest="config_command", required=True)

    val = cfg_sub.add_parser("validate", help="validate one or more execution TOML configs")
    val.add_argument("paths", nargs="+", type=Path)
    val.set_defaults(handler=_cmd_config_validate)

    show = cfg_sub.add_parser("show", help="print a validated config as canonical JSON")
    show.add_argument("path", type=Path)
    show.set_defaults(handler=_cmd_config_show)

    fp = cfg_sub.add_parser("fingerprint", help="print a config's SHA-256 fingerprint")
    fp.add_argument("path", type=Path)
    fp.set_defaults(handler=_cmd_config_fingerprint)

    st_cmd = commands.add_parser("status", help="inspect local SQLite state, positions, and stops")
    st_cmd.add_argument("--data-dir", type=Path, default=None)
    st_cmd.set_defaults(handler=_cmd_status)

    aud = commands.add_parser("audit", help="inspect append-only JSONL audit logs")
    aud_sub = aud.add_subparsers(dest="audit_command", required=True)
    tail = aud_sub.add_parser("tail", help="print recent JSONL audit records")
    tail.add_argument("--limit", type=int, default=20, help="max events to return (default: 20)")
    tail.add_argument("--date", type=str, default=None, help="filter by UTC date YYYY-MM-DD")
    tail.add_argument("--data-dir", type=Path, default=None)
    tail.set_defaults(handler=_cmd_audit_tail)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
