"""Global hotkeys through the XDG GlobalShortcuts portal.

Works on KDE Plasma 6, GNOME 48+ and Hyprland (and any other desktop whose
portal backend implements GlobalShortcuts). The desktop owns the actual key
binding: KDE and GNOME show a dialog the first time; on Hyprland the user
binds the key in hyprland.conf with the `global` dispatcher.

Where the portal is missing (X11 sessions, older desktops), users bind
`dalme save` to a key in their desktop's own shortcut settings.
"""
from __future__ import annotations

import os
import random
from pathlib import Path
import string

from gi.repository import Gio, GLib, GObject

from .config import APP_ID

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
IFACE = "org.freedesktop.portal.GlobalShortcuts"

SHORTCUTS = [
    ("save-clip", "Save a clip of the last moments", "F8"),
    ("toggle-recording", "Start or stop a full recording", "ALT+F8"),
]


def _token() -> str:
    return "dalme_" + "".join(random.choices(string.ascii_lowercase + string.digits, k=10))


class Hotkeys(GObject.Object):
    __gsignals__ = {
        "activated": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "status-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self) -> None:
        super().__init__()
        self.available = False
        self.status = "Not set up yet"
        self.triggers: dict[str, str] = {}
        self.version = 0
        self._bus: Gio.DBusConnection | None = None
        self._session: str | None = None
        self._subs: list[int] = []

    @staticmethod
    def is_hyprland() -> bool:
        return bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))

    def setup(self) -> None:
        try:
            # A private connection: GTK has already talked to the portal on
            # the shared one, and the app id must be registered before any
            # other portal call on a connection.
            self._bus = Gio.DBusConnection.new_for_address_sync(
                Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
            self._register_app_id()
            ver = self._bus.call_sync(
                PORTAL_BUS, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (IFACE, "version")), GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NONE, 3000, None)
            self.version = ver.unpack()[0]
        except GLib.Error:
            self._set_status(False, "Your desktop doesn't offer global shortcuts. "
                                    "Bind “dalme save” to a key in your desktop's keyboard settings.")
            return
        self._subs.append(self._bus.signal_subscribe(
            PORTAL_BUS, IFACE, "Activated", PORTAL_PATH, None,
            Gio.DBusSignalFlags.NONE, self._on_activated))
        self._subs.append(self._bus.signal_subscribe(
            PORTAL_BUS, IFACE, "ShortcutsChanged", PORTAL_PATH, None,
            Gio.DBusSignalFlags.NONE, self._on_changed))
        self._request("CreateSession", lambda token: GLib.Variant("(a{sv})", ({
            "handle_token": GLib.Variant("s", token),
            "session_handle_token": GLib.Variant("s", _token()),
        },)), self._on_session)

    def configure(self) -> bool:
        """Open the desktop's own shortcut editor (portal v2). Returns success."""
        if not self._session or self.version < 2 or not self._bus:
            return False
        try:
            self._bus.call_sync(
                PORTAL_BUS, PORTAL_PATH, IFACE, "ConfigureShortcuts",
                GLib.Variant("(osa{sv})", (self._session, "", {})), None,
                Gio.DBusCallFlags.NONE, 5000, None)
            return True
        except GLib.Error as e:
            print(f"dalme: ConfigureShortcuts failed: {e.message}")
            return False

    @staticmethod
    def hyprland_uses_lua() -> bool:
        dirs = {Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"),
                Path.home() / ".config"}
        return any((d / "hypr" / "hyprland.lua").exists() for d in dirs)

    def hyprland_binds(self) -> str:
        """Lines to paste into the Hyprland config (Lua or classic syntax).

        The binds are non-consuming, so the game still sees the key press.
        """
        lines = []
        lua = self.hyprland_uses_lua()
        for sid, _desc, trig in SHORTCUTS:
            *mods, key = trig.split("+")
            if lua:
                combo = " + ".join(mods + [key])
                lines.append(f'hl.bind("{combo}", hl.dsp.global("{APP_ID}:{sid}"), '
                             "{ non_consuming = true })")
            else:
                lines.append(f"bindn = {' '.join(mods)}, {key}, global, {APP_ID}:{sid}")
        return "\n".join(lines)

    def hyprland_autostart(self) -> str:
        from .autostart import launcher
        cmd = f"{launcher()} --background"
        if self.hyprland_uses_lua():
            return f'hl.on("hyprland.start", function() hl.exec_cmd("{cmd}") end)'
        return f"exec-once = {cmd}"

    # -- internals ---------------------------------------------------------
    def _register_app_id(self) -> None:
        # Tells the portal who we are when not running in Flatpak/Snap, so
        # KDE and GNOME remember the binding under our .desktop file.
        try:
            self._bus.call_sync(
                PORTAL_BUS, PORTAL_PATH, "org.freedesktop.host.portal.Registry", "Register",
                GLib.Variant("(sa{sv})", (APP_ID, {})), None,
                Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error as e:
            # Older xdg-desktop-portal (< 1.19) or already identified.
            print(f"dalme: portal app registration failed: {e.message}")

    def _request(self, method: str, make_args, on_response) -> None:
        token = _token()
        sender = self._bus.get_unique_name()[1:].replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{token}"
        sub = [0]

        def response(_c, _s, _p, _i, _n, params):
            self._bus.signal_unsubscribe(sub[0])
            code, results = params.unpack()
            on_response(code, results)

        sub[0] = self._bus.signal_subscribe(
            PORTAL_BUS, "org.freedesktop.portal.Request", "Response", path, None,
            Gio.DBusSignalFlags.NONE, response)

        def done(bus, res):
            try:
                bus.call_finish(res)
            except GLib.Error as e:
                self._bus.signal_unsubscribe(sub[0])
                self._set_status(False, f"Global shortcuts failed: {e.message}")
        self._bus.call(PORTAL_BUS, PORTAL_PATH, IFACE, method, make_args(token),
                       GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, -1, None, done)

    def _on_session(self, code: int, results: dict) -> None:
        if code != 0:
            self._set_status(False, "Global shortcuts were refused.")
            return
        self._session = results.get("session_handle")
        shortcuts = [(sid, {"description": GLib.Variant("s", desc),
                            "preferred_trigger": GLib.Variant("s", trig)})
                     for sid, desc, trig in SHORTCUTS]
        self._request("BindShortcuts", lambda token: GLib.Variant(
            "(oa(sa{sv})sa{sv})",
            (self._session, shortcuts, "", {"handle_token": GLib.Variant("s", token)})),
            self._on_bound)

    def _on_bound(self, code: int, results: dict) -> None:
        if code == 1:
            self._set_status(False, "Shortcut setup was cancelled.")
            return
        if code != 0:
            self._set_status(False, "Global shortcuts couldn't be set up.")
            return
        self._read_triggers(results.get("shortcuts", []))

    def _read_triggers(self, shortcuts) -> None:
        self.triggers = {sid: (props.get("trigger_description") or "").strip()
                         for sid, props in shortcuts}
        save = self.triggers.get("save-clip")
        if save:
            self._set_status(True, f"Save clip: {save}")
        elif self.is_hyprland():
            self._set_status(True, "Registered — bind the keys in your Hyprland config (below)")
        else:
            self._set_status(True, "Registered — no key assigned yet")

    def _on_activated(self, _c, _s, _p, _i, _n, params) -> None:
        session, sid, _ts, _opts = params.unpack()
        if session == self._session:
            self.emit("activated", sid)

    def _on_changed(self, _c, _s, _p, _i, _n, params) -> None:
        session, shortcuts = params.unpack()
        if session == self._session:
            self._read_triggers(shortcuts)

    def _set_status(self, ok: bool, text: str) -> None:
        self.available = ok
        self.status = text
        self.emit("status-changed")
