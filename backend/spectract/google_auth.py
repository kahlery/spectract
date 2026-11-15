"""Sign in with Google (OpenID Connect, authorization code flow with PKCE).

The browser is sent to Google; Google sends it back to /api/auth/google/callback with a one-time code, which the
server exchanges (with its client secret) for tokens and reads the user's profile from Google's userinfo endpoint.
The pending sign-in is bound to a one-time `state` value that expires after 10 minutes.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from urllib.parse import urlencode

import httpx

from .config import settings

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
STATE_TTL = 600

_pending: dict[str, dict] = {}
_lock = threading.Lock()


def enabled() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def redirect_uri(base_url: str) -> str:
    base = (settings.public_url or base_url).rstrip("/")
    return f"{base}/api/auth/google/callback"


def start(base_url: str, mode: str, invite: str | None) -> str:
    """Remember the pending sign-in and return the Google URL to send the browser to."""
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if now - v["created"] > STATE_TTL]:
            del _pending[k]
        _pending[state] = {"created": now, "verifier": verifier, "mode": mode, "invite": invite,
                           "redirect_uri": redirect_uri(base_url)}
    query = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri(base_url),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


def finish(state: str, code: str) -> tuple[dict, dict]:
    """Exchange the code; returns (Google profile, the pending sign-in). Raises ValueError on any problem."""
    with _lock:
        pending = _pending.pop(state, None)
    if pending is None or time.time() - pending["created"] > STATE_TTL:
        raise ValueError("The sign-in link expired. Please try again.")
    with httpx.Client(timeout=20) as http:
        token = http.post(TOKEN_URL, data={
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": pending["redirect_uri"],
            "grant_type": "authorization_code",
            "code_verifier": pending["verifier"],
        })
        if token.status_code != 200:
            raise ValueError("Google did not accept the sign-in.")
        access = token.json().get("access_token")
        info = http.get(USERINFO_URL, headers={"Authorization": f"Bearer {access}"})
        if info.status_code != 200:
            raise ValueError("Could not read the Google profile.")
    profile = info.json()
    if not profile.get("sub") or not profile.get("email"):
        raise ValueError("The Google profile has no email address.")
    return profile, pending
