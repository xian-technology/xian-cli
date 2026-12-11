"""Node initialization translates operator intent without changing precedence."""

import io
import json
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from snapshot_test_support import stopped_home_proof

from xian_cli.abci_bridge import get_node_setup_module
from xian_cli.cli import main

pytestmark = pytest.mark.usefixtures("historical_stack_release")


def initialization_profile(case):
    profile = {"moniker": "validator", "validator_key_ref": "keys/profile.json", "home": "home"}
    network = {"chain_id": "local-test"}
    if case == "inherited":
        network.update(block_policy_mode="periodic", block_policy_interval="7s")
    if case == "overrides":
        network.update(
            block_policy_mode="periodic",
            block_policy_interval="7s",
            p2p={
                "seeds": ["seed-network@127.0.0.1:26656"],
                "persistent_peers": ["peer-network@127.0.0.1:26656"],
            },
        )
        profile.update(
            p2p={
                "seeds": ["seed-local@127.0.0.1:26656"],
                "persistent_peers": ["peer-local@127.0.0.1:26656"],
            },
            pruning_enabled=True,
            blocks_to_keep=500,
            block_policy_mode="idle_interval",
            block_policy_interval="2s",
            transaction_trace_logging=True,
            app_log_level="WARNING",
            app_log_json=True,
            app_log_rotation_hours=8,
            app_log_retention_days=20,
            app_log_max_file_mb=30,
            app_log_max_total_mb=60,
            simulation_enabled=False,
            simulation_max_concurrency=4,
            simulation_timeout_ms=1010,
            simulation_max_chi=333333,
            advanced={
                "cometbft": {
                    "allow_cors": False,
                    "proxy_app": "unix:///tmp/custom.sock",
                    "prometheus": False,
                },
                "metrics": {
                    "enabled": False,
                    "host": "127.0.0.2",
                    "port": 9234,
                    "bds_refresh_seconds": 2.5,
                },
            },
            services={
                "bds": {
                    "enabled": True,
                    "dsn": "postgresql://user@localhost:5432/db",
                    "host": "postgres",
                    "port": 5555,
                    "database": "testdb",
                    "user": "user",
                    "pool_min_size": 2,
                    "pool_max_size": 3,
                    "statement_timeout_ms": 12,
                    "acquire_timeout_ms": 345,
                    "application_name": "test-bds",
                    "queue_max_size": 31,
                    "catchup_enabled": False,
                    "catchup_poll_seconds": 2.0,
                    "rpc_url": "http://localhost:26657",
                    "spool_dir": "/test/spool",
                    "spool_warn_entries": 25,
                    "spool_warn_bytes": 512,
                    "disk_free_warn_bytes": 1024,
                }
            },
        )
    return profile, network


def observe_initialization(tmp_path, case, *flags, profile_changes=None):
    profile, network = initialization_profile(case)
    profile.update(profile_changes or {})
    key = {"address": "profile", "pub_key": {}, "priv_key": {}}
    (tmp_path / "keys").mkdir(exist_ok=True)
    (tmp_path / "keys/profile.json").write_text(json.dumps(key))
    override_key = key | {"address": "override"}
    (tmp_path / "keys/override.json").write_text(json.dumps(override_key))
    real_setup = get_node_setup_module()
    setup = SimpleNamespace(**vars(real_setup))
    setup.render_node_configs = Mock(wraps=real_setup.render_node_configs)
    setup.materialize_cometbft_home = Mock(return_value={"home": "materialized-home"})
    restore = Mock(return_value={"restored": "snapshot"})
    with (
        patch("xian_cli.commands.node.get_node_setup_module", return_value=setup),
        patch(
            "xian_cli.commands.node._load_profile_and_network",
            return_value=(
                tmp_path / "nodes/node.json",
                profile,
                tmp_path / "networks/local.json",
                network,
            ),
        ),
        patch(
            "xian_cli.commands.node._resolve_effective_genesis_payload",
            return_value=(
                {"chain_id": "local-test"},
                "bundle:local",
            ),
        ),
        patch("xian_cli.commands.node._restore_snapshot", restore),
        patch("xian_cli.commands.node._require_stopped_node"),
        redirect_stdout(io.StringIO()) as stdout,
    ):
        assert main(["node", "init", "node", "--base-dir", str(tmp_path), *flags]) == 0
    options = setup.render_node_configs.call_args.kwargs["options"]
    return json.loads(json.dumps(asdict(options))), setup, restore, json.loads(stdout.getvalue())


@pytest.mark.parametrize("case", ["defaults", "inherited", "overrides"])
def test_initialization_preserves_every_effective_option(tmp_path, case):
    expected = json.loads(
        (Path(__file__).parent / "fixtures/node_options_baseline.json").read_text()
    )
    options, setup, restore, result = observe_initialization(tmp_path, case)
    # Older ABCI versions still carry a state-sync option in their dataclass.
    options.pop("statesync", None)
    assert options == expected[case]
    materialized = setup.materialize_cometbft_home.call_args.kwargs
    assert materialized["config"]["statesync"]["enable"] is False
    assert materialized["home"] == tmp_path / "home"
    assert materialized["priv_validator_key"]["address"] == "profile"
    assert result == {
        "home": "materialized-home",
        "effective_genesis_source": "bundle:local",
        "effective_snapshot_url": None,
        "snapshot_restored": False,
    }
    restore.assert_not_called()


def test_explicit_paths_and_snapshot_follow_the_same_initialization_plan(tmp_path):
    (tmp_path / "stack").mkdir()
    _, setup, restore, result = observe_initialization(
        tmp_path,
        "defaults",
        "--validator-key",
        "keys/override.json",
        "--home",
        "explicit-home",
        "--stack-dir",
        "stack",
        "--snapshot-url",
        "http://localhost/snapshot.tar.gz",
        "--restore-snapshot",
        "--force",
    )
    materialized = setup.materialize_cometbft_home.call_args.kwargs
    assert materialized["home"] == tmp_path / "explicit-home"
    assert materialized["priv_validator_key"]["address"] == "override"
    assert materialized["overwrite"] is True
    assert restore.call_args.kwargs["explicit_home"] == tmp_path / "explicit-home"
    assert restore.call_args.kwargs["stack_dir"] == tmp_path / "stack"
    assert result["effective_snapshot_url"] == "http://localhost/snapshot.tar.gz"
    assert result["snapshot_restored"] is True
    assert result["snapshot"] == {"restored": "snapshot"}


@pytest.mark.parametrize("key_reference", [None, "keys/missing.json"])
def test_initialization_requires_an_existing_validator_key(tmp_path, key_reference):
    with pytest.raises(FileNotFoundError, match="validator key reference is required"):
        observe_initialization(
            tmp_path, "defaults", profile_changes={"validator_key_ref": key_reference}
        )


def test_initialization_rejects_unsupported_state_sync(tmp_path):
    profile_dir = tmp_path / "nodes"
    profile_dir.mkdir()
    (profile_dir / "node.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "node",
                "moniker": "node",
                "network": "local",
                "advanced": {"statesync": {"enabled": True}},
            }
        )
    )
    with pytest.raises(ValueError, match=r"advanced.*statesync"):
        main(["node", "init", "node", "--base-dir", str(tmp_path)])


def test_forced_init_refuses_to_rewrite_enabled_cometbft_state_sync(tmp_path, monkeypatch):
    from xian_cli.commands import node

    plan = disk_initialization_plan(tmp_path)
    config_path = plan.home / "config/config.toml"
    config_path.parent.mkdir(parents=True)
    config = "[statesync]\nenable = true\n"
    config_path.write_text(config)
    monkeypatch.setattr(node, "_resolve_initialization", lambda args: plan)

    with pytest.raises(ValueError, match="full-node-store"):
        main(["node", "init", "node", "--base-dir", str(tmp_path), "--force"])
    assert config_path.read_text() == config
    assert not (plan.home / "config/genesis.json").exists()


def disk_initialization_plan(tmp_path):
    setup = get_node_setup_module()
    profile, network = initialization_profile("defaults")
    profile["name"] = "node"
    home = tmp_path / "home"
    return SimpleNamespace(
        base_dir=tmp_path,
        profile_path=tmp_path / "p",
        profile=profile,
        network=network,
        stack_dir=tmp_path / "stack",
        validator_key_payload=setup.build_priv_validator_key("11" * 32),
        genesis={"chain_id": "local-test"},
        effective_genesis_source="public-genesis",
        home=home,
    )


def test_init_materializes_recipient_genesis_config_and_identity_before_restore(
    tmp_path, monkeypatch
):
    from xian_cli.commands import node, node_context

    plan = disk_initialization_plan(tmp_path)
    home = plan.home
    monkeypatch.setattr(node, "_resolve_initialization", lambda args: plan)
    status_query = Mock(
        return_value={
            "runtime_status_known": True,
            "runtime_services_running": False,
            "backend_running": False,
            "compose_services": [],
        }
    )
    monkeypatch.setattr(node_context, "get_xian_stack_node_status", status_query)
    monkeypatch.setattr(node_context, "run_backend_command", stopped_home_proof)

    def verify_recipient_before_restore(**kwargs):
        assert kwargs["explicit_home"] == home
        assert (home / "config/config.toml").is_file()
        assert json.loads((home / "config/genesis.json").read_text())["chain_id"] == "local-test"
        assert (home / "config/node_key.json").is_file()
        assert (home / "config/priv_validator_key.json").is_file()
        assert json.loads((home / "data/priv_validator_state.json").read_text())["height"] == "0"
        return {"restored": "snapshot"}

    verifier = Mock(side_effect=verify_recipient_before_restore)
    monkeypatch.setattr(node, "_restore_snapshot", verifier)
    run = ["node", "init", "node", "--base-dir", str(tmp_path), "--restore-snapshot"]
    with redirect_stdout(io.StringIO()):
        assert main(run) == 0
    verifier.assert_called_once()
    assert status_query.call_args.kwargs["stack_dir"] == plan.stack_dir


def test_init_snapshot_refuses_running_home_before_any_materialization(tmp_path, monkeypatch):
    from xian_cli.commands import node, node_context

    plan = disk_initialization_plan(tmp_path)
    monkeypatch.setattr(node, "_resolve_initialization", lambda args: plan)
    monkeypatch.setattr(
        node_context,
        "get_xian_stack_node_status",
        lambda **kw: {
            "runtime_status_known": True,
            "runtime_services_running": True,
            "backend_running": True,
            "compose_services": [{"service": "abci", "state": "running"}],
        },
    )
    writer = Mock(side_effect=AssertionError("materialization ran before stopped-runtime proof"))
    monkeypatch.setattr(get_node_setup_module(), "materialize_cometbft_home", writer)
    with pytest.raises(RuntimeError, match="stop"):
        main(["node", "init", "node", "--base-dir", str(tmp_path), "--restore-snapshot", "--force"])
    writer.assert_not_called()
