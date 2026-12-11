from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from xian_cli.cli import main
from xian_cli.models import read_network_manifest, read_node_profile


@pytest.fixture
def native_recipe() -> dict:
    digest = "a" * 64
    components = ("xian-abci", "xian-configs", "xian-contracting", "xian-py", "xian-js")
    return {
        "schema_version": 2,
        "consensus": {"engine": "malachite"},
        "components": {
            name: {"repository": f"xian-technology/{name}", "ref": "b" * 40} for name in components
        },
        "build": {
            "python_image": f"python:3.14-bookworm@sha256:{digest}",
            "rust_image": f"rust:1.100.0-bookworm@sha256:{digest}",
            "uv_image": f"ghcr.io/astral-sh/uv:0.11.25@sha256:{digest}",
            "debian_snapshot": "20260515T000000Z",
            "source_date_epoch": "1704067200",
            "pip_version": "26.1.2",
            "packaging_version": "26.2",
            "wheel_version": "0.47.0",
            "maturin_version": "1.14.1",
            "malachite_version": "0.1.0",
            "malachite_cargo_lock_sha256": digest,
        },
        "images": {"integrated": "xian-node-malachite"},
    }


def test_native_recipe_preserves_every_pin_in_network_manifest_and_node_profile(
    tmp_path, native_recipe
):
    base = {"schema_version": 1, "name": "local", "node_release_manifest": native_recipe}
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            base | {"chain_id": "local", "genesis": {"kind": "source", "source": "genesis.json"}}
        )
    )
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(base | {"network": "local", "moniker": "local"}))

    assert read_network_manifest(manifest)["node_release_manifest"] == native_recipe
    assert "block_policy_mode" not in read_network_manifest(manifest)
    assert read_node_profile(profile)["node_release_manifest"] == native_recipe


def test_native_manifest_rejects_the_cometbft_block_policy(tmp_path, native_recipe):
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "local",
                "chain_id": "local",
                "genesis": {"kind": "source", "source": "genesis.json"},
                "node_release_manifest": native_recipe,
                "block_policy_mode": "idle_interval",
            }
        )
    )

    with pytest.raises(ValueError, match="block_policy_mode"):
        read_network_manifest(path)


@pytest.mark.parametrize(
    ("section", "field", "value", "error"),
    [
        ("consensus", "engine", "cometbft", "consensus"),
        ("build", "malachite_cargo_lock_sha256", "a", "malachite_cargo_lock_sha256"),
        ("build", "python_image", "python:3.14-bookworm", "python_image"),
        ("build", "cometbft_version", "0.40.0", "cometbft_version"),
        (
            "components",
            "xian-abci",
            {"repository": "xian-technology/xian-abci", "ref": "main"},
            "ref",
        ),
    ],
)
def test_native_recipe_rejects_mixed_engines_and_floating_pins(
    tmp_path, native_recipe, section, field, value, error
):
    native_recipe[section][field] = value
    profile = {
        "schema_version": 1,
        "name": "local",
        "network": "local",
        "moniker": "local",
        "node_release_manifest": native_recipe,
    }
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile))

    with pytest.raises(ValueError, match=error):
        read_node_profile(path)


def test_native_operator_bundle_pins_written_genesis_and_guides_native_prepare(
    tmp_path, native_recipe, capsys
):
    genesis = Path(__file__).parent / "fixtures" / "genesis.json"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "local",
                "chain_id": "xian-testnet-1",
                "genesis": {"kind": "source", "source": str(genesis.resolve())},
                "node_release_manifest": native_recipe,
            }
        )
    )

    bundle = tmp_path / "bundle"
    assert (
        main(
            [
                "network",
                "package-operator-bundle",
                "local",
                "--network-manifest",
                str(manifest),
                "--output",
                str(bundle),
                "--archive",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    bundled = read_network_manifest(Path(result["manifest_path"]))
    assert bundled["node_release_manifest"] == native_recipe
    assert (
        bundled["genesis_sha256"] == sha256(Path(result["genesis_path"]).read_bytes()).hexdigest()
    )
    instructions = (bundle / "README.md").read_text()
    assert "xian node malachite prepare" in instructions
    assert "xian network join" not in instructions
    assert not list(bundle.glob("participant-*.sh"))


@pytest.mark.parametrize(
    "command",
    [
        ["setup", "node"],
        ["network", "create", "local", "--chain-id", "local"],
        ["network", "join", "node-a", "--network", "local"],
        ["node", "init", "node-a"],
        ["node", "start", "node-a"],
        ["node", "status", "node-a"],
        ["node", "stop", "node-a"],
        ["snapshot", "restore", "node-a"],
        ["doctor", "node-a"],
    ],
)
def test_current_stack_guides_legacy_commands_before_profile_access(
    tmp_path, native_recipe, command
):
    stack = tmp_path / "xian-stack"
    stack.mkdir()
    (stack / "release-manifest.json").write_text(json.dumps(native_recipe))

    with pytest.raises(ValueError, match=r"xian network localnet.*xian node malachite prepare"):
        main([*command, "--base-dir", str(tmp_path), "--stack-dir", str(stack)])
    assert not (tmp_path / "nodes").exists()


def test_archived_stack_refuses_malachite_network_join(tmp_path, native_recipe):
    stack = tmp_path / "xian-stack"
    stack.mkdir()
    (stack / "release-manifest.json").write_text(json.dumps({"schema_version": 1}))
    manifest = tmp_path / "native.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "local",
                "chain_id": "local",
                "genesis": {"kind": "source", "source": "genesis.json"},
                "node_release_manifest": native_recipe,
            }
        )
    )

    with pytest.raises(ValueError, match=r"selects Malachite.*xian node malachite prepare"):
        main(
            [
                "network",
                "join",
                "node-a",
                "--network",
                "local",
                "--network-manifest",
                str(manifest),
                "--base-dir",
                str(tmp_path),
                "--stack-dir",
                str(stack),
            ]
        )
    assert not (tmp_path / "nodes").exists()
