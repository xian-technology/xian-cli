"""Schema-1 CometBFT source pins and the version string printed by the binary."""

from __future__ import annotations

import re

TIMER_FIELD = "cometbft_abci_flush_patch_sha256"
TIMER_SHA256 = "cd1b4d4fc38d108ad57e557cb9d15a0cdce044c2c2c21324166dee39e2cc8d00"
UPSTREAM_COMMIT = "0880b4d378f347ab16e54ec677ff50d803f37d62"
UPSTREAM_SOURCE = {
    "cometbft_version": "0.40.0",
    "cometbft_source_url": "https://codeload.github.com/cometbft/cometbft/tar.gz/"
    + UPSTREAM_COMMIT,
    "cometbft_source_sha256": "c421c1461494d4e1e922a334f1899aab2f638e990a465316ed6e2437a8d71a66",
    "cometbft_source_commit": UPSTREAM_COMMIT,
}
TAGGED_SOURCE = {
    "cometbft_version": "0.39.3",
    "cometbft_source_url": "https://github.com/cometbft/cometbft/archive/refs/tags/v0.39.3.tar.gz",
    "cometbft_source_sha256": "f674a39ce3bdb3f62ac547a1c3296142ef1433f56fff185055c50a38b3afeee8",
}


def comet_release_fields(build: dict) -> dict[str, str]:
    for key in build:
        if (
            key.startswith("cometbft_")
            and key != TIMER_FIELD
            and ("patch" in key or "history" in key)
        ):
            raise ValueError(f"unsupported cometbft build field: {key}")
    optional = {}
    if "cometbft_source_commit" in build:
        commit = build["cometbft_source_commit"]
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("cometbft_source_commit must be a lowercase 40-character hex string")
        optional["cometbft_source_commit"] = commit
    if TIMER_FIELD in build:
        if build[TIMER_FIELD] != TIMER_SHA256 or any(
            build.get(k) != v for k, v in UPSTREAM_SOURCE.items()
        ):
            raise ValueError(
                f"{TIMER_FIELD} requires the approved timer patch and upstream source pins"
            )
        optional[TIMER_FIELD] = TIMER_SHA256
    return optional


def comet_binary_check(manifest: dict | None, observed: str | None) -> dict:
    if not manifest:
        return {}
    build = manifest["build"]
    commit = build.get("cometbft_source_commit")
    expected = None
    if commit == UPSTREAM_COMMIT:
        expected = "0.39.0+" + commit
        if TIMER_FIELD in build:
            expected += ".xian." + build[TIMER_FIELD]
    elif not commit and all(build.get(k) == v for k, v in TAGGED_SOURCE.items()):
        # This release built a tag archive without injecting a git hash.
        expected = "0.39.0"
    ok = None
    if not observed:
        if TIMER_FIELD in build:
            ok = False
    elif expected:
        ok = observed == expected
    elif commit:
        ok = observed.partition("+")[2] == commit
    elif ".xian." in observed:
        ok = False
    return {"expected_version": expected, "observed_version": observed, "ok": ok}
