"""Test sessions: short-lived signed tokens that stand in for an access key (and the proxy key) in the proxy's test client.

The admin frontend issues one per key (`POST /api/keys/{id}/test-session`); the admin never sees the key itself.
Format (same in `proxy/app/test_session.py`): `mcpt_<base64url(payload JSON)>.<base64url(HMAC-SHA256)>`, signed with
TEST_SESSION_SECRET, payload `{"k": key id, "e": expiry (unix time), "f": key fingerprint}`. The fingerprint binds the
token to the current key secret, so rotating the key ends its test sessions; disabling, expiring or deleting the key
does too, because the MCP server looks the key up on every request.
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


def fingerprint(key_hash: str) -> str:
    return hashlib.sha256(("test-session:" + key_hash).encode("utf-8")).hexdigest()[:16]


def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())


def issue(secret: str, key_id: int, key_hash: str, ttl: int, now: Optional[float] = None) -> tuple[str, int]:
    """Returns (token, expiry as unix time)."""
    exp = int((now or time.time()) + ttl)
    payload = json.dumps({"k": key_id, "e": exp, "f": fingerprint(key_hash)}, separators=(",", ":"))
    body = _b64(payload.encode("utf-8"))
    return f"{TOKEN_PREFIX}{body}.{_sign(secret, body)}", exp


def verify(secret: str, token: str, now: Optional[float] = None) -> tuple[Optional[dict], str]:
    """Checks format, signature and expiry. Returns (payload or None, reason)."""
    if not secret:
        return None, "test_sessions_disabled"
    if not token.startswith(TOKEN_PREFIX) or token.count(".") != 1 or len(token) > 200:
        return None, "malformed_test_session"
    body, sig = token[len(TOKEN_PREFIX):].split(".")
    if not hmac.compare_digest(sig, _sign(secret, body)):
        return None, "invalid_test_session"
    try:
        payload = json.loads(_unb64(body))
    except ValueError:
        return None, "malformed_test_session"
    if (not isinstance(payload, dict) or not isinstance(payload.get("k"), int)
            or not isinstance(payload.get("e"), int) or not isinstance(payload.get("f"), str)):
        return None, "malformed_test_session"
    if payload["e"] < (now or time.time()):
        return None, "test_session_expired"
    return payload, "ok"
