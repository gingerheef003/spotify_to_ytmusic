#!/usr/bin/env python3

import json
import sys
import os
import time
import re
import logging

from ytmusicapi import YTMusic
from typing import Optional, Union, Iterator, Dict, List
from collections import namedtuple
from dataclasses import dataclass, field

try:
    from .progress import (
        ProgressStore,
        STATUS_CREATED,
        STATUS_IN_PROGRESS,
        STATUS_COMPLETED,
        STATUS_COMPLETED_WITH_ERRORS,
        STATUS_FAILED,
        OUTCOME_ADDED,
        OUTCOME_DUPLICATE,
        OUTCOME_LIKED,
        OUTCOME_ERROR,
    )
except ImportError:  # pragma: no cover - allows running as a loose script
    from progress import (  # type: ignore
        ProgressStore,
        STATUS_CREATED,
        STATUS_IN_PROGRESS,
        STATUS_COMPLETED,
        STATUS_COMPLETED_WITH_ERRORS,
        STATUS_FAILED,
        OUTCOME_ADDED,
        OUTCOME_DUPLICATE,
        OUTCOME_LIKED,
        OUTCOME_ERROR,
    )


# `spotify_track_id` and `duration_s` are optional so existing 3-argument
# construction (e.g. liked albums) keeps working unchanged.
SongInfo = namedtuple(
    "SongInfo",
    ["title", "artist", "album", "spotify_track_id", "duration_s"],
    defaults=(None, None),
)


class PlaylistNotFoundError(Exception):
    """Raised when a destination YTMusic playlist can't be retrieved after retries."""


class _ConsoleFormatter(logging.Formatter):
    """Format like the old ``print()`` output: bare messages, with ``ERROR:`` /
    ``WARNING:`` prefixes only for those levels."""

    def format(self, record):
        message = record.getMessage()
        if record.levelno >= logging.WARNING:
            return f"{record.levelname}: {message}"
        return message


class _StdoutHandler(logging.Handler):
    """Print log records through the *current* ``sys.stdout``.

    This is the default, so library callers and the GUI (which swaps
    ``sys.stdout.write`` to show output in its window) see the same per-track
    output as before.  The CLI replaces it with a file handler for compact mode.
    """

    def emit(self, record):
        try:
            print(self.format(record))
        except Exception:
            self.handleError(record)


# Detailed per-track activity is logged here.
logger = logging.getLogger("spotify2ytmusic")
logger.setLevel(logging.INFO)
logger.propagate = False
if not logger.handlers:
    _default_handler = _StdoutHandler()
    _default_handler.setFormatter(_ConsoleFormatter())
    logger.addHandler(_default_handler)


class _NullReporter:
    """No-op progress reporter used when none is supplied (library/GUI/tests)."""

    def playlist_start(self, *a, **k):
        pass

    def track(self, *a, **k):
        pass

    def playlist_finish(self, *a, **k):
        pass

    def note(self, *a, **k):
        pass


def get_ytmusic() -> YTMusic:
    """
    @@@
    """
    if not os.path.exists("oauth.json"):
        print("ERROR: No file 'oauth.json' exists in the current directory.")
        print("       Have you logged in to YTMusic?  Run 'ytmusicapi oauth' to login")
        sys.exit(1)

    try:
        return YTMusic("oauth.json")
    except json.decoder.JSONDecodeError as e:
        print(f"ERROR: JSON Decode error while trying start YTMusic: {e}")
        print("       This typically means a problem with a 'oauth.json' file.")
        print("       Have you logged in to YTMusic?  Run 'ytmusicapi oauth' to login")
        sys.exit(1)


def _ytmusic_create_playlist(
    yt: YTMusic, title: str, description: str, privacy_status: str = "PRIVATE"
) -> str:
    """Wrapper on ytmusic.create_playlist

    This wrapper does retries with back-off because sometimes YouTube Music will
    rate limit requests or otherwise fail.

    privacy_status can be: PRIVATE, PUBLIC, or UNLISTED
    """

    def _create(
        yt: YTMusic, title: str, description: str, privacy_status: str
    ) -> Union[str, dict]:
        exception_sleep = 5
        for _ in range(10):
            try:
                """Create a playlist on YTMusic, retrying if it fails."""
                id = yt.create_playlist(
                    title=title, description=description, privacy_status=privacy_status
                )
                return id
            except Exception as e:
                logger.error(
                    "(Retrying create_playlist: %s) %s in %s seconds",
                    title,
                    e,
                    exception_sleep,
                )
                time.sleep(exception_sleep)
                exception_sleep *= 2

        return {
            "s2yt error": 'ERROR: Could not create playlist "{title}" after multiple retries'
        }

    id = _create(yt, title, description, privacy_status)
    #  create_playlist returns a dict if there was an error
    if isinstance(id, dict):
        print(f"ERROR: Failed to create playlist (name: {title}): {id}")
        sys.exit(1)

    time.sleep(1)  # seems to be needed to avoid missing playlist ID error

    return id


def load_playlists_json(filename: str = "playlists.json", encoding: str = "utf-8"):
    """Load the `playlists.json` Spotify playlist file"""
    return json.load(open(filename, "r", encoding=encoding))


def _count_playlist_tracks(
    spotify_playlist_id: Optional[str],
    spotify_playlist_file: str = "playlists.json",
    encoding: str = "utf-8",
) -> Optional[int]:
    """Return how many tracks a Spotify playlist has, for progress display."""
    try:
        pls = load_playlists_json(spotify_playlist_file, encoding)
    except Exception:
        return None
    for pl in pls.get("playlists", []):
        if spotify_playlist_id is None and str(pl.get("name")) == "Liked Songs":
            return len(pl.get("tracks", []))
        if spotify_playlist_id is not None and str(pl.get("id")) == spotify_playlist_id:
            return len(pl.get("tracks", []))
    return None


def create_playlist(pl_name: str, privacy_status: str = "PRIVATE") -> None:
    """Create a YTMusic playlist


    Args:
        `pl_name` (str): The name of the playlist to create. It should be different to "".

        `privacy_status` (str: PRIVATE, PUBLIC, UNLISTED) The privacy setting of created playlist.
    """
    yt = get_ytmusic()

    id = _ytmusic_create_playlist(
        yt, title=pl_name, description=pl_name, privacy_status=privacy_status
    )
    print(f"Playlist ID: {id}")


def iter_spotify_liked_albums(
    spotify_playlist_file: str = "playlists.json",
    spotify_encoding: str = "utf-8",
) -> Iterator[SongInfo]:
    """Songs from liked albums on Spotify."""
    spotify_pls = load_playlists_json(spotify_playlist_file, spotify_encoding)

    if "albums" not in spotify_pls:
        return None

    for album in [x["album"] for x in spotify_pls["albums"]]:
        for track in album["tracks"]["items"]:
            yield SongInfo(track["name"], track["artists"][0]["name"], album["name"])


def iter_spotify_playlist(
    src_pl_id: Optional[str] = None,
    spotify_playlist_file: str = "playlists.json",
    spotify_encoding: str = "utf-8",
    reverse_playlist: bool = True,
) -> Iterator[SongInfo]:
    """Songs from a specific album ("Liked Songs" if None)

    Args:
        `src_pl_id` (Optional[str], optional): The ID of the source playlist. Defaults to None.
        `spotify_playlist_file` (str, optional): The path to the playlists backup files. Defaults to "playlists.json".
        `spotify_encoding` (str, optional): Characters encoding. Defaults to "utf-8".
        `reverse_playlist` (bool, optional): Is the playlist reversed when loading?  Defaults to True.

    Yields:
        Iterator[SongInfo]: The song's information
    """
    spotify_pls = load_playlists_json(spotify_playlist_file, spotify_encoding)

    def find_spotify_playlist(spotify_pls: Dict, src_pl_id: Union[str, None]) -> Dict:
        """Return the spotify playlist that matches the `src_pl_id`.

        Args:
            `spotify_pls`: The playlist datastrcuture saved by spotify-backup.
            `src_pl_id`: The ID of a playlist to find, or None for the "Liked Songs" playlist.
        """
        for src_pl in spotify_pls["playlists"]:
            if src_pl_id is None and str(src_pl.get("name")) == "Liked Songs":
                return src_pl
            if src_pl_id is not None and str(src_pl.get("id")) == src_pl_id:
                return src_pl
        raise ValueError(f"Could not find Spotify playlist {src_pl_id}")

    src_pl = find_spotify_playlist(spotify_pls, src_pl_id)
    src_pl_name = src_pl["name"]

    logger.info("== Spotify Playlist: %s", src_pl_name)

    pl_tracks = src_pl["tracks"]
    if reverse_playlist:
        pl_tracks = reversed(pl_tracks)

    for src_track in pl_tracks:
        if src_track["track"] is None:
            logger.warning(
                "Spotify track seems to be malformed, Skipping.  Track: %r", src_track
            )
            continue

        try:
            src_album_name = src_track["track"]["album"]["name"]
            src_track_artist = src_track["track"]["artists"][0]["name"]
        except TypeError as e:
            logger.error("Spotify track seems to be malformed.  Track: %r", src_track)
            raise e
        src_track_name = src_track["track"]["name"]
        src_track_id = src_track["track"].get("id")
        duration_ms = src_track["track"].get("duration_ms")
        src_duration_s = round(duration_ms / 1000) if duration_ms else None

        yield SongInfo(
            src_track_name,
            src_track_artist,
            src_album_name,
            src_track_id,
            src_duration_s,
        )


def get_playlist_id_by_name(yt: YTMusic, title: str) -> Optional[str]:
    """Look up a YTMusic playlist ID by name.

    Args:
        `yt` (YTMusic): _description_
        `title` (str): _description_

    Returns:
        Optional[str]: The playlist ID or None if not found.
    """
    #  ytmusicapi seems to run into some situations where it gives a Traceback on listing playlists
    #  https://github.com/sigma67/ytmusicapi/issues/539
    try:
        playlists = yt.get_library_playlists(limit=5000)
    except KeyError as e:
        print("=" * 60)
        print(f"Attempting to look up playlist '{title}' failed with KeyError: {e}")
        print(
            "This is a bug in ytmusicapi that prevents 'copy_all_playlists' from working."
        )
        print(
            "You will need to manually copy playlists using s2yt_list_playlists and s2yt_copy_playlist"
        )
        print(
            "until this bug gets resolved.  Try `pip install --upgrade ytmusicapi` just to verify"
        )
        print("you have the latest version of that library.")
        print("=" * 60)
        raise

    for pl in playlists:
        if pl["title"] == title:
            return pl["playlistId"]

    return None


@dataclass
class ResearchDetails:
    query: Optional[str] = field(default=None)
    songs: Optional[List[Dict]] = field(default=None)
    suggestions: Optional[List[str]] = field(default=None)


def lookup_song(
    yt: YTMusic,
    track_name: str,
    artist_name: str,
    album_name,
    yt_search_algo: int,
    details: Optional[ResearchDetails] = None,
) -> dict:
    """Look up a song on YTMusic

    Given the Spotify track information, it does a lookup for the album by the same
    artist on YTMusic, then looks at the first 3 hits looking for a track with exactly
    the same name. In the event that it can't find that exact track, it then does
    a search of songs for the track name by the same artist and simply returns the
    first hit.

    The idea is that finding the album and artist and then looking for the exact track
    match will be more likely to be accurate than searching for the song and artist and
    relying on the YTMusic yt_search_algorithm to figure things out, especially for short tracks
    that might have many contradictory hits like "Survival by Yes".

    Args:
        `yt` (YTMusic)
        `track_name` (str): The name of the researched track
        `artist_name` (str): The name of the researched track's artist
        `album_name` (str): The name of the researched track's album
        `yt_search_algo` (int): 0 for exact matching, 1 for extended matching (search past 1st result), 2 for approximate matching (search in videos)
        `details` (ResearchDetails): If specified, more information about the search and the response will be populated for use by the caller.

    Raises:
        ValueError: If no track is found, it returns an error

    Returns:
        dict: The infos of the researched song
    """
    albums = yt.search(query=f"{album_name} by {artist_name}", filter="albums")
    for album in albums[:3]:
        # print(album)
        # print(f"ALBUM: {album['browseId']} - {album['title']} - {album['artists'][0]['name']}")

        try:
            for track in yt.get_album(album["browseId"])["tracks"]:
                if track["title"] == track_name:
                    return track
            # print(f"{track['videoId']} - {track['title']} - {track['artists'][0]['name']}")
        except Exception as e:
            logger.info("Unable to lookup album (%s), continuing...", e)

    query = f"{track_name} by {artist_name}"
    if details:
        details.query = query
        details.suggestions = yt.get_search_suggestions(query=query)
    songs = yt.search(query=query, filter="songs")

    match yt_search_algo:
        case 0:
            if details:
                details.songs = songs
            return songs[0]

        case 1:
            for song in songs:
                if (
                    song["title"] == track_name
                    and song["artists"][0]["name"] == artist_name
                    and song["album"]["name"] == album_name
                ):
                    return song
                # print(f"SONG: {song['videoId']} - {song['title']} - {song['artists'][0]['name']} - {song['album']['name']}")

            raise ValueError(
                f"Did not find {track_name} by {artist_name} from {album_name}"
            )

        case 2:
            #  This would need to do fuzzy matching
            for song in songs:
                # Remove everything in brackets in the song title
                song_title_without_brackets = re.sub(r"[\[(].*?[])]", "", song["title"])
                if (
                    (
                        song_title_without_brackets == track_name
                        and song["album"]["name"] == album_name
                    )
                    or (song_title_without_brackets == track_name)
                    or (song_title_without_brackets in track_name)
                    or (track_name in song_title_without_brackets)
                ) and (
                    song["artists"][0]["name"] == artist_name
                    or artist_name in song["artists"][0]["name"]
                ):
                    return song

            # Finds approximate match
            # This tries to find a song anyway. Works when the song is not released as a music but a video.
            else:
                track_name = track_name.lower()
                first_song_title = songs[0]["title"].lower()
                if (
                    track_name not in first_song_title
                    or songs[0]["artists"][0]["name"] != artist_name
                ):  # If the first song is not the one we are looking for
                    logger.info("Not found in songs, searching videos")
                    new_songs = yt.search(
                        query=f"{track_name} by {artist_name}", filter="videos"
                    )  # Search videos

                    # From here, we search for videos reposting the song. They often contain the name of it and the artist. Like with 'Nekfeu - Ecrire'.
                    for new_song in new_songs:
                        new_song_title = new_song[
                            "title"
                        ].lower()  # People sometimes mess up the capitalization in the title
                        if (
                            track_name in new_song_title
                            and artist_name in new_song_title
                        ) or (track_name in new_song_title):
                            logger.info("Found a video")
                            return new_song
                    else:
                        # Basically we only get here if the song isn't present anywhere on YouTube
                        raise ValueError(
                            f"Did not find {track_name} by {artist_name} from {album_name}"
                        )
                else:
                    return songs[0]


def copier(
    src_tracks: Iterator[SongInfo],
    dst_pl_id: Optional[str] = None,
    dry_run: bool = False,
    track_sleep: float = 0.1,
    yt_search_algo: int = 0,
    *,
    yt: Optional[YTMusic] = None,
    progress: Optional[ProgressStore] = None,
    spotify_playlist_id: Optional[str] = None,
    reporter: Optional[object] = None,
    track_total: Optional[int] = None,
):
    """
    Copy the given Spotify tracks into a YouTube Music playlist (or Likes).

    When a `progress` store is supplied the copy becomes resumable and safe:
    tracks already copied to this destination in a previous run are skipped,
    previously matched YouTube video IDs are reused instead of searched again,
    duplicates are detected across runs, and every outcome is persisted.

    Per-track detail goes to the module logger.  `reporter` (optional) receives
    compact progress updates so the CLI can show one in-place line per playlist.

    Raises PlaylistNotFoundError if the destination playlist can't be retrieved.
    """
    if reporter is None:
        reporter = _NullReporter()
    if yt is None:
        yt = get_ytmusic()

    if dst_pl_id is not None:
        # A newly created playlist is sometimes not retrievable right away, so
        # retry with exponential backoff before giving up.
        exception_sleep = 5
        yt_pl = None
        for attempt in range(5):
            try:
                yt_pl = yt.get_playlist(playlistId=dst_pl_id)
                break
            except Exception as e:
                if attempt == 4:
                    raise PlaylistNotFoundError(
                        f"Unable to find YTMusic playlist {dst_pl_id}: {e}"
                    )

                logger.info(
                    "Unable to retrieve playlist %s: %s\nRetrying in %s seconds...",
                    dst_pl_id,
                    e,
                    exception_sleep,
                )
                time.sleep(exception_sleep)
                exception_sleep *= 2

        logger.info("== Youtube Playlist: %s", yt_pl["title"])

    # Seed the duplicate set from (a) anything a prior run recorded for this
    # destination and (b) the tracks the destination playlist already contains
    # on YouTube Music, so duplicate prevention survives restarts.
    tracks_added_set = (
        set(progress.added_video_ids(dst_pl_id)) if progress is not None else set()
    )
    if dst_pl_id is not None:
        for existing in yt_pl.get("tracks") or []:
            if isinstance(existing, dict) and existing.get("videoId"):
                tracks_added_set.add(existing["videoId"])
    added_count = 0
    duplicate_count = 0
    error_count = 0
    skipped_count = 0
    processed = 0

    def _counters():
        return {
            "added": added_count,
            "skipped": skipped_count,
            "duplicates": duplicate_count,
            "errors": error_count,
        }

    for src_track in src_tracks:
        processed += 1
        logger.info(
            "Spotify:   %s - %s - %s",
            src_track.title,
            src_track.artist,
            src_track.album,
        )

        # Resume: skip tracks already copied to this playlist previously.
        if progress is not None and progress.is_track_done(
            spotify_playlist_id, src_track.spotify_track_id, dst_pl_id
        ):
            logger.info("  (SKIP, already copied in a previous run)")
            skipped_count += 1
            reporter.track(processed, _counters())
            continue

        # Reuse a previously matched videoId instead of searching again.
        dst_track = None
        cached_video_id = (
            progress.get_cached_video_id(src_track.spotify_track_id)
            if progress is not None
            else None
        )
        if cached_video_id is not None:
            dst_track = {"videoId": cached_video_id, "title": src_track.title}
            logger.info(
                "  Youtube: (reusing cached match) videoId=%s", cached_video_id
            )
        else:
            try:
                dst_track = lookup_song(
                    yt,
                    src_track.title,
                    src_track.artist,
                    src_track.album,
                    yt_search_algo,
                )
            except Exception as e:
                logger.error("Unable to look up song on YTMusic: %s", e)
                error_count += 1
                if progress is not None and not dry_run:
                    progress.record_track(
                        outcome=OUTCOME_ERROR,
                        spotify_track_id=src_track.spotify_track_id,
                        spotify_playlist_id=spotify_playlist_id,
                        ytmusic_playlist_id=dst_pl_id,
                        ytmusic_video_id=None,
                        title=src_track.title,
                        artist=src_track.artist,
                        error=str(e),
                    )
                reporter.track(processed, _counters())
                continue

            yt_artist_name = "<Unknown>"
            if "artists" in dst_track and len(dst_track["artists"]) > 0:
                yt_artist_name = dst_track["artists"][0]["name"]
            logger.info(
                "  Youtube: %s - %s - %s",
                dst_track["title"],
                yt_artist_name,
                dst_track["album"] if "album" in dst_track else "<Unknown>",
            )

        video_id = dst_track["videoId"]
        is_duplicate = video_id in tracks_added_set
        if is_duplicate:
            logger.info("(DUPLICATE, this track has already been added)")
            duplicate_count += 1
        tracks_added_set.add(video_id)

        add_failed = False
        if not dry_run and not is_duplicate:
            exception_sleep = 5
            add_failed = True
            for _ in range(10):
                try:
                    if dst_pl_id is not None:
                        yt.add_playlist_items(
                            playlistId=dst_pl_id,
                            videoIds=[video_id],
                            duplicates=False,
                        )
                    else:
                        yt.rate_song(video_id, "LIKE")
                    add_failed = False
                    break
                except Exception as e:
                    logger.error(
                        "(Retrying add_playlist_items: %s %s) %s in %s seconds",
                        dst_pl_id,
                        video_id,
                        e,
                        exception_sleep,
                    )
                    time.sleep(exception_sleep)
                    exception_sleep *= 2

        if dry_run:
            if not is_duplicate:
                added_count += 1
        elif add_failed:
            error_count += 1
            if progress is not None:
                progress.record_track(
                    outcome=OUTCOME_ERROR,
                    spotify_track_id=src_track.spotify_track_id,
                    spotify_playlist_id=spotify_playlist_id,
                    ytmusic_playlist_id=dst_pl_id,
                    ytmusic_video_id=video_id,
                    title=src_track.title,
                    artist=src_track.artist,
                    error="add_playlist_items failed after retries",
                )
        else:
            if is_duplicate:
                outcome = OUTCOME_DUPLICATE
            elif dst_pl_id is None:
                outcome = OUTCOME_LIKED
                added_count += 1
            else:
                outcome = OUTCOME_ADDED
                added_count += 1
            if progress is not None:
                progress.record_track(
                    outcome=outcome,
                    spotify_track_id=src_track.spotify_track_id,
                    spotify_playlist_id=spotify_playlist_id,
                    ytmusic_playlist_id=dst_pl_id,
                    ytmusic_video_id=video_id,
                    title=src_track.title,
                    artist=src_track.artist,
                )

        reporter.track(processed, _counters())
        if track_sleep:
            time.sleep(track_sleep)

    logger.info("")
    logger.info(
        "Added %s tracks, encountered %s duplicates, %s errors, "
        "skipped %s already-copied",
        added_count,
        duplicate_count,
        error_count,
        skipped_count,
    )
    return {
        "added": added_count,
        "duplicates": duplicate_count,
        "errors": error_count,
        "skipped": skipped_count,
    }


def copy_playlist(
    spotify_playlist_id: str,
    ytmusic_playlist_id: str,
    spotify_playlists_encoding: str = "utf-8",
    dry_run: bool = False,
    track_sleep: float = 0.1,
    yt_search_algo: int = 0,
    reverse_playlist: bool = True,
    privacy_status: str = "PRIVATE",
    *,
    progress: Optional[ProgressStore] = None,
    reporter: Optional[object] = None,
):
    """
    Copy a Spotify playlist to a YTMusic playlist
    @@@
    """
    if reporter is None:
        reporter = _NullReporter()
    logger.info("Using search algo n°:  %s", yt_search_algo)
    yt = get_ytmusic()
    pl_name: str = ""

    if ytmusic_playlist_id.startswith("+"):
        pl_name = ytmusic_playlist_id[1:]

        ytmusic_playlist_id = get_playlist_id_by_name(yt, pl_name)
        logger.info("Looking up playlist '%s': id=%s", pl_name, ytmusic_playlist_id)

    if ytmusic_playlist_id is None:
        if pl_name == "":
            logger.info("No playlist name or ID provided, creating playlist...")
            spotify_pls: dict = load_playlists_json()
            for pl in spotify_pls["playlists"]:
                if len(pl.keys()) > 3 and pl["id"] == spotify_playlist_id:
                    pl_name = pl["name"]

        if dry_run:
            # A dry run must not modify anything on YouTube Music.
            logger.info(
                "DRY RUN: would create playlist '%s' (skipping creation)", pl_name
            )
            reporter.note(f"DRY RUN: would create playlist '{pl_name}' (not created)")
        else:
            ytmusic_playlist_id = _ytmusic_create_playlist(
                yt,
                title=pl_name,
                description=pl_name,
                privacy_status=privacy_status,
            )

            #  create_playlist returns a dict if there was an error
            if isinstance(ytmusic_playlist_id, dict):
                print(f"ERROR: Failed to create playlist: {ytmusic_playlist_id}")
                sys.exit(1)
            logger.info(
                "NOTE: Created playlist '%s' with ID: %s", pl_name, ytmusic_playlist_id
            )
            if progress is not None:
                progress.record_playlist_status(
                    status=STATUS_CREATED,
                    spotify_playlist_id=spotify_playlist_id,
                    ytmusic_playlist_id=ytmusic_playlist_id,
                    name=pl_name,
                )

    if progress is not None and not dry_run:
        progress.record_playlist_status(
            status=STATUS_IN_PROGRESS,
            spotify_playlist_id=spotify_playlist_id,
            ytmusic_playlist_id=ytmusic_playlist_id,
            name=pl_name,
        )

    track_total = _count_playlist_tracks(
        spotify_playlist_id, encoding=spotify_playlists_encoding
    )
    reporter.playlist_start(
        1, 1, pl_name or ytmusic_playlist_id or "playlist", track_total
    )
    try:
        stats = copier(
            iter_spotify_playlist(
                spotify_playlist_id,
                spotify_encoding=spotify_playlists_encoding,
                reverse_playlist=reverse_playlist,
            ),
            ytmusic_playlist_id,
            dry_run,
            track_sleep,
            yt_search_algo,
            yt=yt,
            progress=progress,
            spotify_playlist_id=spotify_playlist_id,
            reporter=reporter,
            track_total=track_total,
        )
    except PlaylistNotFoundError as e:
        reporter.note("")  # finish the in-place line before the fatal message
        print(f"ERROR: {e}")
        print("       Make sure the YTMusic playlist ID is correct.")
        sys.exit(1)
    reporter.playlist_finish(stats)

    if progress is not None and not dry_run:
        final_status = (
            STATUS_COMPLETED_WITH_ERRORS if stats["errors"] else STATUS_COMPLETED
        )
        progress.record_playlist_status(
            status=final_status,
            spotify_playlist_id=spotify_playlist_id,
            ytmusic_playlist_id=ytmusic_playlist_id,
            name=pl_name,
        )
    return stats


def playlist_owner(src_pl: Dict) -> tuple:
    """Return ``(owner_id, owner_display_name)`` for a Spotify playlist dict."""
    owner = src_pl.get("owner")
    if isinstance(owner, dict):
        return (owner.get("id") or "", owner.get("display_name") or "")
    if isinstance(owner, str):
        return (owner, "")
    return ("", "")


def summarize_playlist_owners() -> List[Dict]:
    """List playlist owners found in playlists.json, with playlist counts.

    Read-only helper so you can decide which owners to migrate.
    """
    spotify_pls = load_playlists_json()
    counts: Dict[tuple, int] = {}
    for src_pl in spotify_pls["playlists"]:
        if str(src_pl.get("name")) == "Liked Songs":
            continue
        key = playlist_owner(src_pl)
        counts[key] = counts.get(key, 0) + 1
    return [
        {"id": oid, "display_name": name, "playlists": n}
        for (oid, name), n in sorted(counts.items(), key=lambda kv: -kv[1])
    ]


def _owner_matches(src_pl: Dict, owners: Optional[List[str]]) -> bool:
    """True if the playlist should be included given the owner filter.

    ``owners`` entries are matched case-insensitively against the owner's
    Spotify id *or* display name.  ``None``/empty means "no filter" (include all).
    """
    if not owners:
        return True
    oid, oname = playlist_owner(src_pl)
    wanted = {w.strip().lower() for w in owners if w and w.strip()}
    return oid.lower() in wanted or oname.lower() in wanted


def copy_all_playlists(
    track_sleep: float = 0.1,
    dry_run: bool = False,
    spotify_playlists_encoding: str = "utf-8",
    yt_search_algo: int = 0,
    reverse_playlist: bool = True,
    privacy_status: str = "PRIVATE",
    *,
    progress: Optional[ProgressStore] = None,
    skip_completed: bool = True,
    owners: Optional[List[str]] = None,
    reporter: Optional[object] = None,
):
    """
    Copy all Spotify playlists (except Liked Songs) to YTMusic playlists.

    If ``owners`` is given, only playlists owned by one of those Spotify user
    ids or display names are copied (case-insensitive).  This lets you migrate
    only the playlists you created and skip ones made by Spotify or other users.
    """
    if reporter is None:
        reporter = _NullReporter()
    spotify_pls = load_playlists_json()
    yt = get_ytmusic()

    if owners:
        logger.info("Owner filter active: only copying playlists owned by %s", owners)
        reporter.note(f"Owner filter active: only copying playlists owned by {owners}")

    # Pre-filter so the "x/total" count reflects what will actually be
    # processed (excluding Liked Songs and anything outside the owner filter).
    to_process = []
    for src_pl in spotify_pls["playlists"]:
        if str(src_pl.get("name")) == "Liked Songs":
            continue
        if not _owner_matches(src_pl, owners):
            oid, oname = playlist_owner(src_pl)
            logger.info(
                "Skipping '%s' (owner: %s) - not in owner filter",
                src_pl.get("name"),
                oname or oid or "unknown",
            )
            continue
        to_process.append(src_pl)
    total = len(to_process)

    for index, src_pl in enumerate(to_process, start=1):
        pl_name = src_pl["name"]
        if pl_name == "":
            pl_name = f"Unnamed Spotify Playlist {src_pl['id']}"

        src_pl_id = src_pl["id"]
        track_total = len(src_pl.get("tracks", []))

        dst_pl_id = get_playlist_id_by_name(yt, pl_name)
        logger.info("Looking up playlist '%s': id=%s", pl_name, dst_pl_id)

        # Resume: don't reprocess playlists already finished in a prior run, but
        # only if the YouTube Music playlist is still the one that was filled.
        # If it was deleted and re-created (a new id), it is filled again.
        if (
            progress is not None
            and skip_completed
            and dst_pl_id is not None
            and progress.playlist_status(src_pl_id) == STATUS_COMPLETED
            and progress.playlist_destination(src_pl_id) == dst_pl_id
        ):
            logger.info("Skipping already-completed playlist '%s'", pl_name)
            reporter.note(
                f"[{index:>2}/{total:<2}] {pl_name}  - already completed, skipping"
            )
            continue

        reporter.playlist_start(index, total, pl_name, track_total)

        if dst_pl_id is None:
            if dry_run:
                # A dry run must not modify anything on YouTube Music.
                logger.info(
                    "DRY RUN: would create playlist '%s' (skipping creation)", pl_name
                )
                reporter.note(f"DRY RUN: would create playlist '{pl_name}' (not created)")
            else:
                dst_pl_id = _ytmusic_create_playlist(
                    yt,
                    title=pl_name,
                    description=pl_name,
                    privacy_status=privacy_status,
                )

                #  create_playlist returns a dict if there was an error
                if isinstance(dst_pl_id, dict):
                    print(f"ERROR: Failed to create playlist: {dst_pl_id}")
                    sys.exit(1)
                logger.info("NOTE: Created playlist '%s' with ID: %s", pl_name, dst_pl_id)
                if progress is not None:
                    progress.record_playlist_status(
                        status=STATUS_CREATED,
                        spotify_playlist_id=src_pl_id,
                        ytmusic_playlist_id=dst_pl_id,
                        name=pl_name,
                    )

        if progress is not None and not dry_run:
            progress.record_playlist_status(
                status=STATUS_IN_PROGRESS,
                spotify_playlist_id=src_pl_id,
                ytmusic_playlist_id=dst_pl_id,
                name=pl_name,
            )

        try:
            stats = copier(
                iter_spotify_playlist(
                    src_pl_id,
                    spotify_encoding=spotify_playlists_encoding,
                    reverse_playlist=reverse_playlist,
                ),
                dst_pl_id,
                dry_run,
                track_sleep,
                yt_search_algo,
                yt=yt,
                progress=progress,
                spotify_playlist_id=src_pl_id,
                reporter=reporter,
                track_total=track_total,
            )
        except PlaylistNotFoundError as e:
            # One unreachable playlist must not abort the whole migration.
            logger.error("%s", e)
            logger.info(
                "Skipping playlist '%s' for now; it will be retried on the next run.\n",
                pl_name,
            )
            reporter.note(
                f"[{index:>2}/{total:<2}] {pl_name}  - ERROR, skipped (will retry next run)"
            )
            if progress is not None and not dry_run:
                progress.record_playlist_status(
                    status=STATUS_FAILED,
                    spotify_playlist_id=src_pl_id,
                    ytmusic_playlist_id=dst_pl_id,
                    name=pl_name,
                )
            continue

        if progress is not None and not dry_run:
            final_status = (
                STATUS_COMPLETED_WITH_ERRORS if stats["errors"] else STATUS_COMPLETED
            )
            progress.record_playlist_status(
                status=final_status,
                spotify_playlist_id=src_pl_id,
                ytmusic_playlist_id=dst_pl_id,
                name=pl_name,
            )
        logger.info("\nPlaylist done!\n")
        reporter.playlist_finish(stats)

    print("All done!")
