"""The sync engine: Patreon / YouTube -> Pocket Casts, one full sweep per run.

Order per run:
  1. Per source kind (Patreon, YouTube): session check + discovery. A dead
     session skips that kind only and marks the run aborted.
  2. Pocket Casts catalogue + user state + auto-matching (fresh state every run).
  3. Per matched episode: interpret source progress, apply the rules, write
     (unless dry run) and record a sync_event.

Episodes whose source progress hasn't changed since the last decision are
counted but get no event, to keep the log readable at 96 runs a day.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .crypto import SecretError
from .db import utcnow
from .discovery import (
    check_patreon_session, discover_all, discover_youtube_all, has_sources, note_youtube_expiry,
    refresh_youtube_episode, upsert_post,
)
from .hide_rules import apply_rules
from .http import TransportError
from .api import events as api_events
from .linking import apply_pocketcasts_state, refresh_all
from .patreon import PatreonClient, PatreonError, PatreonSessionExpired
from .pocketcasts import PocketCastsClient, PocketCastsError
from .rules import PC_PLAYED, PC_UNPLAYED, decide, interpret_patreon
from .settings_store import SettingsStore
from .youtube import YouTubeClient, YouTubeError, YouTubeSessionExpired

log = logging.getLogger(__name__)

_lock = threading.Lock()


class SyncBusy(RuntimeError):
    pass


@dataclass
class RunSummary:
    run_id: int
    status: str
    dry_run: bool
    checked: int = 0
    updated: int = 0
    error: str | None = None
    actions: dict[str, int] = field(default_factory=dict)


def _hms(secs: float | None) -> str:
    if secs is None:
        return "–"
    total = int(secs)
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def run_sync(conn: sqlite3.Connection, store: SettingsStore, patreon: PatreonClient | None,
             pocketcasts: PocketCastsClient, tier: str, youtube: YouTubeClient | None = None,
             unavailable: dict[str, str] | None = None, art_dir: Path | None = None,
             youtube_detail_budget: int | None = None) -> RunSummary:
    """`unavailable` maps a source kind to why its client couldn't be built (e.g. not configured).
    `art_dir`, if given, is where Patreon thumbnails are cached during discovery.
    `youtube_detail_budget` caps YouTube watch-page lookups (None = the interactive default)."""
    if not _lock.acquire(blocking=False):
        raise SyncBusy("A sync is already running")
    try:
        return _run(conn, store, patreon, youtube, pocketcasts, tier, unavailable or {}, art_dir,
                    youtube_detail_budget)
    finally:
        _lock.release()


def _discover(conn, store, kind: str, client, unavailable: dict[str, str],
              art_dir: Path | None = None, youtube_detail_budget: int | None = None) -> tuple[str, str] | None:
    """Discovery for one source kind. Returns (status, message) on failure, None on success or no sources.
    Each kind fails independently: a dead YouTube login doesn't stop Patreon, and vice versa."""
    if not has_sources(conn, kind):
        return None
    label = {"patreon": "Patreon", "youtube": "YouTube"}[kind]
    if client is None:
        return "error", f"{label}: {unavailable.get(kind, 'not configured')}"
    try:
        if kind == "patreon":
            discover_all(conn, store, client, art_dir)
        else:
            discover_youtube_all(conn, store, client, youtube_detail_budget)
    except (PatreonSessionExpired, YouTubeSessionExpired) as exc:
        store.set(f"{kind}_status", "expired")
        store.set(f"{kind}_verified_at", utcnow())
        if kind == "youtube":
            note_youtube_expiry(store)
        return "aborted", f"{label} session expired: {exc}"
    except (PatreonError, YouTubeError, TransportError, SecretError) as exc:
        return "error", f"{label}: {type(exc).__name__}: {exc}"
    return None


def _run(conn, store, patreon, youtube, pocketcasts, tier, unavailable, art_dir,
         youtube_detail_budget) -> RunSummary:
    dry_run = store.get_bool("dry_run")
    with conn:
        run_id = conn.execute(
            "INSERT INTO sync_runs (started_at, tier, dry_run, status) VALUES (?, ?, ?, 'running')",
            (utcnow(), tier, int(dry_run)),
        ).lastrowid
    summary = RunSummary(run_id=run_id, status="running", dry_run=dry_run)
    failures: list[tuple[str, str]] = []
    try:
        for kind, client in (("patreon", patreon), ("youtube", youtube)):
            failure = _discover(conn, store, kind, client, unavailable, art_dir, youtube_detail_budget)
            if failure:
                failures.append(failure)
        # Episodes whose source failed this run keep their old progress, which the
        # "unchanged since last decision" rule skips, so processing is still safe.
        refresh_all(conn, store, pocketcasts)
        apply_rules(conn)  # auto-hide before deciding, so hidden junk isn't synced
        api_events.announce_new_episodes(conn)
        _process(conn, run_id, pocketcasts, dry_run, summary)
    except (PocketCastsError, TransportError, SecretError) as exc:
        failures.append(("error", f"Pocket Casts: {type(exc).__name__}: {exc}"))
    except Exception as exc:  # noqa: BLE001 - record and keep the scheduler alive
        log.exception("Sync run %s crashed", run_id)
        failures.append(("error", f"Unexpected {type(exc).__name__}"))
    if not failures:
        summary.status = "ok"
    else:
        summary.status = "aborted" if all(s == "aborted" for s, _ in failures) else "error"
        summary.error = " · ".join(message for _, message in failures)
    with conn:
        conn.execute(
            "UPDATE sync_runs SET finished_at = ?, status = ?, episodes_checked = ?, episodes_updated = ?, "
            "error = ? WHERE id = ?",
            (utcnow(), summary.status, summary.checked, summary.updated, summary.error, run_id),
        )
    log.info("Sync run %s (%s%s): %s, %s checked, %s updated", run_id, tier, ", dry run" if dry_run else "",
             summary.status, summary.checked, summary.updated)
    api_events.sync_done(conn, run_id, summary.status, summary.checked, summary.updated, summary.error, dry_run)
    return summary


def _event(conn, run_id: int, episode_id: int, action: str, detail: str, summary: RunSummary) -> None:
    conn.execute("INSERT INTO sync_events (run_id, episode_id, action, detail) VALUES (?, ?, ?, ?)",
                 (run_id, episode_id, action, detail))
    summary.actions[action] = summary.actions.get(action, 0) + 1


def _mark_decided(conn, episode_id: int, patreon_updated_at: str) -> None:
    conn.execute("UPDATE progress SET synced_patreon_updated_at = ?, last_synced_at = ? WHERE episode_id = ?",
                 (patreon_updated_at, utcnow(), episode_id))


def _process(conn, run_id: int, pocketcasts: PocketCastsClient, dry_run: bool, summary: RunSummary,
             episode_id: int | None = None, force: bool = False) -> None:
    """Apply the rules to every changed episode, or to one episode (`episode_id`). `force`
    re-decides even if the source progress hasn't changed since the last decision."""
    only_one = " AND e.id = ?" if episode_id is not None else ""
    rows = conn.execute(
        "SELECT e.id, e.title, e.duration_secs, e.pocketcasts_episode_uuid, s.kind, "
        "pe.podcast_uuid AS pocketcasts_podcast_uuid, "  # the matched episode's own podcast
        "pe.duration_secs AS pc_duration, p.patreon_position_secs, p.patreon_is_watched, p.patreon_updated_at, "
        "p.pocketcasts_status, p.pocketcasts_position_secs, p.synced_patreon_updated_at "
        "FROM episodes e JOIN sources s ON s.id = e.source_id "
        "JOIN progress p ON p.episode_id = e.id "
        "LEFT JOIN pocketcasts_episodes pe ON pe.uuid = e.pocketcasts_episode_uuid "
        f"WHERE s.enabled = 1 AND p.patreon_updated_at IS NOT NULL{only_one}"
        f"{'' if episode_id is not None else ' AND e.hidden = 0'} ORDER BY e.published_at DESC",
        (episode_id,) if episode_id is not None else (),
    ).fetchall()
    prefix = "Dry run: would " if dry_run else ""

    for row in rows:
        summary.checked += 1
        if not force and row["patreon_updated_at"] == row["synced_patreon_updated_at"]:
            continue  # unchanged since last decision (spec rule 2)
        episode_id = row["id"]
        src = "YouTube" if row["kind"] == "youtube" else "Patreon"
        if not row["pocketcasts_episode_uuid"] or not row["pocketcasts_podcast_uuid"]:
            with conn:
                _event(conn, run_id, episode_id, "no_match",
                       f"{src} at {_hms(row['patreon_position_secs'])} but no Pocket Casts match", summary)
                _mark_decided(conn, episode_id, row["patreon_updated_at"])
            continue

        # "Near the end" is judged on the source's own length; writes use the Pocket Casts length
        # (a YouTube video and the podcast audio can differ in length).
        duration = row["pc_duration"] or row["duration_secs"]
        playback = interpret_patreon(row["patreon_position_secs"], bool(row["patreon_is_watched"]),
                                     row["duration_secs"] or duration)
        decision = decide(playback, row["pocketcasts_status"], row["pocketcasts_position_secs"], duration)
        if decision is None:
            with conn:
                _mark_decided(conn, episode_id, row["patreon_updated_at"])
            continue

        pc_pos = _hms(row["pocketcasts_position_secs"])
        if decision.action == "skipped_played":
            detail = "Already played in Pocket Casts; left alone"
        elif decision.action == "skipped_behind":
            detail = f"{src} {_hms(playback.position_secs)} isn't ahead of Pocket Casts {pc_pos} by 15 s+"
        elif decision.action == "mark_played":
            detail = (f"{prefix}mark played ({src} at {_hms(playback.position_secs)} "
                      f"of {_hms(row['duration_secs'] or duration)})")
        else:
            detail = f"{prefix}set position {pc_pos} → {_hms(decision.position)}"

        writes = decision.action in ("set_position", "mark_played")
        if writes and not dry_run:
            pocketcasts.update_episode(row["pocketcasts_episode_uuid"], row["pocketcasts_podcast_uuid"],
                                       position=decision.position, duration=int(duration or decision.position),
                                       status=decision.status)
            summary.updated += 1
        with conn:
            _event(conn, run_id, episode_id, decision.action, detail, summary)
            if writes and not dry_run:
                conn.execute("UPDATE progress SET pocketcasts_status = ?, pocketcasts_position_secs = ? "
                             "WHERE episode_id = ?", (decision.status, decision.position, episode_id))
                conn.execute("UPDATE pocketcasts_episodes SET playing_status = ?, played_up_to = ? WHERE uuid = ?",
                             (decision.status, decision.position, row["pocketcasts_episode_uuid"]))
            if not (writes and dry_run):
                # A dry-run "would write" stays pending so a real run still acts on it.
                _mark_decided(conn, episode_id, row["patreon_updated_at"])
        if writes and not dry_run:
            api_events.progress_synced(conn, episode_id, decision.action, decision.position)


# --- one episode, on demand ---

def _episode(conn, episode_id: int):
    return conn.execute(
        "SELECT e.*, s.kind, s.id AS source_id, pe.podcast_uuid AS matched_podcast_uuid, "
        "pe.duration_secs AS pc_duration, p.patreon_updated_at "
        "FROM episodes e JOIN sources s ON s.id = e.source_id "
        "LEFT JOIN pocketcasts_episodes pe ON pe.uuid = e.pocketcasts_episode_uuid "
        "LEFT JOIN progress p ON p.episode_id = e.id WHERE e.id = ?", (episode_id,)).fetchone()


def _refresh_pocketcasts(conn, pocketcasts: PocketCastsClient, ep) -> None:
    state = pocketcasts.get_episode_state(ep["pocketcasts_episode_uuid"], ep["matched_podcast_uuid"])
    if state is None:
        return
    with conn:
        apply_pocketcasts_state(conn, ep["id"], state.status, state.played_up_to)
        conn.execute("UPDATE pocketcasts_episodes SET playing_status = ?, played_up_to = ? WHERE uuid = ?",
                     (state.status, state.played_up_to, ep["pocketcasts_episode_uuid"]))


def sync_one_episode(conn, store: SettingsStore, episode_id: int, pocketcasts: PocketCastsClient,
                     patreon: PatreonClient | None = None, youtube: YouTubeClient | None = None) -> RunSummary:
    """Fresh source progress + fresh Pocket Casts state for one episode, then the usual rules,
    applied even if the source hasn't changed since the last decision. Respects dry run."""
    if not _lock.acquire(blocking=False):
        raise SyncBusy("A sync is already running")
    try:
        ep = _episode(conn, episode_id)
        if ep is None:
            raise ValueError("No such episode")
        dry_run = store.get_bool("dry_run")
        with conn:
            run_id = conn.execute("INSERT INTO sync_runs (started_at, tier, dry_run, status) "
                                  "VALUES (?, 'manual', ?, 'running')", (utcnow(), int(dry_run))).lastrowid
        summary = RunSummary(run_id=run_id, status="running", dry_run=dry_run)
        try:
            if ep["kind"] == "youtube":
                if youtube is None:
                    raise YouTubeError("YouTube isn't set up")
                refresh_youtube_episode(conn, store, youtube, ep)
            else:
                if patreon is None:
                    raise PatreonError("Patreon isn't set up")
                if not check_patreon_session(store, patreon):  # logged-out pages look like real data
                    raise PatreonSessionExpired("Patreon session is not logged in")
                post = patreon.get_post(ep["patreon_post_id"])
                if post is not None:
                    with conn:
                        upsert_post(conn, ep["source_id"], post)
            if ep["pocketcasts_episode_uuid"] and ep["matched_podcast_uuid"]:
                _refresh_pocketcasts(conn, pocketcasts, ep)
            _process(conn, run_id, pocketcasts, dry_run, summary, episode_id=episode_id, force=True)
            summary.status = "ok"
        except (PatreonSessionExpired, YouTubeSessionExpired) as exc:
            summary.status, summary.error = "aborted", f"Session expired: {exc}"
        except (PatreonError, YouTubeError, PocketCastsError, TransportError, SecretError) as exc:
            summary.status, summary.error = "error", f"{type(exc).__name__}: {exc}"
        with conn:
            conn.execute("UPDATE sync_runs SET finished_at = ?, status = ?, episodes_checked = ?, "
                         "episodes_updated = ?, error = ? WHERE id = ?",
                         (utcnow(), summary.status, summary.checked, summary.updated, summary.error, run_id))
        return summary
    finally:
        _lock.release()


PLACE_COLUMNS = ("pocketcasts_status", "pocketcasts_position_secs", "pocketcasts_changed_at",
                 "synced_patreon_updated_at", "last_synced_at")


def _place(conn, episode_id: int) -> dict:
    """Everything marking an episode changes, so Undo can put it back."""
    row = conn.execute(f"SELECT {', '.join('p.' + c for c in PLACE_COLUMNS)}, e.marked_played_at FROM episodes e "
                       "LEFT JOIN progress p ON p.episode_id = e.id WHERE e.id = ?", (episode_id,)).fetchone()
    return dict(row)


def _write_state(conn, pocketcasts: PocketCastsClient, ep, status: int, position: int) -> None:
    pocketcasts.update_episode(ep["pocketcasts_episode_uuid"], ep["matched_podcast_uuid"], position=position,
                               duration=int(ep["pc_duration"] or ep["duration_secs"] or 0), status=status)


def _log_manual(conn, episode_id: int, action: str, detail: str) -> None:
    run_id = conn.execute(
        "INSERT INTO sync_runs (started_at, finished_at, tier, dry_run, status, episodes_checked, "
        "episodes_updated) VALUES (?, ?, 'manual', 0, 'ok', 1, 1)", (utcnow(), utcnow())).lastrowid
    conn.execute("INSERT INTO sync_events (run_id, episode_id, action, detail) VALUES (?, ?, ?, ?)",
                 (run_id, episode_id, action, detail))


def _is_matched(ep) -> bool:
    return bool(ep["pocketcasts_episode_uuid"] and ep["matched_podcast_uuid"])


def set_played(conn, episode_id: int, played: bool, pocketcasts: PocketCastsClient) -> tuple[str, dict]:
    """Mark a matched episode played (at its end) or unplayed (back to the start) in Pocket Casts.
    An explicit choice, so it's written even in dry run, and the episode is marked as decided so
    the next sync doesn't immediately push the source's position back over it.
    Returns a summary, and what it was like before, for restore_played()."""
    if not _lock.acquire(blocking=False):
        raise SyncBusy("A sync is already running")
    try:
        ep = _episode(conn, episode_id)
        if ep is None or not _is_matched(ep):
            raise ValueError("This episode isn't matched to a Pocket Casts episode")
        try:  # the place to remember is where Pocket Casts is now, not where it was at the last sync
            _refresh_pocketcasts(conn, pocketcasts, ep)
        except (PocketCastsError, TransportError) as exc:
            log.info("Fresh Pocket Casts state unavailable before marking: %s", type(exc).__name__)
        before = _place(conn, episode_id)
        last_history = _last_history(conn, episode_id)
        duration = int(ep["pc_duration"] or ep["duration_secs"] or 0)
        status, position = (PC_PLAYED, duration) if played else (PC_UNPLAYED, 0)
        _write_state(conn, pocketcasts, ep, status, position)
        detail = "Marked played in Pocket Casts (by you)" if played else "Marked unplayed in Pocket Casts (by you)"
        with conn:
            apply_pocketcasts_state(conn, episode_id, status, float(position))
            conn.execute("UPDATE pocketcasts_episodes SET playing_status = ?, played_up_to = ? WHERE uuid = ?",
                         (status, position, ep["pocketcasts_episode_uuid"]))
            if not played:
                conn.execute("UPDATE episodes SET marked_played_at = NULL WHERE id = ?", (episode_id,))
            if ep["patreon_updated_at"]:
                _mark_decided(conn, episode_id, ep["patreon_updated_at"])
            _log_manual(conn, episode_id, "mark_played" if played else "set_position", detail)
        newest = _last_history(conn, episode_id)
        return detail, {**before, "left_status": status, "history_id": newest if newest != last_history else None}
    finally:
        _lock.release()


def _last_history(conn, episode_id: int) -> int | None:
    return conn.execute("SELECT MAX(id) FROM watch_history WHERE episode_id = ?", (episode_id,)).fetchone()[0]


def mark_here(conn, episode_id: int, played: bool) -> tuple[str, dict]:
    """Played or unplayed inside PodBridge only, for an episode with no Pocket Casts match (as catch-up does)."""
    before = _place(conn, episode_id)
    with conn:
        conn.execute("UPDATE episodes SET marked_played_at = ? WHERE id = ?",
                     (utcnow() if played else None, episode_id))
    return f"Marked {'played' if played else 'unplayed'} in PodBridge (no Pocket Casts match)", before


def restore_played(conn, episode_id: int, before: dict, pocketcasts: PocketCastsClient | None) -> None:
    """Undo set_played or mark_here: the old place, in Pocket Casts and here. Refuses if the episode has been
    played on since."""
    if not _lock.acquire(blocking=False):
        raise SyncBusy("A sync is already running")
    try:
        ep = _episode(conn, episode_id)
        if ep is None:
            raise ValueError("That episode has gone.")
        with conn:
            if "left_status" in before:
                if not _is_matched(ep) or pocketcasts is None:
                    raise ValueError("It isn't matched to a Pocket Casts episode any more, so nothing was changed.")
                if _place(conn, episode_id)["pocketcasts_status"] != before["left_status"]:
                    raise ValueError("It's been played since, so it was left as it is.")
                status = before["pocketcasts_status"] or PC_UNPLAYED
                position = int(before["pocketcasts_position_secs"] or 0)
                _write_state(conn, pocketcasts, ep, status, position)
                conn.execute(f"UPDATE progress SET {', '.join(c + ' = ?' for c in PLACE_COLUMNS)} WHERE episode_id = ?",
                             (*(before[c] for c in PLACE_COLUMNS), episode_id))
                conn.execute("UPDATE pocketcasts_episodes SET playing_status = ?, played_up_to = ? WHERE uuid = ?",
                             (status, position, ep["pocketcasts_episode_uuid"]))
                if before["history_id"]:   # so the stats don't count it as finished
                    conn.execute("DELETE FROM watch_history WHERE id = ? AND episode_id = ?",
                                 (before["history_id"], episode_id))
                _log_manual(conn, episode_id, "mark_played" if status == PC_PLAYED else "set_position",
                            "Put back in Pocket Casts as it was (undo, by you)")
            conn.execute("UPDATE episodes SET marked_played_at = ? WHERE id = ?",
                         (before["marked_played_at"], episode_id))
    finally:
        _lock.release()
