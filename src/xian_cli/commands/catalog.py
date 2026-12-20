from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from xian_compiler_core import compile_contract_artifact

from xian_cli.contract_bundles import validate_contract_bundle
from xian_cli.models import write_json


def contract_bundle_validate(args: argparse.Namespace) -> int:
    result = validate_contract_bundle(args.path)
    print(json.dumps(result, indent=2))
    return 0


def contract_build_artifacts(args: argparse.Namespace) -> int:
    source_path = args.source
    if str(source_path) == "-":
        source = sys.stdin.read()
        if not args.name:
            raise ValueError("--name is required when reading source from stdin")
        module_name = args.name
    else:
        source_path = source_path.resolve()
        source = source_path.read_text(encoding="utf-8")
        module_name = args.name or _infer_contract_module_name(source_path)

    artifacts = compile_contract_artifact(module_name, source)
    if args.output is None:
        print(json.dumps(artifacts, indent=2, sort_keys=True))
    else:
        write_json(args.output.resolve(), artifacts, force=args.force)
    return 0


def _infer_contract_module_name(source_path: Path) -> str:
    filename = source_path.name
    if filename.endswith(".s.py"):
        return filename[: -len(".s.py")]
    return source_path.stem
