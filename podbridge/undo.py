"""Undo for the one-tap changes: played, unplayed, hide and unhide (DESIGN-SPEC 7.10).

What an episode was like before goes out with the toast, signed, and comes back when Undo is pressed; nothing
is kept on the server. A token works for ten minutes, and playing the episode in the meantime wins over it.
Catch-up has its own undo (catchup.py), because it covers a whole backlog and lasts a day."""

from __future__ import annotations

import sqlite3

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

MAX_AGE = 600
HIDE_COLUMNS = ("hidden", "hidden_by_rule", "hide_override")


class UndoError(ValueError):
    pass


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="podbridge-undo")


def token(kind: str, episode_id: int, before: dict) -> str:
    return _signer().dumps([kind, episode_id, before])


def read(value: str) -> tuple[str, int, dict]:
    try:
        kind, episode_id, before = _signer().loads(value, max_age=MAX_AGE)
    except SignatureExpired:
        raise UndoError("That was too long ago to undo.") from None
    except (BadSignature, ValueError, TypeError):
        raise UndoError("That can't be undone.") from None
    return kind, episode_id, before


def hide_state(conn: sqlite3.Connection, episode_id: int) -> dict | None:
    row = conn.execute(f"SELECT {', '.join(HIDE_COLUMNS)} FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    return dict(row) if row else None


def restore_hide(conn: sqlite3.Connection, episode_id: int, before: dict) -> None:
    with conn:
        conn.execute("UPDATE episodes SET hidden = ?, hidden_by_rule = ?, hide_override = ? WHERE id = ?",
                     (*(before[c] for c in HIDE_COLUMNS), episode_id))
