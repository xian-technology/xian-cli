from __future__ import annotations

import argparse
from pathlib import Path

from xian_cli.output import emit_json
from xian_cli.runtime import resolve_stack_dir, run_backend_request
from xian_cli.setup_contract import BackendRequest

BACKEND_OPTIONS = (
    "home",
    "nodes",
    "chain_id",
    "port_offset",
    "genesis_profile",
    "configs_dir",
    "abci_dir",
    "node_bin",
    "app_bin",
    "timeout_seconds",
    "intentkit",
    "intentkit_port",
    "intentkit_api_port",
    "node",
    "lines",
)


def _handle_localnet(args: argparse.Namespace) -> int:
    stack_dir = resolve_stack_dir(Path.cwd(), explicit=args.stack_dir)
    options = {}
    for name in BACKEND_OPTIONS:
        value = getattr(args, name, None)
        if isinstance(value, Path):
            value = str(value.expanduser().resolve())
        if value is not None:
            options[name] = value
    request = BackendRequest(command=f"malachite-localnet-{args.localnet_action}", options=options)
    emit_json(run_backend_request(stack_dir, request))
    return 0


def register_localnet_commands(network_subparsers) -> None:
    localnet = network_subparsers.add_parser("localnet", help="manage a local Malachite network")
    localnet.set_defaults(handler=_handle_localnet)
    actions = localnet.add_subparsers(dest="localnet_action", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", type=Path, help="directory for the local network and node data")
    common.add_argument("--stack-dir", type=Path, help="path to the xian-stack checkout")

    sources = argparse.ArgumentParser(add_help=False, parents=[common])
    sources.add_argument("--abci-dir", type=Path, help="path to the xian-abci checkout")

    init = actions.add_parser("init", parents=[sources], help="initialize a fresh network")
    init.add_argument("--nodes", type=int, help="number of validators (default: 4)")
    init.add_argument("--chain-id", help="chain identifier (default: xian-malachite-local-1)")
    init.add_argument("--port-offset", type=int, help="offset to add to the default local ports")
    init.add_argument(
        "--genesis-profile",
        choices=("standard", "strict", "matrict"),
        help="genesis profile (default: standard)",
    )
    init.add_argument("--configs-dir", type=Path, help="path to the xian-configs checkout")

    start = actions.add_parser("start", parents=[sources], help="start and wait for validators")
    start.add_argument(
        "--intentkit",
        action="store_true",
        default=None,
        help="start IntentKit v4 in Docker with this localnet",
    )
    start.add_argument(
        "--intentkit-port", type=int, help="local IntentKit frontend port (default: 38000)"
    )
    start.add_argument(
        "--intentkit-api-port", type=int, help="local IntentKit API port (default: 38080)"
    )
    start.add_argument("--node-bin", type=Path, help="path to the Malachite node executable")
    start.add_argument("--app-bin", type=Path, help="path to the Xian ABCI executable")
    start.add_argument("--timeout-seconds", type=float, help="startup timeout in seconds")

    actions.add_parser("stop", parents=[common], help="stop all local validators")
    actions.add_parser("status", parents=[common], help="show validator and RPC status")

    logs = actions.add_parser("logs", parents=[common], help="show a validator's recent logs")
    logs.add_argument("--node", type=int, help="zero-based validator index (default: 0)")
    logs.add_argument("--lines", type=int, help="lines per log (default: 50)")
