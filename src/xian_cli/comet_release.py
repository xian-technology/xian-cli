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


def _validate_patch(build: dict) -> None:
    for key in build:
        if (
            key.startswith("cometbft_")
            and key != TIMER_FIELD
            and ("patch" in key or "history" in key)
        ):
            raise ValueError(f"unsupported cometbft build field: {key}")
    if TIMER_FIELD in build:
        if build[TIMER_FIELD] != TIMER_SHA256 or any(
            build.get(k) != v for k, v in UPSTREAM_SOURCE.items()
        ):
            raise ValueError(
                f"{TIMER_FIELD} requires the approved timer patch and upstream source pins"
            )


def comet_release_fields(build: dict) -> dict[str, str]:
    _validate_patch(build)
    optional = {}
    if "cometbft_source_commit" in build:
        commit = build["cometbft_source_commit"]
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("cometbft_source_commit must be a lowercase 40-character hex string")
        optional["cometbft_source_commit"] = commit
    if TIMER_FIELD in build:
        optional[TIMER_FIELD] = TIMER_SHA256
    return optional


def _expected_version(build: dict) -> str | None:
    commit = build.get("cometbft_source_commit")
    if commit == UPSTREAM_COMMIT:
        version = "0.39.0+" + commit
        if TIMER_FIELD in build:
            version += ".xian." + build[TIMER_FIELD]
        return version
    if not commit and all(build.get(k) == v for k, v in TAGGED_SOURCE.items()):
        # The tag archive was built without injecting the commit.
        return "0.39.0"
    return None


def _version_matches(build: dict, expected: str | None, observed: str | None) -> bool | None:
    if not observed:
        return False if TIMER_FIELD in build else None
    if expected:
        return observed == expected
    commit = build.get("cometbft_source_commit")
    if commit:
        return bool(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\+" + commit, observed))
    # A bare version cannot identify a historical source archive.
    if build and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", observed):
        return False
    return None


def comet_binary_check(manifest: dict | None, observed: str | None) -> dict:
    build = manifest["build"] if manifest else {}
    expected = _expected_version(build)
    return {
        "expected_version": expected,
        "observed_version": observed,
        "ok": _version_matches(build, expected, observed),
    }
