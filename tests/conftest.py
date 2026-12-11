import json
from pathlib import Path

import pytest


@pytest.fixture
def historical_stack_release(monkeypatch):
    """Exercise the archival operator commands with the matching Stack release."""
    stack = Path(__file__).resolve().parents[2] / "xian-stack"
    historical = json.loads((stack / "release-manifest.cometbft.json").read_text(encoding="utf-8"))
    monkeypatch.setattr("xian_cli.runtime._read_stack_release", lambda _stack_dir: historical)
