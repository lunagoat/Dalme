"""Small desktop-specific queries, with KDE Plasma first.

Only things that differ per desktop live here; everything else in Dalme is
desktop-neutral.
"""
from __future__ import annotations

import json
import os
import subprocess

from gi.repository import Gio, GLib


def current_desktop() -> str:
    """'kde', 'gnome', 'hyprland' or 'other'."""
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    names = os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")
    if "kde" in names:
        return "kde"
    if "gnome" in names:
        return "gnome"
    return "other"


def active_output() -> str | None:
    """Connector name (e.g. DP-2) of the monitor the user is working on."""
    desktop = current_desktop()
    if desktop == "kde":
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            res = bus.call_sync("org.kde.KWin", "/KWin", "org.kde.KWin", "activeOutputName",
                                None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 1000, None)
            return res.unpack()[0] or None
        except GLib.Error:
            return None
    if desktop == "hyprland":
        try:
            out = subprocess.run(["hyprctl", "-j", "monitors"], capture_output=True,
                                 timeout=2, check=True).stdout
            for m in json.loads(out):
                if m.get("focused"):
                    return m.get("name")
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
    return None
