"""Atomic publication of verified native snapshots to an operator-owned directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path


def digest(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ValueError("expected a 32-byte hexadecimal commitment")
    return value.lower()


def positive(value: str) -> int:
    result = int(value)
    if result <= 0:
        raise ValueError("expected a positive integer")
    return result


def _validate_heights(report):
    for key in ("height", "earliest_height"):
        if type(report.get(key)) is not int or report[key] < 1:
            raise ValueError("invalid snapshot heights")
    if report["earliest_height"] > report["height"]:
        raise ValueError("invalid snapshot floor")


def validate_report(report):
    if not isinstance(report, dict) or report.get("kind") != "certified_state_snapshot":
        raise ValueError("expected a certified snapshot report")
    version = report.get("schema_version")
    if type(version) is not int or version != 1:
        raise ValueError("invalid snapshot schema")
    if not isinstance(report.get("chain_id"), str) or not report["chain_id"]:
        raise ValueError("invalid snapshot chain")
    _validate_heights(report)
    for key in ("genesis_domain", "sha256", "block_hash", "app_hash"):
        if digest(report.get(key)) != report[key]:
            raise ValueError("expected canonical lowercase commitments")


@contextmanager
def _exclusive(directory):
    import fcntl

    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Keep the lock across export and retention, including index replacement.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _stage(directory):
    # A previous publisher may have been killed with a partial native export.
    # A directory named .staging alone does not establish who created it.
    stage = directory / ".staging"
    marker = stage / ".xian-snapshot-publish"
    if stage.exists():
        if stage.is_symlink() or marker.is_symlink() or not marker.is_file():
            raise ValueError(f"unmanaged staging path, inspect before retrying: {stage}")
        shutil.rmtree(stage)
    stage.mkdir(mode=0o700)
    marker.open("xb").close()
    try:
        yield stage
    finally:
        shutil.rmtree(stage)


def _filename(report):
    return f"snapshot-{report['height']}-{report['sha256']}.bin"


def _catalog(index: Path, new):
    if index.is_symlink():
        raise ValueError("catalog index must not be a symlink")
    if not index.exists():
        return []
    document = json.loads(index.read_bytes())
    if not isinstance(document, dict) or document.get("kind") != "xian_snapshot_catalog_v1":
        raise ValueError("not a managed snapshot catalog")
    entries = document.get("snapshots")
    if not isinstance(entries, list) or not entries:
        raise ValueError("catalog has no snapshots")
    _validate_entries(entries, new)
    return entries


def _validate_entries(entries, new):
    previous = None
    for report in entries:
        validate_report(report)
        if any(report[key] != new[key] for key in ("genesis_domain", "chain_id")):
            raise ValueError("snapshot belongs to another chain")
        if report.get("file") != _filename(report):
            raise ValueError("invalid snapshot filename")
        if previous is not None and report["height"] >= previous:
            raise ValueError("invalid catalog order")
        previous = report["height"]


def _check_file(directory, entry):
    path = directory / _filename(entry)
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular managed snapshot")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != entry["sha256"]:
            raise ValueError("managed snapshot digest mismatch")
    return path


def _install(source, directory, entry):
    destination = directory / entry["file"]
    try:
        os.link(source, destination)
    except FileExistsError:
        # A previous attempt may have exited after linking the archive.
        _check_file(directory, entry)


def _commit(fd, stage, index, retained, expired):
    tmp = stage / "index.json"
    with tmp.open("x") as f:
        json.dump({"kind": "xian_snapshot_catalog_v1", "snapshots": retained}, f)
        f.flush()
        os.fsync(f.fileno())
    # Archive link must be durable before its index. Delete old archives only
    # after readers can obtain the new, successfully rehearsed checkpoint.
    os.fsync(fd)
    os.replace(tmp, index)
    os.fsync(fd)
    for path in expired:
        path.unlink()
    if expired:
        os.fsync(fd)


def publish(directory, keep, export, drill):
    """Run one scheduler tick. Never remove files discovered by scanning a directory."""
    with _exclusive(directory) as fd, _stage(directory) as stage:
        source = stage / "snapshot.bin"
        report = export(source)
        index = directory / "index.json"
        entries = _catalog(index, report)
        if entries and report["height"] <= entries[0]["height"]:
            if any(entries[0].get(key) != value for key, value in report.items()):
                raise ValueError("refusing to roll back or replace a published checkpoint")
            entries.pop(0)
        drill(source, report)
        entry = {**report, "file": _filename(report)}
        generations = [entry, *entries]
        # Do not retire a good archive to make room for a damaged generation.
        verified = [_check_file(directory, item) for item in entries]
        expired = verified[keep - 1 :]  # The new checkpoint occupies the first slot.
        _install(source, directory, entry)
        _commit(fd, stage, index, generations[:keep], expired)
        return {**report, "archive": str(directory / entry["file"]), "index": str(index)}
