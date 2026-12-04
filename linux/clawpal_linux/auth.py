"""Signed requests; a port of companion/DeviceAuth.cs. firmware/main/network/buddy_auth.h is the other side.

Every HTTP or WebSocket request carries
    Authorization: ClawPal-HMAC c=<challenge>,n=<counter>,s=<signature>
where signature = HMAC-SHA256(token, "clawpal-auth-v2\\n" METHOD "\\n" URI "\\n" challenge "\\n" counter
"\\n" body-hash). The counter must grow with each request for the same challenge.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import itertools

EMPTY_BODY_HASH = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
BODY_HASH_HEADER = "X-ClawPal-Body-SHA256"


def signature(token: str, method: str, path: str, challenge: str, counter: int, body_hash: str) -> str:
    message = f"clawpal-auth-v2\n{method}\n{path}\n{challenge}\n{counter}\n{body_hash}"
    return hmac.new(token.encode(), message.encode(), hashlib.sha256).hexdigest()


def body_hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class DeviceAuth:
    """Authorization headers for one display challenge (from its discovery reply)."""

    def __init__(self, token: str, challenge: str) -> None:
        self._token = token
        self._challenge = challenge
        self._counter = itertools.count(1)
        # The display accepts only a counter above the last it took, so signed requests go one at a
        # time, each from signing to its answer (display_http.request holds this).
        self.lock = asyncio.Lock()

    def authorization(self, method: str, path: str, body_sha256: str = EMPTY_BODY_HASH) -> str:
        """Build exactly one header per request sent: each call uses the next counter."""
        n = next(self._counter)
        return f"ClawPal-HMAC c={self._challenge},n={n},s={signature(self._token, method, path, self._challenge, n, body_sha256)}"
