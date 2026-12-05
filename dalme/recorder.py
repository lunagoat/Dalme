"""Replay-buffer controller around gpu-screen-recorder.

gpu-screen-recorder keeps the last N seconds in RAM and encodes on the GPU
(NVENC / VA-API), so it runs on AMD, Intel and NVIDIA under X11 or Wayland.
We talk to it over its IPC socket, whose save-replay reply tells us the path
of the saved file.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
from datetime import datetime
from pathlib import Path

from gi.repository import Gio, GLib, GObject

from . import desktop, games
from .config import CONFIG_DIR, GSR_SOCKET, RUNTIME_DIR, Config
from .library import Library

GSR = "gpu-screen-recorder"


class State:
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    WAITING = "waiting"   # games-only mode, no game running
    ERROR = "error"


def gsr_available() -> bool:
    return shutil.which(GSR) is not None


def list_monitors() -> list[tuple[str, str]]:
    """[(connector name, resolution)] as gpu-screen-recorder sees them."""
    try:
        out = GLib.spawn_command_line_sync(f"{GSR} --list-capture-options")[1].decode()
    except GLib.Error:
        return []
    mons = []
    for line in out.splitlines():
        name, _, res = line.partition("|")
        if not name or name in ("window", "focused", "region", "screen", "portal") or name.startswith("/dev/"):
            continue
        mons.append((name, res))
    return mons


def list_capture_options() -> list[tuple[str, str]]:
    """[(value, label)] for the capture source setting."""
    opts = [("auto", "Monitor you're playing on"), ("screen", "First monitor")]
    for name, res in list_monitors():
        opts.append((name, f"{name} ({res})" if res else name))
    if os.environ.get("WAYLAND_DISPLAY"):
        opts.append(("portal", "Choose with the desktop's screen picker"))
    return opts


def _kill_stale_recorders() -> None:
    """Stop gpu-screen-recorder processes left behind by an earlier Dalme
    (identified by our IPC socket path, so other users of gsr are untouched)."""
    marker = f"\0-ipc\0{GSR_SOCKET}\0".encode()
    me = os.getpid()
    stale: list[int] = []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            with open(f"/proc/{entry.name}/cmdline", "rb") as f:
                cmd = f.read()
        except OSError:
            continue
        if marker in cmd + b"\0" and b"gpu-screen-recorder" in cmd.split(b"\0")[0]:
            try:
                os.kill(int(entry.name), 2)
                stale.append(int(entry.name))
                print(f"dalme: stopping stale recorder {entry.name}")
            except OSError:
                pass
    # Let them exit (and remove their socket) before we start a new one.
    deadline = time.monotonic() + 3
    while stale and time.monotonic() < deadline:
        stale = [p for p in stale if os.path.exists(f"/proc/{p}")]
        time.sleep(0.05)
    for p in stale:
        try:
            os.kill(p, 9)
        except OSError:
            pass


class Recorder(GObject.Object):
    __gsignals__ = {
        "state-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # path, game name
        "clip-saved": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        "save-failed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "recording-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
    }

    def __init__(self, config: Config, library: Library) -> None:
        super().__init__()
        self.config = config
        self.library = library
        self.state = State.STOPPED
        self.error = ""
        self.current_game: games.Game | None = None
        self.recording = False
        self._proc: Gio.Subprocess | None = None
        self._stopping = False
        self._enabled = False          # user wants the buffer on
        self._stderr_tail: list[str] = []
        self._failures: list[float] = []
        self._restart_id = 0
        self._ready_id = 0
        self._game_poll_id = 0
        self._no_game_polls = 0
        self._saving = False
        self._ipc_id = 0
        self._started_at = 0.0
        self._monitors: list[str] | None = None
        self.capture_target = "screen"
        config.connect(self._on_config_changed)

    # -- public ----------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self._enabled

    def enable(self) -> None:
        self._enabled = True
        self._failures.clear()
        # Game polling runs in both modes: it names the current game, starts
        # and stops the buffer in "During games" mode, and lets the
        # automatic monitor choice follow the game.
        self._start_game_polling()
        if self.config["mode"] == "games":
            self._set_state(State.WAITING)
            self._poll_game()
        else:
            self._spawn()

    def disable(self) -> None:
        self._enabled = False
        self._stop_game_polling()
        self._kill()
        self._set_state(State.STOPPED)

    def toggle(self) -> None:
        self.disable() if self._enabled else self.enable()

    def save_clip(self, seconds: int | None = None) -> None:
        if self.state != State.RUNNING or not self._proc:
            self.emit("save-failed", self._why_not_running())
            return
        if self._saving:
            return
        if time.monotonic() - self._started_at < 1.5:
            self.emit("save-failed", "The replay buffer just started — nothing to save yet.")
            return
        self._saving = True
        request = {"name": "save-replay"}
        if seconds:
            request["data"] = {"seconds": int(seconds)}
        threading.Thread(target=self._save_worker, args=(request, self.current_game, time.time()),
                         daemon=True).start()

    def toggle_recording(self) -> None:
        """Start/stop a full-length recording alongside the replay buffer."""
        if self.state != State.RUNNING:
            self.emit("save-failed", self._why_not_running())
            return
        if not self.recording:
            rules = list(self.config["window_rules"] or [])

            def run_start():
                detected = games.detect_game(rules) or self.current_game
                reply = self._ipc({"name": "start-replay-recording"})

                def done():
                    if reply.get("result") == "ok":
                        self.recording = True
                        self._record_game = detected
                        self.emit("recording-changed", True)
                    else:
                        self.emit("save-failed", f"Couldn't start recording: {reply.get('data')}")
                    return False
                GLib.idle_add(done)
            threading.Thread(target=run_start, daemon=True).start()
        else:
            game = getattr(self, "_record_game", None)

            def stopped(reply):
                self.recording = False
                self.emit("recording-changed", False)
                if reply.get("result") == "ok" and reply.get("data"):
                    threading.Thread(target=self._finish_clip,
                                     args=(Path(reply["data"]), game, time.time(), "Recording"),
                                     daemon=True).start()
                else:
                    self.emit("save-failed", f"Recording failed: {reply.get('data')}")
            self._ipc_async({"name": "stop-replay-recording"}, stopped)

    def shutdown(self) -> None:
        self._enabled = False
        self._stop_game_polling()
        self._kill(wait=True)

    # -- process management ----------------------------------------------
    def _argv(self) -> list[str]:
        c = self.config
        clips = c.clips_dir
        argv = [GSR, "-w", self.capture_target, "-c", "mp4", "-ac", "aac",
                "-r", str(int(c["buffer_seconds"])),
                "-f", str(int(c["fps"])),
                "-q", c["quality"],
                "-replay-storage", c["replay_storage"],
                "-cursor", "yes" if c["cursor"] else "no",
                "-o", str(clips), "-ro", str(clips),
                "-ipc", str(GSR_SOCKET), "-v", "no"]
        if c["codec"] != "auto":
            argv += ["-k", c["codec"]]
        if c["resolution_limit"] not in ("", "0x0"):
            argv += ["-s", c["resolution_limit"]]
        if self.capture_target == "portal":
            argv += ["-restore-portal-session", "yes",
                     "-portal-session-token-filepath", str(CONFIG_DIR / "portal_token")]
        sources = []
        if c["record_desktop_audio"]:
            sources.append("default_output")
        if c["record_mic"]:
            sources.append("default_input")
        if sources:
            if c["separate_audio_tracks"]:
                for s in sources:
                    argv += ["-a", s]
            else:
                argv += ["-a", "|".join(sources)]
        return argv

    def _spawn(self) -> None:
        if self._proc:
            return
        if not gsr_available():
            self._fail("gpu-screen-recorder is not installed.\n"
                       "Install it with: sudo pacman -S gpu-screen-recorder")
            return
        self.config.clips_dir.mkdir(parents=True, exist_ok=True)
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        _kill_stale_recorders()
        GSR_SOCKET.unlink(missing_ok=True)
        self.capture_target = self._resolve_capture()
        self._stderr_tail = []
        self._stopping = False
        argv = self._argv()
        print("dalme: starting", " ".join(GLib.shell_quote(a) for a in argv))
        # If Dalme dies (crash, kill -9), take the recorder down with it
        # instead of leaving an orphan holding GPU and RAM.
        setpriv = shutil.which("setpriv")
        if setpriv:
            argv = [setpriv, "--pdeathsig", "INT", "--"] + argv
        try:
            proc = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDERR_PIPE
                                      | Gio.SubprocessFlags.STDOUT_SILENCE)
        except GLib.Error as e:
            self._fail(f"Couldn't start gpu-screen-recorder: {e.message}")
            return
        self._proc = proc
        self._set_state(State.STARTING)
        err = Gio.DataInputStream.new(proc.get_stderr_pipe())
        err.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_stderr, proc)
        proc.wait_async(None, self._on_exit)
        waited = [0]

        def check_ready():
            if self._proc is not proc:
                return False
            if GSR_SOCKET.exists():
                self._ready_id = 0
                self._started_at = time.monotonic()
                self._set_state(State.RUNNING)
                return False
            waited[0] += 1
            if waited[0] > 600:  # 60 s, the portal picker may be open
                self._ready_id = 0
                self._fail("gpu-screen-recorder didn't become ready.")
                self._kill()
                return False
            return True
        self._ready_id = GLib.timeout_add(100, check_ready)

    def _kill(self, wait: bool = False) -> None:
        if self._restart_id:
            GLib.source_remove(self._restart_id)
            self._restart_id = 0
        if self._ready_id:
            GLib.source_remove(self._ready_id)
            self._ready_id = 0
        proc, self._proc = self._proc, None
        if proc:
            self._stopping = True
            if self.recording:
                self.recording = False
                self.emit("recording-changed", False)
            # SIGINT: in replay mode this stops without saving.
            proc.send_signal(2)
            if wait:
                deadline = time.monotonic() + 5
                ctx = GLib.MainContext.default()
                while not proc.get_if_exited() and not proc.get_if_signaled() \
                        and time.monotonic() < deadline:
                    ctx.iteration(False)
                    time.sleep(0.02)
                if time.monotonic() >= deadline:
                    proc.force_exit()

    def _on_stderr(self, stream, res, proc):
        try:
            line, _ = stream.read_line_finish_utf8(res)
        except GLib.Error:
            return
        if line is None:
            return
        line = line.strip()
        if line:
            self._stderr_tail = (self._stderr_tail + [line])[-15:]
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_stderr, proc)

    def _on_exit(self, proc, res):
        try:
            proc.wait_finish(res)
        except GLib.Error:
            pass
        if self._proc is proc:
            self._proc = None
        if self._stopping and self._proc is None:
            self._stopping = False
            if self.state != State.WAITING:
                self._set_state(State.STOPPED if not self._enabled else self.state)
            return
        if self._proc is not None:
            return  # an older process; a new one is already running
        if self.recording:
            self.recording = False
            self.emit("recording-changed", False)
        errors = [l for l in self._stderr_tail if "error" in l.lower()] or self._stderr_tail
        msg = errors[-1] if errors else f"gpu-screen-recorder exited (status {proc.get_exit_status()})"
        print("dalme: gpu-screen-recorder exited:\n  " + "\n  ".join(self._stderr_tail))
        now = time.monotonic()
        self._failures = [t for t in self._failures if now - t < 120] + [now]
        if self._enabled and len(self._failures) <= 3:
            self.error = msg
            self._set_state(State.STARTING)
            delay = [2, 5, 15][len(self._failures) - 1]
            self._restart_id = GLib.timeout_add_seconds(delay, self._restart_after_crash)
        else:
            self._fail(msg)

    def _restart_after_crash(self):
        self._restart_id = 0
        if self._enabled and not self._proc:
            if self.config["mode"] == "games" and not self.current_game:
                self._set_state(State.WAITING)
            else:
                self._spawn()
        return False

    def _fail(self, msg: str) -> None:
        self.error = msg
        self._set_state(State.ERROR)

    def _set_state(self, state: str) -> None:
        if state != State.ERROR:
            if state == State.RUNNING:
                self.error = ""
        self.state = state
        self.emit("state-changed")

    def _why_not_running(self) -> str:
        if self.state == State.WAITING:
            return "The replay buffer is waiting for a game to start."
        if self.state == State.STARTING:
            return "The replay buffer is still starting."
        if self.state == State.ERROR:
            return f"The replay buffer isn't running: {self.error}"
        return "The replay buffer is off."

    def _resolve_capture(self, output: str | None = None) -> str:
        """Turn the 'auto' setting into a monitor name gpu-screen-recorder knows."""
        cap = self.config["capture"]
        if cap != "auto":
            return cap
        if self._monitors is None:
            self._monitors = [n for n, _ in list_monitors()]
        output = output or desktop.active_output()
        if output and output in self._monitors:
            return output
        return "screen"

    # -- IPC ---------------------------------------------------------------
    def _ipc(self, request: dict, timeout: float = 60) -> dict:
        self._ipc_id += 1
        request = {"id": self._ipc_id, **request}
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(str(GSR_SOCKET))
                s.sendall(json.dumps(request).encode() + b"\n")
                buf = b""
                while not buf.endswith(b"\n"):
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
            return json.loads(buf or b"{}")
        except (OSError, ValueError) as e:
            return {"result": "error", "data": str(e)}

    def _ipc_async(self, request: dict, callback) -> None:
        def run():
            reply = self._ipc(request)
            GLib.idle_add(lambda: callback(reply) and False)
        threading.Thread(target=run, daemon=True).start()

    def _save_worker(self, request: dict, game, pressed_at: float) -> None:
        # Which game/window is it? Decide right away, while it's still focused/running.
        game = games.detect_game(self.config["window_rules"]) or game
        reply = self._ipc(request)
        if reply.get("result") == "ok" and reply.get("data"):
            self._finish_clip(Path(reply["data"]), game, pressed_at, "Clip")
        else:
            msg = reply.get("data") or "unknown error"
            GLib.idle_add(lambda: self.emit("save-failed", f"Couldn't save clip: {msg}") and False)
        self._saving = False

    def _finish_clip(self, raw: Path, game, when: float, kind: str) -> None:
        """Move a saved file into place, index it, then announce it."""
        game_name = games.safe_name(game.name) if game else ""
        stamp = datetime.fromtimestamp(when).strftime("%Y-%m-%d %H-%M-%S")
        folder = self.config.clips_dir
        if game_name and self.config["organize_by_game"]:
            folder = folder / game_name
        folder.mkdir(parents=True, exist_ok=True)
        from .media import unique_path
        target = unique_path(folder / f"{game_name or kind} {stamp}{raw.suffix}")
        try:
            raw.rename(target)
        except OSError:
            try:
                shutil.move(str(raw), str(target))
            except OSError:
                target = raw
        try:
            self.library.add(target, game=game_name, created=when)
        except OSError as e:
            print(f"dalme: couldn't index {target}: {e}")
        GLib.idle_add(lambda: self.emit("clip-saved", str(target), game_name) and False)

    # -- games-only mode -------------------------------------------------
    def _start_game_polling(self) -> None:
        if not self._game_poll_id:
            self._game_poll_id = GLib.timeout_add_seconds(5, self._poll_game)

    def _stop_game_polling(self) -> None:
        if self._game_poll_id:
            GLib.source_remove(self._game_poll_id)
            self._game_poll_id = 0

    def _poll_game(self):
        rules = list(self.config["window_rules"] or [])

        def work():
            g = games.detect_game(rules)
            out = None
            if g and self.config["capture"] == "auto":
                out = g.monitor or desktop.active_output()
            GLib.idle_add(lambda: self._on_game(g, out) and False)
        threading.Thread(target=work, daemon=True).start()
        return True

    def _on_game(self, game, output: str | None = None) -> None:
        if not self._enabled:
            return
        changed = (game.name if game else None) != (self.current_game.name if self.current_game else None)
        if self.config["mode"] != "games":
            self.current_game = game
            self._follow_game_monitor(game, output)
            if changed:
                self.emit("state-changed")
            return
        if game:
            self._follow_game_monitor(game, output)
            self._no_game_polls = 0
            self.current_game = game
            if not self._proc and not self._restart_id and self.state != State.ERROR:
                self._spawn()
        else:
            self._no_game_polls += 1
            # Two empty polls in a row (~10 s) before stopping, so a game's
            # launcher → game hand-off doesn't drop the buffer.
            if self._no_game_polls >= 2 and not self.recording:
                self.current_game = None
                if self._proc or self.state != State.WAITING:
                    self._kill()
                    self._set_state(State.WAITING)
        if changed:
            self.emit("state-changed")

    def _follow_game_monitor(self, game, output: str | None) -> None:
        """With automatic capture, move the buffer to the monitor the game is
        on. Only while a game runs, so moving the mouse between monitors on
        the desktop never resets the buffer."""
        if not game or not output or self.config["capture"] != "auto":
            return
        if self.state != State.RUNNING or self.recording or self._saving:
            return
        if time.monotonic() - self._started_at < 8:
            return
        target = self._resolve_capture(output)
        if target != self.capture_target and target != "screen":
            print(f"dalme: game is on {target}, moving the replay buffer there")
            self._kill(wait=True)
            self._spawn()

    # -- settings ----------------------------------------------------------
    _RESTART_KEYS = {"buffer_seconds", "fps", "quality", "codec", "capture", "resolution_limit",
                     "cursor", "replay_storage", "record_desktop_audio", "record_mic",
                     "separate_audio_tracks", "clips_dir"}

    def _on_config_changed(self, key, value) -> None:
        if key == "window_rules" and self._enabled:
            self._poll_game()
            return
        if key == "mode" and self._enabled:
            self.disable()
            self.current_game = None
            self.enable()
            return
        if key in self._RESTART_KEYS and self._enabled and self._proc:
            # Debounce: spin buttons fire on every step.
            if getattr(self, "_cfg_restart_id", 0):
                GLib.source_remove(self._cfg_restart_id)

            def restart():
                self._cfg_restart_id = 0
                if self._enabled:
                    self._kill(wait=True)
                    self._failures.clear()
                    self._spawn()
                return False
            self._cfg_restart_id = GLib.timeout_add(800, restart)
