from __future__ import annotations

import argparse
import math

from xian_cli.client import handlers


def _nonnegative_integer(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return number


def _poll_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("expected a finite nonnegative interval")
    return seconds


def _timeout_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("expected a finite positive timeout")
    return seconds


def _add_connection_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--node-url",
        help="RPC base URL; defaults to XIAN_NODE_URL",
    )
    parser.add_argument(
        "--chain-id",
        help="optional explicit chain ID; defaults to XIAN_CHAIN_ID",
    )


def _add_wallet_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--active-backup-file",
        help="encrypted hybrid active backup; cannot be combined with private-key inputs",
    )
    parser.add_argument(
        "--account-policy-version",
        choices=("1", "2"),
        help="wire policy for a historical unmarked active backup",
    )
    parser.add_argument(
        "--backup-password-env", help="environment variable containing the active backup password"
    )
    parser.add_argument(
        "--private-key-env",
        help="environment variable that contains the private key",
    )
    parser.add_argument(
        "--private-key-file",
        help="path to a 0600 file that contains the private key hex",
    )
    parser.add_argument(
        "--private-key-stdin",
        action="store_true",
        help="read the private key hex from stdin",
    )


def _add_submission_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--chi",
        type=_nonnegative_integer,
        help="explicit chi to supply; omit to supply the simulated chi plus the SDK's 2-chi margin",
    )
    parser.add_argument(
        "--nonce",
        type=_nonnegative_integer,
        help="explicit nonce override",
    )
    parser.add_argument(
        "--mode",
        choices=("async", "checktx", "commit"),
        help="submission mode",
    )
    parser.add_argument(
        "--wait-for-tx",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="wait for final receipt after submission",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=_timeout_seconds,
        help="positive receipt wait timeout in seconds",
    )
    parser.add_argument(
        "--poll-interval-seconds",
        type=_poll_seconds,
        help="nonnegative receipt poll interval in seconds",
    )


def register_client_commands(subparsers: argparse._SubParsersAction) -> None:
    client_parser = subparsers.add_parser(
        "client",
        help="wallet, query, and transaction automation backed by xian-py",
    )
    client_subparsers = client_parser.add_subparsers(
        dest="client_command",
        required=True,
    )

    wallet_parser = client_subparsers.add_parser("wallet", help="wallet helpers")
    wallet_subparsers = wallet_parser.add_subparsers(
        dest="client_wallet_command",
        required=True,
    )
    wallet_generate_parser = wallet_subparsers.add_parser(
        "generate",
        help="generate a new Xian wallet",
    )
    wallet_generate_parser.add_argument(
        "--private-key-out",
        required=True,
        help="new file for the private key hex; the key is never printed",
    )
    wallet_generate_parser.set_defaults(handler=handlers.handle_wallet_generate)

    upgrade_parser = wallet_subparsers.add_parser(
        "upgrade",
        help="move an old address to new keys on a network that lists it",
        description=(
            "Give an address of the old network new keys. The command saves the encrypted "
            "keys before it sends anything. Run it again with the same folder if it stopped."
        ),
    )
    _add_connection_args(upgrade_parser)
    upgrade_parser.add_argument(
        "--old-key-env", help="environment variable with the old private key or recovery phrase"
    )
    upgrade_parser.add_argument(
        "--old-key-file", help="0600 file with the old private key or recovery phrase"
    )
    upgrade_parser.add_argument(
        "--old-key-stdin", action="store_true", help="read the old key or phrase from stdin"
    )
    upgrade_parser.add_argument(
        "--backup-password-env", help="environment variable with the password for the new keys"
    )
    upgrade_parser.add_argument("--out", required=True, help="folder for the new keys; keep it")
    upgrade_parser.add_argument("--address", help="which old address, if a phrase has several")
    upgrade_parser.add_argument("--yes", action="store_true", help="send without asking")
    upgrade_parser.add_argument(
        "--timeout-seconds",
        type=_timeout_seconds,
        default=60,
        help="how long to wait for the commit",
    )
    upgrade_parser.set_defaults(handler=handlers.handle_wallet_upgrade)

    query_parser = client_subparsers.add_parser("query", help="readonly queries")
    query_subparsers = query_parser.add_subparsers(
        dest="client_query_command",
        required=True,
    )

    query_nonce_parser = query_subparsers.add_parser(
        "nonce",
        help="get the next nonce for an address",
    )
    _add_connection_args(query_nonce_parser)
    query_nonce_parser.add_argument("address", help="account public key/address")
    query_nonce_parser.set_defaults(handler=handlers.handle_query_nonce)

    query_balance_parser = query_subparsers.add_parser(
        "balance",
        help="get a token balance for an address",
    )
    _add_connection_args(query_balance_parser)
    query_balance_parser.add_argument("address", help="account public key/address")
    query_balance_parser.add_argument(
        "--contract",
        default="currency",
        help="token contract name; defaults to currency",
    )
    query_balance_parser.set_defaults(handler=handlers.handle_query_balance)

    query_tx_parser = query_subparsers.add_parser(
        "tx",
        help="get a transaction receipt by hash",
    )
    _add_connection_args(query_tx_parser)
    query_tx_parser.add_argument("tx_hash", help="uppercase or lowercase tx hash")
    query_tx_parser.set_defaults(handler=handlers.handle_query_tx)

    query_indexed_tx_parser = query_subparsers.add_parser(
        "indexed-tx",
        help="get a BDS-indexed transaction by hash",
    )
    _add_connection_args(query_indexed_tx_parser)
    query_indexed_tx_parser.add_argument("tx_hash", help="uppercase or lowercase tx hash")
    query_indexed_tx_parser.set_defaults(handler=handlers.handle_query_indexed_tx)

    query_txs_by_sender_parser = query_subparsers.add_parser(
        "txs-by-sender",
        help="list BDS-indexed transactions for a sender",
    )
    _add_connection_args(query_txs_by_sender_parser)
    query_txs_by_sender_parser.add_argument("sender", help="sender public key/address")
    query_txs_by_sender_parser.add_argument("--limit", type=int, default=100)
    query_txs_by_sender_parser.add_argument("--offset", type=int, default=0)
    query_txs_by_sender_parser.set_defaults(handler=handlers.handle_query_txs_by_sender)

    query_txs_by_contract_parser = query_subparsers.add_parser(
        "txs-by-contract",
        help="list BDS-indexed transactions for a contract",
    )
    _add_connection_args(query_txs_by_contract_parser)
    query_txs_by_contract_parser.add_argument("contract", help="contract name")
    query_txs_by_contract_parser.add_argument("--limit", type=int, default=100)
    query_txs_by_contract_parser.add_argument("--offset", type=int, default=0)
    query_txs_by_contract_parser.set_defaults(handler=handlers.handle_query_txs_by_contract)

    query_block_parser = query_subparsers.add_parser(
        "block",
        help="get a block by height or hash",
    )
    _add_connection_args(query_block_parser)
    block_group = query_block_parser.add_mutually_exclusive_group(required=True)
    block_group.add_argument("--height", type=int, help="block height")
    block_group.add_argument("--block-hash", help="block hash")
    query_block_parser.set_defaults(handler=handlers.handle_query_block)

    call_parser = client_subparsers.add_parser(
        "call",
        help="call a contract function without submitting a transaction",
    )
    _add_connection_args(call_parser)
    call_parser.add_argument("contract", help="contract name")
    call_parser.add_argument("function", help="exported function name")
    call_parser.add_argument(
        "--kwargs-json",
        default="{}",
        help="JSON object of keyword arguments",
    )
    call_parser.set_defaults(handler=handlers.handle_call)

    simulate_parser = client_subparsers.add_parser(
        "simulate",
        help="simulate a transaction and estimate chi",
    )
    _add_connection_args(simulate_parser)
    simulate_parser.add_argument("contract", help="contract name")
    simulate_parser.add_argument("function", help="exported function name")
    simulate_parser.add_argument(
        "--kwargs-json",
        default="{}",
        help="JSON object of keyword arguments",
    )
    simulate_parser.set_defaults(handler=handlers.handle_simulate)

    tx_parser = client_subparsers.add_parser(
        "tx",
        help="signed transaction submission helpers",
    )
    tx_subparsers = tx_parser.add_subparsers(
        dest="client_tx_command",
        required=True,
    )

    tx_send_parser = tx_subparsers.add_parser(
        "send",
        help="submit a contract transaction",
    )
    _add_connection_args(tx_send_parser)
    _add_wallet_args(tx_send_parser)
    _add_submission_args(tx_send_parser)
    tx_send_parser.add_argument("contract", help="contract name")
    tx_send_parser.add_argument("function", help="exported function name")
    tx_send_parser.add_argument(
        "--kwargs-json",
        default="{}",
        help="JSON object of keyword arguments",
    )
    tx_send_parser.set_defaults(handler=handlers.handle_tx_send)

    tx_submit_source_parser = tx_subparsers.add_parser(
        "submit-source",
        help="submit contract source for node-side compilation",
    )
    _add_connection_args(tx_submit_source_parser)
    _add_wallet_args(tx_submit_source_parser)
    _add_submission_args(tx_submit_source_parser)
    tx_submit_source_parser.add_argument(
        "source",
        help="contract source file path, or '-' to read from stdin",
    )
    tx_submit_source_parser.add_argument(
        "--name",
        help="contract name; defaults to the source filename with '.s.py' stripped",
    )
    tx_submit_source_parser.add_argument(
        "--args-json",
        default="{}",
        help="JSON object of constructor arguments",
    )
    tx_submit_source_parser.set_defaults(handler=handlers.handle_tx_submit_source)

    tx_transfer_parser = tx_subparsers.add_parser(
        "transfer",
        help="transfer tokens between accounts",
    )
    _add_connection_args(tx_transfer_parser)
    _add_wallet_args(tx_transfer_parser)
    _add_submission_args(tx_transfer_parser)
    tx_transfer_parser.add_argument("to", help="recipient address or deployed contract name")
    tx_transfer_parser.add_argument("amount", help="positive amount to transfer")
    tx_transfer_parser.add_argument(
        "--token",
        default="currency",
        help="token contract name; defaults to currency",
    )
    tx_transfer_parser.set_defaults(handler=handlers.handle_tx_transfer)
