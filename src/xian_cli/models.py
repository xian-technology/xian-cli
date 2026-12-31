from __future__ import annotations

import decimal
import json
import math
import re
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

from xian_runtime_types.decimal import ContractingDecimal
from xian_runtime_types.time import Datetime

SCHEMA_VERSION = 1
SUPPORTED_GENESIS_KINDS = {"source", "bundle"}
SUPPORTED_SHIELDED_HISTORY_COMPATIBILITY = {
    "best_effort",
    "versioned",
}
SUPPORTED_SHIELDED_HISTORY_RETENTION = {
    "operator_defined",
    "archive",
}
SUPPORTED_PRIVACY_DISCLOSURE_POLICIES = {
    "user_controlled",
    "network_governed",
}
SUPPORTED_NODE_IMAGE_MODES = {"local_build", "registry"}
SUPPORTED_RUNTIME_FEATURES = {"zk", "matrict"}


def _require_str(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _require_optional_str(payload: dict, key: str) -> str | None:
    return _require_optional(payload, key, str, "a string")


def _require_sha256(payload: dict, key: str) -> str:
    value = _require_str(payload, key).lower()
    if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
        raise ValueError(f"{key} must be a 64-character lowercase hex sha256")
    return value


def _require_optional_sha256(payload: dict, key: str) -> str | None:
    if payload.get(key) is None:
        return None
    return _require_sha256(payload, key)


def _require_choice(payload: dict, key: str, *, supported: set[str]) -> str:
    value = _require_str(payload, key)
    if value not in supported:
        raise ValueError(f"{key} must be one of {sorted(supported)}")
    return value


def canonical_fee_policy(settings: dict) -> dict:
    """Return the genesis ``__fee_policy`` form, with the node's defaults and bounds."""
    # The node runtime owns the fee policy rules (default caps, bounds, the VM
    # ceiling); importing it lazily keeps CLI help free of runtime imports.
    from xian.fee_policy import fee_policy_state

    return fee_policy_state(settings)


def _normalize_manifest_fee_policy(payload: dict, genesis: dict) -> dict | None:
    value = payload.get("fee_policy")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("fee_policy must be an object")
    if genesis["kind"] != "bundle":
        raise ValueError(
            "fee_policy only applies to bundle genesis; a source genesis already "
            "carries its fee policy"
        )
    return canonical_fee_policy(value)


def _normalize_execution_schedule(payload: dict) -> dict | None:
    """The genesis schedule's governance timing; the chain's genesis must match it."""
    value = _require_optional_object(payload, "execution_schedule")
    if value is None:
        return None
    _reject_unknown_fields(
        value,
        allowed={"min_lead_blocks", "cancel_cutoff_blocks"},
        label="execution_schedule",
    )
    lead = _require_positive_int_no_default(value, "min_lead_blocks")
    cutoff = _require_positive_int_no_default(value, "cancel_cutoff_blocks")
    if cutoff >= lead:
        raise ValueError("execution_schedule cancel_cutoff_blocks must be below min_lead_blocks")
    return {"min_lead_blocks": lead, "cancel_cutoff_blocks": cutoff}


def _normalize_replay_floor(payload: dict) -> dict | None:
    """The certified snapshot below which current releases cannot replay; null at launch."""
    value = _require_optional_object(payload, "replay_floor")
    if value is None:
        return None
    _reject_unknown_fields(
        value,
        allowed={"height", "snapshot_sha256", "protocol"},
        label="replay_floor",
    )
    return {
        "height": _require_positive_int_no_default(value, "height"),
        "snapshot_sha256": _require_sha256(value, "snapshot_sha256"),
        "protocol": _require_positive_int_no_default(value, "protocol"),
    }


def _require_bool(payload: dict, key: str, *, default: bool) -> bool:
    value = payload.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _normalize_runtime_features(
    payload: dict,
    key: str = "runtime_features",
) -> dict[str, bool] | None:
    value = _require_optional_object(payload, key)
    if value is None:
        return None
    _reject_unknown_fields(
        value,
        allowed=SUPPORTED_RUNTIME_FEATURES,
        label=key,
    )
    return {
        feature: _require_bool(value, feature, default=False)
        for feature in sorted(SUPPORTED_RUNTIME_FEATURES)
        if feature in value
    }


def _require_positive_int_no_default(payload: dict, key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{key} must be a positive integer")
    return value


def _require_object(
    payload: dict,
    key: str,
    *,
    default: dict | None = None,
) -> dict:
    value = payload.get(key, deepcopy(default or {}))
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be an object")
    return value


def _require_optional(payload: dict, key: str, expected: type, label: str):
    value = payload.get(key)
    if value is not None and not isinstance(value, expected):
        raise ValueError(f"{key} must be {label} when provided")
    return value


def _require_optional_object(payload: dict, key: str) -> dict | None:
    return _require_optional(payload, key, dict, "an object")


_MALACHITE_RELEASE_COMPONENTS = {"xian-abci", "xian-configs", "xian-contracting", "xian-py"}
_VERSION_PIN = r"[0-9]+\.[0-9]+\.[0-9]+"
_IMAGE_PIN = r"[^@\s]+@sha256:[0-9a-f]{64}"
_MALACHITE_BUILD_PINS = {
    "python_image": _IMAGE_PIN,
    "rust_image": _IMAGE_PIN,
    "uv_image": _IMAGE_PIN,
    "debian_snapshot": r"\S+",
    "source_date_epoch": r"\S+",
    "pip_version": r"\S+",
    "packaging_version": r"\S+",
    "wheel_version": r"\S+",
    "maturin_version": r"\S+",
    "malachite_version": _VERSION_PIN,
    "malachite_cargo_lock_sha256": r"[0-9a-f]{64}",
}


def _validate_malachite_component_pins(components: dict, key: str) -> None:
    _reject_unknown_fields(
        components, allowed=_MALACHITE_RELEASE_COMPONENTS | {"xian-js"}, label=key
    )
    for name in sorted(_MALACHITE_RELEASE_COMPONENTS | components.keys()):
        component = _require_object(components, name)
        label = f"{key}.{name}"
        _reject_unknown_fields(component, allowed={"repository", "ref"}, label=label)
        if not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", _require_str(component, "repository")
        ):
            raise ValueError(f"{label}.repository must be an owner/repository identifier")
        if not re.fullmatch(r"[0-9a-f]{40}", _require_str(component, "ref")):
            raise ValueError(f"{label}.ref must be a full lowercase commit SHA")


def _read_malachite_release_manifest(value: dict, key: str) -> dict:
    _reject_unknown_fields(
        value, allowed={"schema_version", "consensus", "components", "build", "images"}, label=key
    )
    if value.get("consensus") != {"engine": "malachite"}:
        raise ValueError(f"{key}.consensus.engine must be malachite")

    _validate_malachite_component_pins(_require_object(value, "components"), f"{key}.components")
    build = _require_object(value, "build")
    _reject_unknown_fields(build, allowed=set(_MALACHITE_BUILD_PINS), label=f"{key}.build")
    for name, pattern in _MALACHITE_BUILD_PINS.items():
        if not re.fullmatch(pattern, _require_str(build, name)):
            raise ValueError(f"{key}.build.{name} must have a pinned value")

    images = _require_object(value, "images")
    _reject_unknown_fields(images, allowed={"integrated"}, label=f"{key}.images")
    if not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", _require_str(images, "integrated")):
        raise ValueError(f"{key}.images.integrated must be a container repository name")
    return deepcopy(value)


def _normalize_node_release_manifest(
    payload: dict,
    key: str,
) -> dict | None:
    value = _require_optional_object(payload, key)
    if value is None:
        return None
    version = value.get("schema_version")
    if type(version) is not int or version != 2:
        raise ValueError(f"{key}.schema_version must be 2")
    return _read_malachite_release_manifest(value, key)


def _normalize_privacy_artifact_catalog(
    payload: dict,
    key: str,
) -> dict | None:
    value = _require_optional_object(payload, key)
    if value is None:
        return None
    return {
        "path": _require_str(value, "path"),
        "sha256": _require_sha256(value, "sha256"),
    }


def _normalize_shielded_history_policy(
    payload: dict,
    key: str,
) -> dict | None:
    value = _require_optional_object(payload, key)
    if value is None:
        return None
    return {
        "feed_version": _require_positive_int_no_default(value, "feed_version"),
        "compatibility_commitment": _require_choice(
            value, "compatibility_commitment", supported=SUPPORTED_SHIELDED_HISTORY_COMPATIBILITY
        ),
        "retention_class": _require_choice(
            value, "retention_class", supported=SUPPORTED_SHIELDED_HISTORY_RETENTION
        ),
        "bds_snapshot_support": _require_bool(value, "bds_snapshot_support", default=False),
        "operator_notice": _require_str(value, "operator_notice"),
    }


def _normalize_privacy_submission_policy(
    payload: dict,
    key: str,
) -> dict | None:
    value = _require_optional_object(payload, key)
    if value is None:
        return None
    disclosure_policy = _require_choice(
        value,
        "disclosure_policy",
        supported=SUPPORTED_PRIVACY_DISCLOSURE_POLICIES,
    )
    return {
        "disclosure_policy": disclosure_policy,
        "shared_relayer_auth_required": _require_bool(
            value, "shared_relayer_auth_required", default=False
        ),
        "hidden_sender_submission_mode": _require_str(value, "hidden_sender_submission_mode"),
        "operator_notice": _require_str(value, "operator_notice"),
    }


def _require_network_name(payload: dict) -> str:
    # The name becomes a directory in every operator bundle.
    name = _require_str(payload, "name")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise ValueError(f"network manifest name must be a plain directory name: {name}")
    return name


def _require_schema_version(payload: dict) -> int:
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema_version: {schema_version}; expected {SCHEMA_VERSION}")
    return schema_version


def _reject_unknown_fields(
    payload: dict,
    *,
    allowed: set[str],
    label: str,
) -> None:
    unknown = sorted(set(payload) - allowed)
    if unknown:
        fields = ", ".join(unknown)
        raise ValueError(f"{label} has unknown field(s): {fields}")


def _require_node_image_mode(payload: dict, key: str) -> str:
    value = payload.get(key, "local_build")
    if not isinstance(value, str) or value not in SUPPORTED_NODE_IMAGE_MODES:
        raise ValueError(f"{key} must be one of {sorted(SUPPORTED_NODE_IMAGE_MODES)}")
    return value


def _validate_node_image_config(
    *,
    mode: str | None,
    integrated_image: str | None,
) -> tuple[str | None, str | None]:
    if mode != "registry" and integrated_image is not None:
        raise ValueError("node_integrated_image requires node_image_mode=registry")
    if mode == "registry" and integrated_image is None:
        raise ValueError("registry node image mode requires node_integrated_image")
    return mode, integrated_image


def _normalize_genesis(payload: dict, key: str = "genesis") -> dict:
    value = _require_object(payload, key)
    kind = _require_str(value, "kind")
    if kind not in SUPPORTED_GENESIS_KINDS:
        raise ValueError(f"{key}.kind must be one of {sorted(SUPPORTED_GENESIS_KINDS)}")
    if kind == "source":
        _reject_unknown_fields(
            value,
            allowed={"kind", "source"},
            label=key,
        )
        source = _require_str(value, "source")
        return {"kind": "source", "source": source}

    _reject_unknown_fields(
        value,
        allowed={"kind", "bundle", "genesis_time"},
        label=key,
    )
    bundle = _require_str(value, "bundle")
    return {
        "kind": "bundle",
        "bundle": bundle,
        "genesis_time": _require_optional_str(value, "genesis_time"),
    }


def normalize_network_manifest(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("network manifest must be a JSON object")
    _reject_unknown_fields(
        payload,
        allowed={
            "schema_version",
            "name",
            "chain_id",
            "genesis",
            "genesis_sha256",
            "genesis_build",
            "node_image_mode",
            "node_integrated_image",
            "privacy_artifact_catalog",
            "shielded_history_policy",
            "privacy_submission_policy",
            "runtime_features",
            "fee_policy",
            "node_release_manifest",
            "execution_schedule",
            "replay_floor",
        },
        label="network manifest",
    )
    node_image_mode, node_integrated_image = _validate_node_image_config(
        mode=_require_node_image_mode(payload, "node_image_mode"),
        integrated_image=_require_optional_str(payload, "node_integrated_image"),
    )
    release = _normalize_node_release_manifest(payload, "node_release_manifest")

    return {
        "schema_version": _require_schema_version(payload),
        "name": _require_network_name(payload),
        "chain_id": _require_str(payload, "chain_id"),
        "genesis": (genesis := _normalize_genesis(payload)),
        "genesis_sha256": _require_optional_sha256(payload, "genesis_sha256"),
        "genesis_build": _require_optional_object(payload, "genesis_build"),
        "node_image_mode": node_image_mode,
        "node_integrated_image": node_integrated_image,
        "privacy_artifact_catalog": _normalize_privacy_artifact_catalog(
            payload, "privacy_artifact_catalog"
        ),
        "shielded_history_policy": _normalize_shielded_history_policy(
            payload, "shielded_history_policy"
        ),
        "privacy_submission_policy": _normalize_privacy_submission_policy(
            payload, "privacy_submission_policy"
        ),
        "runtime_features": _normalize_runtime_features(payload),
        "fee_policy": _normalize_manifest_fee_policy(payload, genesis),
        "node_release_manifest": release,
        "execution_schedule": _normalize_execution_schedule(payload),
        "replay_floor": _normalize_replay_floor(payload),
    }


def _normalize_json_value(value):
    if isinstance(value, dict):
        return {str(key): _normalize_json_value(nested) for key, nested in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_json_value(item) for item in value]
    if isinstance(value, (ContractingDecimal, decimal.Decimal, Datetime)):
        return str(value)
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.hex()
    return value


def write_json(
    path: Path,
    payload: dict,
    *,
    force: bool = False,
) -> None:
    content = json.dumps(_normalize_json_value(payload), indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists; pass --force to overwrite")
    path.write_text(content, encoding="utf-8")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"{token} is not a finite JSON number")
    return value


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate key in JSON object")
    return fields


def parse_json(raw: str, *, parse_float: Callable[[str], Any] = _finite_float) -> Any:
    return json.loads(
        raw,
        parse_float=parse_float,
        parse_constant=_finite_float,
        object_pairs_hook=_unique_fields,
    )


def read_json(path: Path) -> Any:
    try:
        return parse_json(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path} is not a JSON file: {exc}") from exc


def read_network_manifest(path: Path) -> dict:
    return normalize_network_manifest(read_json(path))
