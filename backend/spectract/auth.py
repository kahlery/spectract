"""Accounts and sessions.

- Passwords are hashed with scrypt (salted); sessions are random tokens of which only a SHA-256 hash is stored.
- The session travels in an HttpOnly, SameSite=Lax cookie (Secure behind HTTPS).
- Sign-up is open unless SPECTRACT_SIGNUP_CODE is set. A server that runs pull-request code (SPECTRACT_EXECUTE_CODE)
  falls back to SPECTRACT_ACCESS_TOKEN as invite code, because then every account could run code on it.
- The administrator is the account with SPECTRACT_ADMIN_EMAIL (else the first account). Only the SPECTRACT_ADMIN_EMAIL
  account adopts data created before accounts existed.
- Demo login (SPECTRACT_DEMO_LOGIN, on by default): username "demo", password "demo" opens a shared, restricted
  account that sees only the demo workspace. "demo" is not an email address, so nobody can sign up with it.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from .config import settings
from .db import MergeRequestRow, RepoRow, SessionRow, SettingRow, UserRow, session

COOKIE = "spectract_session"
SESSION_DAYS = 30
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD = 10
DEMO_LOGIN = "demo"  # stored as the account's "email"; never a valid email, so sign-up cannot claim it
DEMO_PASSWORD = "demo"


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def signup_code() -> str:
    """Invite code new accounts need, or "" for open sign-up (the default).

    SPECTRACT_SIGNUP_CODE closes sign-up. A server that runs pull-request code (SPECTRACT_EXECUTE_CODE) keeps it
    closed with SPECTRACT_ACCESS_TOKEN, because there every account could run code on it.
    """
    code = os.environ.get("SPECTRACT_SIGNUP_CODE", "")
    if code:
        return code
    if settings.execute_code:
        return settings.access_token or ""
    return ""


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        test = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(test.hex(), digest)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


# ------------------------------------------------------------------ rate limiting (per client, in memory)
_attempts: dict[str, list[float]] = {}
_lock = threading.Lock()


def check_rate(key: str, limit: int = 10, window: int = 300) -> None:
    now = time.time()
    with _lock:
        recent = [t for t in _attempts.get(key, []) if now - t < window]
        if len(recent) >= limit:
            raise AuthError("Too many attempts. Try again in a few minutes.", 429)
        recent.append(now)
        _attempts[key] = recent


# ------------------------------------------------------------------ sessions
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with session() as db:
        db.add(SessionRow(token_hash=_hash_token(token), user_id=user_id,
                          expires_at=datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)))
        db.commit()
    return token


def user_for_token(token: str | None) -> UserRow | None:
    if not token:
        return None
    with session() as db:
        row = db.get(SessionRow, _hash_token(token))
        if row is None:
            return None
        expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
        if expires < datetime.now(timezone.utc):
            db.delete(row)
            db.commit()
            return None
        user = db.get(UserRow, row.user_id)
        if user is not None and is_demo(user) and not settings.demo_login:
            return None  # demo login switched off: existing demo sessions stop working too
        return user


def end_session(token: str | None) -> None:
    if not token:
        return
    with session() as db:
        row = db.get(SessionRow, _hash_token(token))
        if row is not None:
            db.delete(row)
            db.commit()


# ------------------------------------------------------------------ accounts
def check_invite(invite: str) -> None:
    code = signup_code()
    if code and not hmac.compare_digest(invite.strip().encode(), code.encode()):
        raise AuthError("That invite code is not valid.", 403)


def _create_user(email: str, name: str, password_hash: str, google_sub: str | None = None) -> UserRow:
    with session() as db:
        if db.query(UserRow).filter(UserRow.email == email).first():
            raise AuthError("An account with this email already exists.", 409)
        if settings.admin_email:
            admin = email == settings.admin_email
        else:
            admin = db.query(UserRow).filter(UserRow.email != DEMO_LOGIN).count() == 0
        user = UserRow(email=email, name=name[:200], password_hash=password_hash, google_sub=google_sub, is_admin=admin)
        db.add(user)
        db.commit()
        # Data from before accounts existed (repositories, downloaded pull requests, stored keys) is handed over only
        # to the account named in SPECTRACT_ADMIN_EMAIL - never to whoever happens to sign up first.
        if settings.admin_email and email == settings.admin_email:
            _adopt_legacy_data(db, user.id)
        return user


def signup(email: str, password: str, name: str, invite: str) -> UserRow:
    email = email.strip().lower()
    name = name.strip() or email.split("@")[0]
    check_invite(invite)
    if email == DEMO_LOGIN:
        raise AuthError("This name is reserved for the demo account.", 409)
    if not EMAIL.match(email):
        raise AuthError("Enter a valid email address.")
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"Use at least {MIN_PASSWORD} characters for the password.")
    return _create_user(email, name, hash_password(password))


def google_user(sub: str, email: str, email_verified: bool, name: str, invite: str | None) -> UserRow:
    """Sign in with a Google identity: known identity, else link a verified email, else create (needs an invite)."""
    email = email.strip().lower()
    with session() as db:
        user = db.query(UserRow).filter(UserRow.google_sub == sub).first()
        if user is not None:
            return user
        if not email_verified:
            raise AuthError("Google has not verified this email address.", 403)
        user = db.query(UserRow).filter(UserRow.email == email).first()
        if user is not None:
            user.google_sub = sub
            db.commit()
            return user
    if invite is None:
        raise AuthError("There is no account for this Google address yet. Create one with an invite code.", 404)
    check_invite(invite)
    return _create_user(email, name.strip() or email.split("@")[0], "!", google_sub=sub)


def is_demo(user: UserRow | None) -> bool:
    return user is not None and user.email == DEMO_LOGIN


def demo_user() -> UserRow:
    """The shared demo account, created on first use. It has no password of its own: login() checks demo/demo."""
    with session() as db:
        user = db.query(UserRow).filter(UserRow.email == DEMO_LOGIN).first()
        if user is None:
            user = UserRow(email=DEMO_LOGIN, name="Demo", password_hash="!", is_admin=False)
            db.add(user)
            db.commit()
        elif user.is_admin:
            user.is_admin = False
            db.commit()
        return user


def login(email: str, password: str) -> UserRow:
    if email.strip().lower() == DEMO_LOGIN:
        if settings.demo_login and hmac.compare_digest(password.encode(), DEMO_PASSWORD.encode()):
            return demo_user()
        raise AuthError("Email or password is wrong.", 401)
    with session() as db:
        user = db.query(UserRow).filter(UserRow.email == email.strip().lower()).first()
    if user is None:
        verify_password(password, _DUMMY_HASH)  # same work either way, so timing does not reveal accounts
        raise AuthError("Email or password is wrong.", 401)
    if not verify_password(password, user.password_hash):
        raise AuthError("Email or password is wrong.", 401)
    return user


def _adopt_legacy_data(db, user_id: int) -> None:
    """Repositories, their pull requests and settings from before accounts existed belong to the first user."""
    db.query(RepoRow).filter(RepoRow.owner_id.is_(None)).update({RepoRow.owner_id: user_id})
    db.query(MergeRequestRow).filter(MergeRequestRow.owner_id.is_(None), MergeRequestRow.source == "github") \
        .update({MergeRequestRow.owner_id: user_id})
    for key in ("llm", "github"):
        old = db.get(SettingRow, key)
        if old is not None and db.get(SettingRow, f"{key}:{user_id}") is None:
            db.add(SettingRow(key=f"{key}:{user_id}", value=old.value, secret=old.secret))
            db.delete(old)
    db.commit()


def public_user(user: UserRow) -> dict:
    return {"id": user.id, "email": user.email, "name": user.name, "is_admin": user.is_admin, "is_demo": is_demo(user)}
