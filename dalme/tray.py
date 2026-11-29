"""Tray icon via StatusNotifierItem + a minimal com.canonical.dbusmenu.

GTK 4 has no tray API, so we speak the protocol directly. It shows up in
KDE Plasma, waybar/other bars on Hyprland and Sway, and GNOME with the
AppIndicator extension (enabled by default on many distros). With no tray
host the app keeps working; it just has no icon.
"""
from __future__ import annotations

import os

from gi.repository import Gio, GLib

from .config import APP_ID, APP_NAME

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
    <signal name="NewIcon"/>
    <signal name="NewTitle"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus"><arg type="s"/></signal>
  </interface>
</node>
"""

MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
      <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" direction="in"/><arg type="as" direction="in"/>
      <arg type="a(ia{sv})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" direction="in"/><arg type="s" direction="in"/>
      <arg type="v" direction="in"/><arg type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/>
    </method>
    <method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
    <method name="AboutToShowGroup">
      <arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated"><arg type="a(ia{sv})"/><arg type="a(ias)"/></signal>
    <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
    <signal name="ItemActivationRequested"><arg type="i"/><arg type="u"/></signal>
  </interface>
</node>
"""

ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"


class Tray:
    """items: callable returning [(label, callback) | None-for-separator]."""

    def __init__(self, on_activate, items, icon_theme_path: str = "") -> None:
        self.on_activate = on_activate
        self.items_fn = items
        self.icon_theme_path = icon_theme_path
        self.icon = APP_ID
        self.tooltip = APP_NAME
        self.revision = 1
        self._callbacks: dict[int, object] = {}
        self._layout_cache: list = []
        self._bus: Gio.DBusConnection | None = None
        self._name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"

    def start(self) -> None:
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            return
        sni = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        menu = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        self._bus.register_object(ITEM_PATH, sni, self._sni_call, self._sni_prop, None)
        self._bus.register_object(MENU_PATH, menu, self._menu_call, self._menu_prop, None)
        Gio.bus_own_name_on_connection(self._bus, self._name, Gio.BusNameOwnerFlags.NONE,
                                       None, None)
        # (Re-)register whenever a tray host appears, e.g. after a bar restart.
        Gio.bus_watch_name_on_connection(self._bus, "org.kde.StatusNotifierWatcher",
                                         Gio.BusNameWatcherFlags.NONE,
                                         lambda *_: self._register(), None)

    def _register(self) -> None:
        self._bus.call("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                       "org.kde.StatusNotifierWatcher", "RegisterStatusNotifierItem",
                       GLib.Variant("(s)", (self._name,)), None, Gio.DBusCallFlags.NONE,
                       3000, None, lambda b, r: self._finish(b, r))

    @staticmethod
    def _finish(bus, res) -> None:
        try:
            bus.call_finish(res)
        except GLib.Error as e:
            print(f"dalme: tray registration failed: {e.message}")

    # -- updates -------------------------------------------------------------
    def update(self, icon: str | None = None, tooltip: str | None = None) -> None:
        if not self._bus:
            return
        if icon and icon != self.icon:
            self.icon = icon
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewIcon", None)
        if tooltip is not None and tooltip != self.tooltip:
            self.tooltip = tooltip
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)
        self.revision += 1
        self._emit(MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated",
                   GLib.Variant("(ui)", (self.revision, 0)))

    def _emit(self, path, iface, name, params) -> None:
        try:
            self._bus.emit_signal(None, path, iface, name, params)
        except GLib.Error:
            pass

    # -- StatusNotifierItem ----------------------------------------------------
    def _sni_prop(self, _c, _s, _p, _i, name):
        values = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "dalme"),
            "Title": GLib.Variant("s", APP_NAME),
            "Status": GLib.Variant("s", "Active"),
            "IconName": GLib.Variant("s", self.icon),
            "IconThemePath": GLib.Variant("s", self.icon_theme_path),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", (self.icon, [], APP_NAME, self.tooltip)),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", MENU_PATH),
        }
        return values.get(name)

    def _sni_call(self, _c, _s, _p, _i, method, _params, invocation):
        if method in ("Activate", "SecondaryActivate"):
            GLib.idle_add(lambda: self.on_activate() and False)
        invocation.return_value(None)

    # -- dbusmenu ----------------------------------------------------------------
    def _menu_prop(self, _c, _s, _p, _i, name):
        return {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }.get(name)

    def _layout(self):
        self._callbacks.clear()
        children = []
        for i, item in enumerate(self.items_fn(), start=1):
            if item is None:
                props = {"type": GLib.Variant("s", "separator")}
            else:
                label, cb = item
                props = {"label": GLib.Variant("s", label),
                         "enabled": GLib.Variant("b", cb is not None)}
                self._callbacks[i] = cb
            children.append(GLib.Variant("(ia{sv}av)", (i, props, [])))
        root = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
        return root

    def _menu_call(self, _c, _s, _p, _i, method, params, invocation):
        if method == "GetLayout":
            invocation.return_value(GLib.Variant("(u(ia{sv}av))", (self.revision, self._layout())))
        elif method == "GetGroupProperties":
            ids, _names = params.unpack()
            _root_id, _props, children = self._layout()
            out = []
            for child in children:
                cid, props, _ = child.unpack()
                if not ids or cid in ids:
                    out.append((cid, {k: GLib.Variant("s" if isinstance(v, str) else "b", v)
                                      for k, v in props.items()}))
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (out,)))
        elif method == "GetProperty":
            invocation.return_value(GLib.Variant("(v)", (GLib.Variant("s", ""),)))
        elif method == "Event":
            item_id, event, _data, _ts = params.unpack()
            if event == "clicked":
                self._fire(item_id)
            invocation.return_value(None)
        elif method == "EventGroup":
            (events,) = params.unpack()
            for item_id, event, _data, _ts in events:
                if event == "clicked":
                    self._fire(item_id)
            invocation.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (True,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            invocation.return_value(None)

    def _fire(self, item_id: int) -> None:
        if not self._callbacks:
            self._layout()
        cb = self._callbacks.get(item_id)
        if cb:
            GLib.idle_add(lambda: cb() and False)
