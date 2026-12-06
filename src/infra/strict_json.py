"""Strict JSON parsing for every untrusted input (requests and market snapshots).

Standard `json.loads` happily accepts NaN, Infinity, 1e999 and 4,000-digit integers.
Each of those is a way to smuggle a non-number past later checks or make float
conversion raise. Here they are rejected inside the parser itself.
"""

from __future__ import annotations

import json
import math
from typing import Any

MAX_INT_DIGITS = 15


class StrictJSONError(ValueError):
    pass


def _int(s: str) -> int:
    if len(s.lstrip("-")) > MAX_INT_DIGITS:
        raise StrictJSONError(f"integer with more than {MAX_INT_DIGITS} digits")
    return int(s)


def _float(s: str) -> float:
    f = float(s)
    if not math.isfinite(f):
        raise StrictJSONError("non-finite number")
    return f


def _constant(s: str) -> Any:
    raise StrictJSONError(f"{s} is not valid JSON")


def loads(text: str) -> Any:
    """Parse untrusted JSON. Raises StrictJSONError (a ValueError) with a safe message."""
    try:
        return json.loads(text, parse_int=_int, parse_float=_float, parse_constant=_constant)
    except StrictJSONError:
        raise
    except (ValueError, RecursionError):
        raise StrictJSONError("invalid JSON") from None
