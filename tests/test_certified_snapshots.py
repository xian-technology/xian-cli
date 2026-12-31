"""Public contracts for scheduler and replica operators, with a native binary stand-in."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from xian_cli.cli import main


def _digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def node(tmp_path, monkeypatch):
    home = tmp_path / "replica"
    config = home / "app/config"
    config.mkdir(parents=True)
    (config / "genesis.json").write_text('{"chain_id": "test"}')
    (home / "node.json").write_text('{"network_key":"network.key", "data_dir":"consensus"}')
    (home / "network.key").write_text("never copy")
    state = SimpleNamespace(
        home=home,
        catalog=tmp_path / "catalog",
        report={
            "schema_version": 1,
            "kind": "certified_state_snapshot",
            "genesis_domain": "00" * 32,
            "chain_id": "test",
            "height": 9,
            "earliest_height": 1,
            "block_hash": "aa" * 32,
            "app_hash": "bb" * 32,
        },
        restored=[],
        fail=False,
    )

    def native(cmd, **kwargs):
        cmd = list(map(str, cmd))

        def value(key):
            return cmd[cmd.index("--" + key) + 1]

        if "keygen" in cmd:
            Path(value("output")).write_text("new seed")
            return subprocess.CompletedProcess(cmd, 0, "{}")
        root = Path(value("config")).parent
        assert cmd[0] == "node"
        if "check-config" in cmd:
            report = {"chain_id": "test", "validator_address": None}
        elif "snapshot-witness" in cmd:
            assert value("snapshot-height") == "9"
            Path(value("output")).write_bytes(b"witness")
            return subprocess.CompletedProcess(cmd, 0, "")
        elif "snapshot-export" in cmd:
            assert root == home and value("app-bin") == "app"
            assert "--witness" in cmd or "--witness-config" in cmd
            data = str(state.report["height"]).encode()
            with Path(value("output")).open("xb") as f:
                f.write(data)
            state.report["sha256"] = _digest(data)
            report = state.report
        else:
            assert "snapshot-restore" in cmd
            assert Path(value("app-home")) == root / "app"
            if root != home:
                assert (root / "network.key").read_text() == "new seed"
                assert not (root / "validator.key").exists()
                assert not (root / "consensus").exists()
                assert json.loads((root / "node.json").read_text())["data_dir"] == "consensus"
            state.restored.append(root)
            if state.fail or value("sha256") != _digest(Path(value("archive")).read_bytes()):
                return subprocess.CompletedProcess(cmd, 1, "", "invalid certificate or digest")
            for key in ["block_hash", "app_hash", "height"]:
                assert value(key.replace("_", "-")) == str(state.report[key])
            (root / "consensus").mkdir(exist_ok=True)
            report = state.report
        return subprocess.CompletedProcess(cmd, 0, json.dumps(report))

    monkeypatch.setattr(subprocess, "run", native)
    state.common = ["--home", str(home), "--node-bin", "node"]
    state.publish = [
        "snapshot",
        "publish",
        *state.common,
        "--app-bin",
        "app",
        "--witness-home",
        str(tmp_path / "witness"),
        "--directory",
        str(state.catalog),
        "--keep",
        "2",
    ]
    return state


def _invoke(capsys, argv):
    assert main(argv) == 0
    return json.loads(capsys.readouterr().out)


def test_validate_drills_in_fresh_replica_and_restore_installs_only_with_explicit_trust(
    tmp_path, node, capsys
):
    witness = tmp_path / "witness.bin"
    _invoke(
        capsys,
        ["snapshot", "witness", *node.common, "--snapshot-height", "9", "--output", str(witness)],
    )
    path = tmp_path / "state.bin"
    result = _invoke(
        capsys,
        [
            "snapshot",
            "export",
            *node.common,
            "--app-bin",
            "app",
            "--output",
            str(path),
            "--witness",
            str(witness),
        ],
    )
    assert result["sha256"] == _digest(b"9")
    inputs = [
        *node.common,
        "--archive",
        str(path),
        "--chain-id",
        "test",
        "--height",
        "9",
        "--block-hash",
        "aa" * 32,
        "--app-hash",
        "bb" * 32,
        "--sha256",
        result["sha256"],
    ]
    with pytest.raises(SystemExit):
        main(["snapshot", "verify", *inputs[:-2]])
    for command in [["snapshot", "verify"], ["recovery", "validate"]]:
        assert _invoke(capsys, [*command, *inputs])["height"] == 9
        assert not node.restored[-1].exists()
        assert not (node.home / "consensus").exists()
    with pytest.raises(ValueError):
        main(["snapshot", "restore", *inputs[:-1], "0" * 64])
    assert not (node.home / "consensus").exists()
    with pytest.raises(ValueError):
        main(["snapshot", "restore", *inputs, "--chain-id", "wrong"])
    assert not (node.home / "consensus").exists()
    assert _invoke(capsys, ["snapshot", "restore", *inputs])["app_hash"] == "bb" * 32
    assert (node.home / "consensus").is_dir()


@pytest.mark.parametrize("key", ["validator_key", "remote_signer", "signing_state"])
def test_signer_configuration_refused_before_export(node, key):
    (node.home / "node.json").write_text(json.dumps({key: "signer"}))
    with pytest.raises(ValueError, match="replica"):
        main(node.publish)
    assert not node.restored


def test_publish_is_idempotent_and_prunes_only_verified_previous_files(node, capsys):
    first = _invoke(capsys, node.publish)
    original = Path(first["archive"])
    assert original.read_bytes() == b"9"
    assert not node.restored[-1].exists()
    assert _invoke(capsys, node.publish)["archive"] == str(original)
    other = node.catalog / "unrelated.bin"
    other.write_bytes(b"keep")
    for height in [10, 11]:
        node.report["height"] = height
        new = _invoke(capsys, node.publish)
    index = json.loads((node.catalog / "index.json").read_text())
    assert [entry["height"] for entry in index["snapshots"]] == [11, 10]
    assert not original.exists()
    assert other.read_bytes() == b"keep"
    assert Path(new["archive"]).read_bytes() == b"11"


@pytest.mark.parametrize("linked", [None, "marker", "directory"])
def test_publish_preserves_an_unrelated_staging_directory(node, linked):
    pending = node.catalog / ".staging" / "operator" / "snapshot.bin"
    pending.parent.mkdir(parents=True)
    pending.write_bytes(b"awaiting review")
    stage = pending.parent.parent
    if linked == "marker":
        (stage / ".xian-snapshot-publish").symlink_to(pending)
    if linked == "directory":
        (stage / ".xian-snapshot-publish").touch()
        stage.rename(node.catalog / "operator-data")
        stage.symlink_to(node.catalog / "operator-data", target_is_directory=True)

    with pytest.raises(ValueError, match="unmanaged.*staging"):
        main(node.publish)

    assert pending.read_bytes() == b"awaiting review"
    assert not node.restored
    assert not (node.catalog / "index.json").exists()


def test_publish_reclaims_the_copy_a_killed_publication_left(node, capsys):
    killed = subprocess.call(
        [
            sys.executable,
            "-c",
            "import os, sys, pathlib; from xian_cli.snapshot_catalog import publish;"
            "publish(pathlib.Path(sys.argv[1]), 2,"
            " lambda path: (path.write_bytes(b'half a snapshot'), os._exit(9)), None)",
            str(node.catalog),
        ]
    )
    assert killed == 9
    assert [path.read_bytes() for path in node.catalog.rglob("*.bin")] == [b"half a snapshot"]
    archive = Path(_invoke(capsys, node.publish)["archive"])
    assert {path.name for path in node.catalog.iterdir()} == {"index.json", archive.name}


def test_failed_drill_and_other_domains_leave_last_good_generation_intact(node, capsys):
    original = _invoke(capsys, node.publish)
    before = (node.catalog / "index.json").read_bytes()
    node.report["height"] = 10
    node.fail = True
    with pytest.raises(ValueError, match="invalid certificate"):
        main(node.publish)
    node.fail = False
    node.report["genesis_domain"] = "ee" * 32
    with pytest.raises(ValueError):
        main(node.publish)
    assert (node.catalog / "index.json").read_bytes() == before
    assert Path(original["archive"]).read_bytes() == b"9"


def test_restore_refuses_escaping_data_dir_or_symlink_before_install(tmp_path, node):
    archive = tmp_path / "snapshot.bin"
    archive.write_bytes(b"9")
    node.report["sha256"] = _digest(b"9")
    command = ["snapshot", "restore", *node.common, "--archive", str(archive)]
    for key in ["chain_id", "height", "sha256", "block_hash", "app_hash"]:
        command.extend(["--" + key.replace("_", "-"), str(node.report[key])])
    root = node.home
    settings = root / "node.json"
    settings.write_text(json.dumps({"data_dir": str(tmp_path / "validator")}))
    with pytest.raises(ValueError, match="destination"):
        main(command)
    settings.write_text('{"data_dir": "consensus"}')
    (root / "app/xian").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="destination"):
        main(command)
    assert not node.restored


def test_concurrent_publication_fails_without_generating_snapshot(node):
    import fcntl
    import os

    node.catalog.mkdir()
    fd = os.open(node.catalog, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            main(node.publish)
        assert not node.restored
    finally:
        os.close(fd)


@pytest.mark.parametrize("damage", ["symlink", "corrupt", "path", "older", "unmanaged"])
def test_publish_preserves_catalog_and_unrelated_paths_on_error(node, capsys, tmp_path, damage):
    first = _invoke(capsys, node.publish)
    index = Path(first["index"])
    path = Path(first["archive"])
    other = tmp_path / "other"
    other.write_bytes(b"9")
    node.report["height"] = 10
    if damage == "symlink":
        path.unlink()
        path.symlink_to(other)
    elif damage == "corrupt":
        path.write_bytes(b"unknown")
    elif damage == "path":
        data = json.loads(index.read_bytes())
        data["snapshots"][0]["file"] = "../other"
        index.write_text(json.dumps(data))
    elif damage == "older":
        node.report["height"] = 8
    elif damage == "unmanaged":
        index.write_text("{}")
    before = index.read_bytes()
    with pytest.raises(ValueError):
        main([*node.publish[:-1], "1"])
    assert index.read_bytes() == before
    assert path.exists()
    assert other.read_bytes() == b"9"
    assert len(list(node.catalog.glob("*.bin"))) == 1


def test_keep_zero_or_invalid_height_rejected(node):
    for value in ("0", "-1"):
        with pytest.raises(SystemExit):
            main([*node.publish[:-1], value])
        with pytest.raises(SystemExit):
            main(
                [
                    "snapshot",
                    "witness",
                    *node.common,
                    "--snapshot-height",
                    value,
                    "--output",
                    "ignore",
                ]
            )
    assert not node.restored


def test_interrupted_index_commit_can_retry_without_losing_the_previous_archive(
    node, capsys, monkeypatch
):
    import os

    old = _invoke(capsys, node.publish)
    old_index = Path(old["index"]).read_bytes()
    node.report["height"] = 10

    def fail_index(*_):
        raise OSError("disk full")

    one = [*node.publish[:-1], "1"]
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_index)
        with pytest.raises(OSError, match="disk full"):
            main(one)
    assert Path(old["archive"]).read_bytes() == b"9"
    assert Path(old["index"]).read_bytes() == old_index
    next_report = _invoke(capsys, one)
    assert Path(next_report["archive"]).read_bytes() == b"10"
    assert not Path(old["archive"]).exists()


def test_catalog_rejects_duplicate_entries_before_any_retention(node, capsys):
    old = _invoke(capsys, node.publish)
    index = Path(old["index"])
    document = json.loads(index.read_bytes())
    document["snapshots"] *= 2
    index.write_text(json.dumps(document))
    node.report["height"] = 10
    with pytest.raises(ValueError, match="order"):
        main(node.publish)
    assert Path(old["archive"]).read_bytes() == b"9"


@pytest.mark.parametrize(
    ("key", "invalid"),
    [
        ("height", True),
        ("height", 0),
        ("earliest_height", 10),
        ("schema_version", True),
        ("chain_id", 1),
        ("block_hash", "bad"),
        ("sha256", None),
    ],
)
def test_invalid_catalog_commitments_cannot_authorize_deletion(node, key, invalid, capsys):
    old = _invoke(capsys, node.publish)
    index = Path(old["index"])
    doc = json.loads(index.read_bytes())
    doc["snapshots"][0][key] = invalid
    index.write_text(json.dumps(doc))
    node.report["height"] = 10
    with pytest.raises(ValueError):
        main([*node.publish[:-1], "1"])
    assert Path(old["archive"]).read_bytes() == b"9"


def test_snapshot_can_begin_at_first_committed_height(node, capsys):
    node.report["height"] = 1
    result = _invoke(capsys, node.publish)
    assert result["height"] == result["earliest_height"] == 1


@pytest.mark.parametrize("damage", ["missing", "corrupt", "symlink"])
def test_publish_preserves_older_archive_when_retained_generation_is_damaged(
    node, capsys, damage, tmp_path
):
    oldest = _invoke(capsys, node.publish)
    node.report["height"] = 10
    current = _invoke(capsys, node.publish)
    index = Path(current["index"])
    original_catalog = index.read_bytes()
    damaged = Path(current["archive"])
    damaged.unlink()
    if damage == "corrupt":
        damaged.write_bytes(b"damaged")
    elif damage == "symlink":
        external = tmp_path / "external"
        external.write_bytes(b"10")
        damaged.symlink_to(external)

    node.report["height"] = 11
    with pytest.raises(ValueError, match="managed snapshot"):
        main(node.publish)
    assert index.read_bytes() == original_catalog
    assert Path(oldest["archive"]).read_bytes() == b"9"
    assert not list(node.catalog.glob("snapshot-11-*.bin"))

    damaged.unlink(missing_ok=True)
    damaged.write_bytes(b"10")
    assert _invoke(capsys, node.publish)["height"] == 11
    assert not Path(oldest["archive"]).exists()
    assert damaged.read_bytes() == b"10"
