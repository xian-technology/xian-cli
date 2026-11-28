from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from xian_compiler_core import compile_contract_artifact

from xian_cli.commands.common import _write_validator_material_files
from xian_cli.config_repo import (
    list_network_template_paths,
    resolve_network_template_path,
)
from xian_cli.contract_bundles import validate_contract_bundle
from xian_cli.models import (
    read_json,
    read_network_template,
    write_json,
)
from xian_cli.secret_files import assert_secret_file_permissions, load_secret_from_args


def _load_template(
    *,
    base_dir: Path,
    template_name: str | None,
    configs_dir: Path | None,
) -> dict | None:
    if template_name is None:
        return None
    template_path = resolve_network_template_path(
        base_dir=base_dir,
        template_name=template_name,
        configs_dir=configs_dir,
    )
    return read_network_template(template_path)


def _handle_network_template_list(args: argparse.Namespace) -> int:
    base_dir = args.base_dir.resolve()
    templates = [
        read_network_template(path)
        for path in list_network_template_paths(
            base_dir=base_dir,
            configs_dir=args.configs_dir,
        )
    ]
    print(json.dumps(templates, indent=2))
    return 0


def _handle_network_template_show(args: argparse.Namespace) -> int:
    base_dir = args.base_dir.resolve()
    template = _load_template(
        base_dir=base_dir,
        template_name=args.name,
        configs_dir=args.configs_dir,
    )
    print(json.dumps(template, indent=2))
    return 0


def _handle_contract_bundle_validate(args: argparse.Namespace) -> int:
    result = validate_contract_bundle(args.path)
    print(json.dumps(result, indent=2))
    return 0


def _handle_contract_build_artifacts(args: argparse.Namespace) -> int:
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

    artifacts = compile_contract_artifact(module_name, source, vm_profile=args.vm_profile)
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


def _handle_keys_validator_prove(args: argparse.Namespace) -> int:
    from xian.node_setup import validator_registration_proof
    from xian.validator_keys import ValidatorSuite

    from xian_cli.commands.node_context import _extract_priv_validator_key

    assert_secret_file_permissions(args.key_file)
    key = _extract_priv_validator_key(read_json(args.key_file))
    public = ValidatorSuite.ML_DSA_65.decode_json(key["pub_key"]).hex()
    proof = validator_registration_proof(key, args.chain_id, args.account)
    print(json.dumps({"consensus_public_key": public, "consensus_proof": proof}))
    return 0


def _handle_keys_validator_generate(args: argparse.Namespace) -> int:
    if args.out_dir is None:
        raise ValueError(
            "validator private key material must be written with --out-dir; "
            "refusing to print private key material to stdout"
        )
    private_key = load_secret_from_args(
        args,
        env_attr="private_key_env",
        file_attr="private_key_file",
        stdin_attr="private_key_stdin",
        secret_name="validator private key",
        env_flag="--private-key-env",
        file_flag="--private-key-file",
        stdin_flag="--private-key-stdin",
        required=False,
    )
    metadata_path = _write_validator_material_files(
        out_dir=args.out_dir.resolve(),
        private_key=private_key,
        key_type=args.validator_key_type or "ed25519",
        force=args.force,
    )
    payload = read_json(metadata_path)
    json.dump(
        {
            "validator_key_info_path": str(metadata_path),
            "priv_validator_key_path": str(metadata_path.parent / "priv_validator_key.json"),
            "address": payload["priv_validator_key"]["address"],
            "validator_public_key_hex": payload["validator_public_key_hex"],
        },
        sys.stdout,
        indent=2,
    )
    sys.stdout.write("\n")
    return 0
