from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import shutil
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from xian.formatting import vk_is_formatted
from xian.node_defaults import DEFAULT_BLOCK_POLICY_INTERVAL, DEFAULT_BLOCK_POLICY_MODE
from xian.validator_keys import ValidatorSuite

from xian_cli.abci_bridge import get_node_setup_module
from xian_cli.commands.catalog import _load_template
from xian_cli.commands.common import (
    _default_intentkit_network_id,
    _default_network_manifest_path,
    _effective_node_release_manifest,
    _pick_template_value,
    _require_cometbft_network,
    _resolve_node_image_settings,
    _resolve_output_path,
    _stringify_path_for_profile,
    _write_validator_material_files,
)
from xian_cli.commands.node import _initialize_node_from_args
from xian_cli.commands.node_context import (
    _build_creation_genesis,
    _extract_priv_validator_key,
    _extract_validator_private_key_hex,
    _resolve_effective_genesis_payload,
    _resolve_path,
)
from xian_cli.config_repo import resolve_network_manifest_path
from xian_cli.models import (
    NetworkManifest,
    NodeProfile,
    is_malachite_release,
    normalize_network_manifest,
    read_json,
    read_network_manifest,
    write_json,
)
from xian_cli.network_plans import (
    build_genesis_fee_policy,
    build_profile_runtime_fields,
    explicit_fee_policy_args,
)
from xian_cli.secret_files import load_secret_from_args, validate_secret_sources


def _collect_creation_validator_names(
    args: argparse.Namespace,
    *,
    template: dict | None = None,
) -> tuple[str | None, list[str]]:
    bootstrap_name = args.bootstrap_node
    if bootstrap_name is None and template is not None:
        bootstrap_name = template.get("bootstrap_node_name")
    validator_names: list[str] = []

    if bootstrap_name is not None:
        validator_names.append(bootstrap_name)

    validator_inputs = (
        args.validator
        if args.validator is not None
        else (template.get("additional_validator_names") if template else [])
    )
    for validator_name in validator_inputs or []:
        if validator_name in validator_names:
            raise ValueError(f"duplicate validator name in network creation: {validator_name}")
        validator_names.append(validator_name)

    return bootstrap_name, validator_names


def _creation_accounts(args, names: list[str]) -> dict[str, str]:
    pairs = {}
    for spec in args.validator_account or []:
        name, _, account = spec.partition("=")
        if (
            name not in names
            or name in pairs
            or account in pairs.values()
            or not vk_is_formatted(account)
        ):
            raise ValueError(
                "--validator-account must bind a distinct validator NAME=64hex account"
            )
        pairs[name] = account
    if args.validator_key_type == "ml_dsa_65" and args.genesis_source is None:
        if not names or set(pairs) != set(names):
            raise ValueError("supply --validator-account NAME=ADDRESS for every ML-DSA validator")
        if not (args.generate_validator_key or args.validator_key_ref):
            raise ValueError("ML-DSA genesis requires validator key material")
        if not (
            args.founder_private_key_file
            or args.founder_private_key_stdin
            or args.founder_private_key_env
        ):
            raise ValueError("ML-DSA genesis requires a separate founder private key")
    elif pairs:
        raise ValueError("--validator-account requires generated ML-DSA genesis")
    return pairs


def _collect_creation_validators(
    *,
    args: argparse.Namespace,
    base_dir: Path,
    bootstrap_name: str | None,
    validator_names: list[str],
    accounts: dict[str, str],
) -> list[dict[str, object]]:
    validators: list[dict[str, object]] = []
    if not validator_names:
        if args.validator_key_ref is not None:
            raise ValueError("--validator-key-ref requires --bootstrap-node")
        return validators

    if not args.generate_validator_key:
        if len(validator_names) > 1:
            raise ValueError(
                "multi-validator network creation currently requires --generate-validator-key"
            )
        if args.validator_key_ref is None:
            return validators

    for index, validator_name in enumerate(validator_names):
        validator_key_ref: str | None = None
        validator_key_payload: dict | None = None

        if args.generate_validator_key:
            key_dir = args.validator_key_dir or base_dir / "keys" / validator_name
            if args.validator_key_dir is not None and len(validator_names) > 1:
                key_dir = key_dir / validator_name
            if not key_dir.is_absolute():
                key_dir = (base_dir / key_dir).resolve()
            metadata_path = _write_validator_material_files(
                out_dir=key_dir,
                key_type=args.validator_key_type or "ed25519",
                force=args.force,
            )
            validator_key_ref = _stringify_path_for_profile(
                metadata_path,
                base_dir=base_dir,
            )
            validator_key_payload = read_json(metadata_path)
        elif index == 0 and args.validator_key_ref is not None:
            validator_key_path = _resolve_output_path(
                base_dir=base_dir,
                explicit_output=args.validator_key_ref,
                default_path=args.validator_key_ref,
            )
            validator_key_ref = _stringify_path_for_profile(
                validator_key_path,
                base_dir=base_dir,
            )
            validator_key_payload = read_json(validator_key_path)
            supplied = _extract_priv_validator_key(validator_key_payload)["pub_key"]
            if (
                args.validator_key_type
                and ValidatorSuite.from_json_key(supplied).comet_name != args.validator_key_type
            ):
                raise ValueError("referenced validator key type disagrees with the requested suite")

        validators.append(
            {
                "name": validator_name,
                "account_public_key": accounts.get(validator_name),
                "moniker": (
                    args.moniker
                    if validator_name == bootstrap_name and args.moniker is not None
                    else validator_name
                ),
                "validator_key_ref": validator_key_ref,
                "validator_key_payload": validator_key_payload,
                "power": args.validator_power,
                "is_bootstrap": validator_name == bootstrap_name,
            }
        )

    return validators


def _validator_constructor_overrides(args: argparse.Namespace) -> dict[str, object] | None:
    validator_selection_mode = getattr(args, "validator_selection_mode", None)
    if validator_selection_mode is None:
        return None
    return {"selection_mode": validator_selection_mode}


def _validate_founder_private_key_sources(args: argparse.Namespace) -> None:
    validate_secret_sources(
        args,
        env_attr="founder_private_key_env",
        file_attr="founder_private_key_file",
        stdin_attr="founder_private_key_stdin",
        secret_name="founder private key",
        env_flag="--founder-private-key-env",
        file_flag="--founder-private-key-file",
        stdin_flag="--founder-private-key-stdin",
        required=False,
    )


def _load_founder_private_key(args: argparse.Namespace) -> str | None:
    return load_secret_from_args(
        args,
        env_attr="founder_private_key_env",
        file_attr="founder_private_key_file",
        stdin_attr="founder_private_key_stdin",
        secret_name="founder private key",
        env_flag="--founder-private-key-env",
        file_flag="--founder-private-key-file",
        stdin_flag="--founder-private-key-stdin",
        required=False,
    )


def _created_genesis_time() -> str:
    """Sample the network's genesis time once so every joining node shares it."""
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


_SELECTION_MODE_NEEDS_GENERATED_GENESIS = (
    "--validator-selection-mode requires generated local genesis; pass "
    "--generate-validator-key with --bootstrap-node"
)


def _validate_validator_key_args(args: argparse.Namespace) -> None:
    if args.generate_validator_key and args.validator_key_ref is not None:
        raise ValueError("pass either --validator-key-ref or --generate-validator-key, not both")
    if args.validator_key_dir is not None and not args.generate_validator_key:
        raise ValueError("--validator-key-dir requires --generate-validator-key")


def _validate_network_create_args(
    args: argparse.Namespace,
    *,
    template: dict | None,
    validator_constructor_overrides: dict[str, object] | None,
) -> None:
    _validate_validator_key_args(args)
    if validator_constructor_overrides is not None and args.genesis_source is not None:
        raise ValueError("--validator-selection-mode only applies when generating a local genesis")
    if args.init_node and args.bootstrap_node is None:
        if template is None or template.get("bootstrap_node_name") is None:
            raise ValueError("--init-node requires --bootstrap-node")


def _validate_selection_mode_has_keys(
    args: argparse.Namespace,
    *,
    validator_names: list[str],
    validator_constructor_overrides: dict[str, object] | None,
) -> None:
    if validator_constructor_overrides is not None and (
        not validator_names or (not args.generate_validator_key and args.validator_key_ref is None)
    ):
        raise ValueError(_SELECTION_MODE_NEEDS_GENERATED_GENESIS)


def _network_fee_policy(args: argparse.Namespace, template: dict | None) -> dict:
    if args.genesis_source is not None and explicit_fee_policy_args(args):
        raise ValueError(
            "fee policy options shape a generated or bundle genesis; an external "
            "--genesis-source already carries its fee policy"
        )
    return build_genesis_fee_policy(args=args, template=template)


def _network_create_dry_plan(
    args: argparse.Namespace,
    *,
    template: dict | None,
    target: Path,
    bootstrap_name: str | None,
    validator_constructor_overrides: dict[str, object] | None,
    fee_policy: dict,
) -> dict[str, object]:
    """Summarize the planned layout; the same inputs without --dry-run run the real flow."""
    dry_plan: dict[str, object] = {
        "dry_run": True,
        "name": args.name,
        "template": template["name"] if template else None,
        "manifest_path": str(target),
        "network_dir": str(target.parent),
        "bootstrap_node": bootstrap_name,
        "generate_validator_key": bool(args.generate_validator_key),
        "init_node": bool(args.init_node),
        "genesis": (
            {"kind": "source", "source": args.genesis_source}
            if args.genesis_source
            else {"kind": "bundle", "bundle": args.genesis_bundle}
        ),
    }
    if validator_constructor_overrides is not None:
        dry_plan["validator_policy"] = dict(validator_constructor_overrides)
    if args.genesis_source is None:
        dry_plan["fee_policy"] = fee_policy
    return dry_plan


def _generate_creation_genesis(
    args: argparse.Namespace,
    *,
    network_dir: Path,
    validators: list[dict[str, object]],
    validator_constructor_overrides: dict[str, object] | None,
    fee_policy: dict,
) -> tuple[dict, dict[str, object], Path]:
    """Write a local genesis signed by the founder; return its manifest reference."""
    registry = read_json(args.account_registry) if args.account_registry else None
    if registry is not None and (
        not isinstance(registry, dict) or set(registry) != {"policy", "records"}
    ):
        raise ValueError("--account-registry requires public policy and records")
    founder_private_key = _load_founder_private_key(args) or _extract_validator_private_key_hex(
        validators[0]["validator_key_payload"]
    )
    generated_genesis_path = network_dir / "genesis.json"
    genesis = _build_creation_genesis(
        chain_id=args.chain_id,
        founder_private_key=founder_private_key,
        validators=validators,
        genesis_bundle=args.genesis_bundle,
        **({"registry": registry} if registry is not None else {}),
        validator_constructor_overrides=validator_constructor_overrides,
        fee_policy=fee_policy,
    )
    write_json(
        generated_genesis_path,
        genesis,
        force=args.force,
        preserve_runtime_types=True,
    )
    genesis_build: dict[str, object] = {
        "bundle": args.genesis_bundle,
        "generated_by": "xian network create",
    }
    if validator_constructor_overrides is not None:
        genesis_build["validator_policy"] = dict(validator_constructor_overrides)
    return {"kind": "source", "source": "./genesis.json"}, genesis_build, generated_genesis_path


def _resolve_creation_genesis(
    args: argparse.Namespace,
    *,
    network_dir: Path,
    validators: list[dict[str, object]],
    has_validator_names: bool,
    validator_constructor_overrides: dict[str, object] | None,
    fee_policy: dict,
) -> tuple[dict, dict[str, object] | None, Path | None]:
    """Pick the network genesis: external source, generated local, or bundle."""
    if args.genesis_source is not None:
        genesis, genesis_build, generated_path = (
            {"kind": "source", "source": args.genesis_source},
            None,
            None,
        )
    elif validators and all(v["validator_key_payload"] is not None for v in validators):
        genesis, genesis_build, generated_path = _generate_creation_genesis(
            args,
            network_dir=network_dir,
            validators=validators,
            validator_constructor_overrides=validator_constructor_overrides,
            fee_policy=fee_policy,
        )
    elif has_validator_names:
        raise ValueError(
            "local network creation without --genesis-source "
            "requires validator key material; pass "
            "--generate-validator-key or --validator-key-ref"
        )
    else:
        genesis, genesis_build, generated_path = (
            {
                "kind": "bundle",
                "bundle": args.genesis_bundle,
                "genesis_time": _created_genesis_time(),
            },
            None,
            None,
        )
    if validator_constructor_overrides is not None and generated_path is None:
        raise ValueError(_SELECTION_MODE_NEEDS_GENERATED_GENESIS)
    return genesis, genesis_build, generated_path


def _network_manifest(
    args: argparse.Namespace,
    *,
    template: dict | None,
    genesis: dict,
    genesis_build: dict[str, object] | None,
    fee_policy: dict,
) -> NetworkManifest:
    node_image_mode, node_integrated_image = _resolve_node_image_settings(
        node_image_mode=_pick_template_value(
            args.node_image_mode,
            None,
            "local_build",
        ),
        node_integrated_image=args.node_integrated_image,
    )
    return NetworkManifest(
        name=args.name,
        chain_id=args.chain_id,
        genesis=genesis,
        genesis_build=genesis_build,
        fee_policy=fee_policy if genesis["kind"] == "bundle" else None,
        snapshot_url=args.snapshot_url,
        snapshot_signing_keys=args.snapshot_signing_key or [],
        p2p={"seeds": args.seed or [], "persistent_peers": []},
        block_policy_mode=_pick_template_value(
            args.block_policy_mode,
            None if template is None else template.get("block_policy_mode"),
            DEFAULT_BLOCK_POLICY_MODE,
        ),
        block_policy_interval=_pick_template_value(
            args.block_policy_interval,
            None if template is None else template.get("block_policy_interval"),
            DEFAULT_BLOCK_POLICY_INTERVAL,
        ),
        node_image_mode=node_image_mode,
        node_integrated_image=node_integrated_image,
        node_release_manifest=None,
    )


def _creation_validator_profile(
    args: argparse.Namespace,
    *,
    template: dict | None,
    manifest: NetworkManifest,
    validator: dict[str, object],
) -> NodeProfile:
    """Only the bootstrap validator inherits node-local paths and snapshot settings."""
    is_bootstrap = bool(validator["is_bootstrap"])
    return NodeProfile(
        name=validator["name"],
        network=args.name,
        moniker=validator["moniker"],
        validator_key_ref=validator["validator_key_ref"],
        node_image_mode=manifest.node_image_mode,
        node_integrated_image=manifest.node_integrated_image,
        node_release_manifest=manifest.node_release_manifest,
        stack_dir=(str(args.stack_dir) if is_bootstrap and args.stack_dir is not None else None),
        p2p={"seeds": [], "persistent_peers": []},
        genesis=None,
        snapshot_url=(args.snapshot_url if is_bootstrap else None),
        snapshot_signing_keys=(list(args.snapshot_signing_key or []) if is_bootstrap else []),
        home=(str(args.home) if is_bootstrap and args.home is not None else None),
        block_policy_mode=manifest.block_policy_mode,
        block_policy_interval=manifest.block_policy_interval,
        **build_profile_runtime_fields(
            args=args,
            template=template,
            runtime_services=is_bootstrap,
            intentkit_network_id_default="xian-localnet",
        ),
    )


def _write_creation_validator_profiles(
    args: argparse.Namespace,
    *,
    base_dir: Path,
    template: dict | None,
    manifest: NetworkManifest,
    validators: list[dict[str, object]],
    result: dict[str, object],
) -> None:
    result["validators"] = []
    for validator in validators:
        profile_path = _resolve_output_path(
            base_dir=base_dir,
            explicit_output=(args.node_output if validator["is_bootstrap"] else None),
            default_path=base_dir / "nodes" / f"{validator['name']}.json",
        )
        profile = _creation_validator_profile(
            args, template=template, manifest=manifest, validator=validator
        )
        write_json(profile_path, profile.to_dict(), force=args.force)
        result["validators"].append(
            {
                "name": validator["name"],
                "moniker": validator["moniker"],
                "validator_key_ref": validator["validator_key_ref"],
                "profile_path": str(profile_path),
            }
        )
        if validator["is_bootstrap"]:
            result["profile_path"] = str(profile_path)
            if validator["validator_key_ref"] is not None:
                result["validator_key_ref"] = validator["validator_key_ref"]


def _finish_bootstrap_node(
    args: argparse.Namespace,
    *,
    base_dir: Path,
    target: Path,
    bootstrap_name: str,
    validators: list[dict[str, object]],
    result: dict[str, object],
) -> None:
    bootstrap_validator = next(
        (validator for validator in validators if validator["name"] == bootstrap_name),
        None,
    )
    if bootstrap_validator is None or bootstrap_validator["validator_key_ref"] is None:
        raise ValueError(
            "--bootstrap-node requires validator key material; "
            "pass --generate-validator-key or --validator-key-ref"
        )
    if not args.init_node:
        return
    init_args = argparse.Namespace(
        name=bootstrap_name,
        base_dir=base_dir,
        profile=Path(result["profile_path"]),
        network=target,
        validator_key=None,
        stack_dir=args.stack_dir,
        configs_dir=args.configs_dir,
        home=args.home,
        force=args.force,
        restore_snapshot=False,
        snapshot_url=None,
    )
    result["node_initialized"] = True
    result["node_init"] = _initialize_node_from_args(init_args)


def _created_genesis_sha256(
    args: argparse.Namespace, *, base_dir: Path, target: Path, manifest: NetworkManifest
) -> str | None:
    """Pin the genesis this network fixed, resolved the way every joining node resolves it."""
    if args.genesis_source is not None:
        # An external genesis is pinned by whoever publishes it.
        return None
    genesis, _ = _resolve_effective_genesis_payload(
        profile={},
        network=normalize_network_manifest(manifest.to_dict()),
        base_dir=base_dir,
        manifest_path=target,
        configs_dir=args.configs_dir,
    )
    return get_node_setup_module().genesis_sha256(genesis)


def _handle_network_create(args: argparse.Namespace) -> int:
    base_dir = args.base_dir.resolve()
    _validate_founder_private_key_sources(args)
    template = _load_template(
        base_dir=base_dir,
        template_name=args.template,
        configs_dir=args.configs_dir,
    )
    target = _resolve_output_path(
        base_dir=base_dir,
        explicit_output=args.output,
        default_path=_default_network_manifest_path(base_dir, args.name),
    )
    overrides = _validator_constructor_overrides(args)
    _validate_network_create_args(
        args, template=template, validator_constructor_overrides=overrides
    )
    bootstrap_name, validator_names = _collect_creation_validator_names(args, template=template)
    accounts = _creation_accounts(args, validator_names)
    if args.account_registry and (
        args.genesis_source
        or not validator_names
        or not (args.generate_validator_key or args.validator_key_ref)
    ):
        raise ValueError("--account-registry requires generated local genesis")
    _validate_selection_mode_has_keys(
        args, validator_names=validator_names, validator_constructor_overrides=overrides
    )
    fee_policy = _network_fee_policy(args, template)
    if getattr(args, "dry_run", False):
        # All argument validation has passed; nothing is written and no keys are generated.
        dry_plan = _network_create_dry_plan(
            args,
            template=template,
            target=target,
            bootstrap_name=bootstrap_name,
            validator_constructor_overrides=overrides,
            fee_policy=fee_policy,
        )
        print(json.dumps(dry_plan, indent=2))
        return 0
    if args.init_node and bootstrap_name is None:
        raise ValueError("--init-node requires --bootstrap-node")
    validators = _collect_creation_validators(
        args=args,
        base_dir=base_dir,
        bootstrap_name=bootstrap_name,
        validator_names=validator_names,
        accounts=accounts,
    )
    genesis, genesis_build, generated_genesis_path = _resolve_creation_genesis(
        args,
        network_dir=target.parent,
        validators=validators,
        has_validator_names=bool(validator_names),
        validator_constructor_overrides=overrides,
        fee_policy=fee_policy,
    )
    if any(validator["validator_key_ref"] is None for validator in validators):
        raise ValueError(
            "initial validator profiles require validator key material; "
            "pass --generate-validator-key"
        )

    manifest = _network_manifest(
        args,
        template=template,
        genesis=genesis,
        genesis_build=genesis_build,
        fee_policy=fee_policy,
    )
    manifest.genesis_sha256 = _created_genesis_sha256(
        args, base_dir=base_dir, target=target, manifest=manifest
    )
    write_json(target, manifest.to_dict(), force=args.force)

    result: dict[str, object] = {
        "manifest_path": str(target),
        "genesis": genesis,
        "template": None if template is None else template["name"],
    }
    if generated_genesis_path is not None:
        result["generated_genesis_path"] = str(generated_genesis_path)
    if overrides is not None:
        result["validator_policy"] = dict(overrides)
    _write_creation_validator_profiles(
        args,
        base_dir=base_dir,
        template=template,
        manifest=manifest,
        validators=validators,
        result=result,
    )
    if bootstrap_name is not None:
        _finish_bootstrap_node(
            args,
            base_dir=base_dir,
            target=target,
            bootstrap_name=bootstrap_name,
            validators=validators,
            result=result,
        )

    print(json.dumps(result, indent=2))
    return 0


def _validate_join_flags(args: argparse.Namespace) -> None:
    _validate_validator_key_args(args)
    if args.restore_snapshot and not args.init_node:
        raise ValueError("--restore-snapshot requires --init-node")


def _join_dry_run_plan(args: argparse.Namespace, *, network_path: Path, target: Path) -> dict:
    return {
        "dry_run": True,
        "name": args.name,
        "network": args.network,
        "network_manifest": str(network_path),
        "node_profile_path": str(target),
        "generate_validator_key": bool(args.generate_validator_key),
        "init_node": bool(args.init_node),
        "restore_snapshot": bool(args.restore_snapshot),
    }


def _join_node_image(args: argparse.Namespace, network: dict) -> tuple[str, str | None]:
    mode = _pick_template_value(
        args.node_image_mode, None, network.get("node_image_mode") or "local_build"
    )
    network_image = network.get("node_integrated_image") if mode == "registry" else None
    return _resolve_node_image_settings(
        node_image_mode=mode,
        node_integrated_image=_pick_template_value(args.node_integrated_image, None, network_image),
    )


def _join_validator_key_ref(
    args: argparse.Namespace, base_dir: Path, network: dict, manifest_path: Path
) -> str | None:
    if args.validator_key_ref is not None:
        return _stringify_path_for_profile(args.validator_key_ref, base_dir=base_dir)
    if not args.generate_validator_key:
        return None
    key_dir = args.validator_key_dir or base_dir / "keys" / args.name
    if not key_dir.is_absolute():
        key_dir = (base_dir / key_dir).resolve()
    key_type = args.validator_key_type or "ed25519"
    if network.get("genesis_sha256"):
        genesis, _ = _resolve_effective_genesis_payload(
            profile={},
            network=network,
            base_dir=base_dir,
            manifest_path=manifest_path,
            configs_dir=args.configs_dir,
        )
        setup = get_node_setup_module()
        setup.verify_genesis_sha256(setup.genesis_sha256(genesis), network["genesis_sha256"])
        key_type = ValidatorSuite.from_genesis(genesis).comet_name
        if args.validator_key_type and args.validator_key_type != key_type:
            raise ValueError("validator key type disagrees with the pinned genesis")
    metadata_path = _write_validator_material_files(
        out_dir=key_dir, key_type=key_type, force=args.force
    )
    return _stringify_path_for_profile(metadata_path, base_dir=base_dir)


def _join_block_policy(args: argparse.Namespace, template: dict | None, network: dict) -> dict:
    template = template or {}
    return {
        "block_policy_mode": _pick_template_value(
            args.block_policy_mode,
            template.get("block_policy_mode"),
            network.get("block_policy_mode", DEFAULT_BLOCK_POLICY_MODE),
        ),
        "block_policy_interval": _pick_template_value(
            args.block_policy_interval,
            template.get("block_policy_interval"),
            network.get("block_policy_interval", DEFAULT_BLOCK_POLICY_INTERVAL),
        ),
    }


def _join_profile(
    args: argparse.Namespace,
    *,
    template: dict | None,
    network: dict,
    node_image: tuple[str, str | None],
    validator_key_ref: str | None,
) -> NodeProfile:
    node_image_mode, node_integrated_image = node_image
    return NodeProfile(
        name=args.name,
        network=args.network,
        moniker=args.moniker or args.name,
        validator_key_ref=validator_key_ref,
        node_image_mode=node_image_mode,
        node_integrated_image=node_integrated_image,
        node_release_manifest=_effective_node_release_manifest(
            {"node_image_mode": node_image_mode, "node_integrated_image": node_integrated_image},
            network,
        ),
        stack_dir=str(args.stack_dir) if args.stack_dir is not None else None,
        p2p={"seeds": args.seed or [], "persistent_peers": []},
        genesis=(
            {"kind": "source", "source": args.genesis_source} if args.genesis_source else None
        ),
        snapshot_url=args.snapshot_url,
        snapshot_signing_keys=args.snapshot_signing_key or [],
        home=str(args.home) if args.home is not None else None,
        **_join_block_policy(args, template, network),
        **build_profile_runtime_fields(
            args=args,
            template=template,
            runtime_services=True,
            intentkit_network_id_default=_default_intentkit_network_id(network.get("name")),
        ),
    )


def _join_init_node(
    args: argparse.Namespace, *, base_dir: Path, target: Path, network_path: Path
) -> dict:
    init_args = argparse.Namespace(
        name=args.name,
        base_dir=base_dir,
        profile=target,
        network=network_path,
        validator_key=None,
        stack_dir=args.stack_dir,
        configs_dir=args.configs_dir,
        home=args.home,
        force=args.force,
        restore_snapshot=args.restore_snapshot,
        snapshot_url=args.snapshot_url,
    )
    return _initialize_node_from_args(init_args)


def _handle_network_join(args: argparse.Namespace) -> int:
    base_dir = args.base_dir.resolve()
    template = _load_template(
        base_dir=base_dir,
        template_name=args.template,
        configs_dir=args.configs_dir,
    )
    network_path = resolve_network_manifest_path(
        base_dir=base_dir,
        network_name=args.network,
        explicit_manifest=args.network_manifest,
        configs_dir=args.configs_dir,
    )
    network = read_network_manifest(network_path)
    _require_cometbft_network(network)
    _validate_join_flags(args)
    target = _resolve_output_path(
        base_dir=base_dir,
        explicit_output=args.output,
        default_path=base_dir / "nodes" / f"{args.name}.json",
    )
    if getattr(args, "dry_run", False):
        print(
            json.dumps(_join_dry_run_plan(args, network_path=network_path, target=target), indent=2)
        )
        return 0

    node_image = _join_node_image(args, network)
    validator_key_ref = _join_validator_key_ref(args, base_dir, network, network_path)
    profile = _join_profile(
        args,
        template=template,
        network=network,
        node_image=node_image,
        validator_key_ref=validator_key_ref,
    )
    write_json(target, profile.to_dict(), force=args.force)
    if not args.init_node:
        print(f"wrote node profile to {target} using {network_path}")
        return 0

    init_result = _join_init_node(args, base_dir=base_dir, target=target, network_path=network_path)
    print(
        json.dumps(
            {
                "profile_path": str(target),
                "network_path": str(network_path),
                "template": None if template is None else template["name"],
                "validator_key_ref": validator_key_ref,
                "node_initialized": True,
                "node_init": init_result,
            },
            indent=2,
        )
    )
    return 0


def _write_text_file(
    path: Path,
    content: str,
    *,
    force: bool = False,
    executable: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists; pass --force to overwrite")
    path.write_text(content, encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | 0o755)


def _safe_bundle_relative_path(ref: str) -> Path:
    path = Path(ref)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"bundle reference must stay relative: {ref}")
    return path


def _copy_optional_network_asset(
    *,
    manifest_path: Path,
    bundle_dir: Path,
    ref: str,
    force: bool,
) -> None:
    source_path = _resolve_path(
        ref,
        base_dir=manifest_path.parent,
        fallback_dir=manifest_path.parent,
    )
    if source_path is None or not source_path.exists():
        raise FileNotFoundError(f"network asset not found: {ref}")
    target_path = bundle_dir / _safe_bundle_relative_path(ref)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists() and not force:
        raise FileExistsError(f"{target_path} already exists; pass --force to overwrite")
    shutil.copyfile(source_path, target_path)


def _operator_join_script(*, network_name: str, bds_enabled: bool) -> str:
    if bds_enabled:
        service_args = """
  --enable-bds
  --enable-monitoring
  --enable-dashboard
  --dashboard-host "${DASHBOARD_HOST:-127.0.0.1}"
  --dashboard-port "${DASHBOARD_PORT:-8080}"
"""
    else:
        service_args = """
  --no-enable-bds
  --no-enable-monitoring
  --no-enable-dashboard
"""
    return f"""#!/usr/bin/env bash
set -euo pipefail

BUNDLE_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
XIAN_CMD="${{XIAN_CMD:-xian}}"
NODE_NAME="${{NODE_NAME:?set NODE_NAME}}"
if [[ -z "${{BOOTSTRAP_SEED:-}}" ]]; then
  BOOTSTRAP_SEED="$(tr -d '\\n' < "${{BUNDLE_DIR}}/bootstrap-seed.txt")"
fi

if [[ "${{BOOTSTRAP_SEED}}" == REPLACE_WITH_* ]]; then
  echo "set BOOTSTRAP_SEED or update bootstrap-seed.txt before joining" >&2
  exit 2
fi

args=(
  network join "${{NODE_NAME}}"
  --base-dir "${{BUNDLE_DIR}}"
  --network {shlex.quote(network_name)}
  --generate-validator-key
  --seed "${{BOOTSTRAP_SEED}}"
  --simulation-enabled
{service_args}  --init-node
)

if [[ -n "${{STACK_DIR:-}}" ]]; then
  args+=(--stack-dir "${{STACK_DIR}}")
fi
if [[ -n "${{CONFIGS_DIR:-}}" ]]; then
  args+=(--configs-dir "${{CONFIGS_DIR}}")
fi
if [[ -n "${{NODE_IMAGE_MODE:-}}" ]]; then
  args+=(--node-image-mode "${{NODE_IMAGE_MODE}}")
fi

"${{XIAN_CMD}}" "${{args[@]}}"
"${{XIAN_CMD}}" node start "${{NODE_NAME}}" --base-dir "${{BUNDLE_DIR}}"
"${{XIAN_CMD}}" node health "${{NODE_NAME}}" --base-dir "${{BUNDLE_DIR}}"
"""


def _operator_bundle_readme(
    *,
    network_name: str,
    chain_id: str,
    genesis_sha256: str,
    includes_privacy_catalog: bool,
) -> str:
    network_dir = f"networks/{network_name}"
    privacy_note = (
        f"- `{network_dir}/privacy/` - copied privacy artifact catalog referenced by the manifest\n"
        if includes_privacy_catalog
        else ""
    )
    return f"""# {network_name} Operator Bundle

This bundle is a shareable handoff for operators joining `{chain_id}`.

## Included Files

- `{network_dir}/manifest.json` - modern network manifest
- `{network_dir}/genesis.json` - materialized genesis for this network
- `bootstrap-seed.txt` - bootstrap seed placeholder or live seed
- `participant-join.sh` - join as a lean validator-capable node
- `participant-bds-node.sh` - join with BDS, dashboard, and monitoring
- `SMOKE-CHECKLIST.md` - quick post-start checks
{privacy_note}
No private validator keys, node homes, databases, or logs are included.

## Genesis Integrity

The manifest pins `genesis_sha256` = `{genesis_sha256}`, the SHA-256 of the
`config/genesis.json` every joining node installs. `node init` (and the join
scripts) refuse any other genesis. Compare this value with the one the network
coordinator published through a separate channel before you join; after
initialization, `sha256sum <home>/config/genesis.json` prints the same value.

The bundle directory is a workspace: the join scripts write the node profile
under `nodes/` and its keys under `keys/`, and every later `xian node ...`
command for that node runs with `--base-dir` pointing here.

## Lean Validator

```bash
NODE_NAME=<node-name> ./participant-join.sh
```

If `bootstrap-seed.txt` still contains a placeholder:

```bash
BOOTSTRAP_SEED='<node_id>@<public-host>:26656' \\
  NODE_NAME=<node-name> \\
  ./participant-join.sh
```

## BDS Node

```bash
NODE_NAME=<node-name> ./participant-bds-node.sh
```

Optional environment variables:

- `XIAN_CMD` - xian CLI executable, defaults to `xian`
- `STACK_DIR` - explicit `xian-stack` checkout
- `CONFIGS_DIR` - explicit `xian-configs` checkout
- `NODE_IMAGE_MODE` - override manifest image mode, for example `local_build`
- `DASHBOARD_HOST` / `DASHBOARD_PORT` - dashboard bind settings

Keep RPC, GraphQL, Prometheus, and Grafana private unless you intentionally
operate them as public services.
"""


def _operator_bundle_smoke_checklist(*, chain_id: str) -> str:
    return f"""# Smoke Checklist

Run after the node starts.

```bash
xian node health <node-name> --base-dir .
xian node endpoints <node-name> --base-dir .
curl -fsS http://127.0.0.1:26657/status
```

Confirm:

- the status response reports network `{chain_id}`
- `catching_up` becomes `false` after initial sync
- BDS nodes expose dashboard status at `http://127.0.0.1:8080/api/status`
- BDS nodes expose GraphQL at `http://127.0.0.1:5000/graphql`

For validator onboarding, send the generated validator public key to the
network coordinator after startup:

```bash
python3 - <<'PY'
import json
from pathlib import Path

key_path = Path("keys/<node-name>/validator_key_info.json")
payload = json.loads(key_path.read_text())
print(payload["validator_public_key_hex"])
PY
```
"""


_SEED_PLACEHOLDER = "REPLACE_WITH_<node_id>@<public-host>:26656"
_OPERATOR_BUNDLE_FILES = (
    "bootstrap-seed.txt",
    "README.md",
    "SMOKE-CHECKLIST.md",
    "participant-join.sh",
    "participant-bds-node.sh",
)


def _operator_bundle_output_dir(
    args: argparse.Namespace, *, base_dir: Path, network_name: str
) -> Path:
    output_dir = args.output or (base_dir / "dist" / f"{network_name}-operator-bundle")
    if not output_dir.is_absolute():
        output_dir = (base_dir / output_dir).resolve()
    if output_dir.exists() and not output_dir.is_dir():
        raise FileExistsError(f"bundle output is not a directory: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def _bundled_operator_manifest(
    network: dict, *, bootstrap_seed: str | None, genesis_sha256: str
) -> dict:
    """The shared manifest points at the materialized genesis, which carries the fee policy."""
    bundled_manifest = dict(network)
    bundled_manifest["genesis"] = {"kind": "source", "source": "./genesis.json"}
    bundled_manifest["genesis_sha256"] = genesis_sha256
    bundled_manifest["fee_policy"] = None
    if bootstrap_seed:
        p2p = dict(bundled_manifest.get("p2p") or {})
        p2p_seeds = list(p2p.get("seeds") or [])
        if bootstrap_seed not in p2p_seeds:
            p2p_seeds.append(bootstrap_seed)
        p2p["seeds"] = p2p_seeds
        p2p.setdefault("persistent_peers", [])
        bundled_manifest["p2p"] = p2p
    return bundled_manifest


def _operator_bundle_bootstrap_seed(explicit_seed: str | None, bundled_manifest: dict) -> str:
    if explicit_seed is not None:
        return explicit_seed
    p2p = bundled_manifest.get("p2p") or {}
    p2p_seeds = p2p.get("seeds") if isinstance(p2p, dict) else []
    return p2p_seeds[0] if p2p_seeds else _SEED_PLACEHOLDER


def _write_malachite_operator_notes(output_dir: Path, network: dict, *, force: bool) -> None:
    network_dir = f"networks/{network['name']}"
    genesis_argument = shlex.quote(f"./{network_dir}/genesis.json")
    _write_text_file(
        output_dir / "README.md",
        f"""# {network["name"]} Malachite operator bundle

This bundle contains the network manifest and exact genesis bytes for
`{network["chain_id"]}`. It carries no private keys or node data.

Before preparing a home, confirm the genesis SHA-256 through a separate
trusted channel. The bundle records `{network["genesis_sha256"]}` for
`{network_dir}/genesis.json`.

Generate a separate peer key with `xian-malachite peer-keygen --output ./peer-tls.key`.
Prepare `peer-roster.json` as a JSON array of remote peers with independently
verified `peer_id`, `pin` and optional `relay` address.

```bash
xian node malachite prepare \\
  --home ./prepared-node --moniker "$NODE_NAME" \\
  --genesis {genesis_argument} --genesis-sha256 "$GENESIS_SHA256" \\
  --private-ip "$PRIVATE_IP" --network-key ./network.key \\
  --peer-tls-key ./peer-tls.key --peer-roster ./peer-roster.json \\
  --peer "$CONSENSUS_PEER" --relay-peer "$TRANSACTION_PEER"
```

Use the native Malachite deployment playbook in `xian-deploy` to run the
prepared home. Check peer identities and separate validator signing inputs
with the network coordinator before starting a validator.
""",
        force=force,
    )


def _copy_operator_privacy_catalog(
    bundled_manifest: dict, *, manifest_path: Path, output_dir: Path, force: bool
) -> str | None:
    privacy_catalog = bundled_manifest.get("privacy_artifact_catalog")
    if not (isinstance(privacy_catalog, dict) and privacy_catalog.get("path")):
        return None
    _copy_optional_network_asset(
        manifest_path=manifest_path,
        bundle_dir=output_dir,
        ref=str(privacy_catalog["path"]),
        force=force,
    )
    return str(privacy_catalog["path"])


def _write_operator_bundle_docs(
    output_dir: Path,
    *,
    network: dict,
    bootstrap_seed: str,
    privacy_catalog: str | None,
    force: bool,
) -> None:
    _write_text_file(output_dir / "bootstrap-seed.txt", f"{bootstrap_seed}\n", force=force)
    _write_text_file(
        output_dir / "README.md",
        _operator_bundle_readme(
            network_name=network["name"],
            chain_id=network["chain_id"],
            genesis_sha256=network["genesis_sha256"],
            includes_privacy_catalog=privacy_catalog is not None,
        ),
        force=force,
    )
    _write_text_file(
        output_dir / "SMOKE-CHECKLIST.md",
        _operator_bundle_smoke_checklist(chain_id=network["chain_id"]),
        force=force,
    )
    for script_name, bds_enabled in (
        ("participant-join.sh", False),
        ("participant-bds-node.sh", True),
    ):
        _write_text_file(
            output_dir / script_name,
            _operator_join_script(network_name=network["name"], bds_enabled=bds_enabled),
            force=force,
            executable=True,
        )


def _archive_operator_bundle(output_dir: Path, files: list[str], *, force: bool) -> str:
    candidate = output_dir.with_suffix(output_dir.suffix + ".tar.gz")
    try:
        with tarfile.open(candidate, mode="w:gz" if force else "x:gz") as archive:
            for name in files:
                archive.add(output_dir / name, arcname=f"{output_dir.name}/{name}", recursive=False)
    except FileExistsError:
        raise FileExistsError(f"{candidate} already exists; pass --force to overwrite") from None
    return str(candidate)


def _native_source_bytes(source: str, manifest_path: Path, base_dir: Path) -> bytes:
    if urlparse(source).scheme in {"http", "https"}:
        with urlopen(source, timeout=10) as response:
            return response.read()
    path = _resolve_path(source, base_dir=manifest_path.parent, fallback_dir=base_dir)
    if path is None:
        raise FileNotFoundError(f"genesis source not found: {source}")
    return path.read_bytes()


def _operator_genesis(
    network: dict, manifest_path: Path, base_dir: Path, configs_dir: Path | None
) -> tuple[bytes | dict, str, str]:
    # Native preparation installs the approved file verbatim. Re-encoding a
    # source file here would change the pin even for harmless whitespace.
    if (
        is_malachite_release(network["node_release_manifest"])
        and network["genesis"]["kind"] == "source"
    ):
        source = network["genesis"]["source"]
        raw = _native_source_bytes(source, manifest_path, base_dir)
        document = json.loads(raw.decode("utf-8"))
        if not isinstance(document, dict) or document.get("chain_id") != network["chain_id"]:
            raise ValueError("genesis chain_id does not match manifest chain_id")
        return raw, source, hashlib.sha256(raw).hexdigest()

    genesis, source = _resolve_effective_genesis_payload(
        profile={},
        network=network,
        base_dir=base_dir,
        manifest_path=manifest_path,
        configs_dir=configs_dir,
    )
    return genesis, source, get_node_setup_module().genesis_sha256(genesis)


def _write_operator_genesis(
    path: Path, genesis: bytes | dict, network: dict, *, force: bool
) -> None:
    if isinstance(genesis, bytes):
        with path.open("wb" if force else "xb") as target:
            target.write(genesis)
    elif is_malachite_release(network["node_release_manifest"]):
        get_node_setup_module().write_json(path, genesis, overwrite=force)
    else:
        write_json(
            path,
            genesis,
            force=force,
            preserve_runtime_types=network["genesis"]["kind"] == "bundle",
        )


def _handle_network_package_operator_bundle(args: argparse.Namespace) -> int:
    base_dir = args.base_dir.resolve()
    manifest_path = resolve_network_manifest_path(
        base_dir=base_dir,
        network_name=args.network,
        explicit_manifest=args.network_manifest,
        configs_dir=args.configs_dir,
    )
    network = read_network_manifest(manifest_path)
    is_malachite = is_malachite_release(network["node_release_manifest"])
    if is_malachite and args.bootstrap_seed:
        raise ValueError("For Malachite, pass --peer and --relay-peer to node malachite prepare")
    output_dir = _operator_bundle_output_dir(args, base_dir=base_dir, network_name=network["name"])

    genesis, genesis_ref, genesis_sha256 = _operator_genesis(
        network, manifest_path, base_dir, args.configs_dir
    )
    get_node_setup_module().verify_genesis_sha256(genesis_sha256, network["genesis_sha256"])
    bundled_manifest = _bundled_operator_manifest(
        network, bootstrap_seed=args.bootstrap_seed, genesis_sha256=genesis_sha256
    )
    # The bundle is a --base-dir workspace: the network lives where every node
    # command resolves it by name, so the joined node is operated in place.
    bundled_manifest_path = _default_network_manifest_path(output_dir, network["name"])
    network_dir = bundled_manifest_path.parent
    genesis_path = network_dir / "genesis.json"
    write_json(bundled_manifest_path, bundled_manifest, force=args.force)
    _write_operator_genesis(genesis_path, genesis, network, force=args.force)
    privacy_catalog = _copy_operator_privacy_catalog(
        bundled_manifest, manifest_path=manifest_path, output_dir=network_dir, force=args.force
    )
    if is_malachite:
        bootstrap_seed = None
        _write_malachite_operator_notes(output_dir, bundled_manifest, force=args.force)
        docs = ["README.md"]
    else:
        bootstrap_seed = _operator_bundle_bootstrap_seed(args.bootstrap_seed, bundled_manifest)
        _write_operator_bundle_docs(
            output_dir,
            network=bundled_manifest,
            bootstrap_seed=bootstrap_seed,
            privacy_catalog=privacy_catalog,
            force=args.force,
        )
        docs = list(_OPERATOR_BUNDLE_FILES)
    network_files = ["manifest.json", "genesis.json"]
    if privacy_catalog is not None:
        network_files.append(privacy_catalog)
    network_ref = network_dir.relative_to(output_dir)
    files = [str(network_ref / name) for name in network_files] + docs
    write_json(
        output_dir / "operator-bundle.json",
        {
            "schema": "xian.operator_bundle.v1",
            "schema_version": 1,
            "network": network["name"],
            "chain_id": network["chain_id"],
            "source_manifest": str(manifest_path),
            "source_genesis": genesis_ref,
            "genesis_sha256": genesis_sha256,
            "bootstrap_seed": bootstrap_seed,
            "files": files,
        },
        force=args.force,
    )
    archive_path = (
        _archive_operator_bundle(output_dir, [*files, "operator-bundle.json"], force=args.force)
        if args.archive
        else None
    )

    result = {
        "bundle_dir": str(output_dir),
        "manifest_path": str(bundled_manifest_path),
        "genesis_path": str(genesis_path),
        "network": network["name"],
        "chain_id": network["chain_id"],
        "archive_path": archive_path,
    }
    print(json.dumps(result, indent=2))
    return 0
