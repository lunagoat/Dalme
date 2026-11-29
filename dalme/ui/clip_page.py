"""One clip: playback, trimming, exporting and sharing."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import media
from ..library import Clip
from .trimbar import TrimBar
from .util import clip_content_provider, show_in_folder


class ClipPage(Adw.NavigationPage):
    def __init__(self, window, clip: Clip) -> None:
        super().__init__(title=clip.title, tag="clip")
        self.window = window
        self.app = window.get_application()
        self.clip = clip
        self._export: media.Export | None = None
        self._tick_id = 0

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title_label = Gtk.EditableLabel(text=clip.title, xalign=0.5)
        self.title_label.add_css_class("heading")
        self.title_label.set_tooltip_text("Click to rename")
        self.title_label.connect("notify::editing", self._on_rename)
        header.set_title_widget(self.title_label)

        self.fav_btn = Gtk.ToggleButton(icon_name="starred-symbolic" if clip.favorite else "non-starred-symbolic",
                                        active=clip.favorite, tooltip_text="Favorite")
        self.fav_btn.connect("toggled", self._on_fav)
        delete_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Move to trash")
        delete_btn.connect("clicked", self._on_delete)
        folder_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Show in folder")
        folder_btn.connect("clicked", lambda *_: show_in_folder(self.clip.path))
        copy_btn = Gtk.Button(icon_name="edit-copy-symbolic",
                              tooltip_text="Copy file (paste into Discord, a chat or a file manager)")
        copy_btn.connect("clicked", lambda *_: self._copy(self.clip.path))
        header.pack_end(delete_btn)
        header.pack_end(folder_btn)
        header.pack_end(copy_btn)
        header.pack_end(self.fav_btn)
        toolbar.add_top_bar(header)

        # -- body --------------------------------------------------------------
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=12, margin_bottom=18, margin_start=18, margin_end=18)

        self.media_file = Gtk.MediaFile.new_for_filename(str(clip.path))
        self.video = Gtk.Video(media_stream=self.media_file, autoplay=True, vexpand=True)
        self.video.add_css_class("clip-video")
        self.video.set_size_request(-1, 260)
        frame = Gtk.Frame(child=self.video)
        frame.add_css_class("video-frame")
        box.append(frame)

        # Trim row
        self.trim = TrimBar()
        self.trim.connect("seek", lambda _b, t: self._seek(t))
        self.trim.connect("range-changed", lambda *_: self._update_range_label())
        box.append(self.trim)

        controls = Adw.WrapBox(child_spacing=6, line_spacing=4)
        set_in = Gtk.Button(label="Set start", tooltip_text="Start the clip at the playhead  (I)")
        set_in.connect("clicked", lambda *_: self.trim.set_start(self._pos()))
        set_out = Gtk.Button(label="Set end", tooltip_text="End the clip at the playhead  (O)")
        set_out.connect("clicked", lambda *_: self.trim.set_end(self._pos()))
        reset = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Reset trim")
        reset.connect("clicked", lambda *_: self.trim.reset())
        for b in (set_in, set_out, reset):
            b.add_css_class("flat")
            controls.append(b)
        self.range_label = Gtk.Label(hexpand=True, xalign=1)
        self.range_label.add_css_class("dim-label")
        self.range_label.add_css_class("numeric")
        controls.append(self.range_label)
        box.append(controls)

        # Export row
        actions = Adw.WrapBox(child_spacing=8, line_spacing=8, halign=Gtk.Align.CENTER,
                              margin_top=6, justify=Adw.JustifyMode.NONE)
        self.save_btn = Adw.SplitButton(label="Save trimmed copy")
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.set_tooltip_text("Saves exactly the selected part as a new clip")
        self.save_btn.connect("clicked", lambda *_: self._run_trim(precise=True))
        menu = Gio.Menu()
        menu.append("Fast copy (cuts at keyframes, no quality loss)", "clip.trim-fast")
        self.save_btn.set_menu_model(menu)
        group = Gio.SimpleActionGroup()
        a = Gio.SimpleAction.new("trim-fast", None)
        a.connect("activate", lambda *_: self._run_trim(precise=False))
        group.add_action(a)
        self.insert_action_group("clip", group)

        mb = self.app.config["discord_size_mb"]
        self.compress_btn = Gtk.Button(label=f"Compress for sharing (≤ {mb} MB)")
        self.compress_btn.add_css_class("pill")
        self.compress_btn.set_tooltip_text("Re-encode the selected part to fit chat upload limits "
                                           "(Discord's free limit is 10 MB). Copies the result.")
        self.compress_btn.connect("clicked", lambda *_: self._run_compress())
        actions.append(self.save_btn)
        actions.append(self.compress_btn)

        drag_btn = Gtk.Button(tooltip_text="Drag this into Discord, a browser or a file manager")
        drag_btn.set_child(Adw.ButtonContent(icon_name="send-to-symbolic", label="Drag to share"))
        drag_btn.add_css_class("pill")
        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY)
        drag.connect("prepare", lambda *_: clip_content_provider(self.clip.path))
        drag_btn.add_controller(drag)
        actions.append(drag_btn)
        box.append(actions)

        self.progress = Gtk.ProgressBar(show_text=True, visible=False, margin_top=4)
        self.cancel_btn = Gtk.Button(label="Cancel", visible=False, halign=Gtk.Align.CENTER)
        self.cancel_btn.add_css_class("flat")
        self.cancel_btn.connect("clicked", lambda *_: self._export and self._export.cancel())
        box.append(self.progress)
        box.append(self.cancel_btn)

        # Details
        self.details = Gtk.Label(xalign=0.5, wrap=True)
        self.details.add_css_class("dim-label")
        self.details.add_css_class("caption")
        box.append(self.details)
        self._update_details()

        toolbar.set_content(box)
        self.set_child(toolbar)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self.media_file.connect("notify::duration", self._on_duration)
        self.media_file.connect("notify::error", self._on_media_error)
        self._tick_id = self.add_tick_callback(self._on_tick)
        self.connect("hidden", self._on_hidden)
        if self.media_file.get_duration():
            self._on_duration()
        elif clip.duration:
            self.trim.set_duration(clip.duration)

    # -- playback ------------------------------------------------------------
    def _pos(self) -> float:
        return self.media_file.get_timestamp() / 1e6

    def _seek(self, t: float) -> None:
        if self.media_file.is_seekable():
            self.media_file.seek(int(t * 1e6))

    def _on_duration(self, *_):
        d = self.media_file.get_duration() / 1e6
        if d > 0 and abs(d - self.trim.duration) > 0.05:
            self.trim.set_duration(d)

    def _on_media_error(self, *_):
        err = self.media_file.get_error()
        if err:
            self.window.toast(f"Can't play this clip: {err.message}. "
                              "Is gst-libav installed?")

    def _on_tick(self, *_):
        pos = self._pos()
        self.trim.set_position(pos)
        # Loop inside the trimmed range like a clip editor does.
        if self.trim.is_trimmed and self.media_file.get_playing():
            if pos >= self.trim.end or pos < self.trim.start - 0.25:
                self._seek(self.trim.start)
        return GLib.SOURCE_CONTINUE

    def _on_hidden(self, *_):
        self.media_file.set_playing(False)
        if self._tick_id:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = 0

    def _on_key(self, _ctl, keyval, _code, state):
        if isinstance(self.get_root().get_focus(), Gtk.Text):
            return False
        if keyval in (Gdk.KEY_i, Gdk.KEY_I):
            self.trim.set_start(self._pos())
        elif keyval in (Gdk.KEY_o, Gdk.KEY_O):
            self.trim.set_end(self._pos())
        elif keyval == Gdk.KEY_space:
            self.media_file.set_playing(not self.media_file.get_playing())
        elif keyval == Gdk.KEY_Left:
            self._seek(max(0, self._pos() - 2))
        elif keyval == Gdk.KEY_Right:
            self._seek(self._pos() + 2)
        else:
            return False
        return True

    def _update_range_label(self) -> None:
        t = self.trim
        self.range_label.set_label(
            f"{media.fmt_duration(t.start)} – {media.fmt_duration(t.end)}  ·  "
            f"{media.fmt_duration(t.end - t.start)} selected")
        self.save_btn.set_sensitive(t.is_trimmed and not self._export)

    def _update_details(self) -> None:
        c = self.clip
        parts = []
        if c.game:
            parts.append(c.game)
        parts.append(datetime.fromtimestamp(c.created).strftime("%a %d %b %Y, %H:%M"))
        if c.width:
            parts.append(f"{c.width}×{c.height}")
        parts.append(media.fmt_size(c.size))
        self.details.set_label("  ·  ".join(parts))

    # -- header actions ------------------------------------------------------
    def _on_rename(self, label, _pspec):
        if label.get_editing():
            return
        new = label.get_text().strip()
        if not new or new == self.clip.title:
            label.set_text(self.clip.title)
            return
        playing = self.media_file.get_playing()
        pos = self._pos()
        try:
            self.app.library.rename(self.clip, new)
        except OSError as e:
            self.window.toast(f"Couldn't rename: {e.strerror}")
            label.set_text(self.clip.title)
            return
        label.set_text(self.clip.title)
        self.set_title(self.clip.title)
        # Reopen from the new path so later exports read the right file.
        self.media_file.set_filename(str(self.clip.path))
        self.media_file.seek(int(pos * 1e6))
        self.media_file.set_playing(playing)
        self.window.refresh()

    def _on_fav(self, btn):
        self.app.library.set_favorite(self.clip, btn.get_active())
        btn.set_icon_name("starred-symbolic" if btn.get_active() else "non-starred-symbolic")
        self.window.refresh()

    def _on_delete(self, *_):
        dialog = Adw.AlertDialog(heading="Move clip to trash?",
                                 body=f"“{self.clip.title}” will be moved to the trash.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Move to Trash")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def done(d, res):
            if d.choose_finish(res) == "delete":
                self.media_file.set_playing(False)
                self.media_file.clear()
                self.app.library.trash(self.clip)
                self.window.refresh()
                self.window.nav.pop()
                self.window.toast("Moved to trash")
        dialog.choose(self.window, None, done)

    def _copy(self, path: Path) -> None:
        Gdk.Display.get_default().get_clipboard().set_content(clip_content_provider(path))
        self.window.toast("File copied — paste it into Discord or a folder")

    # -- exports -------------------------------------------------------------
    def _begin_export(self, label: str) -> None:
        self.progress.set_visible(True)
        self.progress.set_fraction(0)
        self.progress.set_text(label)
        self.cancel_btn.set_visible(True)
        self.save_btn.set_sensitive(False)
        self.compress_btn.set_sensitive(False)

    def _end_export(self) -> None:
        self._export = None
        self.progress.set_visible(False)
        self.cancel_btn.set_visible(False)
        self.compress_btn.set_sensitive(True)
        self._update_range_label()

    def _progress(self, label: str):
        def update(fraction: float):
            self.progress.set_fraction(fraction)
            self.progress.set_text(f"{label} {int(fraction * 100)}%")
        return update

    def _run_trim(self, precise: bool) -> None:
        if self._export or not self.trim.is_trimmed:
            return
        out = media.unique_path(self.clip.path.with_name(f"{self.clip.title} (trimmed).mp4"))
        self._begin_export("Trimming…")
        self._export = media.trim(self.clip.path, out, self.trim.start, self.trim.end, precise,
                                  self._progress("Trimming…"), self._export_done(copy=False))

    def _run_compress(self) -> None:
        if self._export:
            return
        mb = self.app.config["discord_size_mb"]
        out = media.unique_path(self.clip.path.with_name(f"{self.clip.title} (share).mp4"))
        self._begin_export("Compressing…")
        self._export = media.compress(self.clip.path, out, self.trim.start, self.trim.end,
                                      float(mb), 1080, self._progress("Compressing…"),
                                      self._export_done(copy=True))

    def _export_done(self, copy: bool):
        def done(ok: bool, result: str):
            self._end_export()
            if not ok:
                if result != "Cancelled":
                    self.window.toast(f"Export failed: {result.splitlines()[-1][:160]}")
                return
            path = Path(result)
            self.app.index_async(path, self.clip.game)
            if copy:
                Gdk.Display.get_default().get_clipboard().set_content(clip_content_provider(path))
            size = media.fmt_size(path.stat().st_size)
            toast = Adw.Toast(
                title=f"Saved {path.name} ({size})" + (" — copied, paste it anywhere" if copy else ""),
                button_label="Show", timeout=6)
            toast.connect("button-clicked", lambda *_: show_in_folder(path))
            self.window.toast_overlay.add_toast(toast)
        return done
