import base64
import io
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from xian_cli.cli import main
from xian_cli.commands import malachite


@pytest.fixture
def rpc(monkeypatch):
    bds = {
        "db_status": "ok",
        "worker_running": True,
        "index_ready": True,
        "indexed": {"indexed_height": 100},
        "current_block_height": 100,
        "height_lag": 0,
        "index_height_delta": 0,
        "alerts": [],
    }
    methods = {
        "/status": {
            "node_info": {"network": "test", "id": "peer", "version": "xian-malachite/0.1.0"},
            "sync_info": {"latest_block_height": "100", "catching_up": False},
            "validator_info": {"address": "A1"},
            "signing": {
                "mode": "remote",
                "expected": True,
                "session_up": True,
                "expected_since_height": 50,
                "last_prevote_height": 101,
                "last_precommit_height": 100,
                "failures_total": 1,
            },
        },
        "/ready": {"height": "101"},
        "/abci_info": {"response": {"version": "0.14.0", "last_block_height": "100"}},
        "/net_info": {"n_peers": "1", "peers": [{"node_info": {"id": "peer-2"}}]},
        "/abci_query": bds,
    }

    def get(url, timeout):
        parts = urlsplit(url)
        assert parts.netloc == "127.0.0.1:26657" and timeout > 0
        data = methods[parts.path]
        if isinstance(data, OSError):
            raise data
        if data is None:
            return io.BytesIO(b'{"jsonrpc":"2.0","error":{"code":-32603},"id":null}')
        if parts.path == "/abci_query":
            assert parse_qs(parts.query)["path"] == ["/bds_status"]
            data = {
                "response": {
                    "code": 0,
                    "value": base64.b64encode(json.dumps(data).encode()).decode(),
                }
            }
        return io.BytesIO(json.dumps({"jsonrpc": "2.0", "result": data, "id": None}).encode())

    monkeypatch.setattr("urllib.request.urlopen", get)
    return methods


def test_reports_live_chain_signer_bds_and_peers(rpc, capsys):
    assert main(["node", "health", "--expect-chain-id", "test", "--require-bds"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] and report["signing"]["last_precommit_height"] == 100
    assert report["peer_count"] == 1 and report["bds"]["height_lag"] == 0
    assert main(["node", "peers"]) == 0
    assert json.loads(capsys.readouterr().out) == rpc["/net_info"]


@pytest.mark.parametrize("bad", [None, {}, {"height": "0"}, {"height": True}, OSError("down")])
def test_health_fails_closed_even_when_ready_returns_http_200(rpc, bad, capsys):
    rpc["/ready"] = bad
    assert main(["node", "health"]) == 1
    assert not json.loads(capsys.readouterr().out)["healthy"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_up", False),
        ("last_precommit_height", 80),
        ("last_precommit_height", 0),
        ("last_prevote_height", None),
        ("expected", "False"),
        ("mode", "replica"),
    ],
)
def test_expected_signer_must_be_participating(rpc, field, value, capsys):
    rpc["/status"]["signing"][field] = value
    assert main(["node", "health"]) == 1
    assert not json.loads(capsys.readouterr().out)["healthy"]


def test_status_shows_when_only_half_of_a_node_was_updated(rpc, capsys):
    rpc["/status"]["node_info"]["version"] = "xian-malachite/0.15.0"
    assert main(["node", "status"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["node_info"]["version"] == "xian-malachite/0.15.0"
    assert report["application_version"] == "0.14.0"


@pytest.mark.parametrize("reply", [None, OSError("down"), {}, {"response": {"version": 1}}])
def test_an_unknown_application_version_changes_nothing_else(rpc, reply, capsys):
    rpc["/abci_info"] = reply
    assert main(["node", "health"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["healthy"], report["application_version"]) == (True, None)


def test_replica_never_expected_to_vote_and_bds_is_opt_in(rpc, capsys):
    status = rpc["/status"]
    status["validator_info"] = None
    status["signing"].update(
        mode="replica",
        expected=False,
        expected_since_height=0,
        session_up=False,
        last_precommit_height=0,
        last_prevote_height=0,
    )
    rpc["/abci_query"].update(height_lag=2, indexed={"indexed_height": 98})
    assert main(["node", "health"]) == 0
    assert json.loads(capsys.readouterr().out)["bds"]["height_lag"] == 2
    assert main(["node", "health", "--require-bds"]) == 1
    rpc["/abci_query"] = None
    assert main(["node", "health"]) == 0
    assert main(["node", "health", "--require-bds"]) == 1
    assert main(["node", "health", "--expect-chain-id", "other"]) == 1
    status["sync_info"]["catching_up"] = True
    assert main(["node", "health"]) == 1


def test_index_ahead_is_visible_despite_zero_height_lag(rpc, capsys):
    rpc["/abci_query"].update(index_height_delta=-1, indexed={"indexed_height": 101})
    assert main(["node", "health", "--require-bds"]) == 1
    summary = json.loads(capsys.readouterr().out)["bds"]
    assert summary["available"] and summary["index_height_delta"] == -1


@pytest.mark.parametrize("method", ["/status", "/net_info"])
def test_failed_probes_are_visible_in_status_and_fail_health(rpc, method, capsys):
    rpc[method] = None
    assert main(["node", "status"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["healthy"] and report["issues"]
    assert main(["node", "health"]) == 1


def test_offline_actions_use_exact_config_and_explicit_prune_mode(tmp_path, monkeypatch, capsys):
    config = tmp_path / "node.json"
    config.write_text("{}")
    calls = []

    def node(binary, *argv, **kwargs):
        calls.append((binary, *argv))
        return json.dumps({"height": 100, "dry_run": "--dry-run" in argv})

    monkeypatch.setattr(malachite, "_native_node", node)
    common = ["--home", str(tmp_path), "--node-bin", "my-node"]
    assert main(["node", "inspect", *common]) == 0
    assert json.loads(capsys.readouterr().out)["height"] == 100
    assert calls.pop() == ("my-node", "--config", config, "inspect-store")
    args = ["node", "prune", *common, "--retain-from", "7"]
    for flags in ([], ["--dry-run", "--archive-confirmed"], ["--dry-run", "--retain-from", "0"]):
        with pytest.raises(SystemExit):
            main([*args, *flags])
    assert not calls
    for mode in ("--dry-run", "--archive-confirmed"):
        assert main([*args, mode]) == 0
        assert calls.pop() == (
            "my-node",
            "--config",
            config,
            "prune-history",
            "--retain-from",
            "7",
            mode,
        )


def _storage(home: Path):
    (home / "node.json").write_text('{"data_dir":"custom"}')
    for folder in ("custom", "app/xian/lmdb", "app/xian/bds-spool"):
        path = home / folder
        path.mkdir(parents=True)
        (path / "db").write_bytes(b"x" * 8192)
    (home / "custom" / "linked").symlink_to(home / "app", target_is_directory=True)
    (home / "custom" / "alias").symlink_to(home / "app/xian/lmdb/db")
    return ["node", "storage", "--home", str(home)]


def test_storage_forecast_counts_each_device_once_skips_symlinks(tmp_path, capsys):
    args = _storage(tmp_path)
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["stores"]["consensus"]["bytes"] == 8192
    assert report["stores"]["application"]["bytes"] == 8192
    assert report["stores"]["bds_spool"]["bytes"] == 8192
    assert len(report["filesystems"]) == 1
    assert report["filesystems"][0]["seconds_to_full"] is None
    report["sampled_at"] -= 3600
    report["filesystems"][0]["free_bytes"] += 1_000_000_000
    previous = tmp_path / "old.json"
    previous.write_text(json.dumps(report))
    (tmp_path / "custom/db").write_bytes(b"x" * 16384)
    assert main([*args, "--previous", str(previous)]) == 0
    after = json.loads(capsys.readouterr().out)
    assert after["stores"]["consensus"]["growth_bytes_per_second"] > 0
    assert after["filesystems"][0]["seconds_to_full"] > 0
    report["filesystems"][0]["free_bytes"] = 0
    previous.write_text(json.dumps(report))
    assert main([*args, "--previous", str(previous)]) == 0
    assert json.loads(capsys.readouterr().out)["filesystems"][0]["seconds_to_full"] is None


def test_storage_of_a_running_node_skips_files_that_vanish(tmp_path, capsys, monkeypatch):
    args = _storage(tmp_path)
    spool = tmp_path / "app/xian/bds-spool"
    (spool / "old").mkdir()
    listing = Path.walk

    def follower_removes_indexed_blocks(path, **options):
        for root, dirs, files in listing(path, **options):
            if path == spool and root == spool:
                (spool / "old").rmdir()
                (spool / "1.json.tmp").unlink()
            yield root, dirs, files

    (spool / "1.json.tmp").write_bytes(b"x" * 100)
    monkeypatch.setattr(Path, "walk", follower_removes_indexed_blocks)
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["stores"]["bds_spool"]["bytes"] == 8192


def test_storage_rejects_overlap_and_mismatched_history(tmp_path, capsys):
    args = _storage(tmp_path)
    with pytest.raises(ValueError, match="overlap"):
        main([*args, "--postgres-dir", str(tmp_path)])
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    report["home"] = "/wrong"
    previous = tmp_path / "old.json"
    previous.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="previous"):
        main([*args, "--previous", str(previous)])


@pytest.mark.parametrize(
    "endpoint,changes",
    [
        ("/status", {"sync_info": "invalid"}),
        ("/status", {"validator_info": {}}),
        ("/status", {"validator_info": {"address": 5}}),
        ("/status", {"signing": None}),
        ("/status", {"signing": {"mode": "local"}}),
        ("/net_info", {"peers": [{}]}),
        ("/ready", {"height": "1"}),
        ("/abci_query", {"indexed": {"indexed_height": 90}}),
        ("/abci_query", {"worker_running": False}),
        ("/abci_query", {"index_height_delta": -1}),
        ("/abci_query", {"index_height_delta": 1}),
        ("/abci_query", {"index_height_delta": False}),
        ("/abci_query", {"index_height_delta": None}),
        ("/abci_query", {"alerts": [{"code": "index_history_gap"}]}),
        ("/abci_query", {"db_status": "error"}),
    ],
)
def test_health_fails_on_stale_or_malformed_observation(rpc, endpoint, changes, capsys):
    rpc[endpoint].update(changes)
    assert main(["node", "health", "--require-bds", "--expect-chain-id", "test"]) == 1
    assert not json.loads(capsys.readouterr().out)["healthy"]


def test_signer_grace_period_starts_when_newly_expected(rpc, capsys):
    rpc["/status"]["signing"].update(last_precommit_height=0, expected_since_height=90)
    assert main(["node", "health"]) == 0
    assert json.loads(capsys.readouterr().out)["healthy"]
    rpc["/status"]["signing"]["expected_since_height"] = 89
    assert main(["node", "health"]) == 1
    assert "precommit_stalled" in json.loads(capsys.readouterr().out)["issues"]


def test_abbreviated_archive_confirmation_never_enables_pruning(tmp_path):
    with pytest.raises(SystemExit):
        main(["node", "prune", "--home", str(tmp_path), "--retain-from", "7", "--archive"])


def test_missing_store_not_counted_as_empty_and_invalid_sample_fails(tmp_path, capsys):
    args = _storage(tmp_path)
    (tmp_path / "app/xian/bds-spool/db").unlink()
    (tmp_path / "app/xian/bds-spool").rmdir()
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["stores"]["bds_spool"]["bytes"] is None
    report["sampled_at"] += 500
    previous = tmp_path / "old.json"
    previous.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="previous"):
        main([*args, "--previous", str(previous)])


def test_current_ready_and_next_height_signatures_are_valid(rpc, capsys):
    rpc["/ready"]["height"] = "100"
    rpc["/status"]["signing"].update(last_precommit_height=101, expected_since_height=100)
    assert main(["node", "health"]) == 0
    assert json.loads(capsys.readouterr().out)["healthy"]
    rpc["/status"]["signing"]["last_prevote_height"] = 102
    assert main(["node", "health"]) == 1


def test_zero_ready_height_never_counts_as_ready_even_if_status_missing(rpc, capsys):
    rpc["/status"] = None
    rpc["/ready"]["height"] = "0"
    assert main(["node", "health"]) == 1
    assert not json.loads(capsys.readouterr().out)["ready"]


def test_prune_explains_fresh_application_requirement(tmp_path, monkeypatch):
    (tmp_path / "node.json").write_text("{}")

    def offline(*args, **kwargs):
        raise ValueError("timed out waiting for application socket /run/xian/malachite.sock")

    monkeypatch.setattr(malachite, "_native_node", offline)
    with pytest.raises(ValueError, match="xian-abci --malachite-home"):
        main(["node", "prune", "--home", str(tmp_path), "--retain-from", "5", "--dry-run"])
