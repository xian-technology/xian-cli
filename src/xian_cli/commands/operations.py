"""Public operator commands. Live reads and offline home operations never mix."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from xian_cli.commands import malachite
from xian_cli.node_status import live_report, peer_report
from xian_cli.output import emit_json
from xian_cli.storage import storage_report

_PRUNE_HELP = (
    "Stop consensus. Before each preview or apply, start a fresh "
    "xian-abci --malachite-home HOME/app --socket SOCKET "
    "on the configured private abci_addr."
)


def _positive_height(text: str) -> int:
    height = int(text)
    if height <= 0:
        raise argparse.ArgumentTypeError("height must be positive")
    return height


def _online(args: argparse.Namespace) -> int:
    if args.node_command == "peers":
        emit_json(peer_report(args.node_url))
        return 0
    report = live_report(args.node_url, args.expect_chain_id, args.require_bds)
    emit_json(report)
    return int(args.node_command == "health" and not report["healthy"])


def _storage(args: argparse.Namespace) -> int:
    emit_json(storage_report(args.home, args.postgres_dir, args.spool_dir, args.previous))
    return 0


def _offline(args: argparse.Namespace) -> int:
    config = args.home.expanduser().resolve() / "node.json"
    if not config.is_file():
        raise ValueError(f"missing node configuration at {config}")
    action = ["inspect-store"]
    if args.node_command == "prune":
        mode = "--archive-confirmed" if args.archive_confirmed else "--dry-run"
        action = ["prune-history", "--retain-from", str(args.retain_from), mode]
    # Compaction may take longer than the normal identity command timeout.
    try:
        output = malachite._native_node(args.node_bin, "--config", config, *action, timeout=None)
    except ValueError as exc:
        if args.node_command == "prune" and "application socket" in str(exc):
            raise ValueError(f"{exc}\n{_PRUNE_HELP}") from exc
        raise
    report = json.loads(output)
    if not isinstance(report, dict):
        raise ValueError("invalid native store report")
    emit_json(report)
    return 0


def register_node_operations(commands) -> None:
    for name in ("status", "health", "peers"):
        parser = commands.add_parser(name, help=f"read live {name} via native RPC")
        parser.add_argument(
            "--node-url",
            default="http://127.0.0.1:26657",
            help="Malachite RPC base URL (default http://127.0.0.1:26657)",
        )
        if name != "peers":
            parser.add_argument("--expect-chain-id", help="require this exact chain for health")
            parser.add_argument(
                "--require-bds",
                action="store_true",
                help="require healthy indexing at the chain tip",
            )
        parser.set_defaults(handler=_online)

    storage = commands.add_parser("storage", help="report store sizes and disk capacity")
    storage.add_argument("--home", required=True, type=Path)
    storage.add_argument("--postgres-dir", type=Path, help="optional PostgreSQL data directory")
    storage.add_argument("--spool-dir", type=Path, help="override app/xian/bds-spool")
    storage.add_argument("--previous", type=Path, help="earlier storage JSON for growth rates")
    storage.set_defaults(handler=_storage)

    inspect = commands.add_parser("inspect", help="inspect a stopped native node store")
    prune = commands.add_parser(
        "prune",
        allow_abbrev=False,
        help="preview or prune a stopped replica",
        description=_PRUNE_HELP,
    )
    for parser in (inspect, prune):
        parser.add_argument("--home", required=True, type=Path)
        parser.add_argument("--node-bin", default="xian-malachite")
        parser.set_defaults(handler=_offline)
    prune.add_argument("--retain-from", type=_positive_height, required=True)
    mode = prune.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="preview without removing data")
    mode.add_argument(
        "--archive-confirmed",
        action="store_true",
        help="apply after confirming separate archival coverage",
    )
