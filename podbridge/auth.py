"""Single-password login, CSRF tokens and a simple failed-login lockout (Design Uniformity APP-STANDARD 4).

The password is stored only as a hash, in the database's one-row `auth` table, with a generation number
that every signed-in session carries: changing the password (Settings, or `python -m podbridge
set-password`) bumps it, which signs every other session out. On the first start after this was added,
APP_PASSWORD from the env file seeds the hash; after that APP_PASSWORD is ignored. With neither a hash nor
APP_PASSWORD, PodBridge never opens: every page says how to set a password.

Every endpoint requires login except those in PUBLIC_ENDPOINTS. Every POST requires a valid CSRF token,
including the login form.

Sign in with Pocket ID (Design Uniformity APP-STANDARD 14, du_auth.py), when PODBRIDGE_OIDC_* are in
/etc/podbridge.env. PodBridge is a single-password app, so there are no users: the linked Pocket ID subjects
are a list (`sso_subs`, in the auth row), anyone listed signs in as PodBridge's one owner, and the password
always stays. Pocket ID never signs anyone in before a password is set.
"""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
import time
from collections import deque
from urllib.parse import urlsplit

from flask import (
    Blueprint, Flask, abort, current_app, flash, redirect, render_template, request, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from . import du_auth
from .db import connect, get_db, utcnow

bp = Blueprint("auth", __name__)

# du_auth's start checks its own CSRF token (it gets through _check_csrf too: the button sends the token)
# and its callback checks its own state.
PUBLIC_ENDPOINTS = frozenset({"auth.login", "auth.setup_needed", "main.healthz", "static", "main.old_icon"}) \
    | du_auth.OPEN_ENDPOINTS
OWNER = {"id": "owner", "name": "PodBridge"}   # the one person a single-password app has (APP-STANDARD 14)
MAX_FAILURES = 10
FAILURE_WINDOW_SECS = 15 * 60
MIN_LENGTH = 12
SET_PASSWORD_COMMAND = "sudo -u podbridge /opt/podbridge/.venv/bin/python -m podbridge set-password"


# --- the stored password ---

def _row(conn: sqlite3.Connection | None = None) -> sqlite3.Row:
    conn = conn or get_db()
    row = conn.execute("SELECT password_hash, gen, sso_subs FROM auth WHERE id = 1").fetchone()
    if row is None:  # the row is made by migration 0011; a restored backup could only lack it if damaged
        with conn:
            conn.execute("INSERT OR IGNORE INTO auth (id) VALUES (1)")
        row = conn.execute("SELECT password_hash, gen, sso_subs FROM auth WHERE id = 1").fetchone()
    return row


def password_set(conn: sqlite3.Connection | None = None) -> bool:
    return bool(_row(conn)["password_hash"])


def current_gen(conn: sqlite3.Connection | None = None) -> int:
    return int(_row(conn)["gen"])


def check_password(password: str, conn: sqlite3.Connection | None = None) -> bool:
    stored = _row(conn)["password_hash"]
    return bool(stored) and check_password_hash(stored, password)


def check_strength(password: str) -> str | None:
    """None if the password is acceptable, else why not, as a sentence."""
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters; PodBridge is reachable from the internet."
    if password.strip() != password:
        return "The password can't start or end with a space."
    return None


def _store_hash(conn: sqlite3.Connection, password: str) -> int:
    """Store a hash of `password` and bump the generation. The Pocket ID links (sso_subs) stay."""
    with conn:
        conn.execute("UPDATE auth SET password_hash = ?, gen = gen + 1, changed_at = ? WHERE id = 1",
                     (generate_password_hash(password), utcnow()))
    return current_gen(conn)


def set_password(conn: sqlite3.Connection, password: str) -> int:
    """Set or change the password; every existing session is signed out. Returns the new generation."""
    problem = check_strength(password)
    if problem:
        raise ValueError(problem)
    _row(conn)
    return _store_hash(conn, password)


def bootstrap(conn: sqlite3.Connection, app_password: str) -> bool:
    """First start with the hashed store: seed it from APP_PASSWORD (generation 1). Once a hash is stored,
    APP_PASSWORD is ignored. No strength check: it's the password PodBridge already had."""
    if not app_password or password_set(conn):
        return False
    with conn:
        conn.execute("UPDATE auth SET password_hash = ?, gen = 1, changed_at = ? WHERE id = 1 "
                     "AND password_hash IS NULL", (generate_password_hash(app_password), utcnow()))
    return True


def sso_subs(conn: sqlite3.Connection | None = None) -> list[str]:
    """The Pocket ID subjects linked to PodBridge's one owner (APP-STANDARD 14); empty if none."""
    try:
        subs = json.loads(_row(conn)["sso_subs"] or "[]")
    except ValueError:
        return []
    return [s for s in subs if isinstance(s, str)] if isinstance(subs, list) else []


def add_sso_sub(conn: sqlite3.Connection, sub: str) -> None:
    subs = sso_subs(conn)
    if sub not in subs:
        with conn:
            conn.execute("UPDATE auth SET sso_subs = ? WHERE id = 1", (json.dumps(subs + [sub]),))


def clear_sso_subs(conn: sqlite3.Connection) -> None:
    """Unlink every Pocket ID account: how access through Pocket ID is taken away."""
    with conn:
        conn.execute("UPDATE auth SET sso_subs = '[]' WHERE id = 1")


# --- CSRF ---

def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = session["csrf"] = secrets.token_urlsafe(32)
    return token


def _check_csrf() -> None:
    # Forms send it as a field; JSON calls (the Design system card) as the X-CSRF-Token header.
    if not csrf_ok():
        abort(400, "Invalid or missing CSRF token. Reload the page and try again.")


def csrf_ok() -> bool:
    """_check_csrf's verdict without aborting, for du_auth."""
    sent = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
    expected = session.get("csrf", "")
    # Bytes, not str: compare_digest raises TypeError on a non-ASCII str, which was a 500 (DU v1.31).
    return bool(expected) and hmac.compare_digest(str(sent).encode(), str(expected).encode())


def safe_next(target: str | None) -> str:
    """A path on this site, else the dashboard (APP-STANDARD 14, DU v1.31). Browsers and Werkzeug strip tabs
    and newlines, so "/<tab>/evil" would become "//evil": any control character or backslash is refused
    outright, and so is anything with a scheme or a host."""
    home = url_for("main.dashboard")
    if not target or any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in target):
        return home
    try:
        parts = urlsplit(target)
    except ValueError:
        return home
    if parts.scheme or parts.netloc or not target.startswith("/") or target.startswith("//"):
        return home
    return target


# --- the session ---

def signed_in() -> bool:
    """Signed in, at the current generation: a password change signs every other session out."""
    return bool(session.get("auth")) and session.get("gen") == current_gen()


def sign_in(person: dict = OWNER) -> None:
    """What a right password does, and a linked Pocket ID account: a new session, signed in at the current generation, with a new CSRF token."""
    session.clear()
    session.permanent = True
    session["auth"] = True
    session["gen"] = current_gen()
    csrf_token()


# --- lockout ---

def from_tunnel_peer() -> bool:
    """The TCP peer is cloudflared itself (ProxyFix trusts no X-Forwarded-For, so remote_addr is the real peer)."""
    return (request.remote_addr or "") == current_app.config["PODBRIDGE"].tunnel_peer


def client_addr() -> str:
    """Whom to count wrong passwords against (APP-STANDARD 9): the tunnel visitor's CF-Connecting-IP when the
    request came from cloudflared, otherwise the TCP peer. A LAN client sending its own CF-Connecting-IP is still
    counted by its real address, so changing the header doesn't reset the count."""
    if from_tunnel_peer():
        return request.headers.get("CF-Connecting-IP") or request.remote_addr or "unknown"
    return request.remote_addr or "unknown"


def _failures() -> dict[str, deque[float]]:
    return current_app.extensions.setdefault("login_failures", {})


def _recent_failures(ip: str) -> deque[float]:
    attempts = _failures().setdefault(ip, deque())
    cutoff = time.monotonic() - FAILURE_WINDOW_SECS
    while attempts and attempts[0] < cutoff:
        attempts.popleft()
    return attempts


# --- the check on every request ---

def _require_login():
    # /api/v1/ and /display/ have their own gate (du_api: tokens, or the signed-in session with
    # X-CSRF-Token for writes), so the login redirect and the form CSRF check step aside for them.
    if request.path.startswith(("/api/v1/", "/display/")):
        return None
    if request.method == "POST":
        _check_csrf()
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if not password_set():
        return redirect(url_for("auth.setup_needed"))
    if signed_in():
        return None
    session.pop("auth", None)  # an old generation: signed out by a password change
    nxt = request.full_path.rstrip("?") if request.method == "GET" else None
    return redirect(url_for("auth.login", next=nxt))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if not password_set():
        return redirect(url_for("auth.setup_needed"))
    if signed_in():
        return redirect(url_for("main.dashboard"))
    nxt = request.args.get("next")
    if request.method == "GET":
        return render_template("login.html", next=nxt)

    ip = client_addr()
    attempts = _recent_failures(ip)
    if len(attempts) >= MAX_FAILURES:
        return render_template("login.html", next=nxt, error="Too many attempts. Try again in 15 minutes."), 429

    if check_password(request.form.get("password", "")):
        _failures().pop(ip, None)
        sign_in()
        return redirect(safe_next(nxt))

    attempts.append(time.monotonic())
    time.sleep(current_app.config["PODBRIDGE"].login_failure_delay)
    return render_template("login.html", next=nxt, error="Wrong password."), 401


@bp.get("/setup")
def setup_needed():
    if password_set():
        return redirect(url_for("auth.login"))
    return render_template("setup.html", command=SET_PASSWORD_COMMAND), 503


@bp.post("/logout")
def logout():
    # After a Pocket ID sign-in, end Pocket ID's session in this browser too, so the next sign-in asks for a passkey.
    onward = du_auth.end_session_url(url_for("auth.login", _external=True))
    session.clear()
    return redirect(onward or url_for("auth.login"))


@bp.post("/settings/password")
def change_password():
    # Signed in and CSRF-checked by _require_login.
    form = request.form
    back = url_for("main.settings", _anchor="password")
    if not check_password(form.get("current", "")):
        flash("The current password isn't right, so nothing was changed.", "error")
        return redirect(back)
    if form.get("new", "") != form.get("confirm", ""):
        flash("The two new passwords don't match, so nothing was changed.", "error")
        return redirect(back)
    try:
        gen = set_password(get_db(), form.get("new", ""))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(back)
    session["gen"] = gen  # this session carries on; every other one is signed out by the new generation
    current_app.logger.info("password changed")
    flash("Password changed. Every other device has been signed out.", "ok")
    return redirect(back)


@bp.post("/settings/sso/unlink")
def sso_unlink():
    # Signed in and CSRF-checked by _require_login. Unlinks every Pocket ID account: PodBridge has one owner.
    clear_sso_subs(get_db())
    current_app.logger.info("Pocket ID unlinked")
    flash("Pocket ID unlinked.", "ok")
    return redirect(url_for("main.settings", _anchor="sso"))


# --- Pocket ID (du_auth) ---

def current() -> dict | None:
    return OWNER if signed_in() else None


def find(sub: str) -> dict | None:
    """PodBridge's owner if `sub` is linked, but only once a password is set: Pocket ID never opens a
    PodBridge that's waiting for setup."""
    return OWNER if password_set() and sub in sso_subs() else None


def link(person: dict, sub: str) -> None:
    add_sso_sub(get_db(), sub)
    return None


def sso_context() -> dict:
    """What Settings' Pocket ID card needs (partials/sso_card.html)."""
    return {"sso_linked": bool(sso_subs()), "sso_password_off": None,
            "sso_urls": {"unlink": url_for("auth.sso_unlink")}}


def init_app(app: Flask) -> None:
    conn = connect(app.config["PODBRIDGE"].database_path)
    try:
        if bootstrap(conn, app.config["PODBRIDGE"].app_password):
            app.logger.info("Stored a hash of APP_PASSWORD; from now on APP_PASSWORD is ignored")
    finally:
        conn.close()
    app.before_request(_require_login)
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["is_signed_in"] = signed_in
    app.register_blueprint(bp)
    du_auth.init_sso(app, prefix="PODBRIDGE", app_name="PodBridge", find=find, link=link, sign_in=sign_in,
                     current=current, csrf_ok=csrf_ok, login_endpoint="auth.login",
                     settings_endpoint="main.settings", safe_next=safe_next)
