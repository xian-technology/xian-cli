"""Measure store growth separately from the free space on each backing filesystem."""

from __future__ import annotations

import math
import shutil
import stat
import time
from pathlib import Path

from xian_cli.models import read_json


def _paths(home: Path, postgres: Path | None, spool: Path | None) -> dict[str, Path]:
    config = read_json(home / "node.json")
    if (
        not isinstance(config, dict)
        or not isinstance(config.get("data_dir"), str)
        or not config["data_dir"]
    ):
        raise ValueError("node.json requires data_dir")
    paths = {
        "consensus": home / config["data_dir"],
        "application": home / "app/xian/lmdb",
        "bds_spool": spool or home / "app/xian/bds-spool",
    }
    if postgres is not None:
        paths["postgres"] = postgres
    resolved = {key: path.expanduser().resolve() for key, path in paths.items()}
    for key, path in resolved.items():
        if any(path.is_relative_to(other) for name, other in resolved.items() if name != key):
            raise ValueError("storage paths must not overlap")
    return resolved


def _size(path: Path, device: int) -> int:
    # A running node and its database remove files while this counts them.
    def fail(error: OSError) -> None:
        if not isinstance(error, FileNotFoundError):
            raise error

    total = 0
    for root, dirs, files in path.walk(on_error=fail):
        for name in dirs + files:
            try:
                meta = (root / name).lstat()
            except FileNotFoundError:
                continue
            if meta.st_dev != device:
                raise ValueError(f"multiple filesystems under {path}, measure them separately")
            if stat.S_ISREG(meta.st_mode):
                total += meta.st_size
    return total


def _measure(paths: dict[str, Path]) -> tuple[dict, list[dict]]:
    stores, filesystems = {}, {}
    for key, path in paths.items():
        record = {"path": str(path), "bytes": None, "growth_bytes_per_second": None}
        stores[key] = record
        try:
            meta = path.stat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(meta.st_mode):
            raise ValueError(f"expected a store directory at {path}")
        device = str(meta.st_dev)
        record.update(device=device, bytes=_size(path, meta.st_dev))
        if device not in filesystems:
            disk = shutil.disk_usage(path)
            filesystems[device] = {
                "device": device,
                "free_bytes": disk.free,
                "capacity_bytes": disk.total,
                "free_fraction": disk.free / disk.total if disk.total else None,
                "seconds_to_full": None,
            }
    return stores, list(filesystems.values())


def _bytes(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid byte count")
    return value


def _store_growth(current: dict, old: dict, elapsed: float) -> None:
    if current["path"] != old["path"]:
        raise ValueError("different store path")
    if current["bytes"] is None or old["bytes"] is None:
        return
    if current["device"] != old["device"]:
        raise ValueError("store moved to another disk")
    current["growth_bytes_per_second"] = (current["bytes"] - _bytes(old["bytes"])) / elapsed


def _forecast(current: dict, old: dict) -> None:
    if current["home"] != old["home"] or current["stores"].keys() != old["stores"].keys():
        raise ValueError("different storage sample")
    elapsed = current["sampled_at"] - old["sampled_at"]
    if not math.isfinite(elapsed) or elapsed <= 0 or old["sampled_at"] <= 0:
        raise ValueError("invalid sampling interval")
    for key, store in current["stores"].items():
        _store_growth(store, old["stores"][key], elapsed)
    _disk_forecast(current["filesystems"], old["filesystems"], elapsed)


def _disk_forecast(current: list[dict], old: list[dict], elapsed: float) -> None:
    disks = {disk["device"]: disk for disk in old}
    for fs in current:
        previous = disks.get(fs["device"])
        if previous is None or previous["capacity_bytes"] != fs["capacity_bytes"]:
            continue
        free = _bytes(previous["free_bytes"])
        if free > fs["capacity_bytes"]:
            raise ValueError("free space exceeds volume size")
        used = free - fs["free_bytes"]
        if used > 0:
            fs["seconds_to_full"] = elapsed * fs["free_bytes"] / used


def storage_report(
    home: Path, postgres: Path | None, spool: Path | None, previous: Path | None
) -> dict:
    home = home.expanduser().resolve()
    stores, filesystems = _measure(_paths(home, postgres, spool))
    report = {
        "home": str(home),
        "sampled_at": time.time(),
        "stores": stores,
        "filesystems": filesystems,
    }
    if previous is not None:
        try:
            _forecast(report, read_json(previous.expanduser()))
        except (AttributeError, TypeError, KeyError, ValueError, OverflowError) as exc:
            raise ValueError("invalid or incompatible previous storage report") from exc
    return report
