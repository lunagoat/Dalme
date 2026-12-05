"""Unit tests for custom per-window folder rules, discovery, and detection."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from dalme import desktop, games, rules


class TestRuleMatching(unittest.TestCase):
    def setUp(self) -> None:
        self.vey_win = desktop.WindowInfo(
            title="Capture: C3A USB3 Video: C3A USB3 Video — VeyAmux",
            wm_class="gamescope",
            initial_title="VeyAmux",
            pid=12345,
            process="gamescope",
            cmdline="gamescope -W 2560 -H 1440 -r 60 -f -- /home/luna/AppImages/VeyAmux-x86_64.AppImage --capture /dev/video0",
            focused=True,
            focus_order=0,
            monitor="DP-2",
        )
        self.discord_win = desktop.WindowInfo(
            title="(2) Discord | #general",
            wm_class="vesktop",
            initial_title="Discord",
            pid=22222,
            process="vesktop",
            cmdline="/usr/bin/vesktop",
            focused=False,
            focus_order=1,
            monitor="DP-1",
        )

    def test_smart_match_wrapped_gamescope_appimage(self) -> None:
        match, match_by = rules.smart_match_for_window(self.vey_win)
        self.assertEqual(match, "VeyAmux")
        self.assertEqual(match_by, "any")

    def test_smart_match_dedicated_app(self) -> None:
        match, match_by = rules.smart_match_for_window(self.discord_win)
        self.assertEqual(match, "vesktop")
        self.assertEqual(match_by, "any")

    def test_clean_app_token(self) -> None:
        self.assertEqual(rules.clean_app_token("/home/luna/AppImages/VeyAmux-x86_64.AppImage"), "VeyAmux")
        self.assertEqual(rules.clean_app_token("RetroArch-Linux-x86_64.AppImage"), "RetroArch")
        self.assertEqual(rules.clean_app_token("chiaki-ng-v1.9.3-amd64.AppImage"), "chiaki-ng")

    def test_match_modes(self) -> None:
        r_any = {"match": "veyamux", "match_by": "any", "folder": "Series X", "enabled": True}
        r_title = {"match": "C3A USB3", "match_by": "title", "folder": "Series X", "enabled": True}
        r_class = {"match": "gamescope", "match_by": "class", "folder": "Series X", "enabled": True}
        r_proc = {"match": "VeyAmux-x86_64", "match_by": "process", "folder": "Series X", "enabled": True}
        r_disabled = {"match": "veyamux", "match_by": "any", "folder": "Series X", "enabled": False}

        self.assertTrue(rules.rule_matches_window(r_any, self.vey_win))
        self.assertFalse(rules.rule_matches_window(r_any, self.discord_win))
        self.assertTrue(rules.rule_matches_window(r_title, self.vey_win))
        self.assertTrue(rules.rule_matches_window(r_class, self.vey_win))
        self.assertFalse(rules.rule_matches_window(r_class, self.discord_win))
        self.assertTrue(rules.rule_matches_window(r_proc, self.vey_win))
        self.assertFalse(rules.rule_matches_window(r_disabled, self.vey_win))

    def test_filter_candidates_handles_hyphenated_search(self) -> None:
        cands = [
            rules._window_candidate(self.vey_win, "open"),
            rules._window_candidate(self.discord_win, "open"),
        ]
        # User searches "vey-mux" -> tokens ["vey", "mux"] -> matches "VeyAmux"
        hits = rules.filter_candidates(cands, "vey-mux")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].suggested_match, "VeyAmux")

        hits2 = rules.filter_candidates(cands, "VeyAmux")
        self.assertEqual(len(hits2), 1)
        self.assertEqual(hits2[0].suggested_match, "VeyAmux")


class TestDetectGameWithRules(unittest.TestCase):
    def test_focused_rule_matches_and_preserves_monitor(self) -> None:
        win = desktop.WindowInfo(
            title="Capture: C3A USB3 Video — VeyAmux",
            wm_class="gamescope",
            initial_title="VeyAmux",
            pid=999999,
            process="gamescope",
            cmdline="gamescope -- /home/luna/AppImages/VeyAmux-x86_64.AppImage",
            focused=True,
            focus_order=0,
            monitor="DP-2",
        )
        rule_list = [{"match": "VeyAmux", "match_by": "any", "folder": "Series X", "enabled": True}]
        with mock.patch("dalme.games.os.scandir", return_value=[]):
            g = games.detect_game(rules=rule_list, windows=[win])
        self.assertIsNotNone(g)
        self.assertEqual(g.name, "Series X")
        self.assertEqual(g.source, "rule")
        self.assertEqual(g.monitor, "DP-2")

    def test_unfocused_rule_matches_when_other_app_focused(self) -> None:
        discord = desktop.WindowInfo(
            title="Discord", wm_class="vesktop", pid=111, focused=True, focus_order=0, monitor="DP-1"
        )
        vey = desktop.WindowInfo(
            title="Capture — VeyAmux", wm_class="gamescope", pid=222, focused=False, focus_order=1, monitor="DP-2"
        )
        rule_list = [{"match": "VeyAmux", "match_by": "any", "folder": "Series X", "enabled": True}]
        with mock.patch("dalme.games.os.scandir", return_value=[]):
            g = games.detect_game(rules=rule_list, windows=[discord, vey])
        self.assertIsNotNone(g)
        self.assertEqual(g.name, "Series X")
        self.assertEqual(g.monitor, "DP-2")

    def test_dalme_focused_uses_previous_window(self) -> None:
        dalme_win = desktop.WindowInfo(
            title="Dalme", wm_class="dev.dalme.Dalme", pid=os.getpid(), focused=True, focus_order=0
        )
        vey = desktop.WindowInfo(
            title="Capture — VeyAmux", wm_class="gamescope", pid=222, focused=False, focus_order=1, monitor="DP-2"
        )
        other = desktop.WindowInfo(
            title="Browser", wm_class="firefox", pid=333, focused=False, focus_order=2, monitor="DP-1"
        )
        rule_list = [
            {"match": "firefox", "match_by": "any", "folder": "Browser", "enabled": True},
            {"match": "VeyAmux", "match_by": "any", "folder": "Series X", "enabled": True},
        ]
        with mock.patch("dalme.games.os.scandir", return_value=[]):
            g = games.detect_game(rules=rule_list, windows=[dalme_win, vey, other])
        self.assertIsNotNone(g)
        self.assertEqual(g.name, "Series X")

    def test_focused_steam_game_beats_background_rule(self) -> None:
        steam_win = desktop.WindowInfo(
            title="ELDEN RING", wm_class="steam_app_1245620", pid=444, focused=True, focus_order=0, monitor="DP-1"
        )
        vey = desktop.WindowInfo(
            title="Capture — VeyAmux", wm_class="gamescope", pid=222, focused=False, focus_order=1, monitor="DP-2"
        )
        rule_list = [{"match": "VeyAmux", "match_by": "any", "folder": "Series X", "enabled": True}]
        with mock.patch("dalme.games.os.scandir", return_value=[]), \
             mock.patch("dalme.games.steam_app_name", return_value="ELDEN RING"):
            g = games.detect_game(rules=rule_list, windows=[steam_win, vey])
        self.assertIsNotNone(g)
        self.assertEqual(g.name, "ELDEN RING")
        self.assertEqual(g.source, "steam")

    def test_rule_can_override_focused_steam_game_folder_name(self) -> None:
        steam_win = desktop.WindowInfo(
            title="ELDEN RING", wm_class="steam_app_1245620", pid=444, focused=True, focus_order=0, monitor="DP-1"
        )
        rule_list = [{"match": "ELDEN RING", "match_by": "any", "folder": "Elden Ring Clips", "enabled": True}]
        with mock.patch("dalme.games.os.scandir", return_value=[]), \
             mock.patch("dalme.games.steam_app_name", return_value="ELDEN RING"):
            g = games.detect_game(rules=rule_list, windows=[steam_win])
        self.assertIsNotNone(g)
        self.assertEqual(g.name, "Elden Ring Clips")
        self.assertEqual(g.source, "rule")

    def test_recent_windows_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            recent_file = tmp_path / "recent_windows.json"
            with mock.patch.object(desktop, "CACHE_DIR", tmp_path), \
                 mock.patch.object(desktop, "RECENT_WINDOWS_FILE", recent_file), \
                 mock.patch.object(desktop, "_last_recent_sig", ()):
                w = desktop.WindowInfo(
                    title="Capture — VeyAmux", wm_class="gamescope",
                    initial_title="VeyAmux", process="gamescope",
                    cmdline="gamescope -- /home/luna/AppImages/VeyAmux-x86_64.AppImage",
                )
                desktop.record_recent_windows([w])
                loaded = desktop.load_recent_windows()
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0].initial_title, "VeyAmux")


if __name__ == "__main__":
    unittest.main()
