#!/usr/bin/env python

"""Tests for Phase 1: resumable, safe migration.

Covers the persistent progress store and its integration with ``copier()``:
progress persistence, resume (skip already-copied tracks), cross-run duplicate
prevention, reuse of previously matched video IDs, and true dry-run behaviour.
All YouTube Music calls are mocked; no network access is performed.
"""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from spotify2ytmusic import backend
from spotify2ytmusic.progress import ProgressStore, OUTCOME_ADDED


def song(title, artist="Artist", album="Album", track_id=None, duration=None):
    return backend.SongInfo(title, artist, album, track_id, duration)


def fake_lookup(yt, title, artist, album, algo, details=None):
    # Deterministic videoId derived from the track title.
    return {"videoId": f"v_{title}", "title": title, "artists": [{"name": artist}]}


class ProgressStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "progress.jsonl")

    def test_persistence_roundtrip(self):
        store = ProgressStore(self.path)
        store.record_track(
            outcome=OUTCOME_ADDED,
            spotify_track_id="t1",
            spotify_playlist_id="P",
            ytmusic_playlist_id="D",
            ytmusic_video_id="v1",
            title="Song",
            artist="Artist",
        )
        # Reload from disk in a brand new store instance.
        store2 = ProgressStore(self.path)
        self.assertTrue(store2.is_track_done("P", "t1", "D"))
        self.assertEqual(store2.get_cached_video_id("t1"), "v1")
        self.assertIn("v1", store2.added_video_ids("D"))

    def test_done_is_per_destination_playlist(self):
        store = ProgressStore(self.path)
        store.record_track(
            outcome=OUTCOME_ADDED, spotify_track_id="t1", spotify_playlist_id="P",
            ytmusic_playlist_id="OLD", ytmusic_video_id="v1",
        )
        store2 = ProgressStore(self.path)
        self.assertTrue(store2.is_track_done("P", "t1", "OLD"))
        self.assertFalse(store2.is_track_done("P", "t1", "NEW"))

    def test_liked_songs_have_no_destination(self):
        store = ProgressStore(self.path)
        store.record_track(
            outcome="liked", spotify_track_id="t1", spotify_playlist_id=None,
            ytmusic_playlist_id=None, ytmusic_video_id="v1",
        )
        store2 = ProgressStore(self.path)
        self.assertTrue(store2.is_track_done(None, "t1", None))
        self.assertFalse(store2.is_track_done(None, "t1", "SOME_PLAYLIST"))

    def test_playlist_destination_is_remembered(self):
        store = ProgressStore(self.path)
        store.record_playlist_status(
            status="completed", spotify_playlist_id="P", ytmusic_playlist_id="D1"
        )
        store2 = ProgressStore(self.path)
        self.assertEqual(store2.playlist_status("P"), "completed")
        self.assertEqual(store2.playlist_destination("P"), "D1")
        self.assertIsNone(store2.playlist_destination("unknown"))

    def test_corrupt_final_line_is_ignored(self):
        store = ProgressStore(self.path)
        store.record_track(
            outcome=OUTCOME_ADDED,
            spotify_track_id="t1",
            spotify_playlist_id="P",
            ytmusic_playlist_id="D",
            ytmusic_video_id="v1",
        )
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write('{"type": "track", "outcome": "added"')  # truncated, no newline
        store2 = ProgressStore(self.path)
        self.assertTrue(store2.is_track_done("P", "t1", "D"))

    def test_no_secrets_written(self):
        store = ProgressStore(self.path)
        store.record_track(
            outcome=OUTCOME_ADDED,
            spotify_track_id="t1",
            spotify_playlist_id="P",
            ytmusic_playlist_id="D",
            ytmusic_video_id="v1",
            title="Song",
            artist="Artist",
        )
        contents = open(self.path, encoding="utf-8").read().lower()
        for forbidden in ("cookie", "authorization", "oauth", "token", "bearer"):
            self.assertNotIn(forbidden, contents)


class CopierProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "progress.jsonl")
        self.yt = MagicMock()
        self.yt.get_playlist.return_value = {"title": "Dest"}

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_resume_skips_on_second_run(self, _lookup):
        tracks = [song("A", track_id="t1"), song("B", track_id="t2")]

        store = ProgressStore(self.path)
        stats = backend.copier(
            iter(tracks), "D", track_sleep=0, yt=self.yt,
            progress=store, spotify_playlist_id="P",
        )
        self.assertEqual(stats["added"], 2)
        self.assertEqual(self.yt.add_playlist_items.call_count, 2)

        # Fresh store loaded from disk; a re-run must add nothing.
        self.yt.add_playlist_items.reset_mock()
        store2 = ProgressStore(self.path)
        stats2 = backend.copier(
            iter(tracks), "D", track_sleep=0, yt=self.yt,
            progress=store2, spotify_playlist_id="P",
        )
        self.assertEqual(stats2["skipped"], 2)
        self.assertEqual(stats2["added"], 0)
        self.yt.add_playlist_items.assert_not_called()

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_recreated_destination_playlist_is_filled_again(self, _lookup):
        # Copy into playlist OLD, then the user deletes it on YouTube Music and the
        # script creates a NEW one.  The new playlist must not be treated as done.
        tracks = [song("A", track_id="t1")]
        backend.copier(
            iter(tracks), "OLD", track_sleep=0, yt=self.yt,
            progress=ProgressStore(self.path), spotify_playlist_id="P",
        )
        self.yt.add_playlist_items.reset_mock()
        stats = backend.copier(
            iter(tracks), "NEW", track_sleep=0, yt=self.yt,
            progress=ProgressStore(self.path), spotify_playlist_id="P",
        )
        self.assertEqual(stats["skipped"], 0)
        self.assertEqual(stats["added"], 1)
        self.yt.add_playlist_items.assert_called_once_with(
            playlistId="NEW", videoIds=["v_A"], duplicates=False
        )

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_cached_video_id_reused_without_search(self, lookup):
        # Record track t1 under playlist P.
        store = ProgressStore(self.path)
        backend.copier(
            iter([song("A", track_id="t1")]), "D", track_sleep=0, yt=self.yt,
            progress=store, spotify_playlist_id="P",
        )
        lookup.reset_mock()

        # Same Spotify track in a different playlist Q: not "done" there, but the
        # match should be reused rather than searched again.
        store2 = ProgressStore(self.path)
        backend.copier(
            iter([song("A", track_id="t1")]), "D2", track_sleep=0, yt=self.yt,
            progress=store2, spotify_playlist_id="Q",
        )
        lookup.assert_not_called()
        self.yt.add_playlist_items.assert_called_with(
            playlistId="D2", videoIds=["v_A"], duplicates=False
        )

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_cross_run_duplicate_prevention(self, _lookup):
        # Prior run already put videoId v_A into destination D.
        store = ProgressStore(self.path)
        store.record_track(
            outcome=OUTCOME_ADDED, spotify_track_id="tx",
            spotify_playlist_id="P", ytmusic_playlist_id="D",
            ytmusic_video_id="v_A",
        )
        store2 = ProgressStore(self.path)
        # A different Spotify track that happens to match the same video.
        stats = backend.copier(
            iter([song("A", track_id="t1")]), "D", track_sleep=0, yt=self.yt,
            progress=store2, spotify_playlist_id="P",
        )
        self.assertEqual(stats["duplicates"], 1)
        self.yt.add_playlist_items.assert_not_called()

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_dedup_against_existing_destination_contents(self, _lookup):
        # The destination already contains v_A on YouTube Music, but the
        # progress file knows nothing about it (added before tracking existed).
        self.yt.get_playlist.return_value = {
            "title": "Dest",
            "tracks": [{"videoId": "v_A"}],
        }
        store = ProgressStore(self.path)
        stats = backend.copier(
            iter([song("A", track_id="t1")]), "D", track_sleep=0, yt=self.yt,
            progress=store, spotify_playlist_id="P",
        )
        self.assertEqual(stats["duplicates"], 1)
        self.yt.add_playlist_items.assert_not_called()

    @patch("spotify2ytmusic.backend.time.sleep", lambda *a, **k: None)
    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_unreachable_playlist_raises(self, _lookup):
        self.yt.get_playlist.side_effect = Exception("no contents")
        with self.assertRaises(backend.PlaylistNotFoundError):
            backend.copier(
                iter([song("A", track_id="t1")]), "D", track_sleep=0, yt=self.yt,
                progress=ProgressStore(self.path), spotify_playlist_id="P",
            )

    @patch.object(backend, "lookup_song", side_effect=fake_lookup)
    def test_dry_run_modifies_nothing(self, _lookup):
        store = ProgressStore(self.path)
        stats = backend.copier(
            iter([song("A", track_id="t1")]), "D", dry_run=True, track_sleep=0,
            yt=self.yt, progress=store, spotify_playlist_id="P",
        )
        self.assertEqual(stats["added"], 1)  # would-add is still reported
        self.yt.add_playlist_items.assert_not_called()
        self.yt.rate_song.assert_not_called()
        # Nothing persisted in dry run.
        store2 = ProgressStore(self.path)
        self.assertFalse(store2.is_track_done("P", "t1", "D"))


class CopyAllPlaylistsResilienceTests(unittest.TestCase):
    """copy_all_playlists keeps going after a failure and resumes on re-run."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "progress.jsonl")
        self.playlists = {
            "playlists": [
                {"id": "p1", "name": "One", "tracks": []},
                {"id": "p2", "name": "Two", "tracks": []},
            ]
        }
        self.ok_stats = {"added": 0, "duplicates": 0, "errors": 0, "skipped": 0}

    def _run(self, copier_mock, store, dst_ids=("D1", "D2")):
        with patch.object(backend, "load_playlists_json", return_value=self.playlists), \
             patch.object(backend, "get_ytmusic", return_value=MagicMock()), \
             patch.object(backend, "get_playlist_id_by_name", side_effect=list(dst_ids)), \
             patch.object(backend, "iter_spotify_playlist", return_value=iter([])), \
             patch.object(backend, "copier", copier_mock):
            backend.copy_all_playlists(track_sleep=0, progress=store)

    def test_failed_playlist_is_skipped_and_run_continues(self):
        copier_mock = MagicMock(
            side_effect=[backend.PlaylistNotFoundError("boom"), self.ok_stats]
        )
        store = ProgressStore(self.path)
        self._run(copier_mock, store)

        self.assertEqual(copier_mock.call_count, 2)  # second playlist still processed
        self.assertEqual(ProgressStore(self.path).playlist_status("p1"), "failed")
        self.assertEqual(ProgressStore(self.path).playlist_status("p2"), "completed")

    def test_completed_playlists_are_skipped_on_rerun(self):
        store = ProgressStore(self.path)
        self._run(MagicMock(return_value=self.ok_stats), store)

        copier_mock = MagicMock(return_value=self.ok_stats)
        self._run(copier_mock, ProgressStore(self.path))
        copier_mock.assert_not_called()

    def test_completed_playlist_is_redone_if_destination_was_recreated(self):
        store = ProgressStore(self.path)
        self._run(MagicMock(return_value=self.ok_stats), store)  # fills D1, D2

        # The YouTube playlists were deleted and re-created: names now resolve to new ids.
        copier_mock = MagicMock(return_value=self.ok_stats)
        self._run(copier_mock, ProgressStore(self.path), dst_ids=("N1", "N2"))
        self.assertEqual(copier_mock.call_count, 2)

    def test_no_skip_completed_flag_reprocesses(self):
        self._run(MagicMock(return_value=self.ok_stats), ProgressStore(self.path))
        copier_mock = MagicMock(return_value=self.ok_stats)
        with patch.object(backend, "load_playlists_json", return_value=self.playlists), \
             patch.object(backend, "get_ytmusic", return_value=MagicMock()), \
             patch.object(backend, "get_playlist_id_by_name", side_effect=["D1", "D2"]), \
             patch.object(backend, "iter_spotify_playlist", return_value=iter([])), \
             patch.object(backend, "copier", copier_mock):
            backend.copy_all_playlists(
                track_sleep=0, progress=ProgressStore(self.path), skip_completed=False
            )
        self.assertEqual(copier_mock.call_count, 2)


if __name__ == "__main__":
    unittest.main()
