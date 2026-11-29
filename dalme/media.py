"""ffprobe / ffmpeg helpers: probing, thumbnails, trimming and compressing."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from gi.repository import Gio, GLib

from .config import THUMB_DIR


@dataclass
class ProbeInfo:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vcodec: str = ""
    audio_tracks: int = 0


def probe(path: Path) -> ProbeInfo:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, timeout=20, check=True,
        ).stdout
        data = json.loads(out)
    except (subprocess.SubprocessError, OSError, ValueError):
        return ProbeInfo()
    info = ProbeInfo()
    try:
        info.duration = float(data.get("format", {}).get("duration") or 0)
    except ValueError:
        pass
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and not info.width:
            info.width = int(s.get("width") or 0)
            info.height = int(s.get("height") or 0)
            info.vcodec = s.get("codec_name", "")
            num, _, den = (s.get("avg_frame_rate") or "0/1").partition("/")
            try:
                info.fps = float(num) / float(den or 1)
            except (ValueError, ZeroDivisionError):
                pass
        elif s.get("codec_type") == "audio":
            info.audio_tracks += 1
    return info


def thumb_path(clip: Path) -> Path:
    try:
        st = clip.stat()
        key = f"{clip}:{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        key = str(clip)
    return THUMB_DIR / (hashlib.sha1(key.encode()).hexdigest() + ".jpg")


def make_thumbnail(clip: Path, duration: float = 0.0) -> Path | None:
    """Grab a frame from the clip (blocking). Returns the jpg path or None."""
    out = thumb_path(clip)
    if out.exists():
        return out
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    # The last seconds of a replay are usually the moment that was clipped.
    at = max(0.0, duration - 3.0) if duration > 6 else duration / 2
    for seek in (at, 0.0):
        try:
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-ss", f"{seek:.2f}", "-i", str(clip),
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)],
                capture_output=True, timeout=30, check=True,
            )
            if out.exists() and out.stat().st_size > 0:
                return out
        except (subprocess.SubprocessError, OSError):
            continue
    return None


def fmt_duration(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}" if s < 3600 else f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(2, 10000):
        p = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not p.exists():
            return p
    raise FileExistsError(path)


class Export:
    """Runs one ffmpeg export asynchronously on the GLib main loop.

    on_progress(fraction) and on_done(ok, path_or_error) run on the main loop.
    """

    def __init__(self, argv: list[str], out: Path, duration: float, on_progress, on_done):
        self.out = out
        self.duration = max(duration, 0.01)
        self.on_progress = on_progress
        self.on_done = on_done
        self._err_tail: list[str] = []
        self._cancelled = False
        self.proc = Gio.Subprocess.new(
            argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
        self._out = Gio.DataInputStream.new(self.proc.get_stdout_pipe())
        self._err = Gio.DataInputStream.new(self.proc.get_stderr_pipe())
        self._out.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line)
        self._err.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_err)
        self.proc.wait_check_async(None, self._on_exit)

    def cancel(self) -> None:
        self._cancelled = True
        self.proc.force_exit()

    def _on_line(self, stream, res):
        try:
            line, _ = stream.read_line_finish_utf8(res)
        except GLib.Error:
            return
        if line is None:
            return
        if line.startswith("out_time_us="):
            try:
                t = int(line.split("=", 1)[1]) / 1e6
                self.on_progress(min(1.0, t / self.duration))
            except ValueError:
                pass
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line)

    def _on_err(self, stream, res):
        try:
            line, _ = stream.read_line_finish_utf8(res)
        except GLib.Error:
            return
        if line is None:
            return
        self._err_tail = (self._err_tail + [line])[-8:]
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_err)

    def _on_exit(self, proc, res):
        try:
            proc.wait_check_finish(res)
            ok = True
        except GLib.Error:
            ok = False
        if not ok:
            self.out.unlink(missing_ok=True)
            msg = "Cancelled" if self._cancelled else ("\n".join(self._err_tail) or "ffmpeg failed")
            self.on_done(False, msg)
        else:
            self.on_done(True, str(self.out))


def _base_argv(src: Path, start: float, end: float) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats",
            "-v", "error", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(src)]


def trim(src: Path, out: Path, start: float, end: float, precise: bool,
         on_progress, on_done) -> Export:
    """Cut [start, end]. Fast mode copies streams (cuts on keyframes),
    precise mode re-encodes at high quality."""
    argv = _base_argv(src, start, end)
    # Keep every audio track (desktop + mic when recorded separately).
    argv += ["-map", "0:v:0", "-map", "0:a?"]
    if precise:
        argv += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                 "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]
    else:
        argv += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    argv += ["-movflags", "+faststart", str(out)]
    return Export(argv, out, end - start, on_progress, on_done)


def compress(src: Path, out: Path, start: float, end: float, target_mb: float,
             max_height: int, on_progress, on_done) -> Export:
    """Re-encode to fit under target_mb (e.g. Discord's upload limit).

    All audio tracks are mixed into one, since chat apps play only the first.
    """
    length = max(0.5, end - start)
    audio_kbps = 128
    # 7% headroom for container overhead and rate-control overshoot.
    total_kbps = target_mb * 8 * 1024 * 0.93 / length
    video_kbps = max(150, int(total_kbps - audio_kbps))
    info = probe(src)
    height = min(max_height, info.height or max_height)
    if video_kbps < 1500:
        height = min(height, 720)
    if video_kbps < 600:
        height = min(height, 480)
    fps = 60 if (info.fps or 60) > 50 and video_kbps >= 2500 else 30
    vf = f"scale=-2:{height}:flags=lanczos,fps={fps}"
    argv = _base_argv(src, start, end)
    if info.audio_tracks > 1:
        argv += ["-filter_complex",
                 f"[0:v:0]{vf}[v];" + "".join(f"[0:a:{i}]" for i in range(info.audio_tracks))
                 + f"amix=inputs={info.audio_tracks}:normalize=0[a]",
                 "-map", "[v]", "-map", "[a]"]
    else:
        argv += ["-vf", vf, "-map", "0:v:0", "-map", "0:a:0?"]
    argv += ["-c:v", "libx264", "-preset", "medium", "-b:v", f"{video_kbps}k",
             "-maxrate", f"{int(video_kbps * 1.2)}k", "-bufsize", f"{video_kbps * 2}k",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", f"{audio_kbps}k",
             "-movflags", "+faststart", str(out)]
    return Export(argv, out, length, on_progress, on_done)


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
