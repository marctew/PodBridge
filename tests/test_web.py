"""Login, CSRF, Settings page and /healthz."""

from __future__ import annotations

from conftest import csrf_from, login

from podbridge.auth import MAX_FAILURES
from podbridge.views import normalise_patreon_cookie


def test_pages_require_login(client):
    for path in ("/", "/settings"):
        response = client.get(path)
        assert response.status_code == 302
        assert "/login" in response.headers["Location"]


def test_healthz_is_public_and_reveals_nothing(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {
        "ok": True, "busy": [], "status": "ok", "patreon_session_valid": None, "pocketcasts_session_valid": None,
        "youtube_session_valid": None,
    }


def test_healthz_says_when_a_sync_is_running(client):
    from podbridge.sync import _lock
    with _lock:
        assert client.get("/healthz").get_json()["busy"] == ["sync"]
    assert client.get("/healthz").get_json()["busy"] == []


def test_wrong_password_rejected(client):
    assert login(client, "nope").status_code == 401
    assert client.get("/").status_code == 302


def test_login_redirects_to_next_but_not_offsite(client):
    token = csrf_from(client.get("/login"))
    response = client.post("/login?next=//evil.example/x", data={"password": "correct horse battery staple",
                                                                   "csrf_token": token})
    assert response.headers["Location"] == "/"


def test_lockout_after_repeated_failures(client):
    for _ in range(MAX_FAILURES):
        login(client, "wrong")
    assert login(client).status_code == 429


def test_post_without_csrf_is_rejected(authed):
    assert authed.post("/settings", data={"sync_interval_minutes": "15"}).status_code == 400


def test_logout(authed):
    token = csrf_from(authed.get("/"))
    authed.post("/logout", data={"csrf_token": token})
    assert authed.get("/").status_code == 302


def save(client, **fields):
    token = csrf_from(client.get("/settings"))
    data = {"csrf_token": token, "sync_interval_minutes": "15", "dry_run": "1", **fields}
    return client.post("/settings", data=data, follow_redirects=True)


def test_secrets_are_write_only(authed):
    page = save(authed, patreon_session_id="session_id=super-secret-cookie; Path=/",
                pocketcasts_email="me@example.com", pocketcasts_password="pc-password-123")
    html = page.get_data(as_text=True)
    assert "Settings saved." in html
    for secret in ("super-secret-cookie", "me@example.com", "pc-password-123"):
        assert secret not in html
    assert "Set: leave blank to keep" in html
    assert "Not verified" in html  # both services now configured but unverified


def test_blank_secret_keeps_existing_and_clear_removes(authed, app):
    save(authed, patreon_session_id="cookie-one")
    save(authed)  # blank field: unchanged
    with app.app_context():
        from podbridge.settings_store import get_store
        assert get_store().get_secret("patreon_session_id") == "cookie-one"
    save(authed, clear_patreon_session_id="1")
    with app.app_context():
        from podbridge.settings_store import get_store
        assert get_store().get_secret("patreon_session_id") is None


def test_interval_validation_and_dry_run_toggle(authed, app):
    html = save(authed, sync_interval_minutes="1").get_data(as_text=True)
    assert "between 5 and 1440" in html
    token = csrf_from(authed.get("/settings"))
    authed.post("/settings", data={"csrf_token": token, "sync_interval_minutes": "30"})
    with app.app_context():
        from podbridge.settings_store import get_store
        store = get_store()
        assert store.get_int("sync_interval_minutes") == 30
        assert store.get_bool("dry_run") is False


def test_settings_have_no_webhook_field(authed):
    assert "alert_webhook_url" not in authed.get("/settings").get_data(as_text=True)


def test_stylesheet_url_is_versioned(client):
    import re
    html = client.get("/login").get_data(as_text=True)
    assert re.search(r'href="/static/style\.css\?v=\d+"', html)  # the file's mtime (du_flask)


def test_dashboard_renders(authed):
    html = authed.get("/").get_data(as_text=True)
    assert "Dry run is on" in html
    assert "Enabled sources" in html


def test_normalise_patreon_cookie():
    assert normalise_patreon_cookie("abc") == "abc"
    assert normalise_patreon_cookie(" session_id=abc; Path=/ ") == "abc"
    assert normalise_patreon_cookie("SESSION_ID=abc;") == "abc"


def test_csrf_token_can_come_as_a_header(authed):
    """The Design system card posts JSON, so it sends the token as X-CSRF-Token."""
    token = csrf_from(authed.get("/settings"))
    assert authed.post("/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 400
    assert authed.post("/logout", headers={"X-CSRF-Token": token}).status_code == 302


def test_filter_tabs_scroll_in_their_own_box_on_phones():
    """Matching's tabs were an inline block with no width limit, so at 375px they made the whole page scroll sideways."""
    import re
    from pathlib import Path

    css = (Path(__file__).parent.parent / "podbridge" / "static" / "style.css").read_text(encoding="utf-8")
    phone = css.split("/* Touch-sized controls", 1)[1]
    rule = re.search(r"\n  \.tabs \{([^}]*)\}", phone).group(1)
    assert "overflow-x: auto" in rule and "max-width: calc(100% + .75rem)" in rule
