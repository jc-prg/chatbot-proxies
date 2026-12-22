"""Test sessions issued by the admin frontend of the MCP server (see server/app/test_sessions.py, same format).

A valid token replaces the proxy API key **and** pins the MCP key: requests authenticated with it always use the
token itself as MCP key (the MCP server checks it again and applies the rights of the key it was issued for), never
MCP_ACCESS_KEY or a key from the request.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Optional

TOKEN_PREFIX = "mcpt_"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def valid(secret: str, token: str, now: Optional[float] = None) -> bool:
    """Signature and expiry are fine (whether the key still exists is up to the MCP server)."""
    if not secret or not token.startswith(TOKEN_PREFIX) or token.count(".") != 1 or len(token) > 200:
        return False
    body, sig = token[len(TOKEN_PREFIX):].split(".")
    expected = _b64(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig.encode("ascii", "replace"), expected.encode("ascii")):
        return False
    try:
        payload = json.loads(_unb64(body))
    except ValueError:
        return False
    exp = payload.get("e") if isinstance(payload, dict) else None
    return isinstance(exp, int) and exp >= (now or time.time())
