"""`xian client wallet upgrade` around the SDK: inputs, question, output and exit code."""

import io
import json

import pytest
from xian_py.upgrade import MASTER, UpgradeError
from xian_py.wallet import Wallet

from xian_cli.cli import main
from xian_cli.client import handlers

OLD = Wallet("11" * 32)
PASSWORD = "a long test password"
PLAN = {
    "address": OLD.public_key,
    "chain_id": "xian-test",
    "balance": "10",
    "cost": "8.192",
    "backup": "keys/master.json",
}


@pytest.fixture
def upgrade(tmp_path, monkeypatch):
    calls = []

    async def fake(client, wallet, folder, password, *, chain_id, confirm, timeout_seconds):
        calls.append((client.node_url, wallet.public_key, folder, password, chain_id))
        if upgrade.status == "refused":
            raise UpgradeError("closed", "The upgrade is closed.")
        status = upgrade.status if confirm is None or confirm(PLAN) else "saved"
        return {"status": status, "address": wallet.public_key, "tx_hash": None}

    monkeypatch.setattr(handlers, "upgrade_account", fake)
    monkeypatch.setenv("OLD_KEY", OLD.private_key)
    monkeypatch.setenv("NEW_PASSWORD", PASSWORD)

    def upgrade(*extra, status="completed"):
        upgrade.status = status
        return main([
            "client", "wallet", "upgrade", "--node-url", "http://127.0.0.1:1",
            "--chain-id", "xian-test", "--old-key-env", "OLD_KEY",
            "--backup-password-env", "NEW_PASSWORD", "--address", OLD.public_key,
            "--out", str(tmp_path / "keys"), *extra,
        ])  # fmt: skip

    upgrade.calls, upgrade.folder = calls, tmp_path / "keys"
    return upgrade


def test_the_upgrade_gets_the_named_chain_and_folder(upgrade, capsys):
    assert upgrade("--yes") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "completed"
    assert upgrade.calls == [
        ("http://127.0.0.1:1", OLD.public_key, upgrade.folder, PASSWORD, "xian-test")
    ]


@pytest.mark.parametrize(("answer", "code", "status"), [("n", 1, "saved"), ("y", 0, "completed")])
def test_the_plan_is_shown_before_the_question(upgrade, capsys, monkeypatch, answer, code, status):
    monkeypatch.setattr("builtins.input", lambda: answer)
    assert upgrade() == code
    output = capsys.readouterr()
    assert "8.192 XIAN" in output.err and "second place" in output.err
    assert json.loads(output.out)["status"] == status


@pytest.mark.parametrize("status", ["pending", "refused"])
def test_anything_but_a_committed_upgrade_ends_with_an_error(upgrade, capsys, status):
    if status == "pending":
        assert upgrade("--yes", status=status) == 1
        assert "same command" in capsys.readouterr().err
    else:
        with pytest.raises(UpgradeError, match="The upgrade is closed"):
            upgrade("--yes", status=status)
    output = capsys.readouterr()
    assert OLD.private_key not in output.out + output.err


@pytest.mark.parametrize("extra", [("--yes", "--chain-id", ""), ("--old-key-stdin",)])
def test_incomplete_options_are_refused_before_anything_starts(upgrade, monkeypatch, extra):
    monkeypatch.delenv("XIAN_CHAIN_ID", raising=False)
    with pytest.raises(ValueError, match="--chain-id|--old-key-stdin"):
        upgrade(*extra)
    assert not upgrade.calls


def test_a_new_password_is_typed_twice(upgrade, monkeypatch):
    typed = iter([PASSWORD, PASSWORD + "x", PASSWORD])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(typed))
    with pytest.raises(ValueError, match="differ"):
        upgrade("--yes", "--backup-password-env", "")
    # An empty folder has no keys yet, so a typo would still lock the account for good.
    upgrade.folder.mkdir()
    typed = iter([PASSWORD, PASSWORD + "x", PASSWORD])
    with pytest.raises(ValueError, match="differ"):
        upgrade("--yes", "--backup-password-env", "")
    # The keys exist, so the password is only checked against them.
    (upgrade.folder / MASTER).touch()
    assert upgrade("--yes", "--backup-password-env", "") == 0


def test_a_question_without_a_terminal_ends_with_an_error(upgrade, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO())
    assert upgrade() == 1
    assert "add --yes" in capsys.readouterr().err
