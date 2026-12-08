"""Versioned node profile schema shared with xian-deploy.

Keep this module independent of the node runtime and Ansible. The deployment
role ships a byte-for-byte copy so both readers validate the same input.
"""

from __future__ import annotations

import math
from collections.abc import Callable

SUPPORTED_BLOCK_POLICY_MODES = {"on_demand", "idle_interval", "periodic"}
SUPPORTED_NODE_IMAGE_MODES = {"local_build", "registry"}
SUPPORTED_OPERATOR_PROFILES = {"local_development", "shared_network"}
SUPPORTED_INTENTKIT_NETWORK_IDS = {"xian-mainnet", "xian-localnet"}
SUPPORTED_APP_LOG_LEVELS = {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}
FEE_POLICY_FIELDS = ("tx_fee_mode", "max_tx_chi", "max_block_chi")

Rule = Callable[[object, str], None]


def _rule(test: Callable[[object], bool], expectation: str) -> Rule:
    def validate(value: object, path: str) -> None:
        if not test(value):
            raise ValueError(f"{path} must be {expectation}")

    return validate


def _nullable(rule: Rule) -> Rule:
    def validate(value: object, path: str) -> None:
        if value is not None:
            rule(value, path)

    return validate


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _choice(choices: set[str]) -> Rule:
    return _rule(
        lambda value: isinstance(value, str) and value in choices, f"one of {sorted(choices)}"
    )


_TEXT = _rule(lambda value: isinstance(value, str), "a string")
_NONEMPTY_TEXT = _rule(lambda value: isinstance(value, str) and bool(value), "a non-empty string")
_OPTIONAL_TEXT = _nullable(_TEXT)
_BOOLEAN = _rule(lambda value: isinstance(value, bool), "a boolean")
_POSITIVE_INT = _rule(lambda value: _integer(value) and value > 0, "a positive integer")
_NONNEGATIVE_INT = _rule(lambda value: _integer(value) and value >= 0, "a non-negative integer")
_TEXT_LIST = _rule(
    lambda value: isinstance(value, list) and all(isinstance(item, str) and item for item in value),
    "a list of non-empty strings",
)


def _port(value: object, path: str) -> None:
    if not _integer(value):
        raise ValueError(f"{path} must be an integer")
    if not 1 <= value <= 65535:
        raise ValueError(f"{path} must be between 1 and 65535")


def _positive_number(value: object, path: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path} must be a number")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{path} must be a finite number")
    if value <= 0:
        raise ValueError(f"{path} must be greater than zero")


def _version(value: object, _path: str) -> None:
    if not _integer(value) or value != 1:
        raise ValueError("unsupported schema_version; expected JSON integer 1")


def _fields(rules: dict[str, Rule], *, required: tuple[str, ...] = ()) -> Rule:
    def validate(value: object, path: str) -> None:
        label = path or "node profile"
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be an object")
        unknown = set(value) - rules.keys()
        if unknown:
            names = ", ".join(sorted(map(str, unknown)))
            raise ValueError(f"{label} has unknown field(s): {names}")
        for field in required:
            if field not in value:
                _field(rules, path, field, None)
        for field, raw in value.items():
            _field(rules, path, field, raw)

    return validate


def _field(rules: dict[str, Rule], parent: str, name: str, value: object) -> None:
    rules[name](value, f"{parent}.{name}" if parent else name)


_SOURCE_GENESIS = _fields({"kind": _TEXT, "source": _NONEMPTY_TEXT}, required=("source",))
_BUNDLE_GENESIS = _fields(
    {"kind": _TEXT, "bundle": _NONEMPTY_TEXT, "genesis_time": _OPTIONAL_TEXT},
    required=("bundle",),
)


def _genesis(value: object, path: str) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object")
    match value.get("kind"):
        case "source":
            _SOURCE_GENESIS(value, path)
        case "bundle":
            _BUNDLE_GENESIS(value, path)
        case _:
            raise ValueError(f"{path}.kind must be one of ['bundle', 'source']")


_SERVICE_ENDPOINT = {"enabled": _BOOLEAN, "host": _NONEMPTY_TEXT, "port": _port}
_BDS = _fields(
    {
        "enabled": _BOOLEAN,
        "dsn": _OPTIONAL_TEXT,
        "host": _OPTIONAL_TEXT,
        "port": _port,
        "database": _NONEMPTY_TEXT,
        "user": _OPTIONAL_TEXT,
        "pool_min_size": _NONNEGATIVE_INT,
        "pool_max_size": _POSITIVE_INT,
        "statement_timeout_ms": _NONNEGATIVE_INT,
        "acquire_timeout_ms": _NONNEGATIVE_INT,
        "application_name": _NONEMPTY_TEXT,
        "queue_max_size": _POSITIVE_INT,
        "catchup_enabled": _BOOLEAN,
        "catchup_poll_seconds": _positive_number,
        "rpc_url": _OPTIONAL_TEXT,
        "spool_dir": _OPTIONAL_TEXT,
        "spool_warn_entries": _NONNEGATIVE_INT,
        "spool_warn_bytes": _NONNEGATIVE_INT,
        "disk_free_warn_bytes": _NONNEGATIVE_INT,
    }
)
_SERVICES = _fields(
    {
        "bds": _nullable(_BDS),
        "dashboard": _nullable(_fields(_SERVICE_ENDPOINT)),
        "monitoring": _nullable(_fields({"enabled": _BOOLEAN})),
        "intentkit": _nullable(
            _fields(
                {
                    **_SERVICE_ENDPOINT,
                    "network_id": _nullable(_choice(SUPPORTED_INTENTKIT_NETWORK_IDS)),
                    "api_port": _port,
                }
            )
        ),
        "dex_automation": _nullable(_fields({**_SERVICE_ENDPOINT, "config": _OPTIONAL_TEXT})),
    }
)
_METRICS = _fields({**_SERVICE_ENDPOINT, "bds_refresh_seconds": _positive_number})
_COMETBFT = _fields(
    {
        "allow_cors": _BOOLEAN,
        "prometheus": _BOOLEAN,
        "proxy_app": _NONEMPTY_TEXT,
        "external_address": _TEXT,
    }
)
_ADVANCED = _fields({"cometbft": _nullable(_COMETBFT), "metrics": _nullable(_METRICS)})
_PROFILE = _fields(
    {
        "schema_version": _version,
        "name": _NONEMPTY_TEXT,
        "network": _NONEMPTY_TEXT,
        "moniker": _NONEMPTY_TEXT,
        "validator_key_ref": _OPTIONAL_TEXT,
        "node_image_mode": _nullable(_choice(SUPPORTED_NODE_IMAGE_MODES)),
        "node_integrated_image": _OPTIONAL_TEXT,
        "node_release_manifest": _nullable(
            _rule(lambda value: isinstance(value, dict), "an object")
        ),
        "stack_dir": _OPTIONAL_TEXT,
        "p2p": _nullable(_fields({"seeds": _TEXT_LIST, "persistent_peers": _TEXT_LIST})),
        "genesis": _nullable(_genesis),
        "snapshot_url": _OPTIONAL_TEXT,
        "snapshot_signing_keys": _TEXT_LIST,
        "home": _OPTIONAL_TEXT,
        "pruning_enabled": _BOOLEAN,
        "blocks_to_keep": _POSITIVE_INT,
        "block_policy_mode": _choice(SUPPORTED_BLOCK_POLICY_MODES),
        "block_policy_interval": _NONEMPTY_TEXT,
        "transaction_trace_logging": _BOOLEAN,
        "app_log_level": _rule(
            lambda value: isinstance(value, str) and value.upper() in SUPPORTED_APP_LOG_LEVELS,
            f"one of {sorted(SUPPORTED_APP_LOG_LEVELS)}",
        ),
        "app_log_json": _BOOLEAN,
        "app_log_rotation_hours": _POSITIVE_INT,
        "app_log_retention_days": _POSITIVE_INT,
        "app_log_max_file_mb": _POSITIVE_INT,
        "app_log_max_total_mb": _POSITIVE_INT,
        "simulation_enabled": _BOOLEAN,
        "simulation_max_concurrency": _POSITIVE_INT,
        "simulation_timeout_ms": _POSITIVE_INT,
        "simulation_max_chi": _nullable(_POSITIVE_INT),
        "operator_profile": _nullable(_choice(SUPPORTED_OPERATOR_PROFILES)),
        "services": _nullable(_SERVICES),
        "advanced": _nullable(_ADVANCED),
    },
    required=("schema_version", "name", "network", "moniker"),
)


def _validate_profile_constraints(profile: dict) -> None:
    mode = profile.get("node_image_mode")
    image = profile.get("node_integrated_image")
    if mode == "registry" and not image:
        raise ValueError("registry node image mode requires node_integrated_image")
    if mode != "registry" and image is not None:
        raise ValueError("node_integrated_image requires node_image_mode=registry")
    if profile.get("app_log_max_file_mb", 50) > profile.get("app_log_max_total_mb", 250):
        raise ValueError("app_log_max_total_mb must be at least app_log_max_file_mb")
    bds = (profile.get("services") or {}).get("bds") or {}
    if bds.get("pool_min_size", 1) > bds.get("pool_max_size", 10):
        raise ValueError("services.bds.pool_min_size must be <= pool_max_size")


def validate_node_profile(profile: object) -> dict:
    """Validate shared fields before either consumer resolves runtime settings."""
    if not isinstance(profile, dict):
        raise ValueError("node profile must be an object")
    if fee_fields := sorted(profile.keys() & FEE_POLICY_FIELDS):
        raise ValueError(
            f"node profile must not set {', '.join(fee_fields)}: the fee policy is "
            "chain state chosen at genesis; set fee_policy in the network manifest"
        )
    _PROFILE(profile, "")
    _validate_profile_constraints(profile)
    return profile


class FilterModule:
    """Expose the same entry point when loaded by the deployment role."""

    def filters(self) -> dict:
        return {"xian_validate_node_profile": validate_node_profile}
