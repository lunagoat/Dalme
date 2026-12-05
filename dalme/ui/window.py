"""Main window: replay status, game sidebar and the clip grid."""
from __future__ import annotations

import threading
from datetime import datetime

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from .. import media
from ..library import Clip
from ..recorder import State
from .clip_page import ClipPage
from .util import clip_content_provider, show_in_folder

ALL = "\x00all"
FAVS = "\x00favs"


class ClipItem(GObject.Object):
    def __init__(self, clip: Clip) -> None:
        super().__init__()
        self.clip = clip


def relative_date(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    days = (datetime.now().date() - d.date()).days
    if days == 0:
        return f"Today {d:%H:%M}"
    if days == 1:
        return f"Yesterday {d:%H:%M}"
    if days < 7:
        return d.strftime("%A %H:%M")
    return d.strftime("%d %b %Y")


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app) -> None:
        super().__init__(application=app, title="Dalme", default_width=1100, default_height=720)
        self.app = app
        self.filter = ALL
        self.search = ""
        self._thumb_jobs: set[str] = set()

        self.toast_overlay = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()
        self.toast_overlay.set_child(self.nav)
        self.set_content(self.toast_overlay)
        self.nav.add(self._build_library_page())

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)

        app.recorder.connect("state-changed", lambda *_: self._update_status())
        app.recorder.connect("recording-changed", lambda *_: self._update_status())
        app.hotkeys.connect("status-changed", lambda *_: self._update_status())
        self.connect("close-request", self._on_close)
        self._update_status()
        self.refresh()

    # -- construction ------------------------------------------------------
    def _build_library_page(self) -> Adw.NavigationPage:
        page = Adw.NavigationPage(title="Dalme", tag="library")
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self.sidebar_btn = Gtk.ToggleButton(icon_name="sidebar-show-symbolic",
                                            tooltip_text="Games", active=True)
        header.pack_start(self.sidebar_btn)

        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Open Clips Folder", "app.open-folder")
        section.append("Rescan Clips Folder", "app.rescan")
        menu.append_section(None, section)
        section = Gio.Menu()
        section.append("Folder Rules…", "app.folder-rules")
        section.append("Settings", "app.settings")
        section.append("About Dalme", "app.about")
        section.append("Quit Dalme", "app.quit")
        menu.append_section(None, section)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       primary=True, tooltip_text="Menu"))
        search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic", tooltip_text="Search")
        header.pack_end(search_btn)
        toolbar.add_top_bar(header)

        self.search_bar = Gtk.SearchBar()
        entry = Gtk.SearchEntry(placeholder_text="Search clips", hexpand=True)
        entry.connect("search-changed", self._on_search)
        clamp = Adw.Clamp(maximum_size=500, child=entry)
        self.search_bar.set_child(clamp)
        self.search_bar.connect_entry(entry)
        self.search_bar.set_key_capture_widget(self)
        search_btn.bind_property("active", self.search_bar, "search-mode-enabled",
                                 GObject.BindingFlags.BIDIRECTIONAL)
        toolbar.add_top_bar(self.search_bar)

        self.banner = Adw.Banner(revealed=False)
        self.banner.connect("button-clicked", lambda *_: self.app.activate_action("settings"))
        toolbar.add_top_bar(self.banner)

        # Sidebar: games
        self.sidebar = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.sidebar.add_css_class("navigation-sidebar")
        self.sidebar.connect("row-selected", self._on_sidebar)
        # A separator between Favorites and the game list.
        self.sidebar.set_header_func(
            lambda row, before: row.set_header(
                Gtk.Separator(margin_top=6, margin_bottom=6)
                if before is not None and getattr(before, "key", None) == FAVS else None))
        side_scroll = Gtk.ScrolledWindow(child=self.sidebar, vexpand=True,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)

        # Content: status card + grid
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(self._build_status_card())

        self.store = Gio.ListStore(item_type=ClipItem)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._grid_setup)
        factory.connect("bind", self._grid_bind)
        self.grid = Gtk.GridView(model=Gtk.NoSelection(model=self.store), factory=factory,
                                 max_columns=8, min_columns=1, single_click_activate=True)
        self.grid.add_css_class("clip-grid")
        self.grid.connect("activate", self._on_activate)
        grid_scroll = Gtk.ScrolledWindow(child=self.grid, vexpand=True,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)

        self.empty = Adw.StatusPage(icon_name="dev.dalme.Dalme", vexpand=True,
                                    title="No clips yet")
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(grid_scroll, "grid")
        self.stack.add_named(self.empty, "empty")
        content.append(self.stack)

        self.split = Adw.OverlaySplitView(sidebar=side_scroll, content=content,
                                          min_sidebar_width=200, max_sidebar_width=260)
        self.split.bind_property("show-sidebar", self.sidebar_btn, "active",
                                 GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        toolbar.set_content(self.split)
        page.set_child(toolbar)
        return page

    def _build_status_card(self) -> Gtk.Widget:
        card = Gtk.Box(spacing=12)
        card.add_css_class("card")
        card.add_css_class("status-card")
        self.dot = Gtk.Box(valign=Gtk.Align.CENTER)
        self.dot.add_css_class("status-dot")
        card.append(self.dot)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        self.status_title = Gtk.Label(xalign=0)
        self.status_title.add_css_class("heading")
        self.status_sub = Gtk.Label(xalign=0, wrap=True)
        self.status_sub.add_css_class("dim-label")
        self.status_sub.add_css_class("caption")
        texts.append(self.status_title)
        texts.append(self.status_sub)
        card.append(texts)

        self.save_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        self.save_btn.set_child(Adw.ButtonContent(icon_name="media-seek-backward-symbolic",
                                                  label="Save Clip"))
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.connect("clicked", lambda *_: self.app.recorder.save_clip())
        self.record_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        self.record_btn.add_css_class("record-btn")
        self.record_btn.connect("clicked", lambda *_: self.app.recorder.toggle_recording())
        self.power = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="Replay buffer on/off")
        self._power_handler = self.power.connect("notify::active", self._on_power)
        card.append(self.save_btn)
        card.append(self.record_btn)
        card.append(self.power)
        return card

    # -- grid ------------------------------------------------------------------
    def _grid_setup(self, _f, item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=250)
        box.add_css_class("clip-card")
        overlay = Gtk.Overlay()
        pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        pic.set_size_request(240, 135)
        pic.add_css_class("clip-thumb")
        pic.set_overflow(Gtk.Overflow.HIDDEN)
        overlay.set_child(pic)
        dur = Gtk.Label(halign=Gtk.Align.END, valign=Gtk.Align.END)
        dur.add_css_class("duration-badge")
        overlay.add_overlay(dur)
        fav = Gtk.Image(icon_name="starred-symbolic", halign=Gtk.Align.START,
                        valign=Gtk.Align.START, visible=False)
        fav.add_css_class("fav-badge")
        overlay.add_overlay(fav)
        title = Gtk.Label(xalign=0, ellipsize=3)
        title.add_css_class("clip-title")
        sub = Gtk.Label(xalign=0, ellipsize=3)
        sub.add_css_class("dim-label")
        sub.add_css_class("caption")
        box.append(overlay)
        box.append(title)
        box.append(sub)

        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY)
        drag.connect("prepare", lambda *_: clip_content_provider(item.get_item().clip.path)
                     if item.get_item() else None)
        box.add_controller(drag)

        click = Gtk.GestureClick(button=3)
        click.connect("pressed", lambda g, n, x, y: self._context_menu(item, box, x, y))
        box.add_controller(click)
        item.set_child(box)
        item._w = (pic, dur, fav, title, sub)

    def _grid_bind(self, _f, item: Gtk.ListItem) -> None:
        clip = item.get_item().clip
        pic, dur, fav, title, sub = item._w
        title.set_label(clip.title)
        title.set_tooltip_text(clip.title)
        bits = [b for b in (clip.game, relative_date(clip.created)) if b]
        sub.set_label(" · ".join(bits))
        dur.set_label(media.fmt_duration(clip.duration))
        dur.set_visible(clip.duration > 0)
        fav.set_visible(clip.favorite)
        thumb = media.thumb_path(clip.path)
        if thumb.exists():
            pic.set_filename(str(thumb))
        else:
            pic.set_paintable(None)
            self._make_thumb(clip)

    def _make_thumb(self, clip: Clip) -> None:
        key = str(clip.path)
        if key in self._thumb_jobs:
            return
        self._thumb_jobs.add(key)

        def work():
            media.make_thumbnail(clip.path, clip.duration)
            GLib.idle_add(done)

        def done():
            self._thumb_jobs.discard(key)
            # Rebind the matching row so its picture updates.
            for i in range(self.store.get_n_items()):
                if self.store.get_item(i).clip.path == clip.path:
                    self.store.items_changed(i, 1, 1)
                    break
            return False
        threading.Thread(target=work, daemon=True).start()

    def _context_menu(self, item: Gtk.ListItem, widget: Gtk.Widget, x: float, y: float) -> None:
        if not item.get_item():
            return
        clip = item.get_item().clip
        menu = Gio.Menu()
        menu.append("Open", "ctx.open")
        menu.append("Copy File", "ctx.copy")
        menu.append("Show in Folder", "ctx.folder")
        menu.append("Remove Favorite" if clip.favorite else "Add to Favorites", "ctx.fav")
        menu.append("Move to Trash", "ctx.trash")
        group = Gio.SimpleActionGroup()

        def add(name, fn):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda *_: fn())
            group.add_action(a)
        add("open", lambda: self.open_clip(clip))
        add("copy", lambda: (Gdk.Display.get_default().get_clipboard()
                             .set_content(clip_content_provider(clip.path)),
                             self.toast("File copied — paste it into Discord or a folder")))
        add("folder", lambda: show_in_folder(clip.path))
        add("fav", lambda: (self.app.library.set_favorite(clip, not clip.favorite), self.refresh()))

        def trash():
            self.app.library.trash(clip)
            self.refresh()
            self.toast(f"Moved “{clip.title}” to trash")
        add("trash", trash)
        widget.insert_action_group("ctx", group)
        pop = Gtk.PopoverMenu(menu_model=menu, has_arrow=False)
        pop.set_parent(widget)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()

    def _on_activate(self, _grid, position: int) -> None:
        self.open_clip(self.store.get_item(position).clip)

    def open_clip(self, clip: Clip) -> None:
        if not clip.path.exists():
            self.app.library.forget(clip.path)
            self.refresh()
            self.toast("That clip no longer exists")
            return
        visible = self.nav.get_visible_page()
        if isinstance(visible, ClipPage):
            self.nav.pop()
        self.nav.push(ClipPage(self, clip))

    # -- data --------------------------------------------------------------------
    def refresh(self) -> None:
        lib = self.app.library
        games = lib.games()
        total = sum(n for _g, n in games)
        favs = len(lib.clips(favorites=True))
        self._fill_sidebar(games, total, favs)

        if self.filter == ALL:
            clips = lib.clips(search=self.search)
        elif self.filter == FAVS:
            clips = lib.clips(favorites=True, search=self.search)
        else:
            clips = lib.clips(game=self.filter, search=self.search)
        self.store.splice(0, self.store.get_n_items(), [ClipItem(c) for c in clips])

        if clips:
            self.stack.set_visible_child_name("grid")
        else:
            self.stack.set_visible_child_name("empty")
            if self.search:
                self.empty.set_title("No matching clips")
                self.empty.set_description(None)
            elif self.filter == FAVS:
                self.empty.set_title("No favorites yet")
                self.empty.set_description("Star a clip to keep it here.")
            else:
                key = self.app.hotkeys.triggers.get("save-clip") or "your clip key"
                secs = self.app.config["buffer_seconds"]
                self.empty.set_title("No clips yet")
                self.empty.set_description(
                    f"Press <b>{GLib.markup_escape_text(key)}</b> while playing to save the "
                    f"last {secs} seconds, or use <b>Save Clip</b> above.")

    def _fill_sidebar(self, games, total: int, favs: int) -> None:
        self._filling = True
        while row := self.sidebar.get_row_at_index(0):
            self.sidebar.remove(row)
        entries = [(ALL, "All Clips", "view-grid-symbolic", total),
                   (FAVS, "Favorites", "starred-symbolic", favs)]
        entries += [(g, g or "Other", "input-gaming-symbolic", n) for g, n in games]
        selected = None
        for key, label, icon, count in entries:
            row = Gtk.ListBoxRow()
            row.key = key
            b = Gtk.Box(spacing=10, margin_top=4, margin_bottom=4)
            b.append(Gtk.Image(icon_name=icon))
            name = Gtk.Label(label=label, xalign=0, hexpand=True, ellipsize=3)
            name.set_tooltip_text(label)
            b.append(name)
            c = Gtk.Label(label=str(count))
            c.add_css_class("dim-label")
            c.add_css_class("caption")
            b.append(c)
            row.set_child(b)
            self.sidebar.append(row)
            if key == self.filter:
                selected = row
        if selected is None:
            self.filter = ALL
            selected = self.sidebar.get_row_at_index(0)
        self.sidebar.select_row(selected)
        self._filling = False

    def _on_sidebar(self, _lb, row) -> None:
        if getattr(self, "_filling", False) or row is None or row.key is None:
            return
        if row.key != self.filter:
            self.filter = row.key
            self.refresh()
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)

    def _on_search(self, entry) -> None:
        self.search = entry.get_text().strip()
        self.refresh()

    # -- status --------------------------------------------------------------
    def _update_status(self) -> None:
        r = self.app.recorder
        for cls in ("running", "starting", "waiting", "error", "recording", "stopped"):
            self.dot.remove_css_class(cls)
        state = "recording" if r.recording else r.state
        self.dot.add_css_class(state)

        secs = self.app.config["buffer_seconds"]
        key = self.app.hotkeys.triggers.get("save-clip")
        game = r.current_game.name if r.current_game else None
        if key:
            hint = f"press {key} to clip"
        elif self.app.hotkeys.available:
            hint = "press your clip key (see Settings → General)"
        else:
            hint = "use Save Clip or “dalme save”"
        if r.state == State.RUNNING:
            title = "Recording" if r.recording else "Replay buffer is on"
            sub = f"Keeping the last {secs} s · {hint}"
            if game:
                sub = f"{game} · " + sub
        elif r.state == State.STARTING:
            title = "Starting replay buffer…"
            sub = r.error or "This takes a moment"
        elif r.state == State.WAITING:
            title = "Waiting for a game"
            sub = "The replay buffer starts by itself when a game launches"
        elif r.state == State.ERROR:
            title = "Replay buffer stopped"
            sub = r.error
        else:
            title = "Replay buffer is off"
            sub = "Turn it on to start keeping the last moments"
        self.status_title.set_label(title)
        self.status_sub.set_label(sub)
        self.status_sub.set_tooltip_text(sub)

        running = r.state == State.RUNNING
        self.save_btn.set_sensitive(running)
        self.record_btn.set_sensitive(running)
        self.record_btn.set_child(Adw.ButtonContent(
            icon_name="media-playback-stop-symbolic" if r.recording else "media-record-symbolic",
            label="Stop" if r.recording else "Record"))
        if r.recording:
            self.record_btn.add_css_class("recording")
        else:
            self.record_btn.remove_css_class("recording")
        self.record_btn.set_tooltip_text("Record everything until you press stop, alongside the replay buffer")
        with self.power.handler_block(self._power_handler):
            self.power.set_active(r.enabled)

        issues = self.app.setup_issues()
        if issues:
            self.banner.set_title(issues)
            self.banner.set_button_label(None)
            self.banner.set_revealed(True)
        else:
            self.banner.set_revealed(False)

    def _on_power(self, sw, _pspec) -> None:
        if sw.get_active():
            self.app.recorder.enable()
        else:
            self.app.recorder.disable()

    # -- misc ----------------------------------------------------------------------
    def toast(self, text: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    def _on_close(self, *_):
        if self.app.config["close_to_background"]:
            page = self.nav.get_visible_page()
            if isinstance(page, ClipPage):
                page.media_file.set_playing(False)
            self.set_visible(False)
            self.app.on_window_hidden()
            return True
        self.app.quit_app()
        return True
