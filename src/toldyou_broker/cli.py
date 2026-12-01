"""Layer 9: ``toldyou-broker`` command-line entry point."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from toldyou_broker import __version__
from toldyou_broker.config import fingerprint, load_config
from toldyou_broker.core import ConfigError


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

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
