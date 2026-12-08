"""Use the shared profile fixtures at the CLI profile-loading boundary."""

import json
import re
from copy import deepcopy
from pathlib import Path

import pytest

from xian_cli.models import read_node_profile

FIXTURE = Path(__file__).resolve().parents[2] / "xian-meta/tests/fixtures/node_profile_v1.json"
CONTRACT = json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CONTRACT["cases"], ids=lambda case: case["name"])
def test_node_profile_contract(tmp_path, case):
    profile = deepcopy(CONTRACT["profile"])
    if "path" in case:
        *sections, field = case["path"].split(".")
        target = profile
        for section in sections:
            target = target[section]
        target[field] = case["value"]
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")

    if case["valid"]:
        parsed = read_node_profile(profile_path)
        assert parsed["schema_version"] == profile["schema_version"]
        assert parsed["services"]["monitoring"]["enabled"] is False
    else:
        with pytest.raises(ValueError, match=re.escape(case["error"])):
            read_node_profile(profile_path)
