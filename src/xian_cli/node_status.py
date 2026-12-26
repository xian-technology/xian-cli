"""Combine independent, read-only native RPC observations for operators."""

from __future__ import annotations

import base64
import json
import urllib.request
from http.client import HTTPException
from urllib.parse import urlsplit

MAX_REPLY_BYTES = 4 * 1024 * 1024
SIGNING_LAG_LIMIT = 10


def rpc_base_url(url: str) -> str:
    base = url.strip()
    parts = urlsplit(base)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.query or parts.fragment:
        raise ValueError(f"expected an HTTP(S) RPC base URL like http://127.0.0.1:26657, got {url}")
    return base.rstrip("/")


def _rpc(url: str, path: str) -> dict:
    try:
        with urllib.request.urlopen(f"{rpc_base_url(url)}/{path}", timeout=5) as response:
            raw = response.read(MAX_REPLY_BYTES + 1)
        if len(raw) > MAX_REPLY_BYTES:
            raise ValueError("RPC reply too large")
        payload = json.loads(raw)
    except (OSError, HTTPException, ValueError, RecursionError) as exc:
        raise ValueError("RPC request failed") from exc
    if (
        not isinstance(payload, dict)
        or "error" in payload
        or not isinstance(payload.get("result"), dict)
    ):
        raise ValueError("invalid or unsuccessful RPC result")
    return payload["result"]


def _count(value: object) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    if type(value) is int and value >= 0:
        return value
    raise ValueError("invalid counter")


def _text(record: object, key: str) -> str:
    value = record.get(key) if isinstance(record, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing {key}")
    return value


def peer_report(url: str) -> dict:
    info = _rpc(url, "net_info")
    peers = info.get("peers")
    if not isinstance(peers, list) or len(peers) != _count(info.get("n_peers")):
        raise ValueError("invalid peer report")
    for peer in peers:
        _text(peer.get("node_info") if isinstance(peer, dict) else None, "id")
    return info


def _bds(url: str) -> dict:
    reply = _rpc(url, "abci_query?path=%2Fbds_status").get("response")
    if not isinstance(reply, dict) or _count(reply.get("code")) != 0:
        return {"available": False}
    encoded = reply.get("value")
    if not isinstance(encoded, str):
        raise ValueError("missing BDS data")
    status = json.loads(base64.b64decode(encoded, validate=True))
    if not isinstance(status, dict) or not isinstance(status.get("indexed"), dict):
        raise ValueError("invalid BDS data")
    # Avoid exposing private paths, connection details or raw database errors.
    return {
        "available": True,
        "worker_running": status.get("worker_running"),
        "index_ready": status.get("index_ready"),
        "db_status": status.get("db_status"),
        "indexed_height": status["indexed"].get("indexed_height"),
        "current_block_height": status.get("current_block_height"),
        "height_lag": status.get("height_lag"),
        "index_height_delta": status.get("index_height_delta"),
        "alerts_clear": status.get("alerts") == [],
    }


def _index_healthy(bds: dict, height: int) -> bool:
    delta = bds.get("index_height_delta")
    return (
        bds.get("worker_running") is True
        and bds.get("index_ready") is True
        and bds.get("db_status") == "ok"
        and bds.get("alerts_clear") is True
        and type(delta) is int
        and delta == 0
        and _count(bds.get("height_lag")) == 0
        and _count(bds.get("indexed_height")) == _count(bds.get("current_block_height")) >= height
    )


def _signing_lag(signing: dict, height: int) -> int:
    _count(signing.get("failures_total"))
    prevote = _count(signing.get("last_prevote_height"))
    since = _count(signing.get("expected_since_height"))
    signed = _count(signing.get("last_precommit_height"))
    if signing["expected"] != bool(since) or since > height or max(signed, prevote) > height + 1:
        raise ValueError("inconsistent signer heights")
    return height - max(signed, since)


def _signer_issue(signing: dict, height: int, active: bool) -> str | None:
    mode = signing.get("mode")
    if mode not in ("local", "remote", "replica") or (active and mode == "replica"):
        return "invalid_signer_mode"
    if signing.get("expected") is not active or type(signing.get("session_up")) is not bool:
        return "signer_status_inconsistent"
    lag = _signing_lag(signing, height)
    if not active:
        return None
    if not signing["session_up"]:
        return "signer_unavailable"
    if lag > SIGNING_LAG_LIMIT:
        return "precommit_stalled"
    return None


def _identity_issue(node: dict, chain_id: str | None) -> str | None:
    _text(node, "id")
    if not _text(node, "version").startswith("xian-malachite/"):
        return "invalid_identity"
    network = _text(node, "network")
    if chain_id is not None and network != chain_id:
        return "unexpected_chain"
    return None


def _status_issues(status: dict, chain_id: str | None, height: int) -> list[str]:
    node, sync, signing = (status.get(k) for k in ("node_info", "sync_info", "signing"))
    if not all(isinstance(value, dict) for value in (node, sync, signing)):
        return ["incomplete_status"]
    if issue := _identity_issue(node, chain_id):
        return [issue]
    if sync.get("catching_up") is not False:
        return ["not_synced"]
    if not height or "validator_info" not in status:
        return ["incomplete_status"]
    active = status["validator_info"] is not None
    if active:
        _text(status["validator_info"], "address")
    problem = _signer_issue(signing, height, active)
    return [problem] if problem else []


def _index_report(url: str, required: bool, height: int, issues: list[str]) -> dict:
    try:
        bds = _bds(url)
        if required and not _index_healthy(bds, height):
            issues.append("index_not_ready")
        return bds
    except (ValueError, RecursionError):
        if required:
            issues.append("index_not_ready")
        return {"available": False}


def _ready(url: str, height: int) -> bool:
    try:
        return _count(_rpc(url, "ready").get("height")) >= max(height, 1)
    except ValueError:
        return False


def _application_version(url: str) -> str | None:
    """The release of the application, which is updated apart from the node."""
    try:
        return _text(_rpc(url, "abci_info").get("response"), "version")
    except ValueError:
        return None


def live_report(url: str, chain_id: str | None, require_bds: bool) -> dict:
    issues = []
    height = 0
    try:
        status = _rpc(url, "status")
        sync = status.get("sync_info")
        if isinstance(sync, dict):
            height = _count(sync.get("latest_block_height"))
        issues.extend(_status_issues(status, chain_id, height))
    except ValueError:
        status = {}
        issues.append("invalid_status")
    ready = _ready(url, height)
    if not ready:
        issues.append("not_ready")
    try:
        peer_count = len(peer_report(url)["peers"])
    except ValueError:
        peer_count = None
        issues.append("peers_unavailable")
    bds = _index_report(url, require_bds, height, issues)
    return {
        **{key: status.get(key) for key in ("node_info", "sync_info", "signing", "validator_info")},
        "application_version": _application_version(url),
        "healthy": not issues,
        "issues": issues,
        "ready": ready,
        "peer_count": peer_count,
        "bds": bds,
    }
