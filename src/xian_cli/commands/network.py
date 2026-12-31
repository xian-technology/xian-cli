from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import tarfile
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from xian_cli.abci_bridge import get_genesis_builder_module, get_node_setup_module
from xian_cli.config_repo import resolve_configs_dir, resolve_network_manifest_path
from xian_cli.models import read_network_manifest, write_json

_BUNDLED_GENESIS = "./genesis.json"


def _resolve_path(
    value: str | None, *, base_dir: Path, fallback_dir: Path | None = None
) -> Path | None:
    if value is None:
        return None

    raw_path = Path(value).expanduser()
    if raw_path.is_absolute():
        return raw_path

    candidates = [base_dir / raw_path]
    if fallback_dir is not None:
        candidates.append(fallback_dir / raw_path)

    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()

    return candidates[0].resolve()


def _write_text_file(
    path: Path,
    content: str,
    *,
    force: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists; pass --force to overwrite")
    path.write_text(content, encoding="utf-8")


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
    sha256: str,
    force: bool,
) -> None:
    source_path = _resolve_path(
        ref,
        base_dir=manifest_path.parent,
        fallback_dir=manifest_path.parent,
    )
    if source_path is None or not source_path.exists():
        raise FileNotFoundError(f"network asset not found: {ref}")
    content = source_path.read_bytes()
    if hashlib.sha256(content).hexdigest() != sha256:
        raise ValueError(f"{ref} sha256 mismatch: the manifest pins {sha256}")
    target_path = bundle_dir / _safe_bundle_relative_path(ref)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists() and not force:
        raise FileExistsError(f"{target_path} already exists; pass --force to overwrite")
    target_path.write_bytes(content)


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


def _bundled_operator_manifest(network: dict, *, genesis_sha256: str) -> dict:
    """The shared manifest points at the materialized genesis, which carries the fee policy."""
    bundled_manifest = dict(network)
    bundled_manifest["genesis"] = {"kind": "source", "source": _BUNDLED_GENESIS}
    bundled_manifest["genesis_sha256"] = genesis_sha256
    bundled_manifest["fee_policy"] = None
    return bundled_manifest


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

Generate the networking key with `xian-malachite keygen --output ./network.key`
and a separate peer key with `xian-malachite peer-keygen --output ./peer-tls.key`.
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
        sha256=privacy_catalog["sha256"],
        force=force,
    )
    return str(privacy_catalog["path"])


def _without_owner(entry: tarfile.TarInfo) -> tarfile.TarInfo:
    entry.uid = entry.gid = 0
    entry.uname = entry.gname = ""
    return entry


def _archive_operator_bundle(output_dir: Path, files: list[str], *, force: bool) -> str:
    candidate = output_dir.with_suffix(output_dir.suffix + ".tar.gz")
    try:
        with tarfile.open(candidate, mode="w:gz" if force else "x:gz") as archive:
            for name in files:
                archive.add(
                    output_dir / name,
                    arcname=f"{output_dir.name}/{name}",
                    recursive=False,
                    filter=_without_owner,
                )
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


def _verify_execution_schedule(document: dict, expected: dict | None) -> None:
    if expected is None:
        return
    from xian.execution_policy import genesis_schedule_text

    schedule = json.loads(genesis_schedule_text(document))
    if not isinstance(schedule, dict) or any(
        type(schedule.get(name)) is not int or schedule[name] != value
        for name, value in expected.items()
    ):
        raise ValueError("manifest execution_schedule does not match the genesis upgrade timing")


def _operator_genesis(
    network: dict, manifest_path: Path, base_dir: Path, configs_dir: Path | None
) -> tuple[bytes | dict, str, str]:
    # Native preparation installs the approved file verbatim. Re-encoding a
    # source file here would change the pin even for harmless whitespace.
    genesis = network["genesis"]
    if genesis["kind"] == "source":
        source = network["genesis"]["source"]
        raw = _native_source_bytes(source, manifest_path, base_dir)
        document = json.loads(raw.decode("utf-8"))
        if not isinstance(document, dict) or document.get("chain_id") != network["chain_id"]:
            raise ValueError("genesis chain_id does not match manifest chain_id")
        _verify_execution_schedule(document, network["execution_schedule"])
        # The input may be a private filesystem path or a signed download URL.
        return raw, _BUNDLED_GENESIS, hashlib.sha256(raw).hexdigest()

    if not genesis["genesis_time"]:
        raise ValueError("bundle genesis must pin genesis_time for consistent builds")
    document = get_genesis_builder_module().build_bundle_network_genesis(
        chain_id=network["chain_id"],
        network=genesis["bundle"],
        contracts_dir=resolve_configs_dir(base_dir, explicit=configs_dir) / "contracts",
        genesis_time=genesis["genesis_time"],
        runtime_features=network["runtime_features"],
        fee_policy=network["fee_policy"],
    )
    _verify_execution_schedule(document, network["execution_schedule"])
    return document, f"bundle:{genesis['bundle']}", get_node_setup_module().genesis_sha256(document)


def _write_operator_genesis(path: Path, genesis: bytes | dict, *, force: bool) -> None:
    if isinstance(genesis, bytes):
        with path.open("wb" if force else "xb") as target:
            target.write(genesis)
    else:
        get_node_setup_module().write_json(path, genesis, overwrite=force)


def network_package_operator_bundle(args: argparse.Namespace) -> int:
    base_dir = args.base_dir.resolve()
    manifest_path = resolve_network_manifest_path(
        base_dir=base_dir,
        network_name=args.network,
        explicit_manifest=args.network_manifest,
        configs_dir=args.configs_dir,
    )
    network = read_network_manifest(manifest_path)
    output_dir = _operator_bundle_output_dir(args, base_dir=base_dir, network_name=network["name"])

    genesis, genesis_ref, genesis_sha256 = _operator_genesis(
        network, manifest_path, base_dir, args.configs_dir
    )
    get_node_setup_module().verify_genesis_sha256(genesis_sha256, network["genesis_sha256"])
    bundled_manifest = _bundled_operator_manifest(network, genesis_sha256=genesis_sha256)
    bundled_manifest_path = output_dir / "networks" / network["name"] / "manifest.json"
    network_dir = bundled_manifest_path.parent
    genesis_path = network_dir / "genesis.json"
    write_json(bundled_manifest_path, bundled_manifest, force=args.force)
    _write_operator_genesis(genesis_path, genesis, force=args.force)
    privacy_catalog = _copy_operator_privacy_catalog(
        bundled_manifest, manifest_path=manifest_path, output_dir=network_dir, force=args.force
    )
    _write_malachite_operator_notes(output_dir, bundled_manifest, force=args.force)
    network_files = ["manifest.json", "genesis.json"]
    if privacy_catalog is not None:
        network_files.append(privacy_catalog)
    network_ref = network_dir.relative_to(output_dir)
    files = [str(network_ref / name) for name in network_files] + ["README.md"]
    write_json(
        output_dir / "operator-bundle.json",
        {
            "schema": "xian.operator_bundle.v1",
            "schema_version": 1,
            "network": network["name"],
            "chain_id": network["chain_id"],
            "source_genesis": genesis_ref,
            "genesis_sha256": genesis_sha256,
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
