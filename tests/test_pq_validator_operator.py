import json
import shutil

import pytest

from xian_cli.cli import main
from xian_cli.commands.node_context import (
    _build_creation_validator_entries,
    _extract_validator_private_key_hex,
)

pytestmark = pytest.mark.usefixtures("historical_stack_release")


@pytest.mark.skipif(
    not shutil.which("xian-validator-key"), reason="requires pinned CometBFT helper"
)
def test_operator_generates_typed_filepv_and_keeps_account_distinct(tmp_path, capsys):
    output = tmp_path / "keys"
    assert (
        main(
            [
                "keys",
                "validator",
                "generate",
                "--validator-key-type",
                "ml_dsa_65",
                "--out-dir",
                str(output),
            ]
        )
        == 0
    )
    public_output = json.loads(capsys.readouterr().out)
    material = json.loads((output / "validator_key_info.json").read_text())
    assert material["priv_validator_key"]["pub_key"]["type"] == "cometbft/PubKeyMlDsa65"
    assert len(public_output["validator_public_key_hex"]) == 3904
    assert material["validator_private_key_hex"] not in str(public_output)
    key = material["priv_validator_key"]
    validator = {"validator_key_payload": key, "power": 10, "name": "v"}
    with pytest.raises(ValueError, match="account"):
        _build_creation_validator_entries(validators=[validator])
    with pytest.raises(ValueError, match="founder"):
        _extract_validator_private_key_hex(material)
    validator["account_public_key"] = "11" * 32
    (entry,) = _build_creation_validator_entries(validators=[validator])
    assert entry["account_public_key"] == "11" * 32
    assert entry["priv_validator_key"] == key


def test_pq_network_creation_does_not_generate_keys_with_missing_account_inputs(tmp_path):
    with pytest.raises(ValueError, match="validator-account"):
        main(
            [
                "network",
                "create",
                "pq",
                "--chain-id",
                "local-pq",
                "--base-dir",
                str(tmp_path),
                "--bootstrap-node",
                "validator",
                "--generate-validator-key",
                "--validator-key-type",
                "ml_dsa_65",
            ]
        )
    assert not (tmp_path / "keys").exists()


@pytest.mark.skipif(
    not shutil.which("xian-validator-key"), reason="requires pinned CometBFT helper"
)
def test_operator_proves_registration_without_exposing_private_key(tmp_path, capsys):
    assert (
        main(
            [
                "keys",
                "validator",
                "generate",
                "--validator-key-type",
                "ml_dsa_65",
                "--out-dir",
                str(tmp_path),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "keys",
                "validator",
                "prove",
                "--key-file",
                str(tmp_path / "priv_validator_key.json"),
                "--chain-id",
                "chain-A",
                "--account",
                "02" * 32,
            ]
        )
        == 0
    )
    enrollment = json.loads(capsys.readouterr().out)
    assert set(enrollment) == {"consensus_public_key", "consensus_proof"}
    assert len(bytes.fromhex(enrollment["consensus_proof"])) == 3309


@pytest.mark.skipif(
    not shutil.which("xian-validator-key"), reason="requires pinned CometBFT helper"
)
def test_create_and_join_strict_network_with_independent_operator_and_signer(tmp_path, capsys):
    from xian_accounts import Ed25519Account
    from xian_py.account_master import create_account_master

    founder = Ed25519Account.generate()
    seed = tmp_path / "founder"
    seed.write_text(founder.private_key)
    seed.chmod(0o600)
    master = create_account_master("local-pq", founder.public_key, 0)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "policy": {"version": 2, "transition_chi": 1000},
                "records": {founder.public_key: master["record"]},
            }
        )
    )
    assert (
        main(
            [
                "network",
                "create",
                "pq",
                "--base-dir",
                str(tmp_path),
                "--bootstrap-node",
                "first",
                "--chain-id",
                "local-pq",
                "--generate-validator-key",
                "--validator-key-type",
                "ml_dsa_65",
                "--validator-account",
                f"first={founder.public_key}",
                "--founder-private-key-file",
                str(seed),
                "--account-registry",
                str(registry),
            ]
        )
        == 0
    )
    genesis = json.loads((tmp_path / "networks/pq/genesis.json").read_text())
    assert genesis["consensus_params"]["validator"]["pub_key_types"] == ["ml_dsa_65"]
    state = {e["key"]: e["value"] for e in genesis["abci_genesis"]["genesis"]}
    assert state["validators.active_validators"] == [founder.public_key]
    assert state["_accounts.policy"]["version"] == 2
    assert len(state[f"validators.consensus_public_keys:{founder.public_key}"]) == 3904
    assert (
        main(
            [
                "network",
                "join",
                "peer",
                "--base-dir",
                str(tmp_path),
                "--network",
                "pq",
                "--generate-validator-key",
                "--init-node",
                "--home",
                str(tmp_path / "peer-home"),
            ]
        )
        == 0
    )
    key = json.loads((tmp_path / "peer-home/config/priv_validator_key.json").read_text())
    assert key["pub_key"]["type"] == "cometbft/PubKeyMlDsa65"
    assert key["pub_key"] != genesis["validators"][0]["pub_key"]
