from __future__ import annotations

import os
import subprocess
import sys

from xian_py.exception import XianException
from xian_runtime_types.decimal import DecimalOverflowError

from xian_cli.parser import build_parser


def _should_raise_cli_errors(argv: list[str] | None) -> bool:
    return argv is not None or bool(os.environ.get("XIAN_CLI_DEBUG"))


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
        return args.handler(args)
    except KeyboardInterrupt as exc:
        if _should_raise_cli_errors(argv):
            raise
        print(": ".join(["xian: interrupted", *exc.args]), file=sys.stderr)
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
