from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

from xian_cli.models import parse_json, read_json
from xian_cli.output import emit_json
from xian_cli.secret_files import assert_private_mode, assert_secret_file_permissions

# The native seed reader accepts the hex key and surrounding whitespace up to this limit.
MAX_SEED_FILE_BYTES = 128

# The native image initializes app/ on the target from the verified root genesis.
_RUNTIME_PATHS = {
    "integrated": ("app/config/genesis.json", "/run/xian/malachite.sock"),
    "native": ("genesis.json", "/var/lib/xian/malachite/app/replay.sock"),
}


def _native_node(binary: str | Path, *args: str | Path, timeout: int | None = 30) -> str:
    result = subprocess.run(
        [binary, *args], capture_output=True, text=True, timeout=timeout, check=False
    )
    if result.returncode:
        raise ValueError(f"{Path(binary).name} failed: {result.stderr.strip()}")
    return result.stdout


def _private_ipv4(value: str) -> ipaddress.IPv4Address:
    address = ipaddress.IPv4Address(value)
    if not any(
        address in ipaddress.IPv4Network(network)
        for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise argparse.ArgumentTypeError("the node requires an RFC 1918 private peer interface")
    return address


def _copy_key(source: Path, destination: Path) -> None:
    # The containing home is new, private and reserved before any key is read.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    else:
        assert_secret_file_permissions(source)
    with os.fdopen(os.open(source, flags), "rb") as handle:
        mode = os.fstat(handle.fileno()).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError(f"Malachite seed must be a regular file: {source}")
        assert_private_mode(source, mode)
        seed = handle.read(MAX_SEED_FILE_BYTES + 1)
    if len(seed) > MAX_SEED_FILE_BYTES:
        raise ValueError(f"Malachite seed file exceeds {MAX_SEED_FILE_BYTES} bytes: {source}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(destination, flags, 0o600), "wb") as handle:
        handle.write(seed)


def _identity(binary: str, config: Path) -> dict:
    public = json.loads(_native_node(binary, "--config", config, "check-config"))
    if (
        not isinstance(public, dict)
        or not re.fullmatch("[0-9a-f]{64}", str(public.get("peer_tls_pin")))
        or not {"chain_id", "peer_id", "validator_address"} <= public.keys()
    ):
        raise ValueError("the native node did not report its deployment identity")
    return public


def _pruning_limits(keep: int | None, gb: int | None) -> dict[str, int]:
    if gb is None and keep is None:
        raise ValueError("pruning requires --keep-blocks or --max-history-gb")
    if keep is not None and keep < 2:
        raise ValueError("--keep-blocks must be at least 2")
    limits = {"keep_blocks": keep if keep is not None else 2}
    if gb is not None:
        if gb < 1 or gb > 18_446_744_073:  # Largest whole decimal GB that fits in u64 bytes.
            raise ValueError("--max-history-gb must be positive and fit in 64 bits as bytes")
        limits["max_history_gb"] = gb
    return limits


def _retention(args: argparse.Namespace) -> dict | None:
    if args.retention_profile == "archive":
        if (
            args.keep_blocks is not None
            or args.max_history_gb is not None
            or args.archive_confirmed
        ):
            raise ValueError("archive retention keeps all history, omit pruning options")
        return None
    validator = args.validator_key is not None or args.remote_signer_public_key is not None
    if validator != (args.retention_profile == "validator"):
        raise ValueError("retention profile must match the configured signer role")
    if not args.archive_confirmed:
        raise ValueError("pruning requires --archive-confirmed")
    return {
        "profile": args.retention_profile,
        **_pruning_limits(args.keep_blocks, args.max_history_gb),
        "archive_confirmed": True,
    }


def _prepare(args: argparse.Namespace) -> int:
    retention = _retention(args)
    genesis = args.genesis.read_bytes()
    digest = hashlib.sha256(genesis).hexdigest()
    if digest != args.genesis_sha256:
        raise ValueError("the genesis file differs from the trusted SHA-256")
    parse_json(genesis.decode("utf-8"))
    home = args.home.expanduser().absolute()
    home.mkdir(mode=0o700, parents=True)
    try:
        genesis_path, socket = _RUNTIME_PATHS[args.runtime]
        (home / genesis_path).parent.mkdir(parents=True, exist_ok=True)
        (home / genesis_path).write_bytes(genesis)

        _copy_key(args.peer_tls_key, home / "peer-tls.key")
        peers = read_json(args.peer_roster)
        if not isinstance(peers, list):
            raise ValueError("the peer roster must be a JSON array")
        network_key = home / "network.key"
        if args.network_key is None:
            _native_node(args.node_bin, "keygen", "--output", network_key)
        else:
            _copy_key(args.network_key, network_key)
        candidate = {
            "genesis_path": genesis_path,
            "data_dir": "consensus",
            "network_key": "network.key",
            "peer_tls": {"key": "peer-tls.key", "peers": peers},
            "abci_addr": socket,
            "rpc_addr": "127.0.0.1:26657",
            "p2p_addr": f"/ip4/{args.private_ip}/tcp/26656",
            "peers": args.peer,
            "mempool_addr": f"{args.private_ip}:26658",
            "mempool_peers": args.relay_peer,
            "moniker": args.moniker,
        }
        if args.validator_key is not None:
            _copy_key(args.validator_key, home / "validator.key")
            candidate["validator_key"] = "validator.key"
        elif args.remote_signer_public_key is not None:
            candidate["remote_signer"] = {
                "socket": "signer.sock",
                "public_key": args.remote_signer_public_key,
            }
        if retention is not None:
            candidate["retention"] = retention
        if args.metrics:
            candidate["metrics_addr"] = f"{args.private_ip}:26660"

        config_path = home / "node.json"
        config_path.write_text(json.dumps(candidate, indent=2) + "\n", encoding="utf-8")
        public = _identity(args.node_bin, config_path)
        config_digest = hashlib.sha256(config_path.read_bytes()).hexdigest()
    except BaseException:
        shutil.rmtree(home)
        raise
    emit_json(
        {
            **public,
            "home": str(home),
            "genesis_sha256": digest,
            "config_sha256": config_digest,
        }
    )
    return 0


def register_malachite_commands(node_subparsers) -> None:
    malachite = node_subparsers.add_parser("malachite", help="prepare a native Malachite node")
    commands = malachite.add_subparsers(dest="malachite_command", required=True)
    prepare = commands.add_parser(
        "prepare", allow_abbrev=False, help="prepare a new node home for a fresh chain"
    )
    prepare.add_argument("--home", required=True, type=Path)
    prepare.add_argument(
        "--runtime",
        choices=_RUNTIME_PATHS,
        default="integrated",
        help="home layout for the integrated image (default) or Python-free native image",
    )
    prepare.add_argument("--genesis", required=True, type=Path)
    prepare.add_argument(
        "--genesis-sha256", required=True, help="trusted SHA-256 of exact file bytes"
    )
    prepare.add_argument("--moniker", required=True)
    prepare.add_argument("--private-ip", required=True, type=_private_ipv4)
    prepare.add_argument("--peer", action="append", default=[], help="consensus peer multiaddress")
    prepare.add_argument(
        "--relay-peer", action="append", default=[], help="private transaction peer IP:port"
    )
    prepare.add_argument(
        "--peer-tls-key", required=True, type=Path, help="dedicated ML-DSA-65 peer seed"
    )
    prepare.add_argument(
        "--peer-roster",
        required=True,
        type=Path,
        help="trusted JSON array of remote peer IDs, TLS pins and relay endpoints",
    )
    prepare.add_argument("--network-key", type=Path, help="previously generated networking key")
    signer = prepare.add_mutually_exclusive_group()
    signer.add_argument("--validator-key", type=Path, help="consensus key file for a validator")
    signer.add_argument(
        "--remote-signer-public-key",
        help="hexadecimal consensus public key for a signer connected at signer.sock",
    )
    prepare.add_argument(
        "--metrics", action="store_true", help="enable metrics on the private interface"
    )
    prepare.add_argument("--node-bin", default="xian-malachite", help="released native executable")
    prepare.add_argument(
        "--retention-profile",
        choices=("archive", "replica", "validator"),
        default="archive",
        help="keep all history by default",
    )
    prepare.add_argument(
        "--max-history-gb",
        type=int,
        help="best-effort budget in decimal GB for block and receipt history (minimum two blocks)",
    )
    prepare.add_argument("--keep-blocks", type=int, help="minimum retained blocks for pruning")
    prepare.add_argument(
        "--archive-confirmed",
        action="store_true",
        help="confirm a separate archive retains all pruned history",
    )
    prepare.set_defaults(handler=_prepare)
