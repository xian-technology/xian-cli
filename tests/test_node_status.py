"""Pin the status JSON contract before separating its projections."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from xian_cli.cli import main
from xian_cli.commands import node

pytestmark = pytest.mark.usefixtures("historical_stack_release")

BASELINE = json.loads((Path(__file__).parent / "fixtures/node_status_baseline.json").read_text())


@pytest.mark.parametrize("name", BASELINE["inputs"])
def test_status_summary_preserves_complete_output(name):
    with patch("xian_cli.commands.node._block_age_seconds", return_value=7.25):
        summary = node._summarize_node_status(BASELINE["inputs"][name])
    assert summary == BASELINE["outputs"][name]


def test_cli_import_keeps_node_helpers_lazy():
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import xian_cli.cli; assert 'xian.node_setup' not in sys.modules",
        ],
        check=True,
    )


@pytest.mark.parametrize("backend_fails", [False, True])
def test_status_reports_collection_failures_and_recovers_invalid_node_key(
    tmp_path, capsys, backend_fails
):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    for name in ("config.toml", "xian.toml"):
        (home / "config" / name).write_text("")
    (home / "config/node_key.json").write_text("invalid json")
    context = {
        "profile_path": tmp_path / "nodes/node.json",
        "profile": {},
        "network_path": tmp_path / "networks/local.json",
        "network": {},
        "stack_dir": tmp_path / "stack",
        "home": home,
    }
    backend = {"backend_running": True, "node_id": "backend-node"}
    with (
        patch("xian_cli.commands.node._resolve_node_context", return_value=context),
        patch(
            "xian_cli.commands.node.get_xian_stack_node_status",
            return_value=backend,
            side_effect=RuntimeError("backend unavailable") if backend_fails else None,
        ),
        patch("xian_cli.commands.node.fetch_json", side_effect=OSError("RPC unavailable")),
    ):
        assert main(["node", "status", "node"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["backend_checked"] is True
    assert result["rpc_checked"] is True
    assert result["rpc_reachable"] is False
    assert result["rpc_error"] == "RPC unavailable"
    if backend_fails:
        assert result["node_id"] is None
        assert result["backend_error"] == "backend unavailable"
        assert result["summary"]["state"] == "stopped"
    else:
        assert result["node_id"] == "backend-node"
        assert result["backend_running"] is True
        assert result["summary"]["state"] == "rpc_unreachable"


@pytest.mark.parametrize(
    "config_files", [(), ("config.toml",), ("xian.toml",), ("config.toml", "xian.toml")]
)
def test_status_requires_both_configs_and_skips_unconfigured_backend(
    tmp_path, capsys, config_files
):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    for name in config_files:
        (home / "config" / name).write_text("")
    context = {
        "profile_path": tmp_path / "nodes/node.json",
        "profile": {},
        "network_path": tmp_path / "networks/local.json",
        "network": {},
        "stack_dir": None,
        "home": home,
    }
    with (
        patch("xian_cli.commands.node._resolve_node_context", return_value=context),
        patch("xian_cli.commands.node.get_xian_stack_node_status") as backend,
        patch("xian_cli.commands.node.fetch_json") as fetch,
    ):
        assert main(["node", "status", "node", "--skip-rpc"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["initialized"] is (len(config_files) == 2)
    assert "backend_checked" not in result
    assert result["rpc_checked"] is False
    backend.assert_not_called()
    fetch.assert_not_called()


def test_status_preserves_backend_error_for_a_non_object_response():
    result = {
        "backend_checked": True,
        "backend_error": "invalid response",
        "initialized": True,
        "backend_status": ["old incompatible backend"],
    }
    assert node._summarize_node_status(result)["state"] == "stopped"


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"error": {"message": "Method not found"}},
        {"result": []},
        {"result": {}},
        {"result": {"sync_info": None}},
        {"result": {"node_info": []}},
        {"result": {"node_info": {"other": []}}},
    ],
)
def test_status_preserves_diagnostics_when_rpc_status_is_invalid(tmp_path, capsys, payload):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    for name in ("config.toml", "xian.toml"):
        (home / "config" / name).write_text("")
    context = {
        "profile_path": tmp_path / "nodes/node.json",
        "profile": {},
        "network_path": tmp_path / "networks/local.json",
        "network": {},
        "stack_dir": None,
        "home": home,
    }
    with (
        patch("xian_cli.commands.node._resolve_node_context", return_value=context),
        patch("xian_cli.commands.node.fetch_json", return_value=payload),
    ):
        assert main(["node", "status", "node"]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["rpc_reachable"] is False
    assert "invalid CometBFT status response" in result["rpc_error"]
    assert result["summary"]["state"] == "rpc_unreachable"


@pytest.mark.parametrize("rpc_chain_id", [None, "other-chain", "local-dev-1"])
def test_status_checks_the_rpc_network_against_the_manifest(tmp_path, capsys, rpc_chain_id):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    for name in ("config.toml", "xian.toml"):
        (home / "config" / name).write_text("")
    context = {
        "profile_path": tmp_path / "nodes/node.json",
        "profile": {},
        "network_path": tmp_path / "networks/local.json",
        "network": {"chain_id": "local-dev-1"},
        "stack_dir": None,
        "home": home,
    }
    rpc_status = {
        "result": {
            "node_info": {"network": rpc_chain_id},
            "sync_info": {"latest_block_height": "123", "catching_up": False},
        }
    }
    with (
        patch("xian_cli.commands.node._resolve_node_context", return_value=context),
        patch("xian_cli.commands.node.fetch_json", return_value=rpc_status),
    ):
        assert main(["node", "status", "node"]) == 0

    result = json.loads(capsys.readouterr().out)
    if rpc_chain_id == "local-dev-1":
        assert result["rpc_reachable"] is True
        assert result["summary"]["state"] == "ready"
    else:
        assert result["rpc_reachable"] is False
        assert "chain_id" in result["rpc_error"]
        assert result["summary"]["state"] == "rpc_unreachable"


@pytest.mark.parametrize("override", [None, "http://127.0.0.1:26657/status"])
def test_status_probes_the_effective_rpc_endpoint(tmp_path, override):
    backend_url = "http://127.0.0.1:27657/status"
    context = {
        "profile_path": tmp_path / "nodes/node.json",
        "profile": {},
        "network_path": tmp_path / "networks/local.json",
        "network": {"chain_id": "local-dev-1"},
        "stack_dir": tmp_path / "stack",
        "home": tmp_path / "home",
    }
    args = ["node", "status", "node"]
    if override is not None:
        args.extend(["--rpc-url", override])
    with (
        patch("xian_cli.commands.node._resolve_node_context", return_value=context),
        patch(
            "xian_cli.commands.node.get_xian_stack_node_status",
            return_value={"backend_running": True, "endpoints": {"rpc_status": backend_url}},
        ),
        patch(
            "xian_cli.commands.node.fetch_json",
            return_value={"result": {"node_info": {"network": "local-dev-1"}}},
        ) as probe,
    ):
        assert main(args) == 0

    probe.assert_called_once_with(override or backend_url)
