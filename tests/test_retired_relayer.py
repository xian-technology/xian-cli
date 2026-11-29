import pytest

from xian_cli.models import (
    NetworkManifest,
    NodeProfile,
    normalize_network_manifest,
    normalize_node_profile,
)


def test_old_disabled_relayer_profile_is_readable_and_not_serialized():
    old = NodeProfile(name="node", network="local", moniker="node").to_dict()
    old["services"]["shielded_relayer"] = {"enabled": False, "host": "127.0.0.1", "port": 38180}
    assert "shielded_relayer" not in normalize_node_profile(old)["services"]
    old["services"]["shielded_relayer"]["unknown"] = 1
    with pytest.raises(ValueError, match="unknown"):
        normalize_node_profile(old)
    old["services"]["shielded_relayer"]["enabled"] = True
    with pytest.raises(ValueError, match="retired"):
        normalize_node_profile(old)


def test_active_relayer_discovery_cannot_be_packaged():
    old = NetworkManifest(name="test", chain_id="test").to_dict()
    old["shielded_relayers"] = []
    assert "shielded_relayers" not in normalize_network_manifest(old)
    old["shielded_relayers"] = [{"id": "old", "base_url": "http://127.0.0.1"}]
    with pytest.raises(ValueError, match="retired"):
        normalize_network_manifest(old)
