#!/usr/bin/env python

"""Tests for the compact terminal progress display and log file.

Key guarantees:
- By default (library use, GUI) output is unchanged: per-track detail is printed.
- In compact mode per-track detail goes to a log file, not the terminal.
- The compact reporter renders one line per playlist.
"""

import io
import logging
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from spotify2ytmusic import backend, cli
from spotify2ytmusic.reporter import TerminalReporter


def song(title, track_id=None):
    return backend.SongInfo(title, "Artist", "Album", track_id, None)


def fake_lookup(yt, title, artist, album, algo, details=None):
    return {"videoId": f"v_{title}", "title": title, "artists": [{"name": artist}]}


class FakeStream(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


class LoggerIsolation(unittest.TestCase):
    """Restore the backend logger's handlers after tests that reconfigure it."""

    def setUp(self):
        self._saved = list(backend.logger.handlers)

    def tearDown(self):
        for h in list(backend.logger.handlers):
            if h not in self._saved:
                h.close()
        backend.logger.handlers[:] = self._saved


class TestDefaultOutputUnchanged(LoggerIsolation):
    """Without any setup, copier prints per-track detail like it always did."""

    def setUp(self):
        super().setUp()
        self.yt = MagicMock()
        self.yt.get_playlist.return_value = {"title": "Dest"}

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_per_track_lines_are_printed(self, _lookup):
        buf = io.StringIO()
        with redirect_stdout(buf):
            backend.copier(iter([song("A", "t1")]), "D", track_sleep=0, yt=self.yt)
        out = buf.getvalue()
        self.assertIn("== Youtube Playlist: Dest", out)
        self.assertIn("Spotify:   A - Artist - Album", out)
        self.assertIn("  Youtube: A - Artist - <Unknown>", out)
        self.assertIn("Added 1 tracks, encountered 0 duplicates, 0 errors", out)

    @patch.object(backend, "lookup_song", side_effect=Exception("no match"))
    def test_errors_keep_their_prefix(self, _lookup):
        buf = io.StringIO()
        with redirect_stdout(buf):
            backend.copier(iter([song("A", "t1")]), "D", track_sleep=0, yt=self.yt)
        self.assertIn("ERROR: Unable to look up song on YTMusic: no match", buf.getvalue())

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_output_follows_a_swapped_stdout(self, _lookup):
        # The GUI replaces sys.stdout.write; logging must follow the *current*
        # stdout rather than a stream captured at import time.
        buf = io.StringIO()
        with patch.object(sys, "stdout", buf):
            backend.copier(iter([song("A", "t1")]), "D", track_sleep=0, yt=self.yt)
        self.assertIn("Spotify:   A - Artist - Album", buf.getvalue())


class TestCompactMode(LoggerIsolation):
    """With the CLI's log-file setup, detail leaves the terminal."""

    def setUp(self):
        super().setUp()
        self.log_path = os.path.join(tempfile.mkdtemp(), "s2yt.log")
        self.yt = MagicMock()
        self.yt.get_playlist.return_value = {"title": "Dest"}

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_detail_goes_to_log_file_not_terminal(self, _lookup):
        cli._setup_logging(self.log_path, verbose=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            backend.copier(iter([song("A", "t1")]), "D", track_sleep=0, yt=self.yt)
        for h in backend.logger.handlers:
            h.flush()
        self.assertEqual(buf.getvalue(), "")
        with open(self.log_path, encoding="utf-8") as fh:
            log = fh.read()
        self.assertIn("Spotify:   A - Artist - Album", log)
        self.assertIn("INFO", log)

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_verbose_prints_and_logs(self, _lookup):
        cli._setup_logging(self.log_path, verbose=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            backend.copier(iter([song("A", "t1")]), "D", track_sleep=0, yt=self.yt)
        for h in backend.logger.handlers:
            h.flush()
        self.assertIn("Spotify:   A - Artist - Album", buf.getvalue())
        with open(self.log_path, encoding="utf-8") as fh:
            self.assertIn("Spotify:   A - Artist - Album", fh.read())

    @patch.object(backend, "lookup_song", side_effect=Exception("no match"))
    def test_unmatched_tracks_are_findable_in_log(self, _lookup):
        cli._setup_logging(self.log_path, verbose=False)
        backend.copier(iter([song("Lost Song", "t9")]), "D", track_sleep=0, yt=self.yt)
        for h in backend.logger.handlers:
            h.flush()
        with open(self.log_path, encoding="utf-8") as fh:
            log = fh.read()
        self.assertIn("ERROR Unable to look up song on YTMusic: no match", log)
        self.assertIn("Lost Song", log)


class TestReporterCalls(LoggerIsolation):
    def setUp(self):
        super().setUp()
        quiet = patch.object(sys, "stdout", io.StringIO())
        quiet.start()
        self.addCleanup(quiet.stop)
        self.yt = MagicMock()
        self.yt.get_playlist.return_value = {"title": "Dest"}

    def _recorder(self):
        calls = []

        class Rec:
            def playlist_start(self, *a, **k):
                calls.append(("start", a))

            def track(self, processed, counters):
                calls.append(("track", processed, dict(counters)))

            def playlist_finish(self, *a, **k):
                calls.append(("finish", a))

            def note(self, *a, **k):
                calls.append(("note", a))

        return Rec(), calls

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_one_update_per_track(self, _lookup):
        rec, calls = self._recorder()
        backend.copier(
            iter([song("A", "t1"), song("B", "t2")]),
            "D", track_sleep=0, yt=self.yt, reporter=rec, track_total=2,
        )
        tracks = [c for c in calls if c[0] == "track"]
        self.assertEqual([c[1] for c in tracks], [1, 2])
        self.assertEqual(tracks[-1][2]["added"], 2)

    @patch.object(backend, "lookup_song", side_effect=Exception("nope"))
    def test_failed_lookup_still_advances_progress(self, _lookup):
        rec, calls = self._recorder()
        backend.copier(
            iter([song("A", "t1")]), "D", track_sleep=0, yt=self.yt, reporter=rec
        )
        tracks = [c for c in calls if c[0] == "track"]
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0][2]["errors"], 1)

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_skipped_tracks_advance_progress(self, _lookup):
        from spotify2ytmusic.progress import ProgressStore, OUTCOME_ADDED

        path = os.path.join(tempfile.mkdtemp(), "p.jsonl")
        store = ProgressStore(path)
        store.record_track(
            outcome=OUTCOME_ADDED, spotify_track_id="t1", spotify_playlist_id="P",
            ytmusic_playlist_id="D", ytmusic_video_id="v_A",
        )
        rec, calls = self._recorder()
        backend.copier(
            iter([song("A", "t1")]), "D", track_sleep=0, yt=self.yt,
            progress=ProgressStore(path), spotify_playlist_id="P", reporter=rec,
        )
        tracks = [c for c in calls if c[0] == "track"]
        self.assertEqual(tracks[0][2]["skipped"], 1)

    def _copy_all_with_completed_playlist(self, dst_id_now):
        """Playlist 'One' finished earlier into destination D1; it now resolves to dst_id_now."""
        from spotify2ytmusic.progress import ProgressStore

        path = os.path.join(tempfile.mkdtemp(), "p.jsonl")
        ProgressStore(path).record_playlist_status(
            status="completed", spotify_playlist_id="p1", ytmusic_playlist_id="D1"
        )
        rec, calls = self._recorder()
        playlists = {"playlists": [{"id": "p1", "name": "One", "tracks": []}]}
        stats = {"added": 0, "duplicates": 0, "errors": 0, "skipped": 0}
        with patch.object(backend, "load_playlists_json", return_value=playlists), \
             patch.object(backend, "get_ytmusic", return_value=MagicMock()), \
             patch.object(backend, "get_playlist_id_by_name", return_value=dst_id_now), \
             patch.object(backend, "iter_spotify_playlist", return_value=iter([])), \
             patch.object(backend, "copier", return_value=stats) as copier_mock, \
             redirect_stdout(io.StringIO()):
            backend.copy_all_playlists(
                track_sleep=0, progress=ProgressStore(path), reporter=rec
            )
        return calls, copier_mock

    def test_completed_playlist_shows_a_note_and_no_progress_line(self):
        calls, copier_mock = self._copy_all_with_completed_playlist("D1")
        copier_mock.assert_not_called()
        kinds = [c[0] for c in calls]
        self.assertIn("note", kinds)
        self.assertNotIn("start", kinds)
        self.assertIn("already completed", calls[kinds.index("note")][1][0])

    def test_recreated_playlist_shows_progress_and_is_copied(self):
        calls, copier_mock = self._copy_all_with_completed_playlist("NEW_ID")
        copier_mock.assert_called_once()
        self.assertIn("start", [c[0] for c in calls])

    def test_total_reflects_owner_filter(self):
        rec, calls = self._recorder()
        playlists = {
            "playlists": [
                {"id": "p1", "name": "Mine", "tracks": [], "owner": {"id": "me", "display_name": "Me"}},
                {"id": "p2", "name": "Theirs", "tracks": [], "owner": {"id": "x", "display_name": "X"}},
                {"id": "p3", "name": "Mine 2", "tracks": [], "owner": {"id": "me", "display_name": "Me"}},
            ]
        }
        stats = {"added": 0, "duplicates": 0, "errors": 0, "skipped": 0}
        with patch.object(backend, "load_playlists_json", return_value=playlists), \
             patch.object(backend, "get_ytmusic", return_value=MagicMock()), \
             patch.object(backend, "get_playlist_id_by_name", return_value="D"), \
             patch.object(backend, "iter_spotify_playlist", return_value=iter([])), \
             patch.object(backend, "copier", return_value=stats), \
             redirect_stdout(io.StringIO()):
            backend.copy_all_playlists(track_sleep=0, owners=["me"], reporter=rec)
        starts = [c[1] for c in calls if c[0] == "start"]
        self.assertEqual([(s[0], s[1]) for s in starts], [(1, 2), (2, 2)])


class TestTerminalReporter(unittest.TestCase):
    COUNTS = {"added": 3, "skipped": 1, "duplicates": 0, "errors": 2}

    def test_tty_rewrites_line_in_place_and_ends_with_checkmark(self):
        stream = FakeStream(tty=True)
        rep = TerminalReporter(stream=stream)
        rep.playlist_start(3, 33, "Road Trip", 6)
        rep.track(3, self.COUNTS)
        rep.playlist_finish(self.COUNTS)
        out = stream.getvalue()
        self.assertIn("\r", out)
        self.assertIn("[ 3/33]", out)
        self.assertIn("Road Trip", out)
        self.assertIn("add 3  skip 1  dup 0  err 2", out)
        self.assertTrue(out.endswith("\n"))
        self.assertIn("\u2713 3/6", out)  # shows what was processed, not the plan

    def test_non_tty_writes_one_clean_line_per_playlist(self):
        stream = FakeStream(tty=False)
        rep = TerminalReporter(stream=stream)
        rep.playlist_start(1, 2, "One", 2)
        rep.track(1, self.COUNTS)
        rep.track(2, self.COUNTS)
        rep.playlist_finish(self.COUNTS)
        rep.playlist_start(2, 2, "Two", 1)
        rep.track(1, self.COUNTS)
        rep.playlist_finish(self.COUNTS)
        out = stream.getvalue()
        self.assertNotIn("\r", out)
        self.assertEqual(len(out.strip().splitlines()), 2)

    def test_disabled_reporter_writes_nothing(self):
        stream = FakeStream(tty=True)
        rep = TerminalReporter(enabled=False, stream=stream)
        rep.playlist_start(1, 1, "X", 1)
        rep.track(1, self.COUNTS)
        rep.note("hello")
        rep.playlist_finish(self.COUNTS)
        self.assertEqual(stream.getvalue(), "")

    def test_long_names_are_truncated_to_terminal_width(self):
        stream = FakeStream(tty=True)
        rep = TerminalReporter(stream=stream)
        with patch("spotify2ytmusic.reporter._term_width", return_value=60):
            rep.playlist_start(1, 1, "N" * 200, 10)
        last_frame = stream.getvalue().split("\r")[-1]
        self.assertLessEqual(len(last_frame.rstrip()), 60)
        self.assertIn("\u2026", last_frame)

    def test_unknown_total_renders_question_mark(self):
        stream = FakeStream(tty=True)
        rep = TerminalReporter(stream=stream)
        rep.playlist_start(1, 1, "Liked", None)
        self.assertIn("0/?", stream.getvalue())

    def test_note_clears_the_progress_line_first(self):
        stream = FakeStream(tty=True)
        rep = TerminalReporter(stream=stream)
        rep.playlist_start(1, 1, "X", 5)
        rep.note("a standalone message")
        self.assertTrue(stream.getvalue().endswith("a standalone message\n"))


class TestConsoleFormatter(unittest.TestCase):
    def _fmt(self, level, msg):
        rec = logging.LogRecord("x", level, __file__, 1, msg, (), None)
        return backend._ConsoleFormatter().format(rec)

    def test_info_is_bare(self):
        self.assertEqual(self._fmt(logging.INFO, "hello"), "hello")

    def test_warning_and_error_keep_prefix(self):
        self.assertEqual(self._fmt(logging.WARNING, "x"), "WARNING: x")
        self.assertEqual(self._fmt(logging.ERROR, "x"), "ERROR: x")


class TestCliWiring(LoggerIsolation):
    def _run(self, argv, target):
        log = os.path.join(tempfile.mkdtemp(), "s2yt.log")
        with patch.object(sys, "argv", argv + ["--log-file", log]), \
             patch(f"spotify2ytmusic.cli.backend.{target}") as mock:
            getattr(cli, target)()
        return mock.call_args.kwargs, log

    def test_compact_by_default(self):
        kwargs, log = self._run(["copy_all_playlists"], "copy_all_playlists")
        self.assertTrue(kwargs["reporter"].enabled)
        self.assertTrue(os.path.exists(log))

    def test_verbose_disables_compact_line(self):
        kwargs, _ = self._run(["copy_all_playlists", "--verbose"], "copy_all_playlists")
        self.assertFalse(kwargs["reporter"].enabled)

    def test_copy_playlist_gets_reporter_too(self):
        kwargs, _ = self._run(["copy_playlist", "SRC", "DST"], "copy_playlist")
        self.assertTrue(kwargs["reporter"].enabled)


if __name__ == "__main__":
    unittest.main()
