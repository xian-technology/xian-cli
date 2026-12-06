import pytest

from xian_cli.models import (
    NetworkManifest,
    NodeProfile,
    normalize_network_manifest,
    normalize_node_profile,
)


@pytest.mark.parametrize("enabled", [False, True])
def test_retired_relayer_service_is_rejected(enabled):
    profile = NodeProfile(name="node", network="local", moniker="node").to_dict()
    profile["services"]["shielded_relayer"] = {"enabled": enabled}
    with pytest.raises(ValueError, match=r"services.*shielded_relayer"):
        normalize_node_profile(profile)


@pytest.mark.parametrize("relayers", [[], [{"id": "old"}]])
def test_retired_relayer_discovery_is_rejected(relayers):
    manifest = NetworkManifest(name="test", chain_id="test").to_dict()
    manifest["shielded_relayers"] = relayers
    with pytest.raises(ValueError, match=r"network manifest.*shielded_relayers"):
        normalize_network_manifest(manifest)
