"""Read the same UTF-8 input for offline artifacts and signed submissions."""

import sys
from pathlib import Path


def read_contract_source(path: Path | str) -> str:
    # Text-mode universal newlines would change both the source hash and the payload.
    if str(path) != "-":
        return Path(path).read_text(encoding="utf-8", newline="")
    stream = getattr(sys.stdin, "buffer", None)
    return sys.stdin.read() if stream is None else stream.read().decode("utf-8")


def infer_contract_module_name(source: Path | str) -> str:
    path = Path(source)
    if path.name.endswith(".s.py"):
        return path.name.removesuffix(".s.py")
    return path.stem
