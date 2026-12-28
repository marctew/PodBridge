"""Sign in with Pocket ID (du_auth.py, APP-STANDARD 14): PodBridge's side of it, as a single-password app.

Pocket ID itself is a stub here: design-uniformity's tools/check_du_auth.py runs du_auth against a fake OpenID
provider. These tests cover what PodBridge adds: the `sso_subs` list in the auth row, signing in as the one
owner, Unlink, the generation, the lockout and sign-out, over LAN http and through the tunnel.
"""

from __future__ import annotations

import dataclasses
import re
import sqlite3

import pytest
from flask import redirect

from podbridge import auth, create_app, du_auth
from podbridge.db import connect, migrate

from conftest import PASSWORD

ISSUER = "https://auth.marctew.co.uk"
END = ISSUER + "/api/oidc/end-session"
LAN_CB = "http://192.168.4.69:7330/auth/callback"
TUNNEL_CB = "https://podbridge.marctew.co.uk/auth/callback"
OIDC = {"PODBRIDGE_OIDC_ISSUER": ISSUER, "PODBRIDGE_OIDC_CLIENT_ID": "podbridge",
        "PODBRIDGE_OIDC_CLIENT_SECRET": "secret", "PODBRIDGE_OIDC_REDIRECTS": f"{TUNNEL_CB} {LAN_CB}"}

# LAN http (192.168.4.69:7330), and the tunnel: cloudflared sends HTTPS on, the public host and the phone's address.
WAYS = {
    "lan": {"base_url": "http://192.168.4.69:7330", "environ_base": {"REMOTE_ADDR": "192.168.4.9"}},
    "tunnel": {"base_url": "http://127.0.0.1:7330", "environ_base": {"REMOTE_ADDR": "192.168.4.122"},
               "headers": {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "podbridge.marctew.co.uk",
                           "CF-Connecting-IP": "203.0.113.7"}},
}
ADDR = {"lan": "192.168.4.9", "tunnel": "203.0.113.7"}
NEW_PASSWORD = "another good password"


class StubPocketID:
    """Stands in for Authlib's client: whoever 'signs in' at Pocket ID is self.sub."""

    def __init__(self):
        self.sub = None
        self.fail = None
        self.redirect_uri = None

    def authorize_redirect(self, redirect_uri):
        self.redirect_uri = redirect_uri
        return redirect(ISSUER + "/authorize?state=s")

    def authorize_access_token(self):
        if self.fail:
            raise self.fail
        return {"userinfo": {"sub": self.sub}}

    def load_server_metadata(self):
        return {"end_session_endpoint": END}


@pytest.fixture(autouse=True)
def no_oidc_env(monkeypatch):
    for key in OIDC:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def pocket(monkeypatch):
    stub = StubPocketID()
    monkeypatch.setattr(du_auth._SSO, "client", lambda self: stub)
    return stub


@pytest.fixture
def sso_app(app, pocket):
    """conftest's app, with Pocket ID set up as pocketid_inbox.py does."""
    app.config.update(OIDC)
    return app


class Way:
    """A browser on one way in (LAN or tunnel), with its CSRF token to hand."""

    def __init__(self, app, way="lan"):
        self.c = app.test_client()
        self.k = WAYS[way]

    def get(self, url):
        return self.c.get(url, **self.k)

    def token(self):
        m = re.search(r'name="csrf_token" value="([^"]+)"', self.get("/login").get_data(as_text=True))
        return m.group(1) if m else self.session().get("csrf", "")

    def post(self, url, data=None, csrf=True):
        data = dict(data or {})
        if csrf:
            data.setdefault("csrf_token", self.token())
        return self.c.post(url, data=data, **self.k)

    def password(self, pw=PASSWORD):
        return self.post("/login", {"password": pw})

    def session(self):
        with self.c.session_transaction(**self.k) as s:
            return dict(s)


def pocket_sign_in(w, pocket, sub):
    """The login page's button, Pocket ID saying it's `sub`, and the callback."""
    pocket.sub = sub
    r = w.post("/auth/sso", {"next": "/"})
    assert r.status_code == 302 and r.headers["Location"].startswith(ISSUER + "/authorize"), r.headers.get("Location")
    return w.get("/auth/callback?code=c&state=s")


def link(w, pocket, sub):
    pocket.sub = sub
    r = w.post("/auth/sso/link", {"next": "/settings#sso"})
    assert r.status_code == 302 and r.headers["Location"].startswith(ISSUER + "/authorize")
    return w.get("/auth/callback?code=c&state=s")


def signed_in(w):
    return w.get("/").status_code == 200


def db(app):
    conn = sqlite3.connect(app.config["PODBRIDGE"].database_path)
    conn.row_factory = sqlite3.Row
    return conn


def subs(app):
    conn = db(app)
    try:
        return auth.sso_subs(conn)
    finally:
        conn.close()


def gen(app):
    conn = db(app)
    try:
        return conn.execute("SELECT gen FROM auth").fetchone()[0]
    finally:
        conn.close()


def add_sub(app, sub):
    conn = connect(app.config["PODBRIDGE"].database_path)
    try:
        auth.add_sso_sub(conn, sub)
    finally:
        conn.close()


def failures(app):
    return app.extensions["login_lockout"]._failed


# ---- SSO off -----------------------------------------------------------------------------------

def test_off_without_the_settings(app):
    w = Way(app)
    page = w.get("/login").get_data(as_text=True)
    assert "Pocket ID" not in page and '<button type="submit" class="btn btn-primary">Sign in</button>' in page
    w.password()
    settings = w.get("/settings").get_data(as_text=True)
    assert "Pocket ID" not in settings and 'id="sso"' not in settings
    # /auth/sso refuses: back to the login page, nowhere near Pocket ID
    raw = Way(app)
    r = raw.post("/auth/sso")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    # and sign out goes to the login page as before
    r = w.post("/logout")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")


def test_the_csp_lets_the_sign_in_button_reach_pocket_id(sso_app):
    """Browsers hold a form's redirect to form-action too: with 'self' alone the button silently does nothing."""
    policy = Way(sso_app).get("/login").headers["Content-Security-Policy"]
    assert re.search(r"form-action 'self' https://[a-z.]+(;|$)", policy)


# ---- SSO on: the login page and Settings ----------------------------------------------------------

@pytest.mark.parametrize("way", WAYS)
def test_login_page_offers_pocket_id_and_still_the_password(sso_app, way):
    page = Way(sso_app, way).get("/login").get_data(as_text=True)
    assert "Sign in with Pocket ID" in page and 'name="password"' in page
    assert '<button type="submit" class="btn btn-ghost">Sign in</button>' in page
    assert page.index("Sign in with Pocket ID") < page.index('name="password"')
    # its own form, not inside the password one
    assert page.index('action="/auth/sso"') < page.index("</form>") < page.index('name="password"')


def test_login_page_carries_next_to_the_button(sso_app):
    page = Way(sso_app).get("/login?next=/library").get_data(as_text=True)
    assert 'name="next" value="/library"' in page


def test_settings_card_has_link_then_unlink_and_no_password_switch(sso_app, pocket):
    w = Way(sso_app)
    w.password()
    page = w.get("/settings").get_data(as_text=True)
    assert 'id="sso"' in page and "Link Pocket ID" in page
    assert page.index('id="password"') < page.index('id="sso"') < page.index("API tokens")
    link(w, pocket, "sub-marc")
    page = w.get("/settings").get_data(as_text=True)
    assert "Linked. Next time, sign in with Pocket ID." in page and "Linked to Pocket ID." in page
    assert 'action="/settings/sso/unlink"' in page and "data-confirm=" in page
    assert "Only sign in with Pocket ID" not in page


# ---- linking and signing in ----------------------------------------------------------------------

@pytest.mark.parametrize("way", WAYS)
def test_link_sign_out_then_sign_in_with_pocket_id(sso_app, pocket, way):
    w = Way(sso_app, way)
    w.password()
    r = link(w, pocket, "sub-marc")
    assert r.headers["Location"].endswith("/settings#sso")
    assert pocket.redirect_uri == {"lan": LAN_CB, "tunnel": TUNNEL_CB}[way]   # the one registered for this address
    assert subs(sso_app) == ["sub-marc"]
    w.post("/logout")
    assert not signed_in(w)

    fresh = Way(sso_app, way)
    fresh.get("/login")
    with fresh.c.session_transaction(**fresh.k) as s:
        s["leftover"] = "from before"
        s["csrf"] = "old-token"
    r = pocket_sign_in(fresh, pocket, "sub-marc")
    assert r.status_code == 302 and r.headers["Location"] == "/"
    assert signed_in(fresh)
    s = fresh.session()
    assert "leftover" not in s                                          # a new session
    assert s["auth"] is True and s["gen"] == gen(sso_app)
    assert s["csrf"] and s["csrf"] != "old-token" and s[du_auth.VIA] is True
    # the session works for writes too (CSRF)
    assert fresh.post("/settings/sso/unlink").status_code == 302 and subs(sso_app) == []


def test_sso_start_goes_through_the_csrf_check(sso_app, pocket):
    # _require_login checks CSRF on every POST before the open endpoints: the button's token gets through,
    # a missing one doesn't reach Pocket ID.
    w = Way(sso_app)
    w.get("/login")
    r = w.post("/auth/sso", {"next": "/"}, csrf=False)
    assert r.status_code == 400 and pocket.redirect_uri is None
    r = w.post("/auth/sso", {"next": "/"})
    assert r.status_code == 302 and r.headers["Location"].startswith(ISSUER)


def test_linking_twice_is_fine_and_two_people_both_sign_in(sso_app, pocket):
    w = Way(sso_app)
    w.password()
    link(w, pocket, "sub-marc")
    link(w, pocket, "sub-marc")
    assert "already linked to you" in w.get("/settings").get_data(as_text=True)
    link(w, pocket, "sub-sarah")
    assert subs(sso_app) == ["sub-marc", "sub-sarah"]
    for sub in ("sub-marc", "sub-sarah"):
        fresh = Way(sso_app)
        assert pocket_sign_in(fresh, pocket, sub).headers["Location"] == "/"
        assert signed_in(fresh)


def test_an_unlinked_pocket_id_account_gets_no_session(sso_app, pocket):
    w = Way(sso_app)
    r = pocket_sign_in(w, pocket, "sub-nobody")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert not signed_in(w) and not w.session().get("auth")
    page = w.get("/login").get_data(as_text=True).replace("&#39;", "'")
    assert "isn't linked to anyone in PodBridge yet" in page


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("answer", ["refused", "cancelled", "error"])
def test_a_refused_or_cancelled_answer_signs_no_one_in_and_isnt_a_wrong_password(sso_app, pocket, way, answer):
    add_sub(sso_app, "sub-marc")
    w = Way(sso_app, way)
    pocket.sub = "sub-marc"
    w.post("/auth/sso", {"next": "/"})
    if answer == "refused":
        pocket.fail = ValueError("bad signature")
        r = w.get("/auth/callback?code=c&state=s")
    elif answer == "cancelled":
        r = w.get("/auth/callback?error=access_denied&state=s")
    else:
        r = w.get("/auth/callback?error=server_error&state=s")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert not signed_in(w)
    assert not failures(sso_app).get(ADDR[way])


def test_pocket_id_attempts_dont_count_towards_the_lockout_but_passwords_still_do(sso_app, pocket):
    w = Way(sso_app)
    for _ in range(auth.MAX_FAILURES + 2):
        pocket_sign_in(w, pocket, "sub-nobody")
    assert not failures(sso_app).get("192.168.4.9")
    assert w.password("wrong password here").status_code == 401
    assert len(failures(sso_app)["192.168.4.9"]) == 1
    assert w.password().status_code == 302                          # not locked out


def test_unlink_signs_neither_in_any_more(sso_app, pocket):
    add_sub(sso_app, "sub-marc")
    add_sub(sso_app, "sub-sarah")
    w = Way(sso_app)
    w.password()
    r = w.post("/settings/sso/unlink")
    assert r.status_code == 302 and r.headers["Location"].endswith("/settings#sso")
    assert subs(sso_app) == []
    assert "Pocket ID unlinked." in w.get("/settings").get_data(as_text=True)
    for sub in ("sub-marc", "sub-sarah"):
        fresh = Way(sso_app)
        pocket_sign_in(fresh, pocket, sub)
        assert not signed_in(fresh)
    assert signed_in(w)                                             # the password still works


def test_unlink_needs_a_session_and_the_csrf_token(sso_app):
    add_sub(sso_app, "sub-marc")
    stranger = Way(sso_app)
    stranger.post("/settings/sso/unlink")                           # has a token, no session
    w = Way(sso_app)
    w.password()
    assert w.post("/settings/sso/unlink", csrf=False).status_code == 400
    assert subs(sso_app) == ["sub-marc"]


# ---- the password and its generation -------------------------------------------------------------

def test_changing_the_password_signs_out_a_pocket_id_session_and_keeps_the_links(sso_app, pocket):
    add_sub(sso_app, "sub-marc")
    phone = Way(sso_app, "tunnel")
    pocket_sign_in(phone, pocket, "sub-marc")
    assert signed_in(phone)
    pc = Way(sso_app)
    pc.password()
    pc.post("/settings/password", {"current": PASSWORD, "new": NEW_PASSWORD, "confirm": NEW_PASSWORD})
    assert signed_in(pc) and not signed_in(phone)
    assert subs(sso_app) == ["sub-marc"]
    assert pocket_sign_in(Way(sso_app, "tunnel"), pocket, "sub-marc").headers["Location"] == "/"


def test_no_password_means_pocket_id_signs_no_one_in(config, pocket):
    # A PodBridge waiting for setup with a link somehow left behind.
    path = config.database_path
    conn = connect(path)
    migrate(conn)
    with conn:
        conn.execute("""UPDATE auth SET sso_subs = '["sub-marc"]'""")
    conn.close()
    app = create_app(dataclasses.replace(config, app_password=""))
    app.config.update(OIDC, TESTING=True)
    with app.test_request_context():
        assert auth.find("sub-marc") is None
    w = Way(app)
    assert w.get("/login").headers["Location"].endswith("/setup")   # no login page, so no button
    assert "Pocket ID" not in w.get("/setup").get_data(as_text=True)
    with w.c.session_transaction(**w.k) as s:
        s["csrf"] = "t"
    pocket.sub = "sub-marc"
    r = w.post("/auth/sso", {"csrf_token": "t", "next": "/"}, csrf=False)
    assert r.headers["Location"].startswith(ISSUER)                 # Pocket ID says who it is...
    r = w.get("/auth/callback?code=c&state=s")
    assert r.headers["Location"].endswith("/login")                 # ...but that isn't anyone yet
    assert w.get("/").headers["Location"].endswith("/setup")
    assert not w.session().get("auth")


def test_find_is_the_owner_only_when_linked_and_a_password_is_set(sso_app):
    with sso_app.test_request_context():
        assert auth.find("sub-marc") is None
        assert auth.link(auth.OWNER, "sub-marc") is None and auth.sso_subs() == ["sub-marc"]
        assert auth.find("sub-marc") == auth.OWNER == {"id": "owner", "name": "PodBridge"}
        assert auth.find("sub-other") is None


# ---- sign out ------------------------------------------------------------------------------------

@pytest.mark.parametrize("way", WAYS)
def test_sign_out_after_pocket_id_ends_its_session_too(sso_app, pocket, way):
    add_sub(sso_app, "sub-marc")
    w = Way(sso_app, way)
    pocket_sign_in(w, pocket, "sub-marc")
    r = w.post("/logout")
    login = {"lan": "http%3A%2F%2F192.168.4.69%3A7330%2Flogin",
             "tunnel": "https%3A%2F%2Fpodbridge.marctew.co.uk%2Flogin"}[way]
    assert r.status_code == 302 and r.headers["Location"].startswith(END + "?")
    assert "client_id=podbridge" in r.headers["Location"]
    assert "post_logout_redirect_uri=" + login in r.headers["Location"]
    assert not signed_in(w)


def test_sign_out_after_a_password_goes_to_the_login_page(sso_app):
    w = Way(sso_app)
    w.password()
    r = w.post("/logout")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")


# ---- what has its own authorisation is untouched -------------------------------------------------

def test_api_and_display_work_as_before_with_sso_on(sso_app):
    from test_api import bearer, make_token
    from conftest import login
    client = sso_app.test_client()
    login(client)
    read = make_token(client)
    raw = sso_app.test_client()
    assert raw.get("/api/v1/status", headers=bearer(read)).status_code == 200
    assert raw.get("/api/v1/status").status_code == 401
    assert raw.get(f"/display/continue-watching?token={read}").status_code == 200
    assert raw.get("/healthz").status_code == 200


# ---- the app's own safe_next and csrf_ok hold (APP-STANDARD 14, DU v1.31) --------------------------

@pytest.mark.parametrize("target", ["/\t/evil.example", "/\n/x", "//evil", "https://evil", "/\\evil", "evil", ""])
def test_safe_next_refuses_anything_off_the_site(app, target):
    with app.test_request_context():
        assert auth.safe_next(target) == "/"


def test_safe_next_keeps_a_path_on_the_site(app):
    with app.test_request_context():
        assert auth.safe_next("/library?x=1") == "/library?x=1"


@pytest.mark.parametrize("target", ["/\t/evil.example", "/\n/x", "//evil", "https://evil"])
def test_the_password_login_goes_home_for_a_bad_next(app, target):
    w = Way(app)
    r = w.c.post("/login", query_string={"next": target}, data={"password": PASSWORD, "csrf_token": w.token()},
                 **w.k)
    assert r.status_code == 302 and r.headers["Location"] == "/"


def test_a_non_ascii_csrf_token_is_refused_not_a_500(sso_app):
    w = Way(sso_app)
    w.get("/login")
    r = w.c.post("/login", data={"password": PASSWORD, "csrf_token": "tökén"}, **w.k)
    assert r.status_code == 400
    r = w.c.post("/auth/sso", data={"csrf_token": "tökén"}, **w.k)
    assert r.status_code == 400
    with sso_app.test_request_context("/", method="POST", data={"csrf_token": "tökén"}):
        from flask import session
        session["csrf"] = "abc"
        assert auth.csrf_ok() is False
