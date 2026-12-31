from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import xian_py.transaction as tx_api
from xian_py import XianAsync, XianClientConfig
from xian_py.upgrade import MASTER, describe, find_listed, old_wallets, upgrade_account
from xian_py.wallet import Wallet
from xian_py.xian import Xian
from xian_runtime_types.decimal import ContractingDecimal, canonical_fixed

from xian_cli.node_status import rpc_base_url
from xian_cli.output import emit_json
from xian_cli.secret_files import load_secret_from_args, secure_write_text


def _resolve_node_url(args: argparse.Namespace) -> str:
    node_url = getattr(args, "node_url", None) or os.environ.get("XIAN_NODE_URL")
    if not isinstance(node_url, str) or not node_url.strip():
        raise ValueError("node URL is required; pass --node-url or set XIAN_NODE_URL")
    return rpc_base_url(node_url)


def _resolve_chain_id(args: argparse.Namespace) -> str | None:
    chain_id = getattr(args, "chain_id", None) or os.environ.get("XIAN_CHAIN_ID")
    return chain_id.strip() if isinstance(chain_id, str) and chain_id.strip() else None


def _load_private_key_from_args(args: argparse.Namespace) -> str:
    private_key = load_secret_from_args(
        args,
        env_attr="private_key_env",
        file_attr="private_key_file",
        stdin_attr="private_key_stdin",
        secret_name="private key",
        env_flag="--private-key-env",
        file_flag="--private-key-file",
        stdin_flag="--private-key-stdin",
        required=True,
    )
    assert private_key is not None
    return private_key


def _build_wallet(args: argparse.Namespace) -> Wallet:
    backup = getattr(args, "active_backup_file", None)
    password_env = getattr(args, "backup_password_env", None)
    policy = getattr(args, "account_policy_version", None)
    if backup or password_env or policy is not None:
        from xian_py.signers import load_signing_wallet

        if any(
            getattr(args, name, None)
            for name in ("private_key_env", "private_key_file", "private_key_stdin")
        ):
            raise ValueError("active backup cannot be combined with private-key inputs")
        if not backup or not password_env:
            raise ValueError("--active-backup-file and --backup-password-env are both required")
        return load_signing_wallet(
            active_backup_file=backup,
            policy_version=policy,
            backup_password=os.environ.get(password_env),
            chain_id=_resolve_chain_id(args),
        )
    return Wallet(private_key=_load_private_key_from_args(args))


def _make_client(
    args: argparse.Namespace,
    *,
    wallet: Wallet | None = None,
) -> Xian:
    return Xian(
        _resolve_node_url(args),
        chain_id=_resolve_chain_id(args),
        config=XianClientConfig(vm_profile="xian_vm_v2"),
        wallet=wallet,
    )


def _parse_fixed(token: str) -> ContractingDecimal:
    # Validate the original spelling before ContractingDecimal can truncate it.
    return ContractingDecimal(canonical_fixed(token))


def _reject_nonfinite(token: str) -> None:
    raise ValueError(f"{token} is not a finite JSON number")


def _unique_arguments(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    arguments = dict(pairs)
    if len(arguments) != len(pairs):
        raise ValueError("duplicate key in JSON arguments")
    return arguments


def _parse_json_object(raw: str, *, flag_name: str) -> dict[str, Any]:
    try:
        value = json.loads(
            raw,
            parse_float=_parse_fixed,
            parse_constant=_reject_nonfinite,
            object_pairs_hook=_unique_arguments,
        )
    except json.JSONDecodeError as exc:
        raise ValueError(f"{flag_name} must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{flag_name} must decode to a JSON object")
    return value


def _read_text_from_path(path: str) -> str:
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


def _infer_contract_module_name(source_path: str) -> str:
    filename = Path(source_path).name
    if filename.endswith(".s.py"):
        return filename[: -len(".s.py")]
    return Path(filename).stem


def _submission_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "chi": getattr(args, "chi", None),
        "nonce": getattr(args, "nonce", None),
        "mode": getattr(args, "mode", None),
        "wait_for_tx": getattr(args, "wait_for_tx", None),
        "timeout_seconds": getattr(args, "timeout_seconds", None),
        "poll_interval_seconds": getattr(args, "poll_interval_seconds", None),
    }


def handle_wallet_generate(args: argparse.Namespace) -> int:
    wallet = Wallet()
    out_path = Path(args.private_key_out)
    secure_write_text(out_path, wallet.private_key + "\n")
    emit_json(
        {
            "address": wallet.public_key,
            "public_key": wallet.public_key,
            "private_key_path": str(out_path.resolve()),
        }
    )
    return 0


def _old_key(args: argparse.Namespace) -> str:
    secret = load_secret_from_args(
        args,
        env_attr="old_key_env",
        file_attr="old_key_file",
        stdin_attr="old_key_stdin",
        secret_name="old key or recovery phrase",
        env_flag="--old-key-env",
        file_flag="--old-key-file",
        stdin_flag="--old-key-stdin",
        required=False,
    )
    return getpass.getpass("Old private key or recovery phrase: ") if secret is None else secret


def _backup_password(args: argparse.Namespace, *, new: bool) -> str:
    if args.backup_password_env:
        return os.environ.get(args.backup_password_env, "")
    password = getpass.getpass("Password for the new keys: ")
    if new and getpass.getpass("Repeat the password: ") != password:
        raise ValueError("the passwords differ")
    return password


def _confirm_upgrade(plan: dict[str, str]) -> bool:
    print(describe(plan), file=sys.stderr)
    question = "Have you copied the file, and send the upgrade now? [y/N] "
    print(question, end="", file=sys.stderr, flush=True)
    try:
        return input().strip().lower() in ("y", "yes")
    except EOFError:
        print(
            "\nxian: nobody can answer here; add --yes to send without a question", file=sys.stderr
        )
        return False


def handle_wallet_upgrade(args: argparse.Namespace) -> int:
    node_url, chain_id = _resolve_node_url(args), _resolve_chain_id(args)
    if chain_id is None:
        raise ValueError("chain ID is required; pass --chain-id or set XIAN_CHAIN_ID")
    if args.old_key_stdin and not args.yes:
        raise ValueError("--old-key-stdin leaves no input for the question; add --yes")
    folder = Path(args.out)
    wallets = old_wallets(_old_key(args))
    password = _backup_password(args, new=not (folder / MASTER).exists())

    async def run() -> dict[str, Any]:
        async with XianAsync(node_url, chain_id=chain_id) as client:
            return await upgrade_account(
                client,
                await find_listed(client, wallets, args.address),
                folder,
                password,
                chain_id=chain_id,
                confirm=None if args.yes else _confirm_upgrade,
                timeout_seconds=args.timeout_seconds,
            )

    result = asyncio.run(run())
    emit_json(result)
    if result["status"] == "completed":
        return 0
    print(
        "xian: not completed; run the same command again to go on with the keys in this folder",
        file=sys.stderr,
    )
    return 1


def handle_query_nonce(args: argparse.Namespace) -> int:
    payload = {
        "address": args.address,
        "next_nonce": asyncio.run(tx_api.get_nonce_async(_resolve_node_url(args), args.address)),
    }
    emit_json(payload)
    return 0


def _is_account(client: Any, name: str) -> bool:
    """Whether the name is an account address or a deployed contract."""
    if re.fullmatch(r"[0-9a-f]{64}", name):
        return True
    return bool(re.fullmatch(r"[a-z][a-z0-9_]*", name) and client.get_contract_source(name))


def _unknown_account_hint(client: Any, name: str) -> str | None:
    """A mistyped address has the balance 0, like every account without tokens."""
    try:
        known = _is_account(client, name)
    except Exception:
        return None  # the balance is read; a failed lookup says nothing about the name
    if known:
        return None
    return f"{name!r} is neither an address (64 lowercase hex characters) nor a deployed contract"


def handle_query_balance(args: argparse.Namespace) -> int:
    with _make_client(args) as client:
        balance = client.get_balance(
            address=args.address,
            contract=args.contract,
        )
        hint = _unknown_account_hint(client, args.address)
    emit_json(
        {
            "address": args.address,
            "contract": args.contract,
            "balance": balance,
        }
    )
    if hint:
        print(f"xian: hint: {hint}", file=sys.stderr)
    return 0


def handle_query_tx(args: argparse.Namespace) -> int:
    with _make_client(args) as client:
        receipt = client.get_tx(args.tx_hash)
    emit_json(receipt)
    return 0


def handle_query_indexed_tx(args: argparse.Namespace) -> int:
    with _make_client(args) as client:
        tx = client.get_indexed_tx(args.tx_hash)
    emit_json(tx)
    return 0


def handle_query_txs_by_sender(args: argparse.Namespace) -> int:
    with _make_client(args) as client:
        txs = client.list_txs_by_sender(
            args.sender,
            limit=args.limit,
            offset=args.offset,
        )
    emit_json(txs)
    return 0


def handle_query_txs_by_contract(args: argparse.Namespace) -> int:
    with _make_client(args) as client:
        txs = client.list_txs_by_contract(
            args.contract,
            limit=args.limit,
            offset=args.offset,
        )
    emit_json(txs)
    return 0


def handle_query_block(args: argparse.Namespace) -> int:
    with _make_client(args) as client:
        if args.height is not None:
            block = client.get_block(args.height)
        else:
            block = client.get_block_by_hash(args.block_hash)
    emit_json(block)
    return 0


def handle_call(args: argparse.Namespace) -> int:
    kwargs = _parse_json_object(args.kwargs_json, flag_name="--kwargs-json")
    with _make_client(args) as client:
        result = client.call(args.contract, args.function, kwargs)
    emit_json(
        {
            "contract": args.contract,
            "function": args.function,
            "kwargs": kwargs,
            "result": result,
        }
    )
    return 0


def handle_simulate(args: argparse.Namespace) -> int:
    kwargs = _parse_json_object(args.kwargs_json, flag_name="--kwargs-json")
    with _make_client(args) as client:
        result = client.simulate(args.contract, args.function, kwargs)
    emit_json(result)
    return 0 if result.get("status") in (None, 0) else 1


@contextmanager
def _submission_client(args: argparse.Namespace, wallet: Wallet) -> Iterator[Xian]:
    """A client for one submission. Ctrl-C cannot call back what was already broadcast."""
    try:
        with _make_client(args, wallet=wallet) as client:
            yield client
    except KeyboardInterrupt as exc:
        raise KeyboardInterrupt(
            "the transaction may have been sent already, check the account before you repeat it"
        ) from exc


def _emit_submission(result: Any) -> int:
    """Print the submission and report refusal, failed execution, or an incomplete commit."""
    outcome = emit_json(result)
    receipt = outcome.get("receipt")
    if outcome.get("finalized") is True and receipt is not None:
        return 0 if receipt.get("success") is True else 1
    if outcome.get("submitted") is False or outcome.get("admission") == "rejected":
        return 1
    return 1 if outcome.get("mode") == "commit" else 0


def handle_tx_send(args: argparse.Namespace) -> int:
    kwargs = _parse_json_object(args.kwargs_json, flag_name="--kwargs-json")
    wallet = _build_wallet(args)
    with _submission_client(args, wallet) as client:
        result = client.send_tx(
            contract=args.contract,
            function=args.function,
            kwargs=kwargs,
            **_submission_kwargs(args),
        )
    return _emit_submission(result)


def handle_tx_submit_source(args: argparse.Namespace) -> int:
    code = _read_text_from_path(args.source)
    if not isinstance(code, str) or not code.strip():
        raise ValueError("contract source must be a non-empty string")
    constructor_args = _parse_json_object(
        args.args_json,
        flag_name="--args-json",
    )
    name = args.name or (None if args.source == "-" else _infer_contract_module_name(args.source))
    if not isinstance(name, str) or not name.strip():
        raise ValueError("--name is required when reading source from stdin")
    name = name.strip()

    wallet = _build_wallet(args)
    with _submission_client(args, wallet) as client:
        result = client.submit_contract(
            name,
            code,
            args=constructor_args or None,
            **_submission_kwargs(args),
        )
    return _emit_submission(result)


def _require_recipient(client: Any, recipient: str) -> None:
    """Accept an account address or a deployed contract; tokens sent elsewhere are lost."""
    if _is_account(client, recipient):
        return
    raise ValueError(
        f"invalid recipient {recipient!r}: expected 64 lowercase hex characters "
        "or the name of a deployed contract"
    )


def handle_tx_transfer(args: argparse.Namespace) -> int:
    try:
        amount = _parse_fixed(args.amount)
    except ValueError as exc:
        raise ValueError(
            f"invalid amount {args.amount!r}: {exc}, write decimals with a point (1.5)"
        ) from exc
    if amount <= 0:
        raise ValueError(f"invalid amount {args.amount!r}: transfer amount must be positive")
    wallet = _build_wallet(args)
    with _submission_client(args, wallet) as client:
        _require_recipient(client, args.to)
        result = client.send_tx(
            contract=args.token,
            function="transfer",
            kwargs={"to": args.to, "amount": amount},
            **_submission_kwargs(args),
        )
    return _emit_submission(result)
