import io
import json
import os
import stat
from contextlib import redirect_stdout

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from xian_cli.cli import main


@pytest.mark.parametrize(
    "command",
    [
        ["setup", "node"],
        ["network", "create"],
        ["network", "join"],
        ["network", "template"],
        ["node", "init"],
        ["node", "start"],
        ["node", "stop"],
        ["recovery", "apply"],
    ],
)
def test_operator_cli_does_not_expose_archived_commands(command):
    with pytest.raises(SystemExit) as exc:
        main([*command, "--help"])
    assert exc.value.code == 2


def test_doctor_checks_native_workspace(tmp_path, capsys):
    assert main(["doctor", "--stack-dir", str(tmp_path), "--configs-dir", str(tmp_path)]) == 0
    assert {c["name"] for c in json.loads(capsys.readouterr().out)["checks"]} == {
        "configs_dir",
        "stack_dir",
        "node_setup",
        "genesis_builder",
    }


def _generate_args(path):
    return ["keys", "validator", "generate", "--out-dir", str(path)]


@pytest.mark.parametrize(
    ("suite", "key_class"),
    [
        ("ml_dsa_65", MLDSA65PrivateKey),
        ("ed25519", Ed25519PrivateKey),
    ],
)
def test_generate_emits_only_native_public_identity(tmp_path, capsys, suite, key_class):
    assert main([*_generate_args(tmp_path), "--validator-key-type", suite]) == 0
    result = json.loads(capsys.readouterr().out)
    path = tmp_path / "validator.key"
    assert list(tmp_path.iterdir()) == [path]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    seed = bytes.fromhex(path.read_text())
    assert len(seed) == 32
    key = (
        key_class.from_seed_bytes(seed)
        if suite == "ml_dsa_65"
        else key_class.from_private_bytes(seed)
    )
    assert result == {
        "validator_key_path": str(path),
        "validator_key_type": suite,
        "validator_public_key_hex": key.public_key().public_bytes_raw().hex(),
    }
    with pytest.raises(FileExistsError):
        main(_generate_args(tmp_path))
    assert bytes.fromhex(path.read_text()) == seed


def test_validator_enrollment_signs_contract_transcript(tmp_path, capsys):
    assert main([*_generate_args(tmp_path), "--validator-key-type", "ml_dsa_65"]) == 0
    public = json.loads(capsys.readouterr().out)["validator_public_key_hex"]
    account = "ab" * 32
    source = tmp_path / "validator.key"
    assert (
        main(
            [
                "keys",
                "validator",
                "prove",
                "--key-file",
                str(source),
                "--chain-id",
                "test-1",
                "--account",
                account,
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["consensus_public_key"] == public
    key = MLDSA65PrivateKey.from_seed_bytes(bytes.fromhex(source.read_text()))
    key.public_key().verify(
        bytes.fromhex(output["consensus_proof"]),
        f"xian-validator-key-v1\ntest-1\n{account}\n{public}".encode(),
    )


@pytest.mark.parametrize(
    ("chain", "account"),
    [("", "a" * 64), ("test\nchain", "a" * 64), ("test", "AB" * 32), ("test", "a" * 63)],
)
def test_validator_enrollment_rejects_bad_identity(tmp_path, chain, account):
    seed = tmp_path / "validator.key"
    seed.write_text("00" * 32)
    seed.chmod(0o600)
    with pytest.raises(ValueError, match="chain ID|account"):
        main(
            [
                "keys",
                "validator",
                "prove",
                "--key-file",
                str(seed),
                "--chain-id",
                chain,
                "--account",
                account,
            ]
        )


def test_validator_generation_rejects_bad_seed_before_overwrite(tmp_path, monkeypatch):
    seed = tmp_path / "validator.key"
    seed.write_text("00" * 32)
    seed.chmod(0o600)
    monkeypatch.setenv("SEED", "not-hex")
    with pytest.raises(ValueError):
        main([*_generate_args(tmp_path), "--private-key-env", "SEED", "--force"])
    assert seed.read_text() == "00" * 32


@pytest.mark.parametrize("flag", ["--private-key-file", "--private-key-env"])
def test_validator_handoff_reads_the_exact_named_seed(tmp_path, monkeypatch, flag):
    monkeypatch.chdir(tmp_path)
    for name, value in (("SEED", "ab"), (" SEED", "cd")):
        if flag == "--private-key-env":
            monkeypatch.setenv(name, value * 32)
        else:
            path = tmp_path / name
            path.write_text(value * 32 + "\n")
            path.chmod(0o600)
    assert main([*_generate_args(tmp_path), flag, " SEED"]) == 0
    assert (tmp_path / "validator.key").read_text().strip() == "cd" * 32


@pytest.mark.parametrize("flag", ["--private-key-file", "--private-key-env"])
def test_blank_seed_source_cannot_replace_the_validator_key(tmp_path, flag):
    existing = tmp_path / "validator.key"
    existing.write_text("cd" * 32)
    existing.chmod(0o600)
    with pytest.raises(ValueError, match="non-empty"):
        main([*_generate_args(tmp_path), flag, "  ", "--force"])
    assert existing.read_text() == "cd" * 32


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory permissions")
@pytest.mark.parametrize("existing_parent", [False, True])
def test_secret_output_creates_private_parents_without_changing_existing_ones(
    tmp_path, existing_parent
):
    parent = tmp_path / "wallets"
    if existing_parent:
        parent.mkdir()
        parent.chmod(0o755)  # Keep the fixture independent of the test runner's umask.
    with redirect_stdout(io.StringIO()):
        assert (
            main(["client", "wallet", "generate", "--private-key-out", str(parent / "wallet.key")])
            == 0
        )
    assert parent.stat().st_mode & 0o777 == (0o755 if existing_parent else 0o700)
    assert (parent / "wallet.key").stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
def test_validator_outputs_remain_readable_by_owner_under_restrictive_umask(tmp_path):
    previous = os.umask(0o777)
    try:
        with redirect_stdout(io.StringIO()):
            assert main(["keys", "validator", "generate", "--out-dir", str(tmp_path)]) == 0
    finally:
        os.umask(previous)
    assert (tmp_path / "validator.key").stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX secret permissions")
@pytest.mark.parametrize("kind", ["symlink", "public"])
def test_validator_refuses_unsafe_overwrite(tmp_path, kind):
    key = tmp_path / "validator.key"
    if kind == "public":
        key.write_text("unchanged")
        key.chmod(0o644)
    else:
        key.symlink_to(tmp_path / "absent")
    with pytest.raises(PermissionError):
        main([*_generate_args(tmp_path), "--force"])
    assert key.is_symlink() if kind == "symlink" else key.read_text() == "unchanged"


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file size limits")
def test_failed_key_replacement_keeps_the_old_key(tmp_path):
    """A full disk (here: a file size limit) must not cost the operator the current key."""
    import resource

    command = ["keys", "validator", "generate", "--out-dir", str(tmp_path)]
    assert main(command) == 0
    key = tmp_path / "validator.key"
    before = key.read_text()
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (10, hard))
    try:
        with pytest.raises(OSError):
            main([*command, "--force"])
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    assert key.read_text() == before
    assert list(tmp_path.iterdir()) == [key]
    assert main([*command, "--force"]) == 0
    assert key.read_text() != before
    assert list(tmp_path.iterdir()) == [key]
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file size limits")
def test_failed_key_generation_can_be_repeated(tmp_path):
    import resource

    command = ["keys", "validator", "generate", "--out-dir", str(tmp_path)]
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (10, hard))
    try:
        with pytest.raises(OSError):
            main(command)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    assert list(tmp_path.iterdir()) == []
    assert main(command) == 0
