"""Desktop notifications (org.freedesktop.Notifications) and the save sound.

We talk to the notification server directly instead of Gio.Notification so
that the "Open" action works without D-Bus activation, and so notifications
replace each other instead of stacking up while you spam the clip key.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from gi.repository import Gio, GLib

from .config import APP_NAME

_SOUNDS = [
    "/usr/share/sounds/freedesktop/stereo/camera-shutter.oga",
    "/usr/share/sounds/freedesktop/stereo/screen-capture.oga",
    "/usr/share/sounds/ocean/stereo/screen-capture.oga",
    "/usr/share/sounds/freedesktop/stereo/complete.oga",
    "/usr/share/sounds/freedesktop/stereo/message.oga",
]


class Notifier:
    def __init__(self, on_action=None) -> None:
        self._on_action = on_action  # on_action(action_key, data)
        self._last_id = 0
        self._payload: dict[int, str] = {}
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._bus.signal_subscribe(
                None, "org.freedesktop.Notifications", "ActionInvoked",
                "/org/freedesktop/Notifications", None, Gio.DBusSignalFlags.NONE,
                self._on_invoked)
        except GLib.Error:
            self._bus = None

    def notify(self, title: str, body: str = "", icon: str = "dev.dalme.Dalme",
               actions: list[tuple[str, str]] | None = None, data: str = "",
               urgency: int = 1, image: str | None = None) -> None:
        if not self._bus:
            print(f"dalme: {title}: {body}")
            return
        flat: list[str] = []
        for key, label in actions or []:
            flat += [key, label]
        hints = {"urgency": GLib.Variant("y", urgency),
                 "desktop-entry": GLib.Variant("s", "dev.dalme.Dalme")}
        if image:
            hints["image-path"] = GLib.Variant("s", image)

        def done(bus, res):
            try:
                nid = bus.call_finish(res).unpack()[0]
                self._last_id = nid
                self._payload[nid] = data
            except GLib.Error as e:
                print(f"dalme: notification failed: {e.message}")

        self._bus.call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications", "Notify",
            GLib.Variant("(susssasa{sv}i)", (APP_NAME, self._last_id, icon, title, body,
                                              flat, hints, 4000)),
            GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 3000, None, done)

    def _on_invoked(self, _c, _s, _p, _i, _n, params) -> None:
        nid, key = params.unpack()
        if nid in self._payload and self._on_action:
            self._on_action(key, self._payload[nid])


def play_save_sound() -> None:
    sound = next((s for s in _SOUNDS if Path(s).exists()), None)
    if not sound:
        return
    for player in ("pw-play", "paplay"):
        exe = shutil.which(player)
        if exe:
            try:
                Gio.Subprocess.new([exe, sound], Gio.SubprocessFlags.STDOUT_SILENCE
                                   | Gio.SubprocessFlags.STDERR_SILENCE)
            except GLib.Error:
                continue
            return
