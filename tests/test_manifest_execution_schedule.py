from __future__ import annotations

import json
from pathlib import Path

import pytest

from xian_cli.cli import main
from xian_cli.models import read_network_manifest

BASE = {
    "schema_version": 1,
    "name": "local",
    "chain_id": "local",
    "genesis": {"kind": "source", "source": "genesis.json"},
}


def manifest(tmp_path, **extra):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(BASE | extra))
    return path


def test_a_manifest_carries_the_genesis_schedule_timing_and_an_unset_replay_floor(tmp_path):
    read = read_network_manifest(
        manifest(
            tmp_path,
            execution_schedule={"min_lead_blocks": 20, "cancel_cutoff_blocks": 5},
            replay_floor=None,
        )
    )
    assert read["execution_schedule"] == {"min_lead_blocks": 20, "cancel_cutoff_blocks": 5}
    assert read["replay_floor"] is None


def test_a_replay_floor_names_its_height_snapshot_and_protocol(tmp_path):
    floor = {"height": 1000, "snapshot_sha256": "a" * 64, "protocol": 2}
    assert read_network_manifest(manifest(tmp_path, replay_floor=floor))["replay_floor"] == floor


@pytest.mark.parametrize(
    ("schedule", "message"),
    [
        ({"min_lead_blocks": 5, "cancel_cutoff_blocks": 5}, "must be below min_lead_blocks"),
        ({"min_lead_blocks": 20, "cancel_cutoff_blocks": 5, "extra": 1}, "extra"),
        ({"min_lead_blocks": 20}, "cancel_cutoff_blocks"),
    ],
)
def test_an_invalid_schedule_timing_is_refused(tmp_path, schedule, message):
    with pytest.raises(ValueError, match=message):
        read_network_manifest(manifest(tmp_path, execution_schedule=schedule))


def test_a_replay_floor_without_a_snapshot_digest_is_refused(tmp_path):
    with pytest.raises(ValueError, match="snapshot_sha256"):
        read_network_manifest(manifest(tmp_path, replay_floor={"height": 1, "protocol": 1}))


def package(path, output):
    return main(
        [
            "network",
            "package-operator-bundle",
            "local",
            "--network-manifest",
            str(path),
            "--configs-dir",
            str(Path(__file__).resolve().parents[2] / "xian-configs"),
            "--output",
            str(output),
        ]
    )


def test_operator_bundle_checks_the_rendered_upgrade_timing(tmp_path):
    path = manifest(
        tmp_path,
        genesis={"kind": "bundle", "bundle": "local", "genesis_time": "2026-03-30T00:00:00Z"},
        execution_schedule={"min_lead_blocks": 10_000, "cancel_cutoff_blocks": 1_000},
    )
    with pytest.raises(ValueError, match="execution_schedule"):
        package(path, tmp_path / "out")
    assert not (tmp_path / "out/networks/local/manifest.json").exists()


def test_operator_bundle_checks_source_timing_without_rewriting_the_genesis(tmp_path):
    timing = {"min_lead_blocks": 20, "cancel_cutoff_blocks": 5}
    row = {"key": "__execution_policy", "value": timing | {"version": 1}}
    genesis = {"chain_id": "local", "abci_genesis": {"genesis": [row]}}
    source = json.dumps(genesis, indent=4) + "\n"
    (tmp_path / "genesis.json").write_text(source)
    path = manifest(tmp_path, execution_schedule=timing | {"cancel_cutoff_blocks": 6})
    with pytest.raises(ValueError, match="execution_schedule"):
        package(path, tmp_path / "out")

    path = manifest(tmp_path, execution_schedule=timing)
    assert package(path, tmp_path / "out") == 0
    assert (tmp_path / "out/networks/local/genesis.json").read_text() == source


@pytest.mark.parametrize("policy", [[], {"min_lead_blocks": 20, "cancel_cutoff_blocks": True}])
def test_source_timing_requires_integer_fields(tmp_path, policy):
    row = {"key": "__execution_policy", "value": policy}
    genesis = {"chain_id": "local", "abci_genesis": {"genesis": [row]}}
    (tmp_path / "genesis.json").write_text(json.dumps(genesis))
    path = manifest(tmp_path, execution_schedule={"min_lead_blocks": 20, "cancel_cutoff_blocks": 1})
    with pytest.raises(ValueError, match="execution_schedule"):
        package(path, tmp_path / "out")
