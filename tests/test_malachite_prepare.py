import errno
import hashlib
import json
import os
import stat

import pytest

from xian_cli.cli import main
from xian_cli.commands import malachite


def _arguments(tmp_path):
    genesis = tmp_path / "genesis.json"
    genesis.write_bytes(b'{"chain_id":"rehearsal"}\n')
    tls = tmp_path / "peer-tls.key"
    tls.write_text("de" * 32)
    tls.chmod(0o600)
    roster = tmp_path / "peers.json"
    roster.write_text(
        json.dumps([{"peer_id": "peer", "pin": "df" * 32, "relay": "10.0.5.1:26658"}])
    )
    return [
        "node",
        "malachite",
        "prepare",
        "--peer-tls-key",
        str(tls),
        "--peer-roster",
        str(roster),
        "--home",
        str(tmp_path / "node"),
        "--genesis",
        str(genesis),
        "--genesis-sha256",
        hashlib.sha256(genesis.read_bytes()).hexdigest(),
        "--private-ip",
        "10.0.5.2",
        "--moniker",
        "validator-2",
        "--peer",
        "/ip4/10.0.5.1/tcp/26656/p2p/peer",
        "--relay-peer",
        "10.0.5.1:26658",
    ]


@pytest.mark.parametrize(
    ("runtime", "genesis_path", "socket"),
    [
        ([], "app/config/genesis.json", "/run/xian/malachite.sock"),
        (["--runtime", "integrated"], "app/config/genesis.json", "/run/xian/malachite.sock"),
        (["--runtime", "native"], "genesis.json", "/var/lib/xian/malachite/app/replay.sock"),
    ],
)
def test_prepare_validates_the_new_home_and_emits_public_identity(
    tmp_path, monkeypatch, capsys, runtime, genesis_path, socket
):
    arguments = _arguments(tmp_path)
    home = tmp_path / "node"
    key = tmp_path / "consensus.key"
    seed = b"ab" * 32
    contents = seed + b"\n" * 64
    key.write_bytes(contents)
    key.chmod(0o600)

    def native(_binary, *args):
        if args[:2] == ("keygen", "--output"):
            assert args[2] == home / "network.key"
            args[2].touch(mode=0o600)
            return ""
        assert args == ("--config", home / "node.json", "check-config")
        return json.dumps(
            {
                "chain_id": "rehearsal",
                "peer_id": "peer",
                "validator_address": "validator",
                "peer_tls_pin": "ba" * 32,
            }
        )

    monkeypatch.setattr(malachite, "_native_node", native)
    assert main(arguments + runtime + ["--validator-key", str(key), "--metrics"]) == 0
    config = json.loads((home / "node.json").read_text())
    assert config["genesis_path"] == genesis_path
    assert (home / genesis_path).read_bytes() == (tmp_path / "genesis.json").read_bytes()
    assert (home / "app").exists() == (genesis_path != "genesis.json")
    assert config["abci_addr"] == socket
    assert config["peer_tls"] == {
        "key": "peer-tls.key",
        "peers": json.loads((tmp_path / "peers.json").read_text()),
    }
    assert (home / "peer-tls.key").read_text() == "de" * 32
    assert stat.S_IMODE((home / "peer-tls.key").stat().st_mode) == 0o600
    assert config["rpc_addr"] == "127.0.0.1:26657"
    assert config["p2p_addr"] == "/ip4/10.0.5.2/tcp/26656"
    assert config["mempool_peers"] == ["10.0.5.1:26658"]
    assert config["metrics_addr"] == "10.0.5.2:26660"
    assert config["validator_key"] == "validator.key"
    assert (home / "validator.key").read_bytes() == contents
    assert stat.S_IMODE((home / "validator.key").stat().st_mode) == 0o600
    output = capsys.readouterr().out
    assert (
        json.loads(output)["config_sha256"]
        == hashlib.sha256((home / "node.json").read_bytes()).hexdigest()
    )
    assert json.loads(output)["peer_id"] == "peer"
    assert seed.decode() not in output


def test_prepare_rejects_unknown_runtime_before_creating_home(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(_arguments(tmp_path) + ["--runtime", "unexpected"])
    assert exc.value.code == 2
    assert not (tmp_path / "node").exists()


@pytest.mark.parametrize("runtime", ["integrated", "native"])
def test_prepare_preserves_existing_home_and_cleans_failed_new_homes(
    tmp_path, monkeypatch, runtime
):
    arguments = _arguments(tmp_path) + ["--runtime", runtime]
    home = tmp_path / "parent/node"
    arguments[arguments.index("--home") + 1] = str(home)
    key = tmp_path / "network.key"
    key.write_bytes(b"private network seed")
    key.chmod(0o600)

    def native(*_args):
        raise ValueError("invalid native configuration")

    monkeypatch.setattr(malachite, "_native_node", native)
    with pytest.raises(ValueError, match="invalid native configuration"):
        main(arguments + ["--network-key", str(key)])
    assert not home.exists()

    home.mkdir()
    existing = home / "state"
    existing.touch()
    with pytest.raises(FileExistsError):
        main(arguments)
    assert existing.is_file()


def test_prepare_rejects_genesis_without_verified_pin(tmp_path):
    arguments = _arguments(tmp_path)
    pin_index = arguments.index("--genesis-sha256") + 1
    arguments[pin_index] = "0" * 64
    with pytest.raises(ValueError, match="trusted SHA-256"):
        main(arguments)
    assert not (tmp_path / "node").exists()


def test_invalid_roster_discards_native_genesis(tmp_path):
    arguments = _arguments(tmp_path)
    (tmp_path / "peers.json").write_text("{}")
    with pytest.raises(ValueError, match="peer roster must be a JSON array"):
        main(arguments + ["--runtime", "native"])
    assert not (tmp_path / "node").exists()


@pytest.mark.parametrize("filename", ["genesis.json", "peers.json"])
def test_prepare_rejects_duplicate_fields_before_invoking_the_node(tmp_path, monkeypatch, filename):
    arguments = _arguments(tmp_path)
    path = tmp_path / filename
    content = path.read_text().replace("{", '{"pin":"other",', 1)
    if filename == "genesis.json":
        content = '{"chain_id":"other","chain_id":"rehearsal"}'
        arguments[arguments.index("--genesis-sha256") + 1] = hashlib.sha256(
            content.encode()
        ).hexdigest()
    path.write_text(content)

    def native(*_args):
        pytest.fail("ambiguous operator input reached the native executable")

    monkeypatch.setattr(malachite, "_native_node", native)
    with pytest.raises(ValueError, match="duplicate key"):
        main(arguments)
    assert not (tmp_path / "node").exists()


@pytest.mark.parametrize("content", [b"", b'[{"peer_id":', b"\xff\xfe\x80"])
def test_prepare_names_the_roster_file_that_is_no_json(tmp_path, content):
    arguments = _arguments(tmp_path)
    roster = tmp_path / "peers.json"
    roster.write_bytes(content)
    with pytest.raises(ValueError) as error:
        main(arguments)
    assert f"{roster} is not a JSON file" in str(error.value)
    assert not (tmp_path / "node").exists()


def test_prepare_refuses_oversized_key_before_native_validation(tmp_path, monkeypatch):
    arguments = _arguments(tmp_path)
    key = tmp_path / "network.key"
    key.write_bytes(b"a" * 129)
    key.chmod(0o600)

    def native(*_args):
        pytest.fail("oversized key should be rejected before starting the native executable")

    monkeypatch.setattr(malachite, "_native_node", native)
    with pytest.raises(ValueError, match="seed file exceeds 128 bytes"):
        main(arguments + ["--network-key", str(key)])
    assert not (tmp_path / "node").exists()


def test_prepare_refuses_nonregular_key(tmp_path):
    arguments = _arguments(tmp_path)
    with pytest.raises(ValueError, match="seed must be a regular file"):
        main(arguments + ["--network-key", os.devnull])
    assert not (tmp_path / "node").exists()


@pytest.mark.parametrize("runtime", ["integrated", "native"])
def test_prepare_remote_validator_copies_no_signer_key(tmp_path, monkeypatch, runtime):
    arguments = _arguments(tmp_path) + ["--runtime", runtime]
    home = tmp_path / "node"
    public_key = "ab" * 32

    def native(_binary, *args):
        if args[:2] == ("keygen", "--output"):
            args[2].touch(mode=0o600)
            return ""
        assert args == ("--config", home / "node.json", "check-config")
        return json.dumps(
            {
                "chain_id": "rehearsal",
                "peer_id": "peer",
                "validator_address": "validator",
                "peer_tls_pin": "ba" * 32,
            }
        )

    monkeypatch.setattr(malachite, "_native_node", native)
    assert main(arguments + ["--remote-signer-public-key", public_key]) == 0
    config = json.loads((home / "node.json").read_text())
    assert config["remote_signer"] == {"socket": "signer.sock", "public_key": public_key}
    assert "validator_key" not in config
    assert not (home / "validator.key").exists()


@pytest.mark.parametrize("kind", ["network", "validator", "peer-tls"])
@pytest.mark.parametrize("unsafe", ["public", "symlink"])
def test_prepare_refuses_unsafe_seed_inputs(tmp_path, monkeypatch, kind, unsafe):
    arguments = _arguments(tmp_path)
    source = tmp_path / "source.key"
    source.write_bytes(b"ab" * 32)
    source.chmod(0o644 if unsafe == "public" else 0o600)
    if unsafe == "symlink":
        link = tmp_path / "linked.key"
        link.symlink_to(source)
        source = link
    if kind == "validator":
        network = tmp_path / "network.key"
        network.write_bytes(b"cd" * 32)
        network.chmod(0o600)
        arguments += ["--network-key", str(network)]

    def native(*_args):
        pytest.fail("unsafe source was copied into a private key before checking its permissions")

    monkeypatch.setattr(malachite, "_native_node", native)
    with pytest.raises(OSError) as exc:
        main(arguments + [f"--{kind}-key", str(source)])
    if unsafe == "public":
        assert "permissions are too open" in str(exc.value)
    else:
        assert exc.value.errno == errno.ELOOP
    assert not (tmp_path / "node").exists()


def test_prepare_refuses_link_when_platform_has_no_nofollow(tmp_path, monkeypatch):
    arguments = _arguments(tmp_path)
    source = tmp_path / "source.key"
    source.write_bytes(b"ab" * 32)
    source.chmod(0o600)
    link = tmp_path / "linked.key"
    link.symlink_to(source)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    with pytest.raises(PermissionError, match="symlink"):
        main(arguments + ["--network-key", str(link)])
    assert not (tmp_path / "node").exists()


def test_prepare_refuses_legacy_binary_without_peer_pin(tmp_path, monkeypatch):
    arguments = _arguments(tmp_path)

    def legacy(*args):
        return json.dumps({"chain_id": "rehearsal", "peer_id": "peer", "validator_address": None})

    monkeypatch.setattr(malachite, "_native_node", legacy)
    with pytest.raises(ValueError, match="deployment identity"):
        main(arguments)
    assert not (tmp_path / "node").exists()


@pytest.mark.parametrize("runtime", ["integrated", "native"])
def test_explicit_replica_retention_is_written_and_checked(tmp_path, monkeypatch, runtime):
    args = _arguments(tmp_path) + ["--runtime", runtime]
    home = tmp_path / "node"
    monkeypatch.setattr(malachite, "_native_node", lambda *args: "")
    monkeypatch.setattr(malachite, "_identity", lambda *args: {})
    for flags in (
        ["--keep-blocks", "500"],
        ["--max-history-gb", "5"],
        ["--retention-profile", "replica", "--max-history-gb", "5"],
        ["--retention-profile", "replica", "--archive-confirmed"],
        ["--retention-profile", "replica", "--keep-blocks", "500"],
        ["--retention-profile", "validator", "--keep-blocks", "500", "--archive-confirmed"],
        ["--retention-profile", "replica", "--keep-blocks", "1", "--archive-confirmed"],
    ):
        with pytest.raises(ValueError):
            main([*args, *flags])
        assert not home.exists()
    assert (
        main(
            [*args, "--retention-profile", "replica", "--keep-blocks", "500", "--archive-confirmed"]
        )
        == 0
    )
    assert json.loads((home / "node.json").read_text())["retention"] == {
        "profile": "replica",
        "keep_blocks": 500,
        "archive_confirmed": True,
    }


@pytest.mark.parametrize(("keep", "gb"), [(None, 80), (2, 1), (500, 18_446_744_073)])
def test_prepare_validator_history_budget(tmp_path, monkeypatch, keep, gb):
    args = _arguments(tmp_path) + [
        "--remote-signer-public-key",
        "ab" * 32,
        "--retention-profile",
        "validator",
        "--archive-confirmed",
        "--max-history-gb",
        str(gb),
    ]
    monkeypatch.setattr(malachite, "_native_node", lambda *args: "")
    monkeypatch.setattr(malachite, "_identity", lambda *args: {})
    if keep is not None:
        args.extend(["--keep-blocks", str(keep)])
    assert main(args) == 0
    assert json.loads((tmp_path / "node/node.json").read_text())["retention"] == {
        "profile": "validator",
        "keep_blocks": keep or 2,
        "max_history_gb": gb,
        "archive_confirmed": True,
    }


@pytest.mark.parametrize("gb", ["0", "-1", "18446744074"])
def test_prepare_rejects_invalid_history_budget_before_creating_home(tmp_path, gb):
    with pytest.raises(ValueError, match="max-history-gb"):
        main(
            _arguments(tmp_path)
            + [
                "--retention-profile",
                "replica",
                "--archive-confirmed",
                "--max-history-gb",
                gb,
            ]
        )
    assert not (tmp_path / "node").exists()
