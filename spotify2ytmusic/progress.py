#!/usr/bin/env python3

"""Persistent, crash-safe migration progress tracking.

This module implements an append-only JSONL progress store used to make the
Spotify -> YouTube Music migration *resumable* and *safe*:

- Every successfully copied track is recorded as a single JSON line that is
  flushed to disk immediately.  Because the file is append-only, an interrupted
  run (Ctrl+C, crash, sleep, network drop) never corrupts earlier progress.
- On the next run the store is loaded back into memory, letting the migration:
    * skip tracks that were already added to a given destination playlist
      (resume + duplicate prevention across runs), and
    * reuse a previously matched YouTube Music ``videoId`` for a Spotify track
      instead of searching for it again (the persistent
      ``spotify_track_id -> videoId`` mapping).
- Per-playlist status is tracked so a restart can tell which playlists are
  done, in progress, or failed.

SECURITY: only non-sensitive identifiers and display metadata (track/artist
titles, Spotify track IDs, YouTube video/playlist IDs) are ever written.  No
cookies, tokens, headers, or ``oauth.json`` contents are stored or logged.
"""

import json
import os
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Set

DEFAULT_PROGRESS_FILE = "s2yt_progress.jsonl"

# Playlist-level status values.
STATUS_CREATED = "created"
STATUS_IN_PROGRESS = "in_progress"
STATUS_COMPLETED = "completed"
STATUS_COMPLETED_WITH_ERRORS = "completed_with_errors"
STATUS_FAILED = "failed"

# Per-track outcome values.
OUTCOME_ADDED = "added"
OUTCOME_DUPLICATE = "duplicate"
OUTCOME_LIKED = "liked"
OUTCOME_ERROR = "error"

# Sentinel key used when there is no source playlist id (e.g. Liked Songs /
# liked albums), so resume/dedup bookkeeping still has a stable key.
LIKED_KEY = "__liked__"


def _playlist_key(spotify_playlist_id: Optional[str]) -> str:
    return spotify_playlist_id if spotify_playlist_id else LIKED_KEY


@dataclass
class ProgressStore:
    """Append-only JSONL progress store.

    Args:
        path: Path to the JSONL progress file.  Created on first write.
    """

    path: str = DEFAULT_PROGRESS_FILE

    # (playlist_key, destination playlist id, spotify_track_id) that completed.
    # The destination is part of the key so that deleting a playlist on YouTube
    # Music and re-creating it (new id) is filled again instead of skipped.
    _done_tracks: Set = field(default_factory=set)
    # spotify_track_id -> YouTube Music videoId (persistent match cache).
    _video_id_by_track: Dict[str, str] = field(default_factory=dict)
    # ytmusic_playlist_id -> set of videoIds known to be in that playlist.
    _video_ids_by_dst: Dict[str, Set[str]] = field(default_factory=dict)
    # playlist_key -> last recorded status string.
    _playlist_status: Dict[str, str] = field(default_factory=dict)
    # playlist_key -> destination playlist id the last status was recorded for.
    _playlist_dst: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._load()

    # ---- loading -------------------------------------------------------

    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    # A partially written final line from a hard crash: ignore
                    # it rather than aborting the whole resume.
                    continue
                self._index(rec)

    def _index(self, rec: dict) -> None:
        rtype = rec.get("type")
        if rtype == "track":
            track_id = rec.get("spotify_track_id")
            dst = rec.get("ytmusic_playlist_id")
            video_id = rec.get("ytmusic_video_id")
            outcome = rec.get("outcome")
            pkey = rec.get("playlist_key") or _playlist_key(
                rec.get("spotify_playlist_id")
            )
            if outcome in (OUTCOME_ADDED, OUTCOME_DUPLICATE, OUTCOME_LIKED):
                if track_id:
                    self._done_tracks.add((pkey, dst or "", track_id))
                    if video_id:
                        self._video_id_by_track[track_id] = video_id
                if dst and video_id:
                    self._video_ids_by_dst.setdefault(dst, set()).add(video_id)
        elif rtype == "playlist":
            pkey = rec.get("playlist_key") or _playlist_key(
                rec.get("spotify_playlist_id")
            )
            status = rec.get("status")
            if status:
                self._playlist_status[pkey] = status
                self._playlist_dst[pkey] = rec.get("ytmusic_playlist_id") or ""

    # ---- writing -------------------------------------------------------

    def _append(self, rec: dict) -> None:
        rec.setdefault("ts", time.time())
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._index(rec)

    def record_track(
        self,
        *,
        outcome: str,
        spotify_track_id: Optional[str],
        spotify_playlist_id: Optional[str],
        ytmusic_playlist_id: Optional[str],
        ytmusic_video_id: Optional[str],
        title: str = "",
        artist: str = "",
        error: str = "",
    ) -> None:
        """Record the outcome of attempting to copy a single track."""
        rec = {
            "type": "track",
            "outcome": outcome,
            "playlist_key": _playlist_key(spotify_playlist_id),
            "spotify_playlist_id": spotify_playlist_id,
            "spotify_track_id": spotify_track_id,
            "ytmusic_playlist_id": ytmusic_playlist_id,
            "ytmusic_video_id": ytmusic_video_id,
            "title": title,
            "artist": artist,
        }
        if error:
            # Keep only a short, non-sensitive error summary.
            rec["error"] = str(error)[:500]
        self._append(rec)

    def record_playlist_status(
        self,
        *,
        status: str,
        spotify_playlist_id: Optional[str],
        ytmusic_playlist_id: Optional[str] = None,
        name: str = "",
    ) -> None:
        """Record (or update) the migration status of a playlist."""
        self._append(
            {
                "type": "playlist",
                "status": status,
                "playlist_key": _playlist_key(spotify_playlist_id),
                "spotify_playlist_id": spotify_playlist_id,
                "ytmusic_playlist_id": ytmusic_playlist_id,
                "name": name,
            }
        )

    # ---- queries -------------------------------------------------------

    def is_track_done(
        self,
        spotify_playlist_id: Optional[str],
        spotify_track_id: Optional[str],
        ytmusic_playlist_id: Optional[str],
    ) -> bool:
        """True if this track was already copied into this destination playlist.

        ``ytmusic_playlist_id`` is None when liking songs rather than copying
        into a playlist.
        """
        if not spotify_track_id:
            return False
        key = (
            _playlist_key(spotify_playlist_id),
            ytmusic_playlist_id or "",
            spotify_track_id,
        )
        return key in self._done_tracks

    def get_cached_video_id(self, spotify_track_id: Optional[str]) -> Optional[str]:
        """Return a previously matched YouTube videoId for this Spotify track."""
        if not spotify_track_id:
            return None
        return self._video_id_by_track.get(spotify_track_id)

    def added_video_ids(self, ytmusic_playlist_id: Optional[str]) -> Set[str]:
        """videoIds already recorded as present in a destination playlist."""
        if not ytmusic_playlist_id:
            return set()
        return set(self._video_ids_by_dst.get(ytmusic_playlist_id, set()))

    def playlist_status(self, spotify_playlist_id: Optional[str]) -> Optional[str]:
        return self._playlist_status.get(_playlist_key(spotify_playlist_id))

    def playlist_destination(
        self, spotify_playlist_id: Optional[str]
    ) -> Optional[str]:
        """The YouTube Music playlist id the last recorded status refers to."""
        return self._playlist_dst.get(_playlist_key(spotify_playlist_id)) or None
