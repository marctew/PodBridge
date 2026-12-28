"""The password, to APP-STANDARD 4 (sso-rollout/podbridge.md part A): a hash and a generation in the
database, seeded once from APP_PASSWORD, changed in Settings or with `python -m podbridge set-password`."""

from __future__ import annotations

import dataclasses
import io
import re
import sqlite3

import pytest

from podbridge import __main__ as cli
from podbridge import auth, create_app
from podbridge.db import MIGRATIONS_DIR, connect, migrate

from conftest import PASSWORD, csrf_from, login
from test_api import bearer, make_token

NEW_PASSWORD = "a much longer new password"


def auth_row(app):
    conn = sqlite3.connect(app.config["PODBRIDGE"].database_path)
    try:
        return conn.execute("SELECT password_hash, gen, sso_subs FROM auth WHERE id = 1").fetchone()
    finally:
        conn.close()


def change(client, current=PASSWORD, new=NEW_PASSWORD, confirm=None):
    token = csrf_from(client.get("/settings"))
    return client.post("/settings/password", data={
        "csrf_token": token, "current": current, "new": new, "confirm": new if confirm is None else confirm})


def flashes(client, path="/settings"):
    return client.get(path).get_data(as_text=True)


# --- the bootstrap ---

def test_bootstrap_stores_a_hash_never_the_password(app):
    password_hash, gen, subs = auth_row(app)
    assert password_hash and password_hash != PASSWORD and auth.check_password_hash(password_hash, PASSWORD)
    assert gen == 1 and subs == "[]"
    raw = app.config["PODBRIDGE"].database_path.read_bytes()
    for suffix in ("-wal", "-shm"):
        extra = app.config["PODBRIDGE"].database_path.with_name(app.config["PODBRIDGE"].database_path.name + suffix)
        if extra.exists():
            raw += extra.read_bytes()
    assert PASSWORD.encode() not in raw


def test_app_password_is_ignored_once_a_hash_exists(app, config, authed):
    assert change(authed).status_code == 302
    again = create_app(config)               # a restart, APP_PASSWORD still the old one
    client = again.test_client()
    assert login(client, PASSWORD).status_code == 401
    assert login(client, NEW_PASSWORD).status_code == 302
    assert auth_row(again)[1] == 2


def test_a_restart_keeps_the_generation_and_the_session(app, config, authed):
    again = create_app(config)
    assert auth_row(again)[1] == 1
    with authed.session_transaction() as s:
        cookie_session = dict(s)
    client = again.test_client()
    with client.session_transaction() as s:
        s.update(cookie_session)
    assert client.get("/settings").status_code == 200


def test_no_hash_and_no_app_password_never_opens(config):
    app = create_app(dataclasses.replace(config, app_password=""))
    client = app.test_client()
    for path in ("/", "/settings", "/login"):
        r = client.get(path)
        assert r.status_code == 302 and r.headers["Location"].endswith("/setup")
    r = client.get("/setup")
    assert r.status_code == 503 and "python -m podbridge set-password" in r.get_data(as_text=True)
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/status").status_code == 401           # the API's own gate, as before


def test_setup_page_goes_to_login_once_a_password_exists(client):
    r = client.get("/setup")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")


# --- signing in ---

def test_sign_in_checks_the_hash_and_carries_the_generation(client):
    assert login(client, "not it").status_code == 401
    assert login(client).status_code == 302
    with client.session_transaction() as s:
        assert s["auth"] is True and s["gen"] == 1 and s["csrf"]


def test_sign_in_makes_a_fresh_session_and_csrf_token(client):
    token = csrf_from(client.get("/login"))
    client.post("/login", data={"password": PASSWORD, "csrf_token": token})
    with client.session_transaction() as s:
        assert s["csrf"] != token


def test_a_session_from_before_the_generation_is_signed_out(client):
    # What a cookie from the old login looks like: auth, but no gen.
    login(client)
    with client.session_transaction() as s:
        del s["gen"]
    r = client.get("/settings")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    with client.session_transaction() as s:
        assert "auth" not in s


def test_signed_out_body_on_the_login_page_for_a_stale_session(client):
    login(client)
    with client.session_transaction() as s:
        s["gen"] = 99
    assert 'signed-out"' in client.get("/login").get_data(as_text=True)


# --- changing it ---

def test_change_signs_other_sessions_out_and_keeps_this_one(app, authed):
    other = app.test_client()
    assert login(other).status_code == 302
    assert other.get("/settings").status_code == 200

    r = change(authed)
    assert r.status_code == 302 and r.headers["Location"].endswith("/settings#password")
    assert "Every other device has been signed out" in flashes(authed)
    assert authed.get("/settings").status_code == 200              # this one carries on
    r = other.get("/settings")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert auth_row(app)[1] == 2
    assert login(other, PASSWORD).status_code == 401
    assert login(other, NEW_PASSWORD).status_code == 302


@pytest.mark.parametrize("current, new, confirm, message", [
    ("wrong password!!", NEW_PASSWORD, None, "current password isn"),
    (PASSWORD, NEW_PASSWORD, "something else entirely", "don't match"),
    (PASSWORD, "short", None, "at least 12 characters"),
    (PASSWORD, " leading space pw", None, "start or end with a space"),
])
def test_change_refused(app, authed, current, new, confirm, message):
    r = change(authed, current, new, confirm)
    assert r.status_code == 302
    assert message in flashes(authed).replace("&#39;", "'")
    assert auth_row(app)[1] == 1
    assert auth.check_password_hash(auth_row(app)[0], PASSWORD)


def test_change_needs_csrf_and_a_session(app, authed):
    assert authed.post("/settings/password", data={
        "current": PASSWORD, "new": NEW_PASSWORD, "confirm": NEW_PASSWORD}).status_code == 400
    anon = app.test_client()
    token = csrf_from(anon.get("/login"))
    r = anon.post("/settings/password", data={
        "csrf_token": token, "current": PASSWORD, "new": NEW_PASSWORD, "confirm": NEW_PASSWORD})
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert auth_row(app)[1] == 1


def test_settings_has_the_password_card(authed):
    html = authed.get("/settings").get_data(as_text=True)
    assert 'id="password"' in html and 'action="/settings/password"' in html
    assert html.index('id="backup"') < html.index('id="password"')


def test_change_keeps_the_pocket_id_links(app, authed):
    conn = connect(app.config["PODBRIDGE"].database_path)
    with conn:
        conn.execute("""UPDATE auth SET sso_subs = '["sub-1"]'""")
    conn.close()
    change(authed)
    assert auth_row(app)[2] == '["sub-1"]'


# --- the lockout, unchanged ---

def test_lockout_unchanged(client):
    for _ in range(auth.MAX_FAILURES):
        assert login(client, "wrong").status_code == 401
    r = login(client, PASSWORD)
    assert r.status_code == 429 and "Too many wrong passwords. Try again in 15 minutes." in r.get_data(as_text=True)


# --- /api/v1/ and /display/ unchanged ---

def test_api_and_display_follow_the_generation_and_keep_tokens(app, authed):
    read = make_token(authed)
    other = app.test_client()
    login(other)
    assert other.get("/api/v1/status").status_code == 200
    change(authed)
    assert other.get("/api/v1/status").status_code == 401           # signed out by the change
    assert authed.get("/api/v1/status").status_code == 200
    anon = app.test_client()
    assert anon.get("/api/v1/status", headers=bearer(read)).status_code == 200
    assert anon.get(f"/display/continue-watching?token={read}").status_code == 200
    assert anon.get("/display/continue-watching").status_code == 401


# --- the command line ---

def test_set_password_command(app, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_PATH", str(app.config["PODBRIDGE"].database_path))
    answers = iter([NEW_PASSWORD, NEW_PASSWORD])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: next(answers))
    assert cli.main(["podbridge", "set-password"]) == 0
    assert "Every signed-in session is signed out" in capsys.readouterr().out
    assert auth_row(app)[1] == 2 and auth.check_password_hash(auth_row(app)[0], NEW_PASSWORD)

    answers = iter(["short", "short"])
    assert cli.main(["podbridge", "set-password"]) == 1
    answers = iter([NEW_PASSWORD, "different again!!"])
    assert cli.main(["podbridge", "set-password"]) == 1
    assert auth_row(app)[1] == 2


def test_set_password_command_on_a_new_database(tmp_path, config, monkeypatch):
    path = tmp_path / "fresh" / "podbridge.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: NEW_PASSWORD)
    assert cli.main(["podbridge", "set-password"]) == 0
    app = create_app(dataclasses.replace(config, app_password="", database_path=path))
    assert login(app.test_client(), NEW_PASSWORD).status_code == 302


# --- the database ---

def test_upgrade_from_before_the_auth_table(tmp_path, config):
    path = tmp_path / "old.db"
    conn = connect(path)
    for sql in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version = int(sql.name.split("_", 1)[0])
        if version > 10:
            break
        conn.executescript(sql.read_text(encoding="utf-8"))
        conn.execute(f"PRAGMA user_version = {version}")
    conn.close()

    app = create_app(dataclasses.replace(config, database_path=path))
    assert auth_row(app)[1] == 1
    assert login(app.test_client()).status_code == 302


def test_restoring_a_backup_keeps_the_live_password(app, authed):
    backup = authed.get("/settings/backup").data                     # made at generation 1, old password
    change(authed)
    token = csrf_from(authed.get("/settings"))
    r = authed.post("/settings/restore", data={"csrf_token": token, "backup": (io.BytesIO(backup), "b.db")},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    assert "Restored" in flashes(authed)                              # still signed in
    assert auth_row(app)[1] == 2
    assert auth.check_password_hash(auth_row(app)[0], NEW_PASSWORD)


def test_hash_check_is_werkzeugs():
    assert re.match(r"^(scrypt|pbkdf2)", auth.generate_password_hash("x" * 12))
