"""The message body Luminar's nodes publish: an id, who published it, and when."""

from __future__ import annotations

import json
import time


def encode(msg_id: str, origin: str) -> bytes:
    return json.dumps({"id": msg_id, "origin": origin, "sent_ns": time.time_ns()}).encode()


def decode(data: bytes) -> dict | None:
    """The body, or None for anything malformed (the topic validator rejects those)."""
    try:
        body = json.loads(data)
    except ValueError:
        return None
    if isinstance(body, dict) and isinstance(body.get("id"), str):
        return body
    return None


def sent_ns(data: bytes) -> int | None:
    value = (decode(data) or {}).get("sent_ns")
    return value if isinstance(value, int) else None
