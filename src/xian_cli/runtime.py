from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from xian_cli.setup_contract import BackendRequest


def resolve_stack_dir(base_dir: Path, explicit: Path | None = None) -> Path:
    if explicit is not None:
        resolved = explicit.expanduser().resolve()
        if not resolved.exists():
            raise FileNotFoundError(f"xian-stack directory does not exist: {resolved}")
        if not resolved.is_dir():
            raise NotADirectoryError(f"xian-stack path is not a directory: {resolved}")
        return resolved

    candidate = (base_dir / "xian-stack").resolve()
    if candidate.exists():
        return candidate

    workspace_candidate = Path(__file__).resolve().parents[3] / "xian-stack"
    if workspace_candidate.exists():
        return workspace_candidate.resolve()

    raise FileNotFoundError("unable to resolve xian-stack directory; pass --stack-dir")


def _backend_script(stack_dir: Path) -> Path:
    return stack_dir / "scripts" / "backend.py"


def run_backend_request(
    stack_dir: Path,
    request: BackendRequest,
) -> dict:
    cmd = [
        sys.executable,
        str(_backend_script(stack_dir)),
        "--request-json",
        "-",
    ]

    try:
        result = subprocess.run(
            cmd,
            cwd=stack_dir,
            check=True,
            capture_output=True,
            text=True,
            input=json.dumps(request.to_dict()),
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip() or str(exc)
        raise RuntimeError(
            f"xian-stack backend command failed ({request.command}): {detail}"
        ) from exc
    message = f"xian-stack backend command returned invalid JSON: {request.command}"
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(message) from exc
    if not isinstance(payload, dict):
        raise ValueError(message)
    return payload
