"""Preferences dialog."""
from __future__ import annotations

import os

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import autostart, rules
from ..config import (BUFFER_CHOICES, CODEC_CHOICES, FPS_CHOICES, MODE_CHOICES,
                      QUALITY_CHOICES, RESOLUTION_CHOICES)
from ..hotkeys import Hotkeys
from ..recorder import list_capture_options
from .folder_rules import FolderRulesSection


class SettingsDialog(Adw.PreferencesDialog):
    def __init__(self, app, initial_page: str | None = None) -> None:
        super().__init__(title="Settings", search_enabled=False)
        self.app = app
        self.config = app.config
        self._folders = FolderRulesSection(self, app)
        self.add(self._recording_page())
        self.add(self._folders.page)
        general = self._general_page()
        self.add(general)

        target = initial_page or os.environ.get("DALME_SETTINGS_PAGE")
        if target == "general":
            self.set_visible_page(general)
        elif target == "folders":
            self.set_visible_page(self._folders.page)

    # -- helpers -----------------------------------------------------------------
    def _combo(self, title: str, key: str, choices: list, subtitle: str = "") -> Adw.ComboRow:
        """choices: [(value, label)]. Keeps an unknown current value selectable."""
        current = self.config[key]
        if current not in [v for v, _ in choices]:
            choices = choices + [(current, str(current))]
        row = Adw.ComboRow(title=title, subtitle=subtitle,
                           model=Gtk.StringList.new([label for _, label in choices]))
        row.set_selected([v for v, _ in choices].index(current))
        row.connect("notify::selected",
                    lambda r, _p: self.config.set(key, choices[r.get_selected()][0]))
        return row

    def _switch(self, title: str, key: str, subtitle: str = "", on_change=None) -> Adw.SwitchRow:
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=bool(self.config[key]))

        def changed(r, _p):
            self.config.set(key, r.get_active())
            if on_change:
                on_change(r.get_active())
        row.connect("notify::active", changed)
        return row

    # -- pages -------------------------------------------------------------------
    def _recording_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage(title="Recording", icon_name="media-record-symbolic")

        g = Adw.PreferencesGroup(title="Replay buffer",
                                 description="Dalme keeps the last moments of your screen in "
                                             "memory and saves them when you press the clip key.")
        g.add(self._combo("Record", "mode", MODE_CHOICES,
                          "“During games” starts the buffer when a Steam, Proton, Wine, Lutris, Heroic game or folder rule runs"))
        g.add(self._combo("Clip length", "buffer_seconds",
                          [(s, f"{s} seconds" if s < 120 else f"{s // 60} minutes") for s in BUFFER_CHOICES]))
        g.add(self._combo("Screen", "capture", list_capture_options()))
        g.add(self._combo("Frame rate", "fps", [(f, f"{f} fps") for f in FPS_CHOICES]))
        g.add(self._combo("Quality", "quality", QUALITY_CHOICES,
                          "Very high is a good balance; Ultra makes large files"))
        g.add(self._combo("Resolution", "resolution_limit", RESOLUTION_CHOICES))
        g.add(self._combo("Video codec", "codec", CODEC_CHOICES,
                          "H.264 plays everywhere, including Discord embeds. AV1 needs a newer GPU"))
        g.add(self._switch("Show mouse cursor", "cursor"))
        g.add(self._combo("Keep buffer in", "replay_storage",
                          [("ram", "Memory"), ("disk", "Disk")],
                          "Memory is fastest; disk suits very long clips"))
        page.add(g)

        g = Adw.PreferencesGroup(title="Audio")
        g.add(self._switch("Desktop audio", "record_desktop_audio", "Game and everything else you hear"))
        g.add(self._switch("Microphone", "record_mic", "Your default input device"))
        g.add(self._switch("Separate audio tracks", "separate_audio_tracks",
                           "Desktop and mic on their own tracks, for video editors. "
                           "Most players and Discord only play the first track."))
        page.add(g)
        return page

    def _general_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage(title="General", icon_name="emblem-system-symbolic")

        # Hotkeys
        g = Adw.PreferencesGroup(title="Hotkeys")
        hk = self.app.hotkeys
        status = Adw.ActionRow(title="Global shortcuts", subtitle=hk.status)
        status.set_subtitle_selectable(True)
        hk.connect("status-changed", lambda h: status.set_subtitle(h.status))
        if hk.version >= 2 and not Hotkeys.is_hyprland():
            btn = Gtk.Button(label="Change…", valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda *_: hk.configure()
                        or self.add_toast(Adw.Toast(title="Your desktop couldn't open its shortcut editor")))
            status.add_suffix(btn)
        g.add(status)
        if Hotkeys.is_hyprland():
            cfg = "hyprland.lua" if hk.hyprland_uses_lua() else "hyprland.conf"
            row = Adw.ActionRow(title="Hyprland",
                                subtitle=f"Add these lines to {cfg}:\n" + hk.hyprland_binds())
            row.set_subtitle_selectable(True)
            row.add_css_class("property")
            copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text="Copy")
            copy.add_css_class("flat")
            copy.connect("clicked", lambda *_: (Gdk.Display.get_default().get_clipboard()
                                                .set(hk.hyprland_binds()),
                                                self.add_toast(Adw.Toast(title="Copied"))))
            row.add_suffix(copy)
            g.add(row)
        cli = Adw.ActionRow(title="Commands for custom keybinds",
                            subtitle="dalme save · dalme save 30 · dalme record · dalme toggle")
        cli.set_subtitle_selectable(True)
        g.add(cli)
        page.add(g)

        # Clips
        g = Adw.PreferencesGroup(title="Clips")
        folder = Adw.ActionRow(title="Clips folder", subtitle=str(self.config.clips_dir))
        folder.set_subtitle_selectable(True)
        pick = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER,
                          tooltip_text="Choose folder")
        pick.add_css_class("flat")
        pick.connect("clicked", lambda *_: self._choose_folder(folder))
        folder.add_suffix(pick)
        g.add(folder)
        self._org_switch = self._switch("Sort clips into game folders", "organize_by_game",
                                        on_change=lambda _active: self._folders.sync_organize_banner())
        g.add(self._org_switch)
        rules_row = Adw.ActionRow(title="Custom folder names", activatable=True)
        rules_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))

        def update_rules_sub(*_args):
            n = len(rules.normalized_rules(self.config["window_rules"]))
            rules_row.set_subtitle(
                f"{n} rule{'s' if n != 1 else ''} configured" if n
                else "Name folders per window or app")
        update_rules_sub()
        self._rules_row_updater = update_rules_sub
        self.config.connect(self._on_cfg)
        self.connect("closed", self._on_closed)
        rules_row.connect("activated", lambda *_: self.set_visible_page(self._folders.page))
        g.add(rules_row)
        g.add(self._combo("Share size limit", "discord_size_mb",
                          [(10, "10 MB (Discord free)"), (25, "25 MB"), (50, "50 MB (Discord Nitro Basic)"),
                           (100, "100 MB"), (500, "500 MB (Discord Nitro)")],
                          "Target size for “Compress for sharing”"))
        page.add(g)

        # Behaviour
        g = Adw.PreferencesGroup(title="Behavior")
        hypr_note = (f"Hyprland doesn't read autostart entries; add this to your config instead:\n"
                     f"{hk.hyprland_autostart()}"
                     if Hotkeys.is_hyprland() else "Starts hidden, with the replay buffer on")
        login = Adw.SwitchRow(title="Start Dalme when you log in", subtitle=hypr_note,
                              active=autostart.is_enabled(), subtitle_selectable=True)
        login.connect("notify::active", lambda r, _p: autostart.set_enabled(r.get_active()))
        g.add(login)
        g.add(self._switch("Turn on the replay buffer when Dalme starts", "start_replay_on_launch"))
        g.add(self._switch("Keep running when the window is closed", "close_to_background",
                           "Hotkeys keep working; quit from the menu or tray icon"))
        g.add(self._switch("Notify when a clip is saved", "notify_on_save"))
        g.add(self._switch("Play a sound when a clip is saved", "sound_on_save"))
        page.add(g)
        return page

    def _choose_folder(self, row: Adw.ActionRow) -> None:
        dialog = Gtk.FileDialog(title="Choose Clips Folder")
        dialog.set_initial_folder(Gio.File.new_for_path(str(self.config.clips_dir.parent)))

        def done(d, res):
            try:
                f = d.select_folder_finish(res)
            except GLib.Error:
                return
            if f and f.get_path():
                self.config.set("clips_dir", f.get_path())
                row.set_subtitle(f.get_path())
                self.app.on_clips_dir_changed()
        dialog.select_folder(self.get_root(), None, done)

    def _on_cfg(self, key: str, value) -> None:
        if key == "window_rules" and hasattr(self, "_rules_row_updater"):
            self._rules_row_updater()
        elif key == "organize_by_game" and hasattr(self, "_org_switch"):
            if self._org_switch.get_active() != bool(value):
                self._org_switch.set_active(bool(value))
            self._folders.sync_organize_banner()

    def _on_closed(self, *_args) -> None:
        try:
            self.config._listeners.remove(self._on_cfg)
        except ValueError:
            pass
