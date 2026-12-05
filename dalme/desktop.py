"""Small desktop-specific queries, with KDE Plasma and Hyprland first.

Only things that differ per desktop live here; everything else in Dalme is
desktop-neutral.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from gi.repository import Gio, GLib

from .config import APP_ID, CACHE_DIR, RECENT_WINDOWS_FILE

_RECENT_MAX = 80
_recent_lock = threading.Lock()
_last_recent_sig: tuple = ()
_WRAPPER_CLASSES = {
    "gamescope", "steam", "wine", "explorer.exe",
    "com.mitchellh.ghostty", "ghostty", "kitty", "alacritty", "foot",
    "org.wezfurlong.wezterm", "org.kde.konsole", "gnome-terminal-server",
    "firefox", "chromium", "google-chrome", "brave-browser", "helium",
    "vivaldi-stable", "zen", "librewolf", "mpv", "vlc",
}


@dataclass(frozen=True)
class WindowInfo:
    title: str
    wm_class: str = ""
    initial_title: str = ""
    pid: int = 0
    process: str = ""
    cmdline: str = ""
    focused: bool = False
    focus_order: int = 9999
    monitor: str = ""

    @property
    def is_dalme(self) -> bool:
        if self.pid and self.pid == os.getpid():
            return True
        return self.wm_class.lower() == APP_ID.lower()


def current_desktop() -> str:
    """'kde', 'gnome', 'hyprland', 'sway', 'niri' or 'other'."""
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if os.environ.get("SWAYSOCK"):
        return "sway"
    if os.environ.get("NIRI_SOCKET"):
        return "niri"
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
    if desktop == "sway":
        try:
            out = subprocess.run(["swaymsg", "-t", "get_outputs"], capture_output=True,
                                 timeout=2, check=True).stdout
            for m in json.loads(out):
                if m.get("focused"):
                    return m.get("name")
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
    if desktop == "niri":
        try:
            out = subprocess.run(["niri", "msg", "-j", "focused-output"], capture_output=True,
                                 timeout=2, check=True).stdout
            return json.loads(out).get("name")
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
    return None


def proc_info(pid: int) -> tuple[str, str]:
    """Return (executable basename, cmdline string) for a PID, or ('', '')."""
    if not pid or pid <= 0:
        return "", ""
    cmdline = ""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        parts = [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]
        cmdline = " ".join(parts)
    except OSError:
        parts = []
    process = ""
    try:
        exe = os.readlink(f"/proc/{pid}/exe")
        process = exe.rsplit("/", 1)[-1]
    except OSError:
        if parts:
            process = parts[0].rsplit("/", 1)[-1]
        else:
            try:
                process = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                process = ""
    return process, cmdline


def _make_window(title: str, wm_class: str = "", initial_title: str = "",
                 pid: int = 0, focused: bool = False, focus_order: int = 9999,
                 monitor: str = "") -> WindowInfo:
    process, cmdline = proc_info(pid) if pid else ("", "")
    return WindowInfo(
        title=(title or "").strip(),
        wm_class=(wm_class or "").strip(),
        initial_title=(initial_title or "").strip(),
        pid=int(pid or 0),
        process=process,
        cmdline=cmdline,
        focused=bool(focused),
        focus_order=focus_order,
        monitor=(monitor or "").strip(),
    )


def _hyprland_windows() -> list[WindowInfo] | None:
    try:
        clients_raw = subprocess.run(["hyprctl", "-j", "clients"], capture_output=True,
                                     timeout=2, check=True).stdout
        clients = json.loads(clients_raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    mon_map: dict[int, str] = {}
    try:
        mons_raw = subprocess.run(["hyprctl", "-j", "monitors"], capture_output=True,
                                  timeout=2, check=True).stdout
        for m in json.loads(mons_raw):
            if "id" in m and m.get("name"):
                mon_map[int(m["id"])] = str(m["name"])
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    wins: list[WindowInfo] = []
    for c in clients:
        if not c.get("mapped", True):
            continue
        title = c.get("title") or ""
        wm_class = c.get("class") or c.get("initialClass") or ""
        if not title and not wm_class:
            continue
        fhid = c.get("focusHistoryID")
        order = int(fhid) if isinstance(fhid, int) and fhid >= 0 else 9999
        mon_id = c.get("monitor")
        monitor = mon_map.get(int(mon_id), "") if isinstance(mon_id, int) else ""
        wins.append(_make_window(
            title=title,
            wm_class=wm_class,
            initial_title=c.get("initialTitle") or "",
            pid=int(c.get("pid") or 0),
            focused=(order == 0),
            focus_order=order,
            monitor=monitor,
        ))
    return wins


def _sway_windows() -> list[WindowInfo] | None:
    try:
        raw = subprocess.run(["swaymsg", "-t", "get_tree"], capture_output=True,
                             timeout=2, check=True).stdout
        tree = json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    wins: list[WindowInfo] = []

    def walk(node: dict, output: str = "") -> None:
        if node.get("type") == "output" and node.get("name"):
            output = str(node["name"])
        pid = node.get("pid")
        props = node.get("window_properties") or {}
        wm_class = node.get("app_id") or props.get("class") or props.get("instance") or ""
        title = node.get("name") or ""
        if node.get("type") in ("con", "floating_con") and (pid or wm_class) and not node.get("nodes"):
            focused = bool(node.get("focused"))
            wins.append(_make_window(
                title=title,
                wm_class=wm_class,
                pid=int(pid or 0),
                focused=focused,
                focus_order=0 if focused else len(wins) + 1,
                monitor=output,
            ))
        for child in node.get("nodes", ()) + node.get("floating_nodes", ()):
            walk(child, output)

    walk(tree)
    return wins


def _niri_windows() -> list[WindowInfo] | None:
    try:
        raw = subprocess.run(["niri", "msg", "-j", "windows"], capture_output=True,
                             timeout=2, check=True).stdout
        items = json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    wins: list[WindowInfo] = []
    for idx, w in enumerate(items):
        focused = bool(w.get("is_focused"))
        wins.append(_make_window(
            title=w.get("title") or "",
            wm_class=w.get("app_id") or "",
            pid=int(w.get("pid") or 0),
            focused=focused,
            focus_order=0 if focused else idx + 1,
        ))
    return wins


def _kde_windows() -> list[WindowInfo] | None:
    """Query KWin via a transient KWin script returning JSON over a private D-Bus."""
    result: list[str] = []
    done = [False]
    token = uuid.uuid4().hex[:12]
    obj_path = f"/dev/dalme/KWinQuery/{token}"
    iface = "dev.dalme.KWinQuery"
    xml = (f"<node><interface name='{iface}'>"
           "<method name='Report'><arg name='data' type='s' direction='in'/></method>"
           "</interface></node>")

    ctx = GLib.MainContext.new()
    ctx.push_thread_default()
    bus = None
    reg_id = 0
    plugin_name = f"dalme_winquery_{token}"
    script_path = None
    loaded = False
    try:
        addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        bus = Gio.DBusConnection.new_for_address_sync(
            addr,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        bus_name = bus.get_unique_name()
        node_info = Gio.DBusNodeInfo.new_for_xml(xml)

        def on_call(_conn, _sender, _path, _iface, method, params, invocation):
            if method == "Report":
                result.append(params.unpack()[0])
                done[0] = True
            invocation.return_value(None)

        reg_id = bus.register_object(obj_path, node_info.interfaces[0], on_call, None, None)

        js = f"""
(function() {{
    var wins = (typeof workspace.windowList === "function")
        ? workspace.windowList()
        : workspace.clientList();
    var active = (typeof workspace.activeWindow !== "undefined")
        ? workspace.activeWindow
        : workspace.activeClient;
    var out = [];
    for (var i = 0; i < wins.length; i++) {{
        var w = wins[i];
        if (!w || w.desktopWindow || w.dock || w.skipTaskbar) continue;
        out.push({{
            title: String(w.caption || ""),
            wm_class: String(w.resourceClass || w.resourceName || ""),
            pid: Number(w.pid || 0),
            focused: (active != null && w === active),
            monitor: (w.output && w.output.name) ? String(w.output.name) : ""
        }});
    }}
    callDBus({json.dumps(bus_name)}, {json.dumps(obj_path)}, {json.dumps(iface)}, "Report", JSON.stringify(out));
}})();
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", prefix="dalme_kwin_",
                                         encoding="utf-8", delete=False) as f:
            f.write(js)
            script_path = f.name

        res = bus.call_sync(
            "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "loadScript",
            GLib.Variant("(ss)", (script_path, plugin_name)),
            GLib.VariantType("(i)"), Gio.DBusCallFlags.NONE, 1000, None)
        script_id = res.unpack()[0]
        if script_id < 0:
            return None
        loaded = True
        for path_prefix in (f"/Scripting/Script{script_id}", f"/{script_id}"):
            try:
                bus.call_sync(
                    "org.kde.KWin", path_prefix, "org.kde.kwin.Script", "run",
                    None, None, Gio.DBusCallFlags.NONE, 1000, None)
                break
            except GLib.Error:
                continue

        deadline = time.monotonic() + 1.5
        while not done[0] and time.monotonic() < deadline:
            if not ctx.iteration(False):
                time.sleep(0.01)

        if not result:
            return None
        items = json.loads(result[0])
        wins: list[WindowInfo] = []
        for idx, w in enumerate(items):
            focused = bool(w.get("focused"))
            wins.append(_make_window(
                title=w.get("title") or "",
                wm_class=w.get("wm_class") or "",
                pid=int(w.get("pid") or 0),
                focused=focused,
                focus_order=0 if focused else idx + 1,
                monitor=w.get("monitor") or "",
            ))
        return wins
    except (GLib.Error, OSError, ValueError):
        return None
    finally:
        if bus is not None:
            if loaded:
                try:
                    bus.call_sync(
                        "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript",
                        GLib.Variant("(s)", (plugin_name,)),
                        GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 500, None)
                except GLib.Error:
                    pass
            if reg_id:
                try:
                    bus.unregister_object(reg_id)
                except Exception:
                    pass
            try:
                bus.close_sync(None)
            except Exception:
                pass
        if script_path:
            try:
                os.unlink(script_path)
            except OSError:
                pass
        ctx.pop_thread_default()


def _gnome_windows() -> list[WindowInfo] | None:
    """Query GNOME Shell via the window-calls extension if installed."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            "org.gnome.Shell", "/org/gnome/Shell/Extensions/Windows",
            "org.gnome.Shell.Extensions.Windows", "List",
            None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 1000, None)
        items = json.loads(res.unpack()[0])
    except (GLib.Error, ValueError):
        return None
    wins: list[WindowInfo] = []
    for idx, w in enumerate(items):
        focused = bool(w.get("focus"))
        wins.append(_make_window(
            title=w.get("title") or "",
            wm_class=w.get("wm_class") or "",
            pid=int(w.get("pid") or 0),
            focused=focused,
            focus_order=0 if focused else idx + 1,
        ))
    return wins


_XPROP_HEX = re.compile(r"0x[0-9a-fA-F]+")
_XPROP_QUOTED = re.compile(r'"((?:\\.|[^"\\])*)"')


def _x11_windows() -> list[WindowInfo] | None:
    """Fallback for X11 sessions using xprop."""
    if not os.environ.get("DISPLAY") or not shutil.which("xprop"):
        return None
    try:
        root = subprocess.run(
            ["xprop", "-root", "_NET_ACTIVE_WINDOW", "_NET_CLIENT_LIST"],
            capture_output=True, text=True, timeout=2, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None

    active_id = ""
    client_ids: list[str] = []
    for line in root.splitlines():
        if line.startswith("_NET_ACTIVE_WINDOW"):
            m = _XPROP_HEX.search(line)
            if m:
                active_id = m.group(0).lower()
        elif line.startswith("_NET_CLIENT_LIST"):
            client_ids = [h.lower() for h in _XPROP_HEX.findall(line)]
    if not client_ids:
        return []

    wins: list[WindowInfo] = []
    for idx, wid in enumerate(client_ids[:80]):
        try:
            out = subprocess.run(
                ["xprop", "-id", wid, "_NET_WM_NAME", "WM_NAME", "WM_CLASS", "_NET_WM_PID"],
                capture_output=True, text=True, timeout=1, check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        title = ""
        fallback_title = ""
        wm_class = ""
        pid = 0
        for line in out.splitlines():
            if line.startswith("_NET_WM_NAME("):
                m = _XPROP_QUOTED.search(line)
                if m:
                    title = m.group(1)
            elif line.startswith("WM_NAME("):
                m = _XPROP_QUOTED.search(line)
                if m:
                    fallback_title = m.group(1)
            elif line.startswith("WM_CLASS("):
                parts = _XPROP_QUOTED.findall(line)
                if parts:
                    wm_class = parts[-1]
            elif line.startswith("_NET_WM_PID("):
                _, _, val = line.partition("=")
                try:
                    pid = int(val.strip())
                except ValueError:
                    pass
        title = title or fallback_title
        if not title and not wm_class:
            continue
        focused = (wid == active_id)
        wins.append(_make_window(
            title=title,
            wm_class=wm_class,
            pid=pid,
            focused=focused,
            focus_order=0 if focused else idx + 1,
        ))
    return wins


def list_windows(record_recent: bool = True) -> list[WindowInfo] | None:
    """Return open windows sorted by focus recency, or None if unsupported."""
    desk = current_desktop()
    wins: list[WindowInfo] | None = None
    if desk == "hyprland":
        wins = _hyprland_windows()
    elif desk == "sway":
        wins = _sway_windows()
    elif desk == "niri":
        wins = _niri_windows()
    elif desk == "kde":
        wins = _kde_windows()
        if wins is None and not os.environ.get("WAYLAND_DISPLAY"):
            wins = _x11_windows()
    elif desk == "gnome":
        wins = _gnome_windows()
        if wins is None and not os.environ.get("WAYLAND_DISPLAY"):
            wins = _x11_windows()
    elif not os.environ.get("WAYLAND_DISPLAY"):
        wins = _x11_windows()

    if wins is None:
        return None
    wins.sort(key=lambda w: (not w.focused, w.focus_order))
    if record_recent and wins:
        record_recent_windows(wins)
    return wins


def active_window() -> WindowInfo | None:
    wins = list_windows(record_recent=False)
    if not wins:
        return None
    for w in wins:
        if w.focused:
            return w
    return None


def _recent_key(w: WindowInfo) -> str:
    cls = w.wm_class.lower()
    if cls and cls not in _WRAPPER_CLASSES:
        return f"cls:{cls}"
    # For wrappers (gamescope, terminals, browsers), keep distinct wrapped apps/titles.
    extra = (w.initial_title or w.title or w.process).lower()[:80]
    return f"wrap:{cls}:{extra}"


def record_recent_windows(windows: list[WindowInfo]) -> None:
    """Remember seen windows in cache so users can pick them even when closed."""
    global _last_recent_sig
    usable = [w for w in windows if not w.is_dalme and (w.title or w.wm_class)]
    if not usable:
        return
    sig = tuple(sorted({_recent_key(w): (w.title, w.wm_class, w.initial_title, w.process)
                        for w in usable}.items()))
    with _recent_lock:
        if sig == _last_recent_sig:
            return
        _last_recent_sig = sig
        existing = _read_recent_raw()
        by_key: dict[str, dict] = {item["key"]: item for item in existing if isinstance(item, dict) and item.get("key")}
        now = int(time.time())
        for w in usable:
            key = _recent_key(w)
            by_key[key] = {
                "key": key,
                "title": w.title,
                "wm_class": w.wm_class,
                "initial_title": w.initial_title,
                "process": w.process,
                "cmdline": w.cmdline[:500],
                "seen": now,
            }
        ordered = sorted(by_key.values(), key=lambda x: x.get("seen", 0), reverse=True)[:_RECENT_MAX]
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = RECENT_WINDOWS_FILE.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ordered, f, indent=2)
            os.replace(tmp, RECENT_WINDOWS_FILE)
        except OSError:
            pass


def _read_recent_raw() -> list[dict]:
    try:
        data = json.loads(RECENT_WINDOWS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def load_recent_windows() -> list[WindowInfo]:
    """Return previously seen windows from cache (most recent first)."""
    with _recent_lock:
        raw = _read_recent_raw()
    wins: list[WindowInfo] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        wm_class = str(item.get("wm_class") or "")
        if not title and not wm_class:
            continue
        wins.append(WindowInfo(
            title=title,
            wm_class=wm_class,
            initial_title=str(item.get("initial_title") or ""),
            process=str(item.get("process") or ""),
            cmdline=str(item.get("cmdline") or ""),
        ))
    return wins
