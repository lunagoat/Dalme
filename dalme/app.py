"""Dalme application: one process that owns the replay buffer, hotkeys,
tray icon and (when open) the window.

GApplication makes it single-instance: running `dalme save` while Dalme is
running forwards the command to the running instance over D-Bus.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __version__, media  # noqa: E402
from .config import APP_ID, Config  # noqa: E402
from .hotkeys import Hotkeys  # noqa: E402
from .library import Library  # noqa: E402
from .notify import Notifier, play_save_sound  # noqa: E402
from .recorder import Recorder, State, gsr_available  # noqa: E402
from .tray import Tray  # noqa: E402

PKG_DIR = Path(__file__).resolve().parent
DATA_DIR = PKG_DIR.parent / "data"

USAGE = """Usage: dalme [COMMAND]

Commands:
  (none)          Open the Dalme window (starts Dalme if needed)
  --background    Start Dalme hidden (for autostart)
  save [SECONDS]  Save a clip of the replay buffer (optionally only the last N s)
  record          Start/stop a full recording
  toggle          Turn the replay buffer on/off
  open FILE       Open a video in the clip editor
  status          Print the replay buffer state
  quit            Stop recording and quit Dalme
"""


class DalmeApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        GLib.set_application_name("Dalme")
        self.window = None
        self._services_started = False
        self._held = False
        self._told_background = False
        self.config: Config | None = None

    # -- lifecycle -----------------------------------------------------------------
    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self.config = Config()
        self.library = Library(self.config.clips_dir)
        self.recorder = Recorder(self.config, self.library)
        self.hotkeys = Hotkeys()
        self.notifier = Notifier(on_action=self._on_notification_action)

        icon_dir = DATA_DIR / "icons"
        if icon_dir.is_dir():  # running from a source checkout
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(icon_dir))
        css = Gtk.CssProvider()
        css.load_from_path(str(PKG_DIR / "ui" / "style.css"))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        for name, fn in [("settings", self._show_settings), ("folder-rules", self._show_folder_rules),
                         ("about", self._show_about),
                         ("quit", lambda: self.quit_app()), ("show", self.show_window),
                         ("open-folder", self._open_folder), ("rescan", self.rescan),
                         ("save-clip", lambda: self.recorder.save_clip())]:
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, fn=fn: fn())
            self.add_action(a)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.settings", ["<Control>comma"])
        self.set_accels_for_action("window.close", ["<Control>w"])

    def _start_services(self) -> None:
        if self._services_started:
            return
        self._services_started = True
        from . import autostart
        autostart.ensure_desktop_entry()
        self.hold()
        self._held = True

        self.recorder.connect("clip-saved", self._on_clip_saved)
        self.recorder.connect("save-failed", self._on_save_failed)
        self.recorder.connect("state-changed", lambda *_: self._update_tray())
        self.recorder.connect("recording-changed", self._on_recording_changed)
        self.hotkeys.connect("activated", self._on_hotkey)
        self.hotkeys.connect("status-changed", lambda *_: self.window and self.window.refresh())
        self.hotkeys.setup()

        self.tray = Tray(on_activate=self.show_window, items=self._tray_items,
                         icon_theme_path=str(DATA_DIR / "icons") if (DATA_DIR / "icons").is_dir() else "")
        self.tray.start()

        if self.config["start_replay_on_launch"] and gsr_available():
            self.recorder.enable()
        self.rescan(quiet=True)

    def quit_app(self) -> None:
        self.recorder.shutdown()
        if self.window:
            self.window.destroy()
        if self._held:
            self.release()
            self._held = False
        self.quit()

    # -- command line --------------------------------------------------------------
    def do_command_line(self, cmdline: Gio.ApplicationCommandLine) -> int:
        args = cmdline.get_arguments()[1:]
        first_run = not self._services_started
        cmd = args[0] if args else ""

        if cmd in ("-h", "--help", "help"):
            cmdline.print_literal(USAGE)
            return 0
        if cmd in ("--version", "version"):
            cmdline.print_literal(f"Dalme {__version__}\n")
            return 0
        if cmd in ("save", "record", "toggle", "status", "quit") and first_run:
            # Nothing is running; don't start the whole app just to fail.
            if cmd == "status":
                cmdline.print_literal("not running\n")
                return 1
            cmdline.printerr_literal("Dalme isn't running. Start it with: dalme --background\n")
            return 1

        if cmd == "save":
            secs = None
            if len(args) > 1:
                try:
                    secs = max(1, int(args[1]))
                except ValueError:
                    cmdline.printerr_literal("save takes a number of seconds\n")
                    return 2
            self.recorder.save_clip(secs)
            return 0
        if cmd == "record":
            self.recorder.toggle_recording()
            return 0
        if cmd == "toggle":
            self.recorder.toggle()
            return 0
        if cmd == "status":
            r = self.recorder
            line = r.state + (" (recording)" if r.recording else "")
            if r.current_game:
                line += f" game={r.current_game.name}"
            if r.error and r.state != State.RUNNING:
                line += f" error={r.error}"
            cmdline.print_literal(line + "\n")
            return 0
        if cmd == "quit":
            GLib.idle_add(lambda: self.quit_app() and False)
            return 0
        if cmd == "open":
            if len(args) < 2:
                cmdline.printerr_literal("open takes a file\n")
                return 2
            path = Path(cmdline.create_file_for_arg(args[1]).get_path() or "")
            if not path.is_file():
                cmdline.printerr_literal(f"No such file: {args[1]}\n")
                return 1
            self._start_services()
            self.show_window()
            clip = self.library.get(path)
            if clip is None:
                try:
                    clip = self.library.add(path)
                except OSError as e:
                    cmdline.printerr_literal(f"Can't open {path}: {e}\n")
                    return 1
            self.window.open_clip(clip)
            self.window.refresh()
            return 0
        if cmd and cmd not in ("--background", "--hidden", "show"):
            cmdline.printerr_literal(f"Unknown command: {cmd}\n\n{USAGE}")
            return 2

        self._start_services()
        if cmd in ("--background", "--hidden"):
            if first_run and not gsr_available():
                self.notifier.notify("Dalme can't record",
                                     "gpu-screen-recorder is not installed.", urgency=2)
            return 0
        self.show_window()
        return 0

    def do_activate(self) -> None:
        self._start_services()
        self.show_window()

    # -- window ----------------------------------------------------------------------
    def show_window(self) -> None:
        if self.window is None:
            from .ui.window import MainWindow
            self.window = MainWindow(self)
        self.window.set_visible(True)
        self.window.present()

    def on_window_hidden(self) -> None:
        if not self._told_background:
            self._told_background = True
            if self.recorder.enabled:
                key = self.hotkeys.triggers.get("save-clip")
                self.notifier.notify("Dalme is still running",
                                     f"Press {key} to save a clip." if key else
                                     "The replay buffer keeps running in the background.")

    def _show_settings(self, initial_page: str | None = None) -> None:
        self.show_window()
        from .ui.settings import SettingsDialog
        SettingsDialog(self, initial_page=initial_page).present(self.window)

    def _show_folder_rules(self) -> None:
        self._show_settings(initial_page="folders")

    def _show_about(self) -> None:
        self.show_window()
        about = Adw.AboutDialog(
            application_name="Dalme", application_icon=APP_ID, version=__version__,
            comments="Instant replay clipping for Linux.\n"
                     "Records with gpu-screen-recorder on AMD, Intel and NVIDIA.",
            license_type=Gtk.License.MIT_X11)
        about.present(self.window)

    def _open_folder(self) -> None:
        self.config.clips_dir.mkdir(parents=True, exist_ok=True)
        Gio.AppInfo.launch_default_for_uri(
            Gio.File.new_for_path(str(self.config.clips_dir)).get_uri(), None)

    # -- library ---------------------------------------------------------------------
    def rescan(self, quiet: bool = False) -> None:
        def work():
            added = self.library.scan()
            GLib.idle_add(done, added)

        def done(added):
            if self.window:
                self.window.refresh()
                if not quiet:
                    self.window.toast(f"Found {added} new clip{'s' if added != 1 else ''}"
                                      if added else "Library is up to date")
            return False
        threading.Thread(target=work, daemon=True).start()

    def index_async(self, path: Path, game: str = "") -> None:
        def work():
            try:
                self.library.add(path, game=game)
            except OSError:
                pass
            GLib.idle_add(lambda: (self.window and self.window.refresh()) and False)
        threading.Thread(target=work, daemon=True).start()

    def on_clips_dir_changed(self) -> None:
        self.library.clips_dir = self.config.clips_dir
        self.rescan(quiet=True)

    def setup_issues(self) -> str:
        missing = []
        if not gsr_available():
            missing.append("gpu-screen-recorder")
        if not media.ffmpeg_available():
            missing.append("ffmpeg")
        if missing:
            return (f"Missing {' and '.join(missing)} — install with: "
                    f"sudo pacman -S {' '.join(missing)}")
        return ""

    # -- events ------------------------------------------------------------------------
    def _on_hotkey(self, _hk, sid: str) -> None:
        if sid == "save-clip":
            self.recorder.save_clip()
        elif sid == "toggle-recording":
            self.recorder.toggle_recording()

    def _on_clip_saved(self, _rec, path: str, game: str) -> None:
        if self.config["sound_on_save"]:
            play_save_sound()
        clip = self.library.get(Path(path))
        if self.config["notify_on_save"]:
            body = game or "Desktop"
            if clip and clip.duration:
                body += f" · {media.fmt_duration(clip.duration)}"
            thumb = media.thumb_path(Path(path))
            self.notifier.notify("Clip saved", body,
                                 actions=[("default", "Open"), ("open", "Open")],
                                 data=path, image=str(thumb) if thumb.exists() else None)
        if self.window:
            self.window.refresh()

    def _on_save_failed(self, _rec, msg: str) -> None:
        self.notifier.notify("Couldn't save clip", msg, urgency=1)
        if self.window and self.window.get_visible():
            self.window.toast(msg)

    def _on_recording_changed(self, _rec, recording: bool) -> None:
        self._update_tray()
        if recording:
            self.notifier.notify("Recording started", "Press the record key again to stop.")

    def _on_notification_action(self, key: str, path: str) -> None:
        if key in ("default", "open") and path:
            self.show_window()
            clip = self.library.get(Path(path))
            if clip:
                self.window.open_clip(clip)

    # -- tray ------------------------------------------------------------------------
    def _tray_items(self):
        r = self.recorder
        running = r.state == State.RUNNING
        return [
            ("Open Dalme", self.show_window),
            None,
            ("Save Clip", (lambda: r.save_clip()) if running else None),
            ("Stop Recording" if r.recording else "Start Recording",
             (lambda: r.toggle_recording()) if running else None),
            ("Turn Replay Buffer Off" if r.enabled else "Turn Replay Buffer On", r.toggle),
            None,
            ("Quit Dalme", self.quit_app),
        ]

    def _update_tray(self) -> None:
        r = self.recorder
        if not hasattr(self, "tray"):
            return
        if r.recording:
            icon, tip = "media-record", "Recording"
        elif r.state == State.RUNNING:
            icon, tip = APP_ID, f"Replay buffer on (last {self.config['buffer_seconds']} s)"
        elif r.state == State.WAITING:
            icon, tip = APP_ID + "-idle", "Waiting for a game"
        elif r.state == State.ERROR:
            icon, tip = APP_ID + "-idle", f"Stopped: {r.error}"
        else:
            icon, tip = APP_ID + "-idle", "Replay buffer off"
        self.tray.update(icon=icon, tooltip=tip)


def _apply_driver_workarounds() -> None:
    """NVIDIA's proprietary driver segfaults when GTK's GStreamer video sink
    shares GL textures with it (in playback and on teardown). With GL off in
    GDK, video frames go through memory and GTK renders with Vulkan instead.
    AMD/Intel (Mesa) keep the faster GL path."""
    if os.environ.get("GDK_DISABLE") or os.environ.get("DALME_KEEP_GL"):
        return
    if os.path.exists("/proc/driver/nvidia/version"):
        os.environ["GDK_DISABLE"] = "gl"


def main() -> int:
    _apply_driver_workarounds()
    app = DalmeApp()
    return app.run(sys.argv)
