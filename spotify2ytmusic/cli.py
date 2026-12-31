#!/usr/bin/env python3

import sys
import logging
from argparse import ArgumentParser
import pprint

from . import backend
from . import progress as progress_mod
from .reporter import TerminalReporter


def _setup_logging(log_file: str, verbose: bool) -> None:
    """Send detailed per-track activity to a log file.

    With ``verbose`` it is also printed to the terminal, exactly as before the
    compact display existed.
    """
    logger = backend.logger
    logger.handlers.clear()

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)

    if verbose:
        sh = backend._StdoutHandler()
        sh.setFormatter(backend._ConsoleFormatter())
        logger.addHandler(sh)


def list_liked_albums():
    """
    List albums that have been liked.
    """
    for song in backend.iter_spotify_liked_albums():
        print(f"{song.album} - {song.artist} - {song.title}")


def list_playlists():
    """
    List the playlists on Spotify and YTMusic
    """
    yt = backend.get_ytmusic()

    spotify_pls = backend.load_playlists_json()

    #  Liked music
    print("== Spotify")
    for src_pl in spotify_pls["playlists"]:
        print(
            f"{src_pl.get('id')} - {src_pl['name']:50} ({len(src_pl['tracks'])} tracks)"
        )

    print()
    print("== YTMusic")
    for pl in yt.get_library_playlists(limit=5000):
        print(f"{pl['playlistId']} - {pl['title']:40} ({pl.get('count', '?')} tracks)")


def list_playlist_owners():
    """
    List the owners of your Spotify playlists (from playlists.json) with how
    many playlists each owns.  Read-only.  Use an id or display name shown here
    with 'copy_all_playlists --owner <ID_OR_NAME>' to copy only those playlists.
    """
    rows = backend.summarize_playlist_owners()
    print(f"{'PLAYLISTS':>9}  {'OWNER ID':40}  DISPLAY NAME")
    for row in rows:
        print(f"{row['playlists']:>9}  {row['id']:40}  {row['display_name']}")
    print()
    print("To copy only playlists owned by someone, pass their id or display name:")
    print('  python -m spotify2ytmusic copy_all_playlists --owner "<OWNER ID OR NAME>"')


def create_playlist():
    """
    Create a YTMusic playlist
    """

    def parse_arguments():
        parser = ArgumentParser()
        parser.add_argument(
            "--privacy",
            default="PRIVATE",
            help="The privacy seting of created playlists (PRIVATE, PUBLIC, UNLISTED, default PRIVATE)",
        )
        parser.add_argument(
            "playlist_name",
            type=str,
            help="Name of playlist to create.",
        )

        return parser.parse_args()

    args = parse_arguments()

    backend.create_playlist(args.playlist_name, privacy_status=args.privacy)


def search():
    """Search for a track on ytmusic"""

    def parse_arguments():
        parser = ArgumentParser()
        parser.add_argument(
            "track_name",
            type=str,
            help="Name of track to search for",
        )
        parser.add_argument(
            "--artist",
            type=str,
            help="Artist to look up",
        )
        parser.add_argument(
            "--album",
            type=str,
            help="Album name",
        )
        parser.add_argument(
            "--algo",
            type=int,
            default=0,
            help="Algorithm to use for search (0 = exact, 1 = extended, 2 = approximate)",
        )
        return parser.parse_args()

    args = parse_arguments()

    yt = backend.get_ytmusic()
    details = backend.ResearchDetails()
    ret = backend.lookup_song(
        yt, args.track_name, args.artist, args.album, args.algo, details=details
    )

    print(f"Query: '{details.query}'")
    print("Selected song:")
    pprint.pprint(ret)
    print()
    print(f"Search Suggestions: '{details.suggestions}'")
    if details.songs:
        print("Top 5 songs returned from search:")
        for song in details.songs[:5]:
            pprint.pprint(song)


def load_liked_albums():
    """
    Load the "Liked" albums from Spotify into YTMusic.  Spotify stores liked albums separately
    from liked songs, so "load_liked" does not see the albums, you instead need to use this.
    """

    def parse_arguments():
        parser = ArgumentParser()
        parser.add_argument(
            "--track-sleep",
            type=float,
            default=0.1,
            help="Time to sleep between each track that is added (default: 0.1)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Do not add songs to destination playlist (default: False)",
        )
        parser.add_argument(
            "--spotify-playlists-encoding",
            default="utf-8",
            help="The encoding of the `playlists.json` file.",
        )
        parser.add_argument(
            "--algo",
            type=int,
            default=0,
            help="Algorithm to use for search (0 = exact, 1 = extended, 2 = approximate)",
        )

        return parser.parse_args()

    args = parse_arguments()

    spotify_pls = backend.load_playlists_json()

    backend.copier(
        backend.iter_spotify_liked_albums(
            spotify_encoding=args.spotify_playlists_encoding
        ),
        None,
        args.dry_run,
        args.track_sleep,
        args.algo,
    )


def load_liked():
    """
    Load the "Liked Songs" playlist from Spotify into YTMusic.
    """

    def parse_arguments():
        parser = ArgumentParser()
        parser.add_argument(
            "--track-sleep",
            type=float,
            default=0.1,
            help="Time to sleep between each track that is added (default: 0.1)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Do not add songs to destination playlist (default: False)",
        )
        parser.add_argument(
            "--spotify-playlists-encoding",
            default="utf-8",
            help="The encoding of the `playlists.json` file.",
        )
        parser.add_argument(
            "--algo",
            type=int,
            default=0,
            help="Algorithm to use for search (0 = exact, 1 = extended, 2 = approximate)",
        )
        parser.add_argument(
            "--reverse-playlist",
            action="store_true",
            help="Reverse playlist on load, normally this is not set for liked songs as "
            "they are added in the opposite order from other commands in this program.",
        )

        return parser.parse_args()

    args = parse_arguments()

    backend.copier(
        backend.iter_spotify_playlist(
            None,
            spotify_encoding=args.spotify_playlists_encoding,
            reverse_playlist=args.reverse_playlist,
        ),
        None,
        args.dry_run,
        args.track_sleep,
        args.algo,
    )


def copy_playlist():
    """
    Copy a Spotify playlist to a YTMusic playlist
    """

    def parse_arguments():
        parser = ArgumentParser()
        parser.add_argument(
            "--track-sleep",
            type=float,
            default=0.1,
            help="Time to sleep between each track that is added (default: 0.1)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Do not add songs to destination playlist (default: False)",
        )
        parser.add_argument(
            "spotify_playlist_id",
            type=str,
            help="ID of the Spotify playlist to copy from",
        )
        parser.add_argument(
            "ytmusic_playlist_id",
            type=str,
            help="ID of the YTMusic playlist to copy to.  If this argument starts with a '+', it is asumed to be the playlist title rather than playlist ID, and if a playlist of that name is not found, it will be created (without the +).  Example: '+My Favorite Blues'.  NOTE: The shell will require you to quote the name if it contains spaces.",
        )
        parser.add_argument(
            "--spotify-playlists-encoding",
            default="utf-8",
            help="The encoding of the `playlists.json` file.",
        )
        parser.add_argument(
            "--algo",
            type=int,
            default=0,
            help="Algorithm to use for search (0 = exact, 1 = extended, 2 = approximate)",
        )
        parser.add_argument(
            "--no-reverse-playlist",
            action="store_true",
            help="Do not reverse playlist on load, regular playlists are reversed normally "
            "so they end up in the same order as on Spotify.",
        )
        parser.add_argument(
            "--privacy",
            default="PRIVATE",
            help="The privacy seting of created playlists (PRIVATE, PUBLIC, UNLISTED, default PRIVATE)",
        )
        parser.add_argument(
            "--progress-file",
            default=progress_mod.DEFAULT_PROGRESS_FILE,
            help="Path to the resumable progress file (JSONL). "
            f"Default: {progress_mod.DEFAULT_PROGRESS_FILE}",
        )
        parser.add_argument(
            "--no-progress",
            action="store_true",
            help="Disable progress tracking/resume (restores the old stateless behaviour).",
        )
        parser.add_argument(
            "--log-file",
            default="s2yt.log",
            help="File for detailed per-track activity (default: s2yt.log).",
        )
        parser.add_argument(
            "--verbose",
            action="store_true",
            help="Print detailed per-track activity to the terminal as well, "
            "instead of showing only the compact progress line.",
        )

        return parser.parse_args()

    args = parse_arguments()
    _setup_logging(args.log_file, args.verbose)
    reporter = TerminalReporter(enabled=not args.verbose)
    progress = (
        None if args.no_progress else progress_mod.ProgressStore(args.progress_file)
    )
    backend.copy_playlist(
        spotify_playlist_id=args.spotify_playlist_id,
        ytmusic_playlist_id=args.ytmusic_playlist_id,
        track_sleep=args.track_sleep,
        dry_run=args.dry_run,
        spotify_playlists_encoding=args.spotify_playlists_encoding,
        yt_search_algo=args.algo,
        reverse_playlist=not args.no_reverse_playlist,
        privacy_status=args.privacy,
        progress=progress,
        reporter=reporter,
    )


def copy_all_playlists():
    """
    Copy all Spotify playlists (except Liked Songs) to YTMusic playlists
    """

    def parse_arguments():
        parser = ArgumentParser()
        parser.add_argument(
            "--track-sleep",
            type=float,
            default=0.1,
            help="Time to sleep between each track that is added (default: 0.1)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Do not add songs to destination playlist (default: False)",
        )
        parser.add_argument(
            "--spotify-playlists-encoding",
            default="utf-8",
            help="The encoding of the `playlists.json` file.",
        )
        parser.add_argument(
            "--algo",
            type=int,
            default=0,
            help="Algorithm to use for search (0 = exact, 1 = extended, 2 = approximate)",
        )
        parser.add_argument(
            "--no-reverse-playlist",
            action="store_true",
            help="Do not reverse playlist on load, regular playlists are reversed normally "
            "so they end up in the same order as on Spotify.",
        )
        parser.add_argument(
            "--privacy",
            default="PRIVATE",
            help="The privacy seting of created playlists (PRIVATE, PUBLIC, UNLISTED, default PRIVATE)",
        )
        parser.add_argument(
            "--progress-file",
            default=progress_mod.DEFAULT_PROGRESS_FILE,
            help="Path to the resumable progress file (JSONL). "
            f"Default: {progress_mod.DEFAULT_PROGRESS_FILE}",
        )
        parser.add_argument(
            "--no-progress",
            action="store_true",
            help="Disable progress tracking/resume (restores the old stateless behaviour).",
        )
        parser.add_argument(
            "--no-skip-completed",
            action="store_true",
            help="Reprocess playlists even if a prior run marked them completed.",
        )
        parser.add_argument(
            "--owner",
            action="append",
            default=None,
            metavar="ID_OR_NAME",
            help="Only copy playlists owned by this Spotify user id or display "
            "name (repeatable). Omit to copy every playlist. Run "
            "'list_playlist_owners' to see the choices.",
        )
        parser.add_argument(
            "--log-file",
            default="s2yt.log",
            help="File for detailed per-track activity (default: s2yt.log).",
        )
        parser.add_argument(
            "--verbose",
            action="store_true",
            help="Print detailed per-track activity to the terminal as well, "
            "instead of showing only the compact progress line.",
        )

        return parser.parse_args()

    args = parse_arguments()
    _setup_logging(args.log_file, args.verbose)
    reporter = TerminalReporter(enabled=not args.verbose)
    progress = (
        None if args.no_progress else progress_mod.ProgressStore(args.progress_file)
    )
    backend.copy_all_playlists(
        track_sleep=args.track_sleep,
        dry_run=args.dry_run,
        spotify_playlists_encoding=args.spotify_playlists_encoding,
        yt_search_algo=args.algo,
        reverse_playlist=not args.no_reverse_playlist,
        privacy_status=args.privacy,
        progress=progress,
        skip_completed=not args.no_skip_completed,
        owners=args.owner,
        reporter=reporter,
    )


def gui():
    """
    Run the Spotify2YTMusic GUI.
    """
    from . import gui

    gui.main()


def ytoauth():
    """
    Run the "ytmusicapi oauth" login.
    """
    from ytmusicapi.setup import main

    sys.argv = ["ytmusicapi", "oauth"]
    sys.exit(main())
