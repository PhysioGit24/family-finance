"""Passkey (WebAuthn) sign-in. No passwords exist anywhere in the app.

New people are added only with a one-time invite code created on the server
(`python -m app.cli invite <name>`), so nobody can register from the network alone.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from . import alerts
from . import i18n
from .db import app_name, audit, now, set_setting, transaction

router = APIRouter(prefix="/auth")

MAX_USERS = int(os.environ.get("FD_MAX_USERS", "2"))
SESSION_HOURS = 12
CHALLENGE_MINUTES = 5
FRESH_MINUTES = 5  # how recent a sign-in must be to add or remove passkeys
# Failed sign-ins or invite attempts allowed per address, and in total, per window.
FAIL_WINDOW_MINUTES = 15
FAIL_LIMIT_PER_IP = 10
FAIL_LIMIT_TOTAL = 30


def rp_id() -> str:
    return os.environ.get("FD_RP_ID", "localhost")


def origin() -> str:
    """FD_ORIGIN written the way a browser sends it, or nobody could sign in."""
    scheme, sep, host = os.environ.get("FD_ORIGIN", "http://localhost:8080").rstrip("/").partition("://")
    return scheme.lower() + sep + host.lower().removesuffix(":443" if scheme.lower() == "https" else ":80")


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode(errors="replace")).hexdigest()  # JSON can carry half a surrogate pair


def create_invite(conn, user_name: str, hours: float = 24) -> str:
    """Returns a one-time code. Allowed for a new user (up to MAX_USERS) or to add a
    backup passkey for an existing one."""
    exists = conn.execute("SELECT 1 FROM users WHERE name = ?", (user_name,)).fetchone()
    count = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    if not exists and count >= MAX_USERS:
        raise ValueError(f"this app is limited to {MAX_USERS} people")
    code = secrets.token_urlsafe(18)
    expires = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")
    with transaction(conn):
        conn.execute(
            "INSERT INTO invites (code_hash, user_name, expires_at) VALUES (?, ?, ?)",
            (_hash(code), user_name, expires),
        )
        audit(conn, "server", "invite_created", {"user": user_name})
    return code


def device_label(user_agent: str) -> str:
    """Browser and system family only, e.g. "Chrome on Android"; the owner can rename it."""
    def first(pairs):
        return next((name for needle, name in pairs if needle in user_agent), "")
    # Order matters: Edge also says Chrome, Chrome also says Safari, Android also says Linux.
    browser = first((("Edg", "Edge"), ("Firefox", "Firefox"), ("FxiOS", "Firefox"), ("Chrome", "Chrome"),
                     ("CriOS", "Chrome"), ("Safari", "Safari")))
    system = first((("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"),
                    ("Mac OS X", "macOS"), ("Linux", "Linux")))
    return " on ".join(part for part in (browser, system) if part)


def _valid_invite(conn, code: str):
    row = conn.execute(
        "SELECT * FROM invites WHERE code_hash = ? AND used = 0", (_hash(code or ""),)
    ).fetchone()
    if not row or row["expires_at"] < now():
        return None
    return row


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _in(minutes: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _store_challenge(request: Request, purpose: str, challenge: bytes, invite_hash: str | None = None) -> None:
    """Keep the challenge on the server; the cookie holds only a random handle to it."""
    conn = request.state.db
    handle = secrets.token_urlsafe(24)
    with transaction(conn):
        conn.execute("DELETE FROM auth_challenges WHERE expires_at < ?", (now(),))
        conn.execute(
            "INSERT INTO auth_challenges (handle_hash, purpose, challenge, invite_hash, expires_at) VALUES (?, ?, ?, ?, ?)",
            (_hash(handle), purpose, _b64(challenge), invite_hash, _in(CHALLENGE_MINUTES)),
        )
    request.session[f"{purpose}_challenge"] = handle


def _take_challenge(request: Request, purpose: str):
    """Returns the challenge row once; it is deleted whether or not it is still valid."""
    conn = request.state.db
    handle = request.session.pop(f"{purpose}_challenge", None)
    if not handle:
        return None
    key = _hash(handle)
    with transaction(conn):
        row = conn.execute(
            "SELECT * FROM auth_challenges WHERE handle_hash = ? AND purpose = ?", (key, purpose)
        ).fetchone()
        conn.execute("DELETE FROM auth_challenges WHERE handle_hash = ?", (key,))
    if not row or row["expires_at"] < now():
        return None
    return row


def _failed(request: Request, user: str, action: str) -> None:
    with transaction(request.state.db):
        audit(request.state.db, user, action, {"ip": _ip(request)})


def _check_rate(request: Request) -> None:
    since = _in(-FAIL_WINDOW_MINUTES)
    q = "SELECT COUNT(*) c FROM audit_log WHERE action IN ('login_failed', 'register_failed') AND ts > ?"
    conn = request.state.db
    total = conn.execute(q, (since,)).fetchone()["c"]
    mine = conn.execute(q + " AND json_extract(detail, '$.ip') = ?", (since, _ip(request))).fetchone()["c"]
    if mine >= FAIL_LIMIT_PER_IP or total >= FAIL_LIMIT_TOTAL:
        raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")




@router.post("/register/options")
async def register_options(request: Request):
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                          ResidentKeyRequirement, UserVerificationRequirement)

    conn = request.state.db
    _check_rate(request)
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(400, "Malformed registration request.")
    invite = _valid_invite(conn, str(body.get("code", "")))
    if not invite:
        _failed(request, "unknown", "register_failed")
        raise HTTPException(403, "This invite code is invalid or has expired.")
    user = conn.execute("SELECT * FROM users WHERE name = ?", (invite["user_name"],)).fetchone()
    user_handle = hashlib.sha256(f"fd-user:{invite['user_name']}".encode()).digest()
    existing = []
    if user:
        existing = [
            PublicKeyCredentialDescriptor(id=r["credential_id"])
            for r in conn.execute("SELECT credential_id FROM credentials WHERE user_id = ?", (user["id"],))
        ]
    options = generate_registration_options(
        rp_id=rp_id(),
        rp_name=app_name(),
        user_name=invite["user_name"],
        user_id=user_handle,
        exclude_credentials=existing,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    _store_challenge(request, "reg", options.challenge, invite["code_hash"])
    return JSONResponse(json.loads(options_to_json(options)))


@router.post("/register/verify")
async def register_verify(request: Request):
    from webauthn import verify_registration_response
    from webauthn.helpers import base64url_to_bytes

    conn = request.state.db
    _check_rate(request)
    challenge = _take_challenge(request, "reg")
    invite = None
    if challenge:
        invite = conn.execute(
            "SELECT * FROM invites WHERE code_hash = ? AND used = 0 AND expires_at >= ?",
            (challenge["invite_hash"], now()),
        ).fetchone()
    if not challenge or not invite:
        raise HTTPException(403, "Registration expired. Open the invite link again.")
    try:
        verified = verify_registration_response(
            credential=(await request.body()).decode("utf-8", "replace"),  # the library takes text, not bytes
            expected_challenge=base64url_to_bytes(challenge["challenge"]),
            expected_origin=origin(),
            expected_rp_id=rp_id(),
            require_user_verification=True,
        )
    except Exception:  # the library raises several error types
        _failed(request, invite["user_name"], "register_failed")
        raise HTTPException(400, "The passkey could not be verified. Open the invite link and try again.")
    with transaction(conn):
        # A new person starts in the language shown to them; someone adding a passkey keeps theirs.
        language = i18n.visitor_lang(request)
        existed = conn.execute("SELECT 1 FROM users WHERE name = ?", (invite["user_name"],)).fetchone()
        # Two invitations may be out at once; the limit holds when they are used, too.
        if not existed and conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] >= MAX_USERS:
            raise HTTPException(403, "This invite code is invalid or has expired.")
        conn.execute("INSERT OR IGNORE INTO users (id, name, created_at, language) VALUES (new_id(), ?, ?, ?)",
                     (invite["user_name"], now(), language))
        user = conn.execute("SELECT * FROM users WHERE name = ?", (invite["user_name"],)).fetchone()
        passkey = conn.execute(
            "INSERT INTO credentials (id, user_id, credential_id, public_key, sign_count, created_at, label) VALUES (new_id(), ?, ?, ?, ?, ?, ?)",
            (user["id"], verified.credential_id, verified.credential_public_key, verified.sign_count, now(),
             device_label(request.headers.get("user-agent", ""))),
        ).lastrowid
        conn.execute("UPDATE invites SET used = 1 WHERE code_hash = ?", (invite["code_hash"],))
        audit(conn, user["name"], "passkey_registered", {"ip": _ip(request)})
        if existed:
            set_setting(conn, f"passkey_added_notice:{user['id']}", now()[:10])
    _start_session(request, user, passkey)
    if existed:
        alerts.ping("A new passkey was added")
    return {"ok": True}


@router.post("/login/options")
async def login_options(request: Request):
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import UserVerificationRequirement

    _check_rate(request)
    options = generate_authentication_options(
        rp_id=rp_id(), user_verification=UserVerificationRequirement.REQUIRED
    )
    _store_challenge(request, "auth", options.challenge)
    return JSONResponse(json.loads(options_to_json(options)))


@router.post("/login/verify")
async def login_verify(request: Request):
    from webauthn import verify_authentication_response
    from webauthn.helpers import base64url_to_bytes

    conn = request.state.db
    _check_rate(request)
    challenge = _take_challenge(request, "auth")
    raw = await request.body()
    try:
        cred_id = base64url_to_bytes(json.loads(raw)["rawId"])
    except Exception:
        _failed(request, "unknown", "login_failed")
        raise HTTPException(400, "Malformed sign-in response.")
    row = conn.execute(
        "SELECT c.*, u.name FROM credentials c JOIN users u ON u.id = c.user_id WHERE c.credential_id = ?",
        (cred_id,),
    ).fetchone()
    if not challenge or not row:
        _failed(request, "unknown", "login_failed")
        raise HTTPException(403, "Sign-in failed.")
    try:
        verified = verify_authentication_response(
            credential=raw.decode("utf-8"),
            expected_challenge=base64url_to_bytes(challenge["challenge"]),
            expected_rp_id=rp_id(),
            expected_origin=origin(),
            credential_public_key=row["public_key"],
            credential_current_sign_count=row["sign_count"],
            require_user_verification=True,
        )
    except Exception:
        _failed(request, row["name"], "login_failed")
        raise HTTPException(403, "Sign-in failed.")
    with transaction(conn):
        conn.execute("UPDATE credentials SET sign_count = ?, last_used_at = ? WHERE id = ?",
                     (verified.new_sign_count, now(), row["id"]))
        audit(conn, row["name"], "login", {"ip": _ip(request)})
    _start_session(request, {"id": row["user_id"], "name": row["name"]}, row["id"])
    return {"ok": True}


@router.post("/logout")
async def logout(request: Request):
    user = session_user(request)
    token = request.session.get("sid")
    request.session.clear()
    with transaction(request.state.db):
        if token:
            request.state.db.execute("DELETE FROM login_sessions WHERE token_hash = ?", (_hash(token),))
        if user:  # anyone can call this; a signed-out visitor mustn't fill the log
            audit(request.state.db, user["name"], "logout")
    return JSONResponse({"ok": True})


def _start_session(request: Request, user, credential_id: int | None = None) -> None:
    """A fresh random token per sign-in (no fixation); it expires after SESSION_HOURS
    however active the session is."""
    conn = request.state.db
    token = secrets.token_urlsafe(32)
    with transaction(conn):
        conn.execute("DELETE FROM login_sessions WHERE expires_at < ?", (now(),))
        conn.execute(
            "INSERT INTO login_sessions (token_hash, user_id, created_at, expires_at, credential_id) VALUES (?, ?, ?, ?, ?)",
            (_hash(token), user["id"], now(), _in(SESSION_HOURS * 60), credential_id),
        )
    request.session.clear()
    request.session["sid"] = token


def session_user(request: Request) -> dict | None:
    token = request.session.get("sid")
    if not token:
        return None
    row = request.state.db.execute(
        "SELECT u.id, u.name, u.language FROM login_sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at >= ?",
        (_hash(token), now()),
    ).fetchone()
    return {"id": row["id"], "name": row["name"], "language": row["language"]} if row else None


def current_passkey(request: Request) -> int | None:
    """Which of the person's passkeys started this sign-in (None for one from before it was recorded)."""
    row = request.state.db.execute(
        "SELECT credential_id FROM login_sessions WHERE token_hash = ?", (_hash(request.session.get("sid") or ""),)
    ).fetchone()
    return row["credential_id"] if row else None


def fresh_sign_in(request: Request) -> bool:
    row = request.state.db.execute(
        "SELECT created_at FROM login_sessions WHERE token_hash = ?", (_hash(request.session.get("sid") or ""),)
    ).fetchone()
    return bool(row) and row["created_at"] > _in(-FRESH_MINUTES)


def _ip(request: Request) -> str:
    if not request.client:
        return ""
    # Keyed hash: the same address still counts toward the rate limit, but no address is stored.
    key = request.app.state.secret_key.encode()
    return hmac.new(key, request.client.host.encode(), hashlib.sha256).hexdigest()[:16]
