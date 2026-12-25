"""Certified Malachite snapshot operations. The native installer verifies all proofs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from xian_cli.commands.malachite import _native_node
from xian_cli.models import read_json
from xian_cli.output import emit_json
from xian_cli.snapshot_catalog import digest, positive, publish, validate_report


def _check_destination(home: Path, settings: dict):
    data = settings.get("data_dir")
    if not isinstance(data, str) or not data:
        raise ValueError("replica requires a consensus destination")
    # Keep both native installation targets within the selected home, including
    # after resolving pre-existing parent symlinks.
    root = home.resolve(strict=True)
    for path in (home / data, home / "app/xian/lmdb"):
        if root not in path.resolve().parents:
            raise ValueError("snapshot destination escapes the replica home")


def _replica(home: Path, *, install: bool = False) -> str:
    settings = read_json(home / "node.json")
    if not isinstance(settings, dict):
        raise ValueError("invalid node configuration")
    if any(
        settings.get(k) is not None for k in ("validator_key", "remote_signer", "signing_state")
    ):
        raise ValueError("select a stopped non-signing replica")
    if install:
        _check_destination(home, settings)
    genesis = read_json(home / "app/config/genesis.json")
    if not isinstance(genesis, dict) or not genesis.get("chain_id"):
        raise ValueError("missing application genesis chain ID")
    return genesis["chain_id"]


def _run(args, home: Path, action: str, *options) -> dict:
    # Large installs may exceed the timeout for key/config operations.
    output = _native_node(
        args.node_bin,
        "--config",
        home / "node.json",
        f"snapshot-{action}",
        "--app-home",
        home / "app",
        "--app-bin",
        args.app_bin,
        *options,
        timeout=None,
    )
    report = json.loads(output)
    validate_report(report)
    return report


def _witness(args):
    _native_node(
        args.node_bin,
        "--config",
        args.home / "node.json",
        "snapshot-witness",
        "--snapshot-height",
        str(args.snapshot_height),
        "--output",
        args.output,
    )
    return {"witness": str(args.output), "snapshot_height": args.snapshot_height}


def _export(args, output):
    chain_id = _replica(args.home)
    witness = (
        ("--witness", args.witness)
        if args.witness
        else ("--witness-config", args.witness_home / "node.json")
    )
    report = _run(args, args.home, "export", "--output", output, *witness)
    if report["chain_id"] != chain_id:
        raise ValueError("snapshot export returned a different chain")
    return report


def _restore(args, home, archive, trust):
    report = _run(
        args,
        home,
        "restore",
        "--archive",
        archive,
        "--height",
        str(trust["height"]),
        "--sha256",
        trust["sha256"],
        "--block-hash",
        trust["block_hash"],
        "--app-hash",
        trust["app_hash"],
    )
    if any(report.get(k) != v for k, v in trust.items()):
        raise ValueError("native restore result differs from the trusted checkpoint")
    return report


def _drill(args, archive, trust):
    # Rebuild a fresh configuration. Never reuse absolute data paths, socket
    # paths, private files or signing identities from the operational node.
    with TemporaryDirectory(dir=args.scratch_dir, prefix="xian-drill-") as directory:
        root = Path(directory)
        genesis = Path("app/config/genesis.json")
        (root / genesis).parent.mkdir(parents=True)
        shutil.copyfile(args.home / genesis, root / genesis)
        _native_node(args.node_bin, "keygen", "--output", root / "network.key")
        settings = {
            "genesis_path": str(genesis),
            "network_key": "network.key",
            "data_dir": "consensus",
            "abci_addr": "abci.sock",
            "rpc_addr": "127.0.0.1:26657",
            "mempool_addr": "127.0.0.1:26658",
            "p2p_addr": "/ip4/127.0.0.1/tcp/26656",
        }
        (root / "node.json").write_text(json.dumps(settings))
        return _restore(args, root, archive, trust)


def _recover(args):
    trust = {
        key: getattr(args, key)
        for key in ("chain_id", "height", "sha256", "block_hash", "app_hash")
    }
    if _replica(args.home, install=args.snapshot_command == "restore") != args.chain_id:
        raise ValueError("replica genesis differs from trusted chain ID")
    if args.snapshot_command == "restore":
        return _restore(args, args.home, args.archive, trust)
    return _drill(args, args.archive, trust)


def _execute(args):
    if args.snapshot_command == "witness":
        result = _witness(args)
    elif args.snapshot_command == "export":
        result = {**_export(args, args.output), "archive": str(args.output)}
    elif args.snapshot_command == "publish":
        result = publish(
            args.directory,
            args.keep,
            lambda path: _export(args, path),
            lambda path, report: _drill(args, path, report),
        )
    else:
        result = _recover(args)
    emit_json(result)
    return 0


def _command(commands, action, help_text):
    parser = commands.add_parser(action, help=help_text, allow_abbrev=False)
    parser.add_argument("--home", required=True, type=Path, help="prepared Malachite node home")
    parser.add_argument("--node-bin", default="xian-malachite")
    if action != "witness":
        parser.add_argument("--app-bin", default="xian-abci")
    if action in ("verify", "validate", "publish"):
        parser.add_argument("--scratch-dir", type=Path, help="workspace for disposable restore")
    parser.set_defaults(handler=_execute)
    return parser


def _trusted_inputs(parser):
    parser.add_argument("--archive", required=True, type=Path)
    trust = parser.add_argument_group("independently authenticated checkpoint")
    trust.add_argument("--chain-id", required=True)
    trust.add_argument("--height", type=positive, required=True)
    for field in ("sha256", "block-hash", "app-hash"):
        trust.add_argument(f"--{field}", type=digest, required=True, metavar="HEX")


def _source(parser):
    witness = parser.add_mutually_exclusive_group(required=True)
    witness.add_argument("--witness", type=Path, help="certified successor from another host")
    witness.add_argument("--witness-home", type=Path, help="stopped archival witness home")


def register_snapshot_commands(subparsers):
    group = subparsers.add_parser("snapshot", help="certified Malachite state snapshots")
    commands = group.add_subparsers(dest="snapshot_command", required=True)
    witness = _command(commands, "witness", "export the certified successor for a checkpoint")
    witness.add_argument("--snapshot-height", required=True, type=positive)
    witness.add_argument("--output", required=True, type=Path)
    export = _command(commands, "export", "export a stopped replica's certified state")
    _source(export)
    export.add_argument("--output", required=True, type=Path)
    scheduled = _command(commands, "publish", "export, rehearse a restore and rotate the catalog")
    _source(scheduled)
    scheduled.add_argument("--directory", type=Path, required=True, help="dedicated local catalog")
    scheduled.add_argument("--keep", type=positive, required=True, help="generations to retain")
    _trusted_inputs(_command(commands, "verify", "restore to a disposable replica"))
    _trusted_inputs(_command(commands, "restore", "install on a stopped fresh replica"))
    recovery = subparsers.add_parser("recovery", help="rehearse a certified snapshot recovery")
    actions = recovery.add_subparsers(dest="snapshot_command", required=True)
    _trusted_inputs(_command(actions, "validate", "verify a snapshot in a disposable replica"))
