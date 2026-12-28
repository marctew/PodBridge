"""Home's Next list and time chips (PO1, PO2), its last line (PO5), and the page's security headers."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from podbridge import library
from podbridge.db import utcnow
from podbridge.resume import Resume

from test_api import lib  # noqa: F401


def ep(eid, state="unwatched", minutes=40, at=0, days=1, show="A", published="2026-12-01T00:00:00Z"):
    touched = datetime.now(timezone.utc) - timedelta(days=days) if state != "unwatched" else None
    return {"id": eid, "state": state, "duration_secs": minutes * 60 if minutes else None, "touched": touched, "hidden": 0,
            "resume": Resume(at * 60.0, "pocketcasts") if at else None, "published_at": published, "show_title": show, "title": f"E{eid}"}


@pytest.fixture
def rows(monkeypatch):
    """A made-up library: what each part of the list finds, without a database."""
    def build(started=(), listed=(), follows=()):
        monkeypatch.setattr(library, "continue_watching", lambda shows, limit=12: list(started))
        monkeypatch.setattr(library, "in_order", lambda shows, ids: list(listed))
        monkeypatch.setattr(library, "up_next", lambda shows, limit=12: list(follows))
        return library.next_list([], [])
    return build


def test_part_played_then_my_list_then_the_shows_you_follow(rows):
    started, saved, follow = ep(1, "in_progress", at=10), ep(2), ep(3)
    out = rows([started], [saved], [follow])
    assert [(e["id"], e["why"]) for e in out] == [(1, "started"), (2, "list"), (3, "follows")]


def test_each_episode_is_listed_once_and_played_ones_not_at_all(rows):
    both = ep(1, "in_progress", at=10)
    out = rows([both], [both, ep(2, "played"), ep(3)], [ep(3)])
    assert [e["id"] for e in out] == [1, 3]


def test_what_you_gave_up_on_a_month_ago_goes_last(rows):
    out = rows([ep(1, "in_progress", at=5, days=2), ep(2, "in_progress", at=5, days=45)], [ep(3)], [ep(4)])
    assert [e["id"] for e in out] == [1, 3, 4, 2]


def test_the_time_is_whats_left_rounded_up(rows):
    out = rows([ep(1, "in_progress", minutes=40, at=25)], [ep(2, minutes=16), ep(3, minutes=None)])
    assert [e["left_secs"] for e in out] == [900, 960, None]
    assert [e["id"] for e in library.fits(out, 15)] == [1]            # an unknown length never claims to fit
    assert [e["id"] for e in library.fits(out, None)] == [1, 2, 3]
    out[0]["left_secs"] = 901
    assert library.fits(out, 15) == []


def test_chips_filter_the_page_without_javascript(lib):  # noqa: F811
    home = lib.get("/").get_data(as_text=True)
    assert re.search(r'data-redraw="any" aria-current="true"', home) and "28 min left" in home
    assert "28 min left" in lib.get("/?minutes=30").get_data(as_text=True)
    short = lib.get("/?minutes=15").get_data(as_text=True)
    assert "28 min left" not in short and "Nothing here you could finish in 15 minutes." in short
    assert "28 min left" in lib.get("/?minutes=999").get_data(as_text=True)      # not a choice: everything
    assert lib.get("/?minutes=abc").status_code == 200


def test_the_api_has_the_same_list(lib):  # noqa: F811
    items = lib.get("/api/v1/feeds/next").get_json()["items"]
    assert items[0]["meta"]["why"] == "started" and items[0]["meta"]["left_secs"] == 1637.8
    assert lib.get("/api/v1/feeds/next?minutes=15").get_json()["items"] == []
    assert lib.get("/api/v1/feeds/next?minutes=0").status_code == 400
    assert lib.get("/api/v1/feeds/next?minutes=soon").status_code == 400


def test_last_line_says_when_it_synced_and_who_needs_you(app, lib):  # noqa: F811
    from podbridge.db import get_db
    from podbridge.settings_store import get_store

    def line():
        return re.sub(r"\s+", " ", re.search(r'class="sync-line.*?<span>(.*?)</span>', lib.get("/").get_data(as_text=True), re.S).group(1)).strip()

    with app.app_context():
        store, db = get_store(), get_db()
        for key in ("patreon_session_id", "youtube_cookies"):
            store.set_secret(key, "x")
        for name in ("patreon", "pocketcasts", "youtube"):
            store.set(f"{name}_status", "ok")
        with db:
            db.execute("INSERT INTO sync_runs (started_at, tier, dry_run, status) VALUES (?, 'full', 0, 'ok')", (utcnow(),))
    assert line() == "Synced just now, all three logins fine"
    with app.app_context():
        get_store().set("patreon_status", "expired")
    assert line() == "Synced just now, Patreon login needs you"
    with app.app_context():
        db = get_db()
        with db:
            db.execute("INSERT INTO sync_runs (started_at, tier, dry_run, status) VALUES ('2026-12-01T00:00:00Z', 'full', 0, 'error')")
    assert line().startswith("Last sync failed ") and "days ago" in line()


def test_ago_and_minutes_read_as_people_say_them(app):
    ago, mins = app.jinja_env.filters["ago"], app.jinja_env.filters["mins"]
    def before(**kw): return (datetime.now(timezone.utc) - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert [ago(before(minutes=m)) for m in (0, 1, 4, 60, 150, 1440 * 3)] == \
        ["just now", "1 minute ago", "4 minutes ago", "1 hour ago", "2 hours ago", "3 days ago"]
    assert ago(None) == "never"
    assert [mins(s) for s in (10, 1500, 3600, 3601)] == ["1 min", "25 min", "1 h", "1 h 1 min"]


# --- headers and cookie (DU4) ---

def test_every_page_has_the_security_headers_and_no_inline_code(app, lib):  # noqa: F811
    for path in ("/", "/library", "/library/1/pc-podcast-bb", "/episodes/1", "/list", "/episodes", "/episodes/1/match", "/activity",
                 "/history", "/stats", "/sources", "/sources/1/rules", "/about", "/settings"):
        r = lib.get(path)
        assert r.status_code == 200, path
        policy = r.headers["Content-Security-Policy"]
        assert "script-src 'self'" in policy and "frame-ancestors 'none'" in policy, path
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        html = r.get_data(as_text=True)
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), path
        assert not re.search(r"<[^>]+\son(error|change|submit|load)=", html), path


def test_displays_can_be_framed_and_run_their_one_script(lib):  # noqa: F811
    policy = lib.get("/display/continue-watching").headers["Content-Security-Policy"]
    assert "frame-ancestors *" in policy and "script-src 'self' 'sha256-" in policy and "form-action 'none'" in policy


def test_the_cookie_is_podbridges_own(client):
    from conftest import login
    cookie = login(client).headers["Set-Cookie"]
    assert cookie.startswith("podbridge=") and "HttpOnly" in cookie and "SameSite=Lax" in cookie
