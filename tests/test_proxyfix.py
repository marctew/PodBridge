"""APP-STANDARD 4 and 9 (design v1.26): ProxyFix must not trust X-Forwarded-For, and the login lockout
counts each tunnel visitor by CF-Connecting-IP rather than cloudflared's own address."""
from flask import request

from podbridge.auth import _failures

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
        fails = _failures()
        assert len(fails.get("203.0.113.9", [])) == 1 and "192.168.4.122" not in fails
