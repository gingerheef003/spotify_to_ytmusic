#!/usr/bin/env python

"""Tests for filtering which Spotify playlists are copied, by playlist owner."""

import io
import os
import re
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from spotify2ytmusic import backend, cli

OK_STATS = {"added": 0, "duplicates": 0, "errors": 0, "skipped": 0}


def pl(pl_id, name, owner_id=None, display_name=None):
    entry = {"id": pl_id, "name": name, "tracks": []}
    if owner_id is not None:
        entry["owner"] = {"id": owner_id, "display_name": display_name}
    return entry


PLAYLISTS = {
    "playlists": [
        pl("p1", "Mine A", "me123", "Me"),
        pl("p2", "Mine B", "me123", "Me"),
        pl("p3", "Editorial", "spotify", "Spotify"),
        pl("p4", "Friend's", "friend9", "A Friend"),
        {"name": "Liked Songs", "tracks": []},
    ]
}


class TestPlaylistOwner(unittest.TestCase):
    def test_dict_owner(self):
        self.assertEqual(backend.playlist_owner(pl("p", "n", "id1", "Name")), ("id1", "Name"))

    def test_string_owner(self):
        self.assertEqual(backend.playlist_owner({"owner": "id1"}), ("id1", ""))

    def test_missing_owner(self):
        self.assertEqual(backend.playlist_owner({"name": "x"}), ("", ""))

    def test_owner_with_null_fields(self):
        self.assertEqual(backend.playlist_owner({"owner": {"id": None}}), ("", ""))


class TestOwnerMatches(unittest.TestCase):
    def test_no_filter_includes_everything(self):
        self.assertTrue(backend._owner_matches(pl("p", "n", "x", "X"), None))
        self.assertTrue(backend._owner_matches(pl("p", "n", "x", "X"), []))

    def test_matches_by_id(self):
        self.assertTrue(backend._owner_matches(pl("p", "n", "me123", "Me"), ["me123"]))

    def test_matches_by_display_name_case_insensitive(self):
        self.assertTrue(backend._owner_matches(pl("p", "n", "me123", "Me"), ["ME"]))

    def test_ignores_surrounding_whitespace(self):
        self.assertTrue(backend._owner_matches(pl("p", "n", "me123", "Me"), ["  me123 "]))

    def test_no_match(self):
        self.assertFalse(backend._owner_matches(pl("p", "n", "me123", "Me"), ["someone"]))

    def test_blank_filter_values_do_not_match_ownerless_playlist(self):
        # An empty string must not accidentally match a playlist with no owner.
        self.assertFalse(backend._owner_matches({"id": "p", "name": "n"}, [""]))

    def test_any_of_several_owners(self):
        self.assertTrue(
            backend._owner_matches(pl("p", "n", "friend9", "A Friend"), ["me123", "friend9"])
        )


class TestSummarizeOwners(unittest.TestCase):
    @patch("spotify2ytmusic.backend.load_playlists_json", return_value=PLAYLISTS)
    def test_counts_sorted_and_excludes_liked_songs(self, _load):
        rows = backend.summarize_playlist_owners()
        self.assertEqual(rows[0], {"id": "me123", "display_name": "Me", "playlists": 2})
        self.assertEqual(sum(r["playlists"] for r in rows), 4)  # Liked Songs excluded
        counts = [r["playlists"] for r in rows]
        self.assertEqual(counts, sorted(counts, reverse=True))


class TestCopyAllPlaylistsOwnerFilter(unittest.TestCase):
    def _run(self, owners):
        copier_mock = MagicMock(return_value=OK_STATS)
        lookup_mock = MagicMock(return_value="DST")
        with patch.object(backend, "load_playlists_json", return_value=PLAYLISTS), \
             patch.object(backend, "get_ytmusic", return_value=MagicMock()), \
             patch.object(backend, "get_playlist_id_by_name", lookup_mock), \
             patch.object(backend, "iter_spotify_playlist", return_value=iter([])), \
             patch.object(backend, "copier", copier_mock), \
             redirect_stdout(io.StringIO()):
            backend.copy_all_playlists(track_sleep=0, owners=owners)
        return copier_mock, lookup_mock

    def test_only_matching_owner_is_copied(self):
        copier_mock, lookup_mock = self._run(["me123"])
        self.assertEqual(copier_mock.call_count, 2)
        looked_up = [c.args[1] for c in lookup_mock.call_args_list]
        self.assertEqual(looked_up, ["Mine A", "Mine B"])

    def test_filtered_out_playlists_are_never_looked_up_or_created(self):
        _copier, lookup_mock = self._run(["me123"])
        names = [c.args[1] for c in lookup_mock.call_args_list]
        for excluded in ("Editorial", "Friend's"):
            self.assertNotIn(excluded, names)

    def test_multiple_owners(self):
        copier_mock, _ = self._run(["me123", "A Friend"])
        self.assertEqual(copier_mock.call_count, 3)

    def test_no_filter_copies_everything_except_liked_songs(self):
        copier_mock, _ = self._run(None)
        self.assertEqual(copier_mock.call_count, 4)

    def test_unknown_owner_copies_nothing(self):
        copier_mock, _ = self._run(["nobody"])
        copier_mock.assert_not_called()


class TestOwnerCli(unittest.TestCase):
    def setUp(self):
        # The CLI configures global logging (and writes s2yt.log); keep tests clean.
        patcher = patch("spotify2ytmusic.cli._setup_logging")
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("spotify2ytmusic.cli.backend.copy_all_playlists")
    def test_owner_flag_is_repeatable(self, mock_copy):
        argv = ["copy_all_playlists", "--owner", "me123", "--owner", "Friend"]
        with patch.object(sys, "argv", argv):
            cli.copy_all_playlists()
        self.assertEqual(mock_copy.call_args.kwargs["owners"], ["me123", "Friend"])

    @patch("spotify2ytmusic.cli.backend.copy_all_playlists")
    def test_owner_defaults_to_none(self, mock_copy):
        with patch.object(sys, "argv", ["copy_all_playlists"]):
            cli.copy_all_playlists()
        self.assertIsNone(mock_copy.call_args.kwargs["owners"])

    @patch("spotify2ytmusic.cli.backend.summarize_playlist_owners")
    def test_list_playlist_owners_prints_table(self, mock_summary):
        mock_summary.return_value = [{"id": "me123", "display_name": "Me", "playlists": 2}]
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.list_playlist_owners()
        out = buf.getvalue()
        self.assertIn("me123", out)
        self.assertIn("Me", out)
        # The example must be a placeholder, never a real owner's id (the owner
        # with the most playlists is often Spotify itself, not the user).
        self.assertIn('--owner "<OWNER ID OR NAME>"', out)


class TestConsoleScripts(unittest.TestCase):
    """Every command has a standalone s2yt_* entry point, as the README teaches."""

    @staticmethod
    def _scripts():
        pyproject = os.path.join(os.path.dirname(__file__), "..", "pyproject.toml")
        with open(pyproject, encoding="utf-8") as fh:
            text = fh.read()
        return dict(re.findall(r'^(s2yt_\w+)\s*=\s*"spotify2ytmusic\.cli:(\w+)"', text, re.M))

    def test_list_playlist_owners_has_an_entry_point(self):
        self.assertEqual(
            self._scripts().get("s2yt_list_playlist_owners"), "list_playlist_owners"
        )

    def test_every_cli_entry_point_resolves_to_a_function(self):
        scripts = self._scripts()
        self.assertTrue(scripts)
        for name, func in scripts.items():
            self.assertTrue(callable(getattr(cli, func, None)), f"{name} -> cli.{func}")


if __name__ == "__main__":
    unittest.main()
