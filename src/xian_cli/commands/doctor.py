from __future__ import annotations

import argparse
import json

from xian_cli.abci_bridge import (
    get_genesis_builder_module,
    get_node_setup_module,
)
from xian_cli.config_repo import resolve_configs_dir
from xian_cli.runtime import resolve_stack_dir


def _run_check(name: str, fn) -> dict[str, object]:
    try:
        detail = fn()
    except Exception as exc:
        return {
            "name": name,
            "ok": False,
            "detail": str(exc),
        }

    return {
        "name": name,
        "ok": True,
        "detail": detail,
    }


def doctor(args: argparse.Namespace) -> int:
    base_dir = args.base_dir.resolve()
    checks = [
        _run_check(
            "configs_dir",
            lambda: str(resolve_configs_dir(base_dir, explicit=args.configs_dir)),
        ),
        _run_check(
            "stack_dir",
            lambda: str(resolve_stack_dir(base_dir, explicit=args.stack_dir)),
        ),
        _run_check("node_setup", lambda: get_node_setup_module().__name__),
        _run_check(
            "genesis_builder",
            lambda: get_genesis_builder_module().__name__,
        ),
    ]
    result = {"ok": all(check["ok"] for check in checks), "checks": checks}
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1
