from __future__ import annotations

import json

import pytest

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
