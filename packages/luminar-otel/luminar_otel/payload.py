"""The message body Luminar's nodes publish: an id, who published it, and when."""

from __future__ import annotations

import json
import time

MAX_BYTES = 4096  # ours are about 80; a validator must not parse whatever a peer sends


def encode(msg_id: str, origin: str) -> bytes:
    return json.dumps({"id": msg_id, "origin": origin, "sent_ns": time.time_ns()}).encode()


def decode(data: bytes) -> dict | None:
    """The body, or None for anything malformed (the topic validator rejects those)."""
    if len(data) > MAX_BYTES:
        return None
    try:
        body = json.loads(data)
    except (ValueError, RecursionError):  # deep nesting exhausts the parser's stack
        return None
    if isinstance(body, dict) and isinstance(body.get("id"), str):
        return body
    return None


def sent_ns(data: bytes) -> int | None:
    value = (decode(data) or {}).get("sent_ns")
    return value if isinstance(value, int) else None
