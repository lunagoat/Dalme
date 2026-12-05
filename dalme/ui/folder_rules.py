"""Settings page and searchable picker for per-window / per-app folder rules."""
from __future__ import annotations

import threading

from gi.repository import Adw, GLib, Gtk

from .. import desktop, games, rules
from ..config import MATCH_BY_CHOICES

_SOURCE_LABELS = {
    "open": "Open",
    "recent": "Recent",
    "appimage": "AppImage",
    "steam": "Steam",
    "app": "App",
}
_MAX_VISIBLE_CANDIDATES = 40


def _esc(text: str) -> str:
    return GLib.markup_escape_text(text or "")


class FolderRulesSection:
    """Manages the Folders preferences page inside SettingsDialog."""

    def __init__(self, dialog: Adw.PreferencesDialog, app) -> None:
        self.dialog = dialog
        self.app = app
        self.config = app.config
        self._open_windows: list[desktop.WindowInfo] = []
        self._rule_rows: list[Gtk.Widget] = []

        self.page = Adw.PreferencesPage(title="Folders", icon_name="folder-symbolic", name="folders")

        # Notice if organize_by_game is currently turned off.
        self._org_group = Adw.PreferencesGroup()
        org_row = Adw.ActionRow(
            title="Sort clips into game folders is off",
            subtitle="Turn it on to create a subfolder per rule. Rules still name clips and group them in the library.",
        )
        enable_btn = Gtk.Button(label="Turn On", valign=Gtk.Align.CENTER)
        enable_btn.add_css_class("suggested-action")
        enable_btn.connect("clicked", self._on_enable_organize)
        org_row.add_suffix(enable_btn)
        self._org_group.add(org_row)
        self._org_group.set_visible(not self.config["organize_by_game"])
        self.page.add(self._org_group)

        # Rules group
        self.group = Adw.PreferencesGroup(
            title="Window folder rules",
            description="Name the folder used when clipping a specific window or app. "
                        "Search open windows, recently seen windows, installed apps, AppImages, or Steam games.",
        )
        add_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        add_btn.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add Rule"))
        add_btn.add_css_class("suggested-action")
        add_btn.connect("clicked", lambda *_: self.open_editor())
        self.group.set_header_suffix(add_btn)
        self.page.add(self.group)

        self.refresh_rows()
        self._refresh_open_windows_async()

    def _on_enable_organize(self, *_args) -> None:
        self.config.set("organize_by_game", True)
        self._org_group.set_visible(False)

    def sync_organize_banner(self) -> None:
        self._org_group.set_visible(not self.config["organize_by_game"])

    def _rules(self) -> list[dict]:
        return rules.normalized_rules(self.config["window_rules"])

    def _save_rules(self, items: list[dict]) -> None:
        self.config.set("window_rules", items)
        self.refresh_rows()

    def _refresh_open_windows_async(self) -> None:
        def work():
            wins = desktop.list_windows(record_recent=True) or []
            GLib.idle_add(self._on_open_windows, wins)
        threading.Thread(target=work, daemon=True).start()

    def _on_open_windows(self, wins: list[desktop.WindowInfo]) -> bool:
        self._open_windows = wins
        self.refresh_rows()
        return False

    def refresh_rows(self) -> None:
        for row in self._rule_rows:
            self.group.remove(row)
        self._rule_rows.clear()

        items = self._rules()
        if not items:
            empty = Adw.ActionRow(
                title="No custom folder rules yet",
                subtitle="For example, match “VeyAmux” to save clips into a “Series X” folder.",
            )
            empty.add_prefix(Gtk.Image(icon_name="folder-new-symbolic"))
            self.group.add(empty)
            self._rule_rows.append(empty)
            return

        for idx, rule in enumerate(items):
            is_open = bool(rule["enabled"] and rules.matching_open_windows(rule, self._open_windows))
            sub = rules.rule_summary(rule)
            if not rule["enabled"]:
                sub += " · Paused"
            elif is_open:
                sub += " · Open now"

            row = Adw.ActionRow(
                title=_esc(rule["folder"]),
                subtitle=_esc(sub),
                activatable=True,
                title_lines=1,
                subtitle_lines=2,
            )
            icon = Gtk.Image(icon_name="folder-symbolic")
            if not rule["enabled"]:
                icon.add_css_class("dim-label")
            elif is_open:
                icon.add_css_class("match-live-ok")
            row.add_prefix(icon)

            sw = Gtk.Switch(active=bool(rule["enabled"]), valign=Gtk.Align.CENTER,
                            tooltip_text="Enable or disable rule")
            sw.connect("notify::active", self._on_toggle_rule, idx)
            row.add_suffix(sw)

            delete_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text="Remove rule")
            delete_btn.add_css_class("flat")
            delete_btn.connect("clicked", self._on_delete_rule, idx)
            row.add_suffix(delete_btn)

            row.connect("activated", lambda _r, i=idx: self.open_editor(i))
            self.group.add(row)
            self._rule_rows.append(row)

    def _on_toggle_rule(self, sw: Gtk.Switch, _pspec, idx: int) -> None:
        items = self._rules()
        if 0 <= idx < len(items):
            items[idx] = {**items[idx], "enabled": sw.get_active()}
            self._save_rules(items)

    def _on_delete_rule(self, _btn: Gtk.Button, idx: int) -> None:
        items = self._rules()
        if 0 <= idx < len(items):
            removed = items.pop(idx)
            self._save_rules(items)
            self.dialog.add_toast(Adw.Toast(title=f"Removed “{_esc(removed['folder'])}”"))

    def open_editor(self, edit_index: int | None = None) -> None:
        items = self._rules()
        existing = items[edit_index] if (edit_index is not None and 0 <= edit_index < len(items)) else None

        def on_save(new_rule: dict) -> None:
            current = self._rules()
            if edit_index is not None and 0 <= edit_index < len(current):
                current[edit_index] = new_rule
            else:
                current.append(new_rule)
            self._save_rules(current)
            self.dialog.pop_subpage()
            self.dialog.add_toast(Adw.Toast(title=f"Saved folder rule “{_esc(new_rule['folder'])}”"))

        def on_delete() -> None:
            if edit_index is not None:
                self._on_delete_rule(None, edit_index)
            self.dialog.pop_subpage()

        editor = RuleEditorPage(
            config=self.config,
            existing=existing,
            open_windows=self._open_windows,
            on_save=on_save,
            on_delete=on_delete if existing is not None else None,
        )
        self.dialog.push_subpage(editor)


class RuleEditorPage(Adw.NavigationPage):
    """Subpage for creating or editing a single window/app folder rule."""

    def __init__(self, config, existing: dict | None, open_windows: list[desktop.WindowInfo],
                 on_save, on_delete=None) -> None:
        is_edit = existing is not None
        super().__init__(title="Edit Folder Rule" if is_edit else "Add Folder Rule", tag="rule-editor")
        self.config = config
        self._existing = existing
        self._open_windows = list(open_windows)
        self._candidates: list[rules.Candidate] = []
        self._on_save = on_save
        self._on_delete = on_delete
        self._loading = False
        self._destroyed = False
        self.connect("destroy", lambda *_: setattr(self, "_destroyed", True))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.save_btn = Gtk.Button(label="Save", valign=Gtk.Align.CENTER)
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.connect("clicked", lambda *_: self._submit())
        header.pack_end(self.save_btn)
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()

        # -- 1. Searchable window / app picker -------------------------------
        picker_group = Adw.PreferencesGroup(
            title="Find a window or app",
            description="Pick an open window, or search recently seen windows, installed apps, "
                        "AppImages, and Steam games even when they aren't open.",
        )
        self._refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER,
                                       tooltip_text="Refresh open windows and apps")
        self._refresh_btn.add_css_class("flat")
        self._refresh_btn.connect("clicked", lambda *_: self._load_candidates_async())
        picker_group.set_header_suffix(self._refresh_btn)

        picker_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.search_entry = Gtk.SearchEntry(
            placeholder_text="Search open windows, apps, AppImages, Steam games…",
            hexpand=True,
        )
        self.search_entry.connect("search-changed", lambda *_: self._render_candidates())
        picker_box.append(self.search_entry)

        self.cand_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.cand_list.add_css_class("boxed-list")
        self.cand_scroll = Gtk.ScrolledWindow(
            child=self.cand_list,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            min_content_height=150,
            max_content_height=220,
            propagate_natural_height=True,
        )
        picker_box.append(self.cand_scroll)
        picker_group.add(picker_box)
        page.add(picker_group)

        # -- 2. Rule fields --------------------------------------------------
        rule_group = Adw.PreferencesGroup(title="Folder rule")
        self.match_row = Adw.EntryRow(title="Match window or app")
        if existing:
            self.match_row.set_text(existing["match"])
        self.match_row.connect("changed", lambda *_: self._update_preview())
        self.match_row.connect("entry-activated", lambda *_: self.folder_row.grab_focus())
        rule_group.add(self.match_row)

        self._match_by_values = [v for v, _ in MATCH_BY_CHOICES]
        self.match_by_row = Adw.ComboRow(
            title="Match using",
            model=Gtk.StringList.new([label for _, label in MATCH_BY_CHOICES]),
        )
        cur_by = existing["match_by"] if existing else "any"
        if cur_by in self._match_by_values:
            self.match_by_row.set_selected(self._match_by_values.index(cur_by))
        self.match_by_row.connect("notify::selected", lambda *_: self._update_preview())
        rule_group.add(self.match_by_row)

        self.folder_row = Adw.EntryRow(title="Folder name")
        if existing:
            self.folder_row.set_text(existing["folder"])
        self.folder_row.connect("changed", lambda *_: self._update_preview())
        self.folder_row.connect("entry-activated", lambda *_: self._submit())
        rule_group.add(self.folder_row)

        self.preview_row = Adw.ActionRow(title="Live preview", subtitle_lines=2)
        self._preview_icon = Gtk.Image(icon_name="dialog-information-symbolic")
        self.preview_row.add_prefix(self._preview_icon)
        rule_group.add(self.preview_row)
        page.add(rule_group)

        if on_delete is not None:
            del_group = Adw.PreferencesGroup()
            del_row = Adw.ButtonRow(title="Remove Rule")
            del_row.add_css_class("destructive-action")
            del_row.connect("activated", lambda *_: on_delete())
            del_group.add(del_row)
            page.add(del_group)

        toolbar.set_content(page)
        self.set_child(toolbar)

        self._update_preview()
        self._load_candidates_async()

    def _current_rule(self) -> dict:
        idx = self.match_by_row.get_selected()
        match_by = self._match_by_values[idx] if 0 <= idx < len(self._match_by_values) else "any"
        enabled = self._existing["enabled"] if self._existing else True
        return {
            "match": self.match_row.get_text().strip(),
            "match_by": match_by,
            "folder": self.folder_row.get_text().strip(),
            "enabled": enabled,
        }

    def _update_preview(self) -> None:
        r = self._current_rule()
        valid = bool(r["match"] and r["folder"])
        self.save_btn.set_sensitive(valid)

        for cls in ("match-live-ok", "dim-label"):
            self._preview_icon.remove_css_class(cls)

        folder_part = ""
        if r["folder"]:
            safe = games.safe_name(r["folder"])
            folder_part = f"Saves to {self.config.clips_dir / safe}"

        if not r["match"]:
            self._preview_icon.set_from_icon_name("dialog-information-symbolic")
            self._preview_icon.add_css_class("dim-label")
            self.preview_row.set_title("Pick a window above or type a match")
            self.preview_row.set_subtitle(_esc(folder_part or "Matches are case-insensitive."))
            return

        test_rule = {**r, "enabled": True}
        hits = rules.matching_open_windows(test_rule, self._open_windows)
        if hits:
            win_label = hits[0].title or hits[0].wm_class or hits[0].process
            extra = f" (+{len(hits) - 1} more)" if len(hits) > 1 else ""
            self._preview_icon.set_from_icon_name("emblem-ok-symbolic")
            self._preview_icon.add_css_class("match-live-ok")
            self.preview_row.set_title(_esc(f"Matches open window: “{win_label}”{extra}"))
            self.preview_row.set_subtitle(_esc(folder_part or "Enter a folder name above."))
        else:
            self._preview_icon.set_from_icon_name("dialog-information-symbolic")
            self._preview_icon.add_css_class("dim-label")
            self.preview_row.set_title("Not open right now — will apply automatically when it opens")
            self.preview_row.set_subtitle(_esc(folder_part or "Enter a folder name above."))

    def _load_candidates_async(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._refresh_btn.set_sensitive(False)
        self._show_loading_row()

        def work():
            wins = desktop.list_windows(record_recent=True) or []
            cands = rules.discover_candidates(open_windows=wins)
            GLib.idle_add(self._on_candidates_loaded, wins, cands)
        threading.Thread(target=work, daemon=True).start()

    def _show_loading_row(self) -> None:
        while child := self.cand_list.get_first_child():
            self.cand_list.remove(child)
        row = Adw.ActionRow(title="Scanning windows and installed apps…")
        spinner = Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER)
        row.add_prefix(spinner)
        self.cand_list.append(row)

    def _on_candidates_loaded(self, wins: list[desktop.WindowInfo], cands: list[rules.Candidate]) -> bool:
        self._loading = False
        if self._destroyed:
            return False
        self._refresh_btn.set_sensitive(True)
        self._open_windows = wins
        self._candidates = cands
        self._render_candidates()
        self._update_preview()
        return False

    def _render_candidates(self) -> None:
        while child := self.cand_list.get_first_child():
            self.cand_list.remove(child)

        query = self.search_entry.get_text().strip()
        filtered = rules.filter_candidates(self._candidates, query)

        for cand in filtered[:_MAX_VISIBLE_CANDIDATES]:
            row = Adw.ActionRow(
                title=_esc(cand.label),
                subtitle=_esc(cand.subtitle or f"Matches “{cand.suggested_match}”"),
                activatable=True,
                title_lines=1,
                subtitle_lines=1,
            )
            if cand.icon_name:
                row.add_prefix(Gtk.Image(icon_name=cand.icon_name))
            badge = Gtk.Label(label=_SOURCE_LABELS.get(cand.source, cand.source),
                              valign=Gtk.Align.CENTER)
            badge.add_css_class("source-badge")
            badge.add_css_class(cand.source)
            row.add_suffix(badge)
            row.connect("activated", self._on_pick_candidate, cand)
            self.cand_list.append(row)

        if query:
            custom = Adw.ActionRow(
                title=_esc(f"Use custom match “{query}”"),
                subtitle="Match any window, class, or process containing this text",
                activatable=True,
                title_lines=1,
            )
            custom.add_prefix(Gtk.Image(icon_name="edit-find-symbolic"))
            custom.connect("activated", lambda *_: self._apply_match(query, "any"))
            self.cand_list.append(custom)
        elif not filtered:
            empty = Adw.ActionRow(
                title="No windows or apps found",
                subtitle="Type any window title, app class, or process name in the Match field below.",
            )
            self.cand_list.append(empty)

    def _on_pick_candidate(self, _row: Adw.ActionRow, cand: rules.Candidate) -> None:
        self._apply_match(cand.suggested_match, cand.suggested_match_by)

    def _apply_match(self, match_text: str, match_by: str) -> None:
        self.match_row.set_text(match_text)
        if match_by in self._match_by_values:
            self.match_by_row.set_selected(self._match_by_values.index(match_by))
        self._update_preview()
        if not self.folder_row.get_text().strip():
            self.folder_row.grab_focus()

    def _submit(self) -> None:
        r = rules.normalize_rule(self._current_rule())
        if r is None:
            return
        self._on_save(r)
