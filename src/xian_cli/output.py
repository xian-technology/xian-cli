from __future__ import annotations

import dataclasses
import decimal
import json
import sys
from typing import Any

from xian_runtime_types.decimal import ContractingDecimal, canonical_fixed
from xian_runtime_types.time import Datetime


def _utf8_or_hex(value: bytes) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value.hex()


def to_jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return {
            field.name: to_jsonable(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, (ContractingDecimal, decimal.Decimal)):
        return canonical_fixed(value)
    if isinstance(value, int) and abs(value) >= 1 << 53:
        return {"__big_int__": str(value)}
    if isinstance(value, Datetime):
        return str(value)
    if isinstance(value, bytes):
        return _utf8_or_hex(value)
    return value


def emit_json(payload: Any) -> Any:
    """Write JSON and return the converted value for command outcome checks."""
    converted = to_jsonable(payload)
    json.dump(converted, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return converted
