from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from xian_cli.abci_bridge import get_node_setup_module
from xian_cli.commands.node_options import app_metrics_host_address, app_metrics_host_port
from xian_cli.models import SUPPORTED_NODE_IMAGE_MODES, is_malachite_release, write_json
from xian_cli.secret_files import ensure_secret_dir, validate_secret_output


def _require_cometbft_network(*manifests: dict) -> None:
    if any(is_malachite_release(manifest.get("node_release_manifest")) for manifest in manifests):
        raise ValueError(
            "This manifest selects Malachite. Use `xian node malachite prepare` "
            "and the native xian-deploy playbook."
        )


def _block_age_seconds(block_time: object) -> float | None:
    """
    Seconds elapsed since ``block_time``.

    Surfaces sync lag in ``node status`` — fresh blocks return a small value,
    a stalled chain returns a large one. Returns None if the input is missing
    or unparseable so the caller can omit the field instead of showing 0.
    """
    if not isinstance(block_time, str) or not block_time:
        return None
    try:
        # CometBFT emits e.g. "2024-01-01T12:00:00.123456789Z" — Python's
        # datetime can't parse sub-microsecond precision or the trailing Z,
        # so normalize before handing to fromisoformat.
        normalized = block_time.rstrip("Z")
        if "." in normalized:
            head, frac = normalized.split(".", 1)
            frac = frac[:6]
            normalized = f"{head}.{frac}"
        parsed = datetime.fromisoformat(normalized).replace(tzinfo=UTC)
    except ValueError:
        return None
    delta = datetime.now(UTC) - parsed
    return max(delta.total_seconds(), 0.0)


def _write_validator_material_files(
    *,
    out_dir: Path,
    private_key: str | None = None,
    key_type: str = "ed25519",
    force: bool = False,
) -> Path:
    for name in ("priv_validator_key.json", "validator_key_info.json"):
        validate_secret_output(out_dir / name, force=force)
    node_setup = get_node_setup_module()
    payload = node_setup.generate_validator_material(private_key, key_type=key_type)
    ensure_secret_dir(out_dir)
    write_json(
        out_dir / "priv_validator_key.json",
        payload["priv_validator_key"],
        force=force,
        private=True,
    )
    metadata_path = out_dir / "validator_key_info.json"
    write_json(metadata_path, payload, force=force, private=True)
    return metadata_path


def _stringify_path_for_profile(path: Path, *, base_dir: Path) -> str:
    resolved_path = path
    if not resolved_path.is_absolute():
        resolved_path = (base_dir / resolved_path).resolve()
    else:
        resolved_path = resolved_path.resolve()
    try:
        return str(resolved_path.relative_to(base_dir.resolve()))
    except ValueError:
        return str(resolved_path)


def _default_network_manifest_path(base_dir: Path, network_name: str) -> Path:
    return base_dir / "networks" / network_name / "manifest.json"


def _resolve_output_path(
    *,
    base_dir: Path,
    explicit_output: Path | None,
    default_path: Path,
) -> Path:
    target = explicit_output or default_path
    if not target.is_absolute():
        target = (base_dir / target).resolve()
    return target


def _pick_template_value(
    explicit,
    template_value,
    default,
):
    if explicit is not None:
        return explicit
    if template_value is not None:
        return template_value
    return default


def _default_intentkit_network_id(network_name: str | None) -> str:
    normalized = (network_name or "").strip().lower()
    if normalized in {"mainnet", "xian-mainnet"}:
        return "xian-mainnet"
    return "xian-localnet"


def _effective_node_image_config(
    profile: dict[str, object],
    network: dict[str, object] | None = None,
) -> tuple[str, str | None]:
    network_mode = None if network is None else network.get("node_image_mode") or "local_build"
    return _resolve_node_image_settings(
        node_image_mode=str(profile.get("node_image_mode") or network_mode or "local_build"),
        node_integrated_image=(
            profile.get("node_integrated_image")
            or (None if network is None else network.get("node_integrated_image"))
        ),
    )


def _effective_node_release_manifest(
    profile: dict[str, object],
    network: dict[str, object] | None = None,
) -> dict[str, object] | None:
    node_image_mode, _ = _effective_node_image_config(profile, network)
    if node_image_mode != "registry":
        return None
    profile_manifest = profile.get("node_release_manifest")
    if isinstance(profile_manifest, dict):
        return profile_manifest
    network_manifest = None if network is None else network.get("node_release_manifest")
    return network_manifest if isinstance(network_manifest, dict) else None


def _stack_runtime_profile_kwargs(
    profile: dict[str, object],
    network: dict[str, object] | None = None,
) -> dict[str, object]:
    node_image_mode, node_integrated_image = _effective_node_image_config(profile, network)
    services = profile.get("services")
    if not isinstance(services, dict):
        services = {}
    bds = services.get("bds") if isinstance(services.get("bds"), dict) else {}
    dashboard = services.get("dashboard") if isinstance(services.get("dashboard"), dict) else {}
    monitoring = services.get("monitoring") if isinstance(services.get("monitoring"), dict) else {}
    intentkit = services.get("intentkit") if isinstance(services.get("intentkit"), dict) else {}
    dex_automation = (
        services.get("dex_automation") if isinstance(services.get("dex_automation"), dict) else {}
    )
    return {
        "node_image_mode": node_image_mode,
        "node_integrated_image": node_integrated_image,
        "bds_enabled": bool(bds.get("enabled")),
        "dashboard_enabled": bool(dashboard.get("enabled")),
        "monitoring_enabled": bool(monitoring.get("enabled")),
        "dashboard_host": str(dashboard.get("host", "127.0.0.1")),
        "dashboard_port": int(dashboard.get("port", 8080)),
        "intentkit_enabled": bool(intentkit.get("enabled")),
        "intentkit_network_id": str(
            intentkit.get("network_id") or _default_intentkit_network_id(profile.get("network"))
        ),
        "intentkit_host": str(intentkit.get("host", "127.0.0.1")),
        "intentkit_port": int(intentkit.get("port", 38000)),
        "intentkit_api_port": int(intentkit.get("api_port", 38080)),
        "dex_automation_enabled": bool(dex_automation.get("enabled")),
        "dex_automation_host": str(dex_automation.get("host", "127.0.0.1")),
        "dex_automation_port": int(dex_automation.get("port", 38280)),
        "dex_automation_config": dex_automation.get("config"),
        "app_metrics_host": app_metrics_host_address(profile),
        "app_metrics_port": app_metrics_host_port(profile),
    }


def _resolve_node_image_settings(
    *,
    node_image_mode: str,
    node_integrated_image: str | None,
) -> tuple[str, str | None]:
    if node_image_mode not in SUPPORTED_NODE_IMAGE_MODES:
        raise ValueError(f"node_image_mode must be one of {sorted(SUPPORTED_NODE_IMAGE_MODES)}")
    if node_image_mode == "registry" and not node_integrated_image:
        raise ValueError("registry node image mode requires --node-integrated-image")
    return node_image_mode, node_integrated_image
