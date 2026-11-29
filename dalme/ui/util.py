from __future__ import annotations

from pathlib import Path

from gi.repository import Gdk, Gio, GLib, GObject


def clip_content_provider(path: Path) -> Gdk.ContentProvider:
    """Clipboard/drag content for a file, understood by GTK and Qt apps,
    file managers, browsers and Electron apps like Discord."""
    uri = Gio.File.new_for_path(str(path)).get_uri()
    providers = []
    try:
        file_list = Gdk.FileList.new_from_list([Gio.File.new_for_path(str(path))])
        value = GObject.Value(Gdk.FileList, file_list)
        providers.append(Gdk.ContentProvider.new_for_value(value))
    except (TypeError, AttributeError):
        pass
    providers += [
        Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(f"{uri}\r\n".encode())),
        Gdk.ContentProvider.new_for_bytes("x-special/gnome-copied-files",
                                          GLib.Bytes.new(f"copy\n{uri}".encode())),
        Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8",
                                          GLib.Bytes.new(str(path).encode())),
    ]
    return Gdk.ContentProvider.new_union(providers)


def show_in_folder(path: Path) -> None:
    """Open the file manager with the file selected (falls back to the folder)."""
    uri = Gio.File.new_for_path(str(path)).get_uri()
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync("org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
                      "org.freedesktop.FileManager1", "ShowItems",
                      GLib.Variant("(ass)", ([uri], "")), None,
                      Gio.DBusCallFlags.NONE, 3000, None)
        return
    except GLib.Error:
        pass
    folder = path if path.is_dir() else path.parent
    Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(str(folder)).get_uri(), None)
