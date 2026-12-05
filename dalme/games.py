"""Find out which game is running, without depending on the desktop.

Focused-window queries differ between KDE, GNOME, Hyprland and X11, and on
Wayland most of them are not available to ordinary apps. Instead we look at
processes in /proc:

1. Steam (native and Proton) starts every game with SteamAppId / SteamGameId
   in its environment; the name comes from the library's appmanifest files.
2. Anything else running a Windows .exe (Wine, Lutris, Heroic, Bottles, non-
   Steam shortcuts) is named after the executable, skipping Wine's own
   helper processes and launchers.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import desktop, rules as rules_mod

# Steam tools that run with their own AppId, never actual games.
STEAM_TOOL_APPIDS = {
    "0", "7", "228980", "1070560", "1391110", "1628350", "1493710",
    "2180100", "2805730", "3658110", "1580130", "1887720", "2348590",
    "1826330", "1161040", "961940", "858280", "1054830", "1113280",
    "1245040", "1420170", "2230260", "769",
}

# Executables that are Wine/Proton plumbing, launchers or crash handlers.
EXE_IGNORE = {
    "services.exe", "winedevice.exe", "explorer.exe", "plugplay.exe",
    "svchost.exe", "rpcss.exe", "tabtip.exe", "conhost.exe", "start.exe",
    "steam.exe", "wineboot.exe", "rundll32.exe", "iexplore.exe", "cmd.exe",
    "winemenubuilder.exe", "wineconsole.exe", "msiexec.exe", "regedit.exe",
    "reg.exe", "control.exe", "taskmgr.exe", "notepad.exe", "uninstaller.exe",
    "unitycrashhandler64.exe", "unitycrashhandler32.exe",
    "crashreportclient.exe", "crashpad_handler.exe", "easyanticheat.exe",
    "easyanticheat_eos.exe", "easyanticheat_eos_setup.exe", "beservice.exe",
    "beservice_x64.exe", "eosoverlayrenderer-win64-shipping.exe",
    "epicgameslauncher.exe", "epicwebhelper.exe", "galaxyclient.exe",
    "galaxyclient helper.exe", "gogGalaxycommunication.exe".lower(),
    "ubisoftconnect.exe", "upc.exe", "uplaywebcore.exe", "eadesktop.exe",
    "eabackgroundservice.exe", "battle.net.exe", "agent.exe",
    "rockstarservice.exe", "launcher.exe", "launcherpatcher.exe",
    "socialclubhelper.exe", "playgtav.exe", "vc_redist.x64.exe",
    "vc_redist.x86.exe", "dxsetup.exe", "dotnetfx.exe", "setup.exe",
    "installer.exe", "updater.exe", "steamwebhelper.exe", "gameoverlayui.exe",
    "steamerrorreporter.exe", "steamerrorreporter64.exe",
    "mscorsvw.exe", "ngen.exe", "dllhost.exe", "sihost.exe", "wmiprvse.exe",
}
EXE_SUFFIX_IGNORE = ("-win64-shipping-crashhandler.exe",)

_STEAM_ROOTS = [
    "~/.local/share/Steam",
    "~/.steam/steam",
    "~/.steam/root",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/snap/steam/common/.local/share/Steam",
]
_VDF_PATH = re.compile(r'^\s*"path"\s*"(.*)"\s*$', re.M)
_ACF_NAME = re.compile(r'^\s*"name"\s*"(.*)"\s*$', re.M)
_UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


@dataclass(frozen=True)
class Game:
    name: str
    source: str  # "steam" | "wine" | "rule"
    pid: int
    monitor: str = ""


def safe_name(name: str) -> str:
    """Make a game name usable as a folder/file name."""
    cleaned = _UNSAFE.sub("", name.replace("™", "").replace("®", "").replace("©", "")).strip().strip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:80] or "Unknown"


def _steam_libraries() -> list[Path]:
    libs: list[Path] = []
    seen: set[str] = set()
    for root in _STEAM_ROOTS:
        root_p = Path(os.path.expanduser(root))
        vdf = root_p / "steamapps" / "libraryfolders.vdf"
        candidates = [root_p]
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
            candidates += [Path(p.replace("\\\\", "\\")) for p in _VDF_PATH.findall(text)]
        except OSError:
            pass
        for c in candidates:
            try:
                key = str(c.resolve())
            except OSError:
                continue
            if key not in seen and (c / "steamapps").is_dir():
                seen.add(key)
                libs.append(c)
    return libs


_name_cache: dict[str, str | None] = {}


def steam_app_name(appid: str) -> str | None:
    if appid in _name_cache:
        return _name_cache[appid]
    name = None
    for lib in _steam_libraries():
        acf = lib / "steamapps" / f"appmanifest_{appid}.acf"
        try:
            m = _ACF_NAME.search(acf.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if m:
            name = m.group(1)
            break
    _name_cache[appid] = name
    return name


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def _env_value(environ: bytes, key: bytes) -> str | None:
    for entry in environ.split(b"\0"):
        if entry.startswith(key + b"="):
            return entry[len(key) + 1:].decode("utf-8", "replace")
    return None


def _exe_from_cmdline(cmdline: bytes) -> str | None:
    """Return the Windows executable a process runs, if it runs one."""
    for arg in cmdline.split(b"\0")[:3]:
        a = arg.decode("utf-8", "replace")
        low = a.lower().replace("/", "\\")
        if not low.endswith(".exe"):
            continue
        # Wine's own services (C:\windows\system32\lsass.exe, ...).
        if "\\windows\\" in low and ("\\system32\\" in low or "\\syswow64\\" in low
                                       or low.startswith("c:\\windows\\")):
            return None
        return re.split(r"[\\/]", a)[-1]
    return None


def _is_wine_process(pid: int) -> bool:
    """True for Wine/Proton processes (their /proc exe is a wine loader)."""
    try:
        exe = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return False
    name = exe.rsplit("/", 1)[-1]
    return name.startswith("wine") or "preloader" in name


def _pretty_exe(exe: str) -> str:
    name = exe[:-4]
    name = re.sub(r"(-Win64-Shipping|_x64|_x86|64|32|_dx12|_dx11|_DX12|_DX11)$", "", name)
    name = name.replace("_", " ").strip()
    return name or exe


def list_steam_games() -> list[tuple[str, str]]:
    """Return installed Steam games as [(appid, name)], sorted by name."""
    found: dict[str, str] = {}
    for lib in _steam_libraries():
        steamapps = lib / "steamapps"
        try:
            acfs = list(steamapps.glob("appmanifest_*.acf"))
        except OSError:
            continue
        for acf in acfs:
            appid = acf.stem.removeprefix("appmanifest_")
            if not appid.isdigit() or appid in STEAM_TOOL_APPIDS or appid in found:
                continue
            try:
                m = _ACF_NAME.search(acf.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            if m and m.group(1).strip():
                found[appid] = m.group(1).strip()
    return sorted(found.items(), key=lambda x: x[1].lower())


def _ppid(pid: int) -> int:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat.rfind(")")
        if rparen < 0:
            return 0
        fields = stat[rparen + 2:].split()
        return int(fields[1]) if len(fields) > 1 else 0
    except (OSError, ValueError):
        return 0


def _pid_chain(pid: int, max_depth: int = 8) -> set[int]:
    chain: set[int] = set()
    cur = pid
    for _ in range(max_depth):
        if cur <= 1 or cur in chain:
            break
        chain.add(cur)
        cur = _ppid(cur)
    return chain


def _window_game(win: desktop.WindowInfo, steam_hits: dict[str, list[int]],
                 wine_hits: list[tuple[int, str, str]]) -> Game | None:
    """If `win` belongs to one of the running Steam/Wine games, return that Game."""
    cls_low = win.wm_class.lower()
    if cls_low.startswith("steam_app_"):
        appid = cls_low.removeprefix("steam_app_")
        if appid and appid not in STEAM_TOOL_APPIDS:
            name = steam_app_name(appid)
            if name:
                return Game(name=name, source="steam", pid=win.pid, monitor=win.monitor)

    if win.pid > 0:
        win_chain = _pid_chain(win.pid)
        for appid, pids in steam_hits.items():
            for p in pids:
                if p in win_chain or win.pid in _pid_chain(p):
                    name = steam_app_name(appid)
                    if name:
                        return Game(name=name, source="steam", pid=p, monitor=win.monitor)
        for p, exe, _cmd in wine_hits:
            if p in win_chain or win.pid in _pid_chain(p):
                return Game(name=_pretty_exe(exe), source="wine", pid=p, monitor=win.monitor)
    return None


def _override_game(game: Game, active_rules: list[dict],
                   win: desktop.WindowInfo | None = None,
                   cmdline: str = "") -> Game:
    if not active_rules:
        return game
    proc = win.process if win else ""
    cmd = (win.cmdline if win else "") or cmdline
    for rule in active_rules:
        if win and rules_mod.rule_matches_window(rule, win):
            return Game(name=safe_name(rule["folder"]), source="rule", pid=game.pid, monitor=game.monitor)
        if rules_mod.rule_matches_game(rule, game.name, proc, cmd):
            return Game(name=safe_name(rule["folder"]), source="rule", pid=game.pid, monitor=game.monitor)
    return game


def detect_game(rules: list[dict] | None = None,
                windows: list[desktop.WindowInfo] | None = None) -> Game | None:
    """Return the most likely running game or matched window rule, or None."""
    active_rules = rules_mod.enabled_rules(rules)
    if active_rules and windows is None:
        windows = desktop.list_windows(record_recent=True)

    need_proc_rules = bool(active_rules) and (
        windows is None or any(r["match_by"] == "process" for r in active_rules)
    )
    uid = os.getuid()
    my_pid = os.getpid()
    steam_hits: dict[str, list[int]] = {}
    wine_hits: list[tuple[int, str, str]] = []
    user_procs: list[tuple[int, str, str]] = []

    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
        except OSError:
            continue
        pid = int(entry.name)
        cmdline = _read(f"/proc/{pid}/cmdline")
        if not cmdline:
            continue  # kernel thread or gone

        if need_proc_rules and pid != my_pid:
            parts = [p.decode("utf-8", "replace") for p in cmdline.split(b"\0") if p]
            if parts:
                cmd_str = " ".join(parts)
                proc_name = parts[0].rsplit("/", 1)[-1]
                if "gpu-screen-recorder" not in proc_name:
                    user_procs.append((pid, proc_name, cmd_str))

        environ = _read(f"/proc/{pid}/environ")
        appid = _env_value(environ, b"SteamAppId") or _env_value(environ, b"STEAM_COMPAT_APP_ID")
        if appid and appid not in STEAM_TOOL_APPIDS:
            # Ignore Steam's own client processes, which never carry an AppId,
            # and the reaper/launch wrappers (they share the game's id anyway).
            steam_hits.setdefault(appid, []).append(pid)
            continue

        exe = _exe_from_cmdline(cmdline)
        if exe and _is_wine_process(pid):
            low = exe.lower()
            if low in EXE_IGNORE or low.endswith(EXE_SUFFIX_IGNORE):
                continue
            if "crash" in low or "setup" in low or "install" in low:
                continue
            cmd_str = " ".join(p.decode("utf-8", "replace") for p in cmdline.split(b"\0") if p)
            wine_hits.append((pid, exe, cmd_str))

    # 1 & 2. Check active/focused window first when rules are configured.
    if active_rules and windows is not None:
        non_dalme = [w for w in windows if not w.is_dalme]
        active_win = next((w for w in non_dalme if w.focused), None)
        if active_win is None and any(w.is_dalme and w.focused for w in windows) and non_dalme:
            # User clicked "Save Clip" inside Dalme: treat the previously focused window as active.
            if non_dalme[0].focus_order < 9999:
                active_win = non_dalme[0]

        if active_win is not None:
            for rule in active_rules:
                if rules_mod.rule_matches_window(rule, active_win):
                    return Game(name=safe_name(rule["folder"]), source="rule",
                                pid=active_win.pid, monitor=active_win.monitor)
            focused_game = _window_game(active_win, steam_hits, wine_hits)
            if focused_game is not None:
                return _override_game(focused_game, active_rules, win=active_win)

        # 3. Any other open window matching a rule (ordered by focus recency).
        for w in non_dalme:
            if w is active_win:
                continue
            for rule in active_rules:
                if rules_mod.rule_matches_window(rule, w):
                    return Game(name=safe_name(rule["folder"]), source="rule",
                                pid=w.pid, monitor=w.monitor)

    # 4. /proc fallback for desktops without window listing, or explicit process rules.
    if need_proc_rules:
        proc_rules = active_rules if windows is None else [r for r in active_rules if r["match_by"] == "process"]
        for rule in proc_rules:
            for pid, proc_name, cmd_str in user_procs:
                if rules_mod.rule_matches_proc(rule, proc_name, cmd_str):
                    return Game(name=safe_name(rule["folder"]), source="rule", pid=pid)

    # 5. Running Steam / Wine games (also allowing rules to rename their folder).
    for appid, pids in steam_hits.items():
        name = steam_app_name(appid)
        if name:
            g = Game(name=name, source="steam", pid=pids[0])
            return _override_game(g, active_rules)
    if wine_hits:
        # The newest exe process is usually the game rather than its launcher.
        pid, exe, cmd_str = max(wine_hits, key=lambda x: x[0])
        g = Game(name=_pretty_exe(exe), source="wine", pid=pid)
        return _override_game(g, active_rules, cmdline=cmd_str)
    return None


if __name__ == "__main__":
    print(detect_game())
