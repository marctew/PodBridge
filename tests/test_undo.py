"""Undo for played, unplayed and hide (PO4): the place you'd got to comes back, in PodBridge and in Pocket Casts."""

from __future__ import annotations

import re

import pytest

from podbridge.db import get_db
from podbridge.linking import apply_pocketcasts_state
from podbridge.pocketcasts import EpisodeState
from podbridge.sync import SyncBusy, _lock, restore_played, set_played

from conftest import csrf_from
from test_api import lib  # noqa: F401
from test_episode_tools import PEEP, env, episode_id, pc_state  # noqa: F401
from test_linking import fake_pocketcasts


def at(secs):
    return EpisodeState("pc-ep-peep", 2, float(secs), 2838.0)


def _place(conn, post_id=PEEP):
    return tuple(conn.execute(
        "SELECT p.pocketcasts_status, p.pocketcasts_position_secs, p.pocketcasts_changed_at, "
        "p.synced_patreon_updated_at, e.marked_played_at FROM progress p JOIN episodes e ON e.id = p.episode_id "
        "WHERE e.patreon_post_id = ?", (post_id,)).fetchone())


def _history(conn):
    return conn.execute("SELECT COUNT(*) FROM watch_history").fetchone()[0]


@pytest.mark.parametrize("played", [True, False])
def test_undo_puts_the_place_back(env, played):  # noqa: F811
    conn, _ = env
    pc, ep = fake_pocketcasts(), episode_id(conn, PEEP)
    pc.states["pc-ep-peep"] = at(1200)
    with conn:
        apply_pocketcasts_state(conn, ep, 2, 1200.0)
        conn.execute("UPDATE progress SET pocketcasts_changed_at = '2026-10-01T10:00:00Z' WHERE episode_id = ?", (ep,))
    before_row, before_history = _place(conn), _history(conn)
    _, before = set_played(conn, ep, played, pc)
    assert pc_state(conn, PEEP) == ((3, 2838.0) if played else (1, 0.0))
    restore_played(conn, ep, before, pc)
    assert pc.updates[-1] == ("pc-ep-peep", "pc-podcast-bb", 1200, 2838, 2)
    assert _place(conn) == before_row          # the times too, so it goes back to its old spot in the list
    assert _history(conn) == before_history    # and "finished" isn't counted in the stats


def test_undo_uses_the_place_pocket_casts_has_now_not_the_last_syncs(env):  # noqa: F811
    conn, _ = env
    pc, ep = fake_pocketcasts(), episode_id(conn, PEEP)
    pc.states["pc-ep-peep"] = at(1950)     # listened on since the last sync
    _, before = set_played(conn, ep, True, pc)
    restore_played(conn, ep, before, pc)
    assert pc.updates[-1][2] == 1950 and pc_state(conn, PEEP) == (2, 1950.0)


def test_undo_leaves_it_alone_if_it_has_moved_since(env):  # noqa: F811
    conn, _ = env
    pc, ep = fake_pocketcasts(), episode_id(conn, PEEP)
    _, before = set_played(conn, ep, False, pc)
    with conn:
        conn.execute("UPDATE progress SET pocketcasts_status = 2, pocketcasts_position_secs = 90 WHERE episode_id = ?", (ep,))
    n = len(pc.updates)
    with pytest.raises(ValueError):
        restore_played(conn, ep, before, pc)
    assert len(pc.updates) == n and pc_state(conn, PEEP) == (2, 90.0)


def test_undo_waits_for_a_running_sync(env):  # noqa: F811
    conn, _ = env
    pc, ep = fake_pocketcasts(), episode_id(conn, PEEP)
    _, before = set_played(conn, ep, True, pc)
    with _lock, pytest.raises(SyncBusy):
        restore_played(conn, ep, before, pc)


# --- through the pages ---

def _post(client, url, fetch=False, **data):
    token = csrf_from(client.get("/library"))
    headers = {"X-Requested-With": "fetch"} if fetch else {}
    return client.post(url, data={"csrf_token": token, **data}, headers=headers)


def _undo_token(client, page="/library"):
    m = re.search(r'data-undo="([^"]+)"', client.get(page).get_data(as_text=True))
    return m.group(1) if m else None


def _id(client, post_id=PEEP):
    with client.application.app_context():
        return episode_id(get_db(), post_id)


def test_marking_offers_undo_in_the_toast(lib):  # noqa: F811
    ep = _id(lib)
    with lib.application.app_context():
        was = pc_state(get_db(), PEEP)
    assert _post(lib, f"/episodes/{ep}/played", played="1").status_code == 302
    token = _undo_token(lib)
    assert token
    r = _post(lib, "/undo", fetch=True, token=token)
    assert r.status_code == 200 and "back" in r.get_json()["message"].lower()
    with lib.application.app_context():
        assert pc_state(get_db(), PEEP) == was


def test_marking_from_a_list_answers_with_json(lib):  # noqa: F811
    ep = _id(lib)
    r = _post(lib, f"/episodes/{ep}/played", fetch=True, played="1")
    body = r.get_json()
    assert r.status_code == 200 and body["undo"] and "marked as played" in body["message"]
    assert _undo_token(lib) is None                       # the page made its own toast: no second one waits


def test_hide_can_be_undone_with_its_rule_kept(lib):  # noqa: F811
    ep = _id(lib)
    with lib.application.app_context():
        db = get_db()
        with db:
            rule = db.execute("INSERT INTO hide_rules (source_id, kind, value, created_at) VALUES (1, 'title_contains', 'peep', 'x')").lastrowid
            db.execute("UPDATE episodes SET hidden = 1, hidden_by_rule = ?, hide_override = 0 WHERE id = ?", (rule, ep))
    _post(lib, f"/episodes/{ep}/hide", hidden="0")
    r = _post(lib, "/undo", fetch=True, token=_undo_token(lib))
    assert r.status_code == 200
    with lib.application.app_context():
        assert tuple(get_db().execute("SELECT hidden, hidden_by_rule, hide_override FROM episodes WHERE id = ?",
                                      (ep,)).fetchone()) == (1, rule, 0)


def test_an_undo_that_isnt_ours_or_is_old_is_refused(lib, monkeypatch):  # noqa: F811
    ep = _id(lib)
    assert _post(lib, "/undo", fetch=True, token="made-up").status_code == 400
    _post(lib, f"/episodes/{ep}/hide", hidden="1")
    token = _undo_token(lib)
    from podbridge import undo
    monkeypatch.setattr(undo, "MAX_AGE", -1)
    r = _post(lib, "/undo", fetch=True, token=token)
    assert r.status_code == 400 and "too long ago" in r.get_json()["error"]


def test_undo_needs_signing_in_and_a_csrf_token(lib):  # noqa: F811
    assert lib.post("/undo", data={"token": "x"}).status_code == 400
    anon = lib.application.test_client()
    token = csrf_from(anon.get("/login"))
    r = anon.post("/undo", data={"token": "x", "csrf_token": token})
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_an_unmatched_episode_is_marked_in_podbridge_only(lib):  # noqa: F811
    ep = _id(lib)
    with lib.application.app_context():
        db = get_db()
        with db:
            db.execute("UPDATE episodes SET pocketcasts_episode_uuid = NULL, match_method = 'none' WHERE id = ?", (ep,))
    body = _post(lib, f"/episodes/{ep}/played", fetch=True, played="1").get_json()
    assert "marked as played" in body["message"]
    with lib.application.app_context():
        assert get_db().execute("SELECT marked_played_at FROM episodes WHERE id = ?", (ep,)).fetchone()[0]
    assert _post(lib, "/undo", fetch=True, token=body["undo"]).status_code == 200
    with lib.application.app_context():
        assert get_db().execute("SELECT marked_played_at FROM episodes WHERE id = ?", (ep,)).fetchone()[0] is None
