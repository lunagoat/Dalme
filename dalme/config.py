"""Settings and well-known paths.

Settings live in ~/.config/dalme/config.json. Unknown keys are kept, missing
keys fall back to DEFAULTS, so old config files keep working after upgrades.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from gi.repository import GLib

APP_ID = "dev.dalme.Dalme"
APP_NAME = "Dalme"

CONFIG_DIR = Path(GLib.get_user_config_dir()) / "dalme"
DATA_DIR = Path(GLib.get_user_data_dir()) / "dalme"
CACHE_DIR = Path(GLib.get_user_cache_dir()) / "dalme"
THUMB_DIR = CACHE_DIR / "thumbs"
RECENT_WINDOWS_FILE = CACHE_DIR / "recent_windows.json"
RUNTIME_DIR = Path(GLib.get_user_runtime_dir()) / "dalme"
CONFIG_FILE = CONFIG_DIR / "config.json"
LIBRARY_DB = DATA_DIR / "library.db"
GSR_SOCKET = RUNTIME_DIR / "gsr.sock"
AUTOSTART_FILE = Path(GLib.get_user_config_dir()) / "autostart" / f"{APP_ID}.desktop"


def _default_clips_dir() -> str:
    videos = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS)
    if not videos or Path(videos) == Path.home():
        videos = str(Path.home() / "Videos")
    return str(Path(videos) / "Dalme")


# Quality names are passed straight to gpu-screen-recorder's -q.
QUALITY_CHOICES = [
    ("medium", "Medium"),
    ("high", "High"),
    ("very_high", "Very high"),
    ("ultra", "Ultra"),
]
CODEC_CHOICES = [
    ("auto", "Automatic"),
    ("h264", "H.264"),
    ("hevc", "HEVC"),
    ("av1", "AV1"),
]
FPS_CHOICES = [30, 60, 120, 144, 165, 240]
BUFFER_CHOICES = [15, 30, 60, 90, 120, 180, 300]
RESOLUTION_CHOICES = [
    ("0x0", "Native"),
    ("3840x2160", "Up to 2160p"),
    ("2560x1440", "Up to 1440p"),
    ("1920x1080", "Up to 1080p"),
    ("1280x720", "Up to 720p"),
]
MODE_CHOICES = [
    ("always", "Always"),
    ("games", "During games"),
]
MATCH_BY_CHOICES = [
    ("any", "Title, class, or process"),
    ("title", "Window title"),
    ("class", "Window class / App ID"),
    ("process", "Process / command"),
]

DEFAULTS: dict = {
    "clips_dir": _default_clips_dir(),
    # Replay buffer
    "buffer_seconds": 60,
    "fps": 60,
    "quality": "very_high",
    "codec": "auto",
    "capture": "auto",
    "resolution_limit": "0x0",
    "cursor": True,
    "replay_storage": "ram",
    "mode": "always",
    # Audio
    "record_desktop_audio": True,
    "record_mic": False,
    "separate_audio_tracks": False,
    # Behaviour
    "start_replay_on_launch": True,
    "organize_by_game": True,
    "window_rules": [],
    "notify_on_save": True,
    "sound_on_save": True,
    "close_to_background": True,
    "discord_size_mb": 10,
}


class Config:
    def __init__(self) -> None:
        self._data: dict = copy.deepcopy(DEFAULTS)
        self._listeners: list = []
        self.load()

    def load(self) -> None:
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                self._data.update(stored)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            print(f"dalme: ignoring unreadable config {CONFIG_FILE}: {e}")

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, sort_keys=True)
        os.replace(tmp, CONFIG_FILE)

    def __getitem__(self, key: str):
        return self._data.get(key, DEFAULTS.get(key))

    def set(self, key: str, value) -> None:
        if self._data.get(key) == value:
            return
        self._data[key] = value
        self.save()
        for cb in list(self._listeners):
            cb(key, value)

    def connect(self, callback) -> None:
        """callback(key, value) runs after every changed setting."""
        self._listeners.append(callback)

    @property
    def clips_dir(self) -> Path:
        return Path(os.path.expanduser(self["clips_dir"]))
