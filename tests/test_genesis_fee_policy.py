"""The fee policy is chain state chosen at genesis, never node-local config."""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from xian_cli.cli import main
from xian_cli.models import read_network_manifest

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
CONFIGS_DIR = WORKSPACE_ROOT / "xian-configs"
FEE_POLICY_KEY = "__fee_policy"
FREE_POLICY = {
    "tx_fee_mode": "free_metered",
    "max_tx_chi": 150000,
    "max_block_chi": 400000,
}


def run_cli(*argv: str) -> dict | None:
    stdout = io.StringIO()
    with redirect_stdout(stdout):
        assert main(list(argv)) == 0
    try:
        return json.loads(stdout.getvalue())
    except json.JSONDecodeError:
        return None


def genesis_fee_policy(path: Path):
    genesis = json.loads(path.read_text())
    entries = {item["key"]: item["value"] for item in genesis["abci_genesis"]["genesis"]}
    return entries.get(FEE_POLICY_KEY)


def create(base_dir: Path) -> None:
    network = base_dir / "networks/shared"
    network.mkdir(parents=True)
    (network / "manifest.json").write_text(
        json.dumps(
            {
                "name": "shared",
                "chain_id": "shared-1",
                "schema_version": 1,
                "genesis": {
                    "kind": "bundle",
                    "bundle": "local",
                    "genesis_time": "2026-03-30T00:00:00Z",
                },
                "fee_policy": FREE_POLICY,
            }
        )
    )


def test_source_genesis_manifest_rejects_a_fee_policy(tmp_path):
    create(tmp_path)
    path = tmp_path / "networks/shared/manifest.json"
    payload = json.loads(path.read_text())
    payload["genesis"] = {"kind": "source", "source": "genesis.json"}
    path.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match="fee_policy"):
        read_network_manifest(path)


def test_operator_bundle_materializes_the_policy_into_its_genesis(tmp_path):
    create(tmp_path)
    output = tmp_path / "bundle"
    run_cli(
        "network",
        "package-operator-bundle",
        "shared",
        "--base-dir",
        str(tmp_path),
        "--configs-dir",
        str(CONFIGS_DIR),
        "--output",
        str(output),
    )

    network_dir = output / "networks" / "shared"
    bundled = json.loads((network_dir / "manifest.json").read_text())
    assert bundled["genesis"] == {"kind": "source", "source": "./genesis.json"}
    assert bundled["fee_policy"] is None
    assert genesis_fee_policy(network_dir / "genesis.json") == FREE_POLICY


@pytest.mark.parametrize(
    ("fee_policy", "message"),
    (
        ({"tx_fee_mode": "free"}, "tx_fee_mode must be one of"),
        (
            {"tx_fee_mode": "free_metered", "free_tx_max_chi": 1},
            "unknown fee policy settings: free_tx_max_chi",
        ),
        ({"tx_fee_mode": "paid_metered", "max_block_chi": 10_000_001}, "must not exceed"),
    ),
)
def test_bundle_manifest_fee_policy_follows_the_node_rules(tmp_path, fee_policy, message):
    create(tmp_path)
    path = tmp_path / "networks/shared/manifest.json"
    payload = json.loads(path.read_text())
    payload["fee_policy"] = fee_policy
    path.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match=message):
        read_network_manifest(path)
