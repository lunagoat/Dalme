"""Start-on-login via an XDG autostart entry (KDE, GNOME, XFCE, Cinnamon...).

Hyprland/Sway don't read XDG autostart unless started through uwsm, so the
settings page tells those users to add an exec-once line instead.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from gi.repository import GLib

from .config import APP_ID, AUTOSTART_FILE


def launcher() -> str:
    """Command that starts this copy of Dalme."""
    mine = os.environ.get("DALME_LAUNCHER")
    on_path = shutil.which("dalme")
    if mine and os.path.isfile(mine):
        if on_path and os.path.realpath(on_path) == os.path.realpath(mine):
            return "dalme"
        return mine
    if on_path:
        return "dalme"
    return f"{sys.executable} -m dalme"


def is_enabled() -> bool:
    return AUTOSTART_FILE.exists()


def set_enabled(on: bool) -> None:
    if not on:
        AUTOSTART_FILE.unlink(missing_ok=True)
        return
    AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUTOSTART_FILE.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Dalme\n"
        "Comment=Instant replay clipping\n"
        f"Exec={launcher()} --background\n"
        f"Icon={APP_ID}\n"
        "X-GNOME-Autostart-enabled=true\n"
        "X-KDE-autostart-phase=2\n"
        "NoDisplay=true\n",
        encoding="utf-8",
    )
    os.chmod(AUTOSTART_FILE, 0o644)


def _desktop_entry_installed() -> bool:
    dirs = [GLib.get_user_data_dir(), *GLib.get_system_data_dirs()]
    return any((Path(d) / "applications" / f"{APP_ID}.desktop").exists() for d in dirs)


def ensure_desktop_entry() -> None:
    """Install a user-level .desktop file + icon when running from source.

    The GlobalShortcuts portal refuses apps it can't match to a .desktop
    file, so without this, hotkeys wouldn't work from a plain checkout.
    """
    if _desktop_entry_installed():
        return
    src = Path(__file__).resolve().parent.parent / "data"
    entry = src / f"{APP_ID}.desktop"
    if not entry.exists():
        return
    apps = Path(GLib.get_user_data_dir()) / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    text = entry.read_text(encoding="utf-8")
    cmd = launcher()
    text = text.replace("Exec=dalme save", f"Exec={cmd} save").replace("Exec=dalme\n", f"Exec={cmd}\n")
    (apps / f"{APP_ID}.desktop").write_text(text, encoding="utf-8")
    icons = Path(GLib.get_user_data_dir()) / "icons" / "hicolor" / "scalable" / "apps"
    icons.mkdir(parents=True, exist_ok=True)
    for svg in (src / "icons" / "hicolor" / "scalable" / "apps").glob("*.svg"):
        shutil.copyfile(svg, icons / svg.name)
    print(f"dalme: installed {apps / f'{APP_ID}.desktop'}")
