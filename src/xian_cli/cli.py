from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from xian_py.exception import XianException
from xian_runtime_types.decimal import DecimalOverflowError

from xian_cli.commands import catalog, doctor, network, node, recovery, setup
from xian_cli.commands.node_context import _resolve_stack_dir_from_profile
from xian_cli.models import read_node_profile
from xian_cli.parser import build_parser as _build_parser
from xian_cli.runtime import require_legacy_stack

_fallback_node_endpoints = node._fallback_node_endpoints
_collect_node_status = node._collect_node_status
_HANDLER_MODULES = (catalog, doctor, network, node, recovery, setup)


def build_parser() -> argparse.ArgumentParser:
    return _build_parser()


def _resolve_handler(args: argparse.Namespace):
    handler = getattr(args, "handler", None)
    if callable(handler):
        return handler

    handler_name = getattr(args, "handler_name", None)
    if isinstance(handler_name, str):
        for module in _HANDLER_MODULES:
            handler = getattr(module, handler_name, None)
            if callable(handler):
                return handler

    raise ValueError("parsed command has no callable handler")


def _should_raise_cli_errors(argv: list[str] | None) -> bool:
    return argv is not None or bool(os.environ.get("XIAN_CLI_DEBUG"))


def _check_legacy_workflow(args: argparse.Namespace) -> None:
    """Use the same profile and Stack precedence as the archival lifecycle."""
    name = getattr(args, "name", None)
    if args.command == "doctor" and name is None:
        return

    base_dir = getattr(args, "base_dir", Path.cwd()).resolve()
    stack_dir = getattr(args, "stack_dir", None)
    profile = {}
    if stack_dir is None and name and args.command in {"node", "snapshot", "doctor"}:
        profile_path = getattr(args, "profile", None) or Path("nodes") / f"{name}.json"
        if (base_dir / profile_path).is_file():
            profile = read_node_profile(base_dir / profile_path)
    resolved = _resolve_stack_dir_from_profile(
        base_dir=base_dir, profile=profile, explicit_stack_dir=stack_dir
    )
    require_legacy_stack(base_dir, resolved)


def _error_message(exc: Exception) -> str:
    message = str(exc)
    if isinstance(exc, XianException):
        tx_hash = exc.details.get("tx_hash")
        if isinstance(tx_hash, str) and tx_hash and tx_hash not in message:
            return f"{message} (transaction {tx_hash})"
    return message


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if getattr(args, "requires_legacy_stack", False):
            _check_legacy_workflow(args)
        try:
            handler = _resolve_handler(args)
        except ValueError as exc:
            parser.error(str(exc))
        return handler(args)
    except KeyboardInterrupt:
        if _should_raise_cli_errors(argv):
            raise
        print("xian: interrupted", file=sys.stderr)
        return 130
    except (
        DecimalOverflowError,
        OSError,
        RuntimeError,
        ValueError,
        subprocess.SubprocessError,
        XianException,
    ) as exc:
        if _should_raise_cli_errors(argv):
            raise
        print(f"xian: error: {_error_message(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
