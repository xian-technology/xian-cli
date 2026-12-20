import pytest

from xian_cli.models import normalize_network_manifest


@pytest.mark.parametrize("relayers", [[], [{"id": "old"}]])
def test_retired_relayer_discovery_is_rejected(relayers):
    manifest = {"name": "test", "chain_id": "test"}
    manifest["shielded_relayers"] = relayers
    with pytest.raises(ValueError, match=r"network manifest.*shielded_relayers"):
        normalize_network_manifest(manifest)
