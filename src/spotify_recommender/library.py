"""Local playlist snapshots, ratings, and recent suggestions backed by SQLite."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pandas as pd

from spotify_recommender.export import REQUIRED_COLUMNS

RECENT_SUGGESTION_DAYS = 7
_SUGGESTION_WINDOW_SECONDS = timedelta(days=RECENT_SUGGESTION_DAYS).total_seconds()


class PlaylistLibrary:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS playlists ("
                "id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL, "
                "track_count INTEGER NOT NULL, tracks TEXT NOT NULL, settings TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS track_feedback ("
                "track_id TEXT NOT NULL PRIMARY KEY, "
                "rating INTEGER NOT NULL CHECK (rating IN (-1, 1)))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS suggestion_history ("
                "track_id TEXT NOT NULL PRIMARY KEY, suggested_at REAL NOT NULL)"
            )

    def recent_suggestion_ids(self, *, now: datetime | None = None) -> list[str]:
        """Return track IDs seen less than seven days before the given time."""
        latest = (now or datetime.now(timezone.utc)).timestamp()
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT track_id FROM suggestion_history WHERE suggested_at > ? "
                "AND suggested_at <= ? ORDER BY track_id",
                (latest - _SUGGESTION_WINDOW_SECONDS, latest),
            )
            return [track_id for (track_id,) in rows]

    def record_suggestions(self, track_ids: Sequence[str], *, now: datetime | None = None) -> None:
        """Keep the latest suggestion time per track and discard expired rows."""
        if not track_ids:
            return
        latest = (now or datetime.now(timezone.utc)).timestamp()
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "DELETE FROM suggestion_history WHERE suggested_at <= ?",
                (latest - _SUGGESTION_WINDOW_SECONDS,),
            )
            connection.executemany(
                "INSERT INTO suggestion_history (track_id, suggested_at) VALUES (?, ?) "
                "ON CONFLICT(track_id) DO UPDATE SET suggested_at = "
                "MAX(suggestion_history.suggested_at, excluded.suggested_at)",
                ((track_id, latest) for track_id in dict.fromkeys(track_ids)),
            )

    def list_feedback(self) -> dict[str, int]:
        with closing(sqlite3.connect(self.path)) as connection:
            return dict(connection.execute("SELECT track_id, rating FROM track_feedback"))

    def set_feedback(self, track_id: str, rating: int) -> None:
        if not track_id.strip() or type(rating) is not int or rating not in {-1, 1}:
            raise ValueError("Feedback requires a track ID and a rating of -1 or 1")
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "INSERT INTO track_feedback (track_id, rating) VALUES (?, ?) "
                "ON CONFLICT(track_id) DO UPDATE SET rating = excluded.rating",
                (track_id, rating),
            )

    def clear_feedback(self, track_id: str) -> None:
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("DELETE FROM track_feedback WHERE track_id = ?", (track_id,))

    def save(self, name: str, tracks: pd.DataFrame, settings: dict) -> str:
        name = name.strip()
        if not name or len(name) > 100:
            raise ValueError("Playlist name must contain 1 to 100 characters")
        if tracks.empty or not REQUIRED_COLUMNS.issubset(tracks.columns):
            raise ValueError("Save a non-empty playlist with the required track columns")
        playlist_id = uuid4().hex
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "INSERT INTO playlists VALUES (?, ?, ?, ?, ?, ?)",
                (
                    playlist_id,
                    name,
                    datetime.now(timezone.utc).isoformat(),
                    len(tracks),
                    tracks.to_json(orient="records"),
                    json.dumps(settings, allow_nan=False),
                ),
            )
        return playlist_id

    def list_playlists(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT id, name, created_at, track_count FROM playlists "
                    "ORDER BY created_at DESC, id DESC"
                )
            ]

    def load(self, playlist_id: str) -> dict:
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM playlists WHERE id = ?", (playlist_id,)
            ).fetchone()
        if row is None:
            raise KeyError("Saved playlist not found")
        snapshot = dict(row)
        snapshot["tracks"] = pd.DataFrame(json.loads(snapshot["tracks"]))
        snapshot["settings"] = json.loads(snapshot["settings"])
        return snapshot

    def delete(self, playlist_id: str) -> None:
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
