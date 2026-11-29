"""Clip library: a small SQLite index kept in sync with the clips folder.

The folder is the source of truth. Files dropped in by hand (or by another
recorder) show up after a rescan, files removed outside Dalme drop out. The
title of a clip is its file name, so renaming in Dalme renames the file.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from gi.repository import Gio

from . import media
from .config import LIBRARY_DB

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".flv"}


@dataclass
class Clip:
    path: Path
    game: str
    created: float
    duration: float
    width: int
    height: int
    size: int
    favorite: bool

    @property
    def title(self) -> str:
        return self.path.stem


class Library:
    def __init__(self, clips_dir: Path) -> None:
        self.clips_dir = clips_dir
        self._lock = threading.RLock()
        LIBRARY_DB.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(LIBRARY_DB, check_same_thread=False)
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS clips (
                path TEXT PRIMARY KEY, game TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL, duration REAL NOT NULL DEFAULT 0,
                width INTEGER NOT NULL DEFAULT 0, height INTEGER NOT NULL DEFAULT 0,
                size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0,
                favorite INTEGER NOT NULL DEFAULT 0)""")
        self._db.commit()

    # -- queries ---------------------------------------------------------
    def _row(self, r) -> Clip:
        return Clip(Path(r[0]), r[1], r[2], r[3], r[4], r[5], r[6], bool(r[7]))

    def clips(self, game: str | None = None, search: str = "",
              favorites: bool = False) -> list[Clip]:
        root = str(self.clips_dir).rstrip("/") + "/"
        q = ("SELECT path, game, created, duration, width, height, size, favorite "
             "FROM clips WHERE substr(path, 1, ?) = ?")
        args: list = [len(root), root]
        if game is not None:
            q += " AND game = ?"
            args.append(game)
        if favorites:
            q += " AND favorite = 1"
        q += " ORDER BY created DESC"
        with self._lock:
            rows = [self._row(r) for r in self._db.execute(q, args)]
        if search:
            s = search.lower()
            rows = [c for c in rows if s in c.title.lower() or s in c.game.lower()]
        return rows

    def games(self) -> list[tuple[str, int]]:
        root = str(self.clips_dir).rstrip("/") + "/"
        with self._lock:
            return list(self._db.execute(
                "SELECT game, COUNT(*) FROM clips WHERE substr(path, 1, ?) = ? "
                "GROUP BY game ORDER BY MAX(created) DESC", (len(root), root)))

    def get(self, path: Path) -> Clip | None:
        with self._lock:
            r = self._db.execute(
                "SELECT path, game, created, duration, width, height, size, favorite "
                "FROM clips WHERE path = ?", (str(path),)).fetchone()
        return self._row(r) if r else None

    # -- updates ---------------------------------------------------------
    def add(self, path: Path, game: str = "", created: float | None = None) -> Clip:
        """Index one file (blocking: probes it and makes a thumbnail)."""
        st = path.stat()
        info = media.probe(path)
        media.make_thumbnail(path, info.duration)
        if not game:
            game = self._game_from_folder(path)
        with self._lock:
            old = self._db.execute("SELECT favorite, created FROM clips WHERE path = ?",
                                   (str(path),)).fetchone()
            fav = old[0] if old else 0
            created = created or (old[1] if old else st.st_mtime)
            self._db.execute(
                "INSERT OR REPLACE INTO clips VALUES (?,?,?,?,?,?,?,?,?)",
                (str(path), game, created, info.duration, info.width, info.height,
                 st.st_size, st.st_mtime, fav))
            self._db.commit()
        return self.get(path)

    def _game_from_folder(self, path: Path) -> str:
        try:
            rel = path.relative_to(self.clips_dir)
        except ValueError:
            return ""
        return rel.parts[0] if len(rel.parts) > 1 else ""

    def scan(self, progress=None) -> int:
        """Sync the index with the folder (blocking). Returns clips added."""
        found: dict[str, Path] = {}
        if self.clips_dir.is_dir():
            for p in self.clips_dir.rglob("*"):
                if (p.suffix.lower() in VIDEO_EXTS and p.is_file()
                        and not any(part.startswith(".") for part in p.relative_to(self.clips_dir).parts)):
                    found[str(p)] = p
        root = str(self.clips_dir).rstrip("/") + "/"
        with self._lock:
            known = {r[0]: (r[1], r[2]) for r in self._db.execute(
                "SELECT path, mtime, size FROM clips WHERE substr(path, 1, ?) = ?",
                (len(root), root))}
            gone = [p for p in known if p not in found]
            self._db.executemany("DELETE FROM clips WHERE path = ?", [(p,) for p in gone])
            self._db.commit()
        added = 0
        todo = []
        for key, p in found.items():
            try:
                st = p.stat()
            except OSError:
                continue
            if key not in known or known[key] != (st.st_mtime, st.st_size):
                todo.append(p)
        for i, p in enumerate(todo):
            # Skip files still being written (gpu-screen-recorder finalising).
            try:
                if time.time() - p.stat().st_mtime < 2:
                    continue
                self.add(p)
                added += 1
            except OSError:
                pass
            if progress:
                progress(i + 1, len(todo))
        return added

    def set_favorite(self, clip: Clip, fav: bool) -> None:
        with self._lock:
            self._db.execute("UPDATE clips SET favorite = ? WHERE path = ?",
                             (int(fav), str(clip.path)))
            self._db.commit()
        clip.favorite = fav

    def rename(self, clip: Clip, title: str) -> Clip:
        title = title.strip().replace("/", "-")
        if not title or title == clip.title:
            return clip
        new = media.unique_path(clip.path.with_name(title + clip.path.suffix))
        old_thumb = media.thumb_path(clip.path)
        clip.path.rename(new)
        new_thumb = media.thumb_path(new)
        if old_thumb.exists() and not new_thumb.exists():
            old_thumb.rename(new_thumb)
        with self._lock:
            self._db.execute("UPDATE clips SET path = ? WHERE path = ?",
                             (str(new), str(clip.path)))
            self._db.commit()
        clip.path = new
        return clip

    def set_game(self, clip: Clip, game: str) -> None:
        with self._lock:
            self._db.execute("UPDATE clips SET game = ? WHERE path = ?", (game, str(clip.path)))
            self._db.commit()
        clip.game = game

    def trash(self, clip: Clip) -> None:
        """Move to the desktop trash (recoverable), falling back to delete."""
        try:
            Gio.File.new_for_path(str(clip.path)).trash(None)
        except Exception:
            clip.path.unlink(missing_ok=True)
        media.thumb_path(clip.path).unlink(missing_ok=True)
        self.forget(clip.path)

    def forget(self, path: Path) -> None:
        with self._lock:
            self._db.execute("DELETE FROM clips WHERE path = ?", (str(path),))
            self._db.commit()
