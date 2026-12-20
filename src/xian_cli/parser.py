from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from xian_cli.client.parser import register_client_commands
from xian_cli.commands import catalog, doctor, network, validator
from xian_cli.commands.localnet import register_localnet_commands
from xian_cli.commands.malachite import register_malachite_commands
from xian_cli.commands.operations import register_node_operations
from xian_cli.commands.snapshots import register_snapshot_commands


def _package_version() -> str:
    try:
        return version("xian-tech-cli")
    except PackageNotFoundError:
        return "unknown"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xian",
        description="Operator CLI for Malachite Xian networks and nodes",
        epilog=(
            "Use 'xian network localnet' to run a native development network or "
            "'xian node malachite prepare' to prepare a native deployment."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_package_version()}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    register_client_commands(subparsers)
    register_snapshot_commands(subparsers)

    keys_parser = subparsers.add_parser("keys", help="key management")
    keys_subparsers = keys_parser.add_subparsers(dest="keys_command", required=True)

    validator_parser = keys_subparsers.add_parser("validator", help="validator key management")
    validator_subparsers = validator_parser.add_subparsers(dest="validator_command", required=True)

    generate_parser = validator_subparsers.add_parser(
        "generate", help="generate validator key material"
    )
    generate_parser.add_argument(
        "--validator-key-type",
        choices=("ed25519", "ml_dsa_65"),
        help="validator signing algorithm (default: ed25519)",
    )
    generate_parser.add_argument(
        "--private-key-env",
        help="environment variable that contains the existing private key",
    )
    generate_parser.add_argument(
        "--private-key-file",
        help="path to a 0600 file that contains the existing private key",
    )
    generate_parser.add_argument(
        "--private-key-stdin",
        action="store_true",
        help="read the existing private key from stdin",
    )
    generate_parser.add_argument(
        "--out-dir",
        type=Path,
        help="directory to write the private validator.key seed to",
    )
    generate_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite existing output files",
    )
    generate_parser.set_defaults(handler=validator.keys_validator_generate)
    prove_parser = validator_subparsers.add_parser(
        "prove", help="prove possession of a consensus key for validators.register"
    )
    prove_parser.add_argument(
        "--key-file", type=Path, required=True, help="0600 validator.key hex seed"
    )
    prove_parser.add_argument("--chain-id", required=True)
    prove_parser.add_argument(
        "--account", required=True, help="64-character validator member address"
    )
    prove_parser.set_defaults(handler=validator.keys_validator_prove)

    network_parser = subparsers.add_parser("network", help="network manifests and localnets")
    network_subparsers = network_parser.add_subparsers(dest="network_command", required=True)
    register_localnet_commands(network_subparsers)

    contract_parser = subparsers.add_parser("contract", help="contract helpers")
    contract_subparsers = contract_parser.add_subparsers(dest="contract_command", required=True)

    contract_build_artifacts_parser = contract_subparsers.add_parser(
        "build-artifacts",
        help="build offline V2 contract artifacts",
    )
    contract_build_artifacts_parser.add_argument(
        "source",
        type=Path,
        help="contract source file path, or '-' to read from stdin",
    )
    contract_build_artifacts_parser.add_argument(
        "--name",
        help=(
            "contract module name; defaults to the source filename, with "
            "'.s.py' stripped when present"
        ),
    )
    contract_build_artifacts_parser.add_argument(
        "--output",
        type=Path,
        help="write artifact JSON to this path instead of stdout",
    )
    contract_build_artifacts_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite --output when it already exists",
    )
    contract_build_artifacts_parser.set_defaults(handler=catalog.contract_build_artifacts)

    contract_bundle_parser = contract_subparsers.add_parser(
        "bundle", help="inspect and validate contract bundles"
    )
    contract_bundle_subparsers = contract_bundle_parser.add_subparsers(
        dest="contract_bundle_command", required=True
    )

    contract_bundle_validate_parser = contract_bundle_subparsers.add_parser(
        "validate", help="validate a hash-pinned contract bundle"
    )
    contract_bundle_validate_parser.add_argument(
        "path", type=Path, help="path to contract-bundle.json"
    )
    contract_bundle_validate_parser.set_defaults(handler=catalog.contract_bundle_validate)

    operator_bundle_parser = network_subparsers.add_parser(
        "package-operator-bundle",
        help="package a shareable operator bundle for an existing network",
    )
    operator_bundle_parser.add_argument("network", help="network name")
    operator_bundle_parser.add_argument(
        "--base-dir",
        type=Path,
        default=Path.cwd(),
        help=("workspace directory that may contain local ./networks and optionally sibling repos"),
    )
    operator_bundle_parser.add_argument(
        "--network-manifest",
        type=Path,
        help=("explicit network manifest path; overrides local and canonical lookup"),
    )
    operator_bundle_parser.add_argument(
        "--configs-dir",
        type=Path,
        help=(
            "explicit xian-configs checkout path; defaults to XIAN_CONFIGS_DIR "
            "or the sibling workspace layout"
        ),
    )
    operator_bundle_parser.add_argument(
        "--output",
        type=Path,
        help=("output directory; defaults to ./dist/<network>-operator-bundle"),
    )
    operator_bundle_parser.add_argument(
        "--archive",
        action="store_true",
        help="also write a .tar.gz archive next to the output directory",
    )
    operator_bundle_parser.add_argument("--force", action="store_true")
    operator_bundle_parser.set_defaults(handler=network.network_package_operator_bundle)

    node_parser = subparsers.add_parser("node", help="prepare and inspect native Malachite nodes")
    node_subparsers = node_parser.add_subparsers(dest="node_command", required=True)
    register_malachite_commands(node_subparsers)
    register_node_operations(node_subparsers)

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="check workspace prerequisites",
    )
    doctor_parser.add_argument(
        "--base-dir",
        type=Path,
        default=Path.cwd(),
        help=("workspace directory containing sibling repos"),
    )
    doctor_parser.add_argument(
        "--stack-dir",
        type=Path,
        help="explicit xian-stack checkout path",
    )
    doctor_parser.add_argument(
        "--configs-dir",
        type=Path,
        help="explicit xian-configs checkout path",
    )
    doctor_parser.set_defaults(handler=doctor.doctor)

    return parser
