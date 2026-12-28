"""APP-STANDARD 4 and 9 (design v1.26): ProxyFix must not trust X-Forwarded-For, and the login lockout
counts each tunnel visitor by CF-Connecting-IP rather than cloudflared's own address."""
from flask import request

import dataclasses

from podbridge import create_app
from podbridge.auth import MAX_FAILURES, lockout
from podbridge.config import Config

from conftest import csrf_from


def test_x_forwarded_for_is_not_trusted(app):
    """The scheme and host still come from cloudflared's headers, but the address never comes from
    X-Forwarded-For, which anyone can send."""
    seen = {}

    @app.before_request
    def _grab():
        seen.update(addr=request.remote_addr, scheme=request.scheme, host=request.host)

    app.test_client().get("/healthz", environ_base={"REMOTE_ADDR": "192.168.4.20"},
                          headers={"X-Forwarded-For": "8.8.8.8", "X-Forwarded-Proto": "https",
                                   "X-Forwarded-Host": "podbridge.marctew.co.uk"})
    assert seen == {"addr": "192.168.4.20", "scheme": "https", "host": "podbridge.marctew.co.uk"}


def test_wrong_password_through_the_tunnel_counts_against_the_visitor(app):
    c = app.test_client()
    with app.app_context():
        token = csrf_from(c.get("/login"))
        r = c.post("/login", data={"password": "nope", "csrf_token": token}, environ_base={"REMOTE_ADDR": "192.168.4.122"},
                   headers={"CF-Connecting-IP": "203.0.113.9"})
        assert r.status_code == 401
        fails = lockout()._failed
        assert len(fails.get("203.0.113.9", [])) == 1 and "192.168.4.122" not in fails


def _wrong(c, peer, cf_ip=None):
    headers = {"CF-Connecting-IP": cf_ip} if cf_ip else {}
    token = csrf_from(c.get("/login", environ_base={"REMOTE_ADDR": peer}))
    return c.post("/login", data={"password": "nope", "csrf_token": token}, environ_base={"REMOTE_ADDR": peer},
                  headers=headers)


def test_lan_peer_rotating_fake_headers_is_still_locked_out_by_its_address(app):
    c = app.test_client()
    with app.app_context():
        for i in range(MAX_FAILURES):
            assert _wrong(c, "192.168.4.20", f"203.0.113.{i + 1}").status_code == 401
        assert _wrong(c, "192.168.4.20", "203.0.113.200").status_code == 429
        fails = lockout()._failed
        assert "192.168.4.20" in lockout()._until and not fails.get("203.0.113.1")
        # a real tunnel visitor isn't caught by the LAN client's lock
        assert _wrong(app.test_client(), "192.168.4.122", "203.0.113.1").status_code == 401


def test_tunnel_peer_env_override(config, tmp_path):
    env = {"SECRET_KEY": "x" * 48, "ENCRYPTION_KEY": config.encryption_key, "DATABASE_PATH": str(tmp_path / "e.db")}
    assert Config.from_env(env).tunnel_peer == "192.168.4.122"
    assert Config.from_env({**env, "PODBRIDGE_TUNNEL_PEER": " 192.168.4.200 "}).tunnel_peer == "192.168.4.200"
    app = create_app(dataclasses.replace(config, tunnel_peer="192.168.4.200"))
    app.config["TESTING"] = True
    c = app.test_client()
    with app.app_context():
        _wrong(c, "192.168.4.200", "203.0.113.9")
        _wrong(c, "192.168.4.122", "203.0.113.9")     # the default address is an ordinary LAN peer now
        fails = lockout()._failed
        assert len(fails["203.0.113.9"]) == 1 and len(fails["192.168.4.122"]) == 1
        assert "192.168.4.200" not in fails
