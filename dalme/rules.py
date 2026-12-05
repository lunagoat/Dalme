"""Custom per-window / per-app folder rules and offline window/app discovery."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

from gi.repository import Gio

from . import desktop
from .config import APP_ID

VALID_MATCH_BY = ("any", "title", "class", "process")

_WRAPPER_CLASSES = {
    "gamescope", "steam", "wine", "explorer.exe",
    "com.mitchellh.ghostty", "ghostty", "kitty", "alacritty", "foot",
    "org.wezfurlong.wezterm", "org.kde.konsole", "gnome-terminal-server",
    "firefox", "chromium", "google-chrome", "brave-browser", "helium",
    "vivaldi-stable", "zen", "librewolf", "mpv", "vlc",
}
_GENERIC_LAUNCHERS = {
    "env", "sh", "bash", "zsh", "fish", "flatpak", "bwrap", "gamescope",
    "mangohud", "gamemoderun", "prime-run", "steam", "steam-runtime",
    "python", "python3", "xdg-open", "gio", "pkexec", "sudo", "nohup",
    "setsid", "nice", "ionice", "taskset", "firejail",
}
_GENERIC_TITLES = {
    "ghostty", "kitty", "alacritty", "konsole", "terminal",
    "new tab", "mozilla firefox", "chromium", "google chrome",
}
_APPIMAGE_DIRS = [
    "~/AppImages",
    "~/Applications",
    "~/.local/share/AppImage",
]
_ARCH_VER_SUFFIX = re.compile(
    r"(?:[-_](?:x86[-_]?64|amd64|aarch64|arm64|i[36]86|linux|gnu|portable|appimage|v?\d+(?:\.\d+)*))+$",
    re.I,
)
_TOKENS = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class Candidate:
    label: str
    subtitle: str
    source: str               # "open" | "recent" | "appimage" | "steam" | "app"
    suggested_match: str
    suggested_match_by: str   # "any" | "title" | "class" | "process"
    search_text: str
    icon_name: str = ""
    window: desktop.WindowInfo | None = None


def normalize_rule(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    match = str(raw.get("match") or "").strip()
    folder = str(raw.get("folder") or "").strip()
    if not match or not folder:
        return None
    match_by = str(raw.get("match_by") or "any").strip().lower()
    if match_by not in VALID_MATCH_BY:
        match_by = "any"
    return {
        "match": match,
        "match_by": match_by,
        "folder": folder,
        "enabled": bool(raw.get("enabled", True)),
    }


def normalized_rules(rules: list[dict] | None) -> list[dict]:
    if not rules:
        return []
    out: list[dict] = []
    for raw in rules:
        r = normalize_rule(raw)
        if r is not None:
            out.append(r)
    return out


def enabled_rules(rules: list[dict] | None) -> list[dict]:
    return [r for r in normalized_rules(rules) if r["enabled"]]


def rule_matches_window(rule: dict, win: desktop.WindowInfo) -> bool:
    if not rule.get("enabled", True):
        return False
    pattern = str(rule.get("match") or "").strip().lower()
    if not pattern:
        return False
    mode = str(rule.get("match_by") or "any").lower()
    title_fields = (win.title, win.initial_title)
    class_fields = (win.wm_class,)
    proc_fields = (win.process, win.cmdline)
    if mode == "title":
        haystacks = title_fields
    elif mode == "class":
        haystacks = class_fields
    elif mode == "process":
        haystacks = proc_fields
    else:
        haystacks = title_fields + class_fields + proc_fields
    return any(pattern in h.lower() for h in haystacks if h)


def rule_matches_game(rule: dict, game_name: str, process: str = "", cmdline: str = "") -> bool:
    """Check if a rule overrides a detected Steam/Wine game."""
    if not rule.get("enabled", True):
        return False
    pattern = str(rule.get("match") or "").strip().lower()
    if not pattern:
        return False
    mode = str(rule.get("match_by") or "any").lower()
    if mode == "class":
        return False
    if mode == "title":
        haystacks = (game_name,)
    elif mode == "process":
        haystacks = (process, cmdline)
    else:
        haystacks = (game_name, process, cmdline)
    return any(pattern in h.lower() for h in haystacks if h)


def rule_matches_proc(rule: dict, process: str, cmdline: str) -> bool:
    """Check if a rule matches a running /proc process (used for process rules or fallback)."""
    if not rule.get("enabled", True):
        return False
    pattern = str(rule.get("match") or "").strip().lower()
    if not pattern:
        return False
    mode = str(rule.get("match_by") or "any").lower()
    if mode not in ("any", "process"):
        return False
    return any(pattern in h.lower() for h in (process, cmdline) if h)


def matching_open_windows(rule: dict, windows: list[desktop.WindowInfo] | None) -> list[desktop.WindowInfo]:
    if not windows:
        return []
    return [w for w in windows if not w.is_dalme and rule_matches_window(rule, w)]


def rule_summary(rule: dict) -> str:
    match = str(rule.get("match") or "").strip()
    mode = str(rule.get("match_by") or "any").lower()
    if mode == "title":
        return f"When title matches “{match}”"
    if mode == "class":
        return f"When app class matches “{match}”"
    if mode == "process":
        return f"When process matches “{match}”"
    return f"When window matches “{match}”"


def clean_app_token(raw: str) -> str:
    """Turn a binary/AppImage path into a clean, reusable match token."""
    token = raw.strip().strip('"').strip("'")
    if not token:
        return ""
    token = token.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    for ext in (".appimage", ".exe", ".sh", ".bin", ".run"):
        if token.lower().endswith(ext):
            token = token[:-len(ext)]
            break
    cleaned = _ARCH_VER_SUFFIX.sub("", token).strip("-_ ")
    return cleaned or token


def _wrapped_target(cmdline: str) -> str:
    """Extract the launched app name from wrapper commands like `gamescope ... -- /path/VeyAmux.AppImage`."""
    if not cmdline or " -- " not in cmdline:
        return ""
    after = cmdline.split(" -- ", 1)[1].strip()
    for part in after.split():
        if "=" in part and not part.startswith("/"):
            continue  # VAR=val
        if part.startswith("-"):
            continue
        base = part.rsplit("/", 1)[-1].lower()
        if base in _GENERIC_LAUNCHERS or base.startswith("python"):
            continue
        cleaned = clean_app_token(part)
        if cleaned:
            return cleaned
    return ""


def smart_match_for_window(win: desktop.WindowInfo) -> tuple[str, str]:
    """Choose the best (match, match_by) default for a picked window."""
    cls = win.wm_class.strip()
    cls_low = cls.lower()
    is_wrapper = (not cls) or (cls_low in _WRAPPER_CLASSES)
    if is_wrapper:
        wrapped = _wrapped_target(win.cmdline)
        if wrapped:
            return wrapped, "any"
        init = win.initial_title.strip()
        if init and init.lower() not in _GENERIC_TITLES and not init.lower().startswith("new tab"):
            return init, "any"
        if win.title.strip():
            return win.title.strip(), "title"
    if cls:
        return cls, "any"
    if win.process.strip():
        return clean_app_token(win.process), "any"
    return win.title.strip(), "title"


def _discover_appimages() -> list[Candidate]:
    out: list[Candidate] = []
    seen_paths: set[str] = set()
    for raw_dir in _APPIMAGE_DIRS:
        root = Path(os.path.expanduser(raw_dir))
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        files: list[Path] = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_file():
                files.append(entry)
            elif entry.is_dir():
                try:
                    files.extend(p for p in entry.iterdir() if p.is_file() and not p.name.startswith("."))
                except OSError:
                    pass
        for p in files:
            if not p.name.lower().endswith(".appimage"):
                continue
            try:
                key = str(p.resolve())
            except OSError:
                key = str(p)
            if key in seen_paths:
                continue
            seen_paths.add(key)
            label = clean_app_token(p.name)
            if not label:
                continue
            search_text = f"{label} {p.name} {p.stem}".lower()
            out.append(Candidate(
                label=label,
                subtitle=p.name,
                source="appimage",
                suggested_match=label,
                suggested_match_by="any",
                search_text=search_text,
                icon_name="application-x-executable-symbolic",
            ))
    return out


def _discover_desktop_apps() -> list[Candidate]:
    out: list[Candidate] = []
    try:
        infos = Gio.AppInfo.get_all()
    except Exception:
        return out
    for info in infos:
        try:
            if not info.should_show():
                continue
            app_id = (info.get_id() or "").removesuffix(".desktop")
            if app_id.lower() == APP_ID.lower():
                continue
            name = (info.get_display_name() or info.get_name() or "").strip()
            if not name:
                continue
            wm_class = ""
            if isinstance(info, Gio.DesktopAppInfo):
                wm_class = (info.get_string("StartupWMClass") or "").strip()
            exe = (info.get_executable() or "").rsplit("/", 1)[-1].strip()
            exe_low = exe.lower()
            if wm_class:
                suggested = wm_class
            elif exe and exe_low not in _GENERIC_LAUNCHERS and not exe_low.startswith("python"):
                suggested = clean_app_token(exe) or exe
            else:
                suggested = name
            parts = [p for p in (wm_class, exe) if p and p.lower() != name.lower()]
            subtitle = " · ".join(dict.fromkeys(parts)) or app_id
            search_text = " ".join(x for x in (name, wm_class, exe, app_id) if x).lower()
            out.append(Candidate(
                label=name,
                subtitle=subtitle,
                source="app",
                suggested_match=suggested,
                suggested_match_by="any",
                search_text=search_text,
                icon_name="application-x-executable-symbolic",
            ))
        except Exception:
            continue
    return out


def _window_candidate(win: desktop.WindowInfo, source: str) -> Candidate:
    suggested, match_by = smart_match_for_window(win)
    wrapped = _wrapped_target(win.cmdline)
    label = win.title or win.wm_class or win.process or suggested
    sub_parts: list[str] = []
    if win.wm_class and win.wm_class.lower() != label.lower():
        sub_parts.append(win.wm_class)
    if wrapped and wrapped.lower() not in (p.lower() for p in sub_parts):
        sub_parts.append(wrapped)
    elif win.process and win.process.lower() not in (label.lower(), win.wm_class.lower()):
        sub_parts.append(win.process)
    subtitle = " · ".join(sub_parts)
    search_text = " ".join(
        x for x in (win.title, win.initial_title, win.wm_class, win.process, win.cmdline, suggested) if x
    ).lower()
    return Candidate(
        label=label,
        subtitle=subtitle,
        source=source,
        suggested_match=suggested,
        suggested_match_by=match_by,
        search_text=search_text,
        icon_name="window-new-symbolic" if source == "open" else "document-open-recent-symbolic",
        window=win if source == "open" else None,
    )


def discover_candidates(open_windows: list[desktop.WindowInfo] | None = None) -> list[Candidate]:
    """Collect open windows plus closed/offline candidates (recent, AppImages, Steam, installed apps)."""
    if open_windows is None:
        open_windows = desktop.list_windows(record_recent=True) or []

    candidates: list[Candidate] = []
    open_sigs: set[tuple[str, str]] = set()
    open_matches: set[str] = set()

    # 1. Currently open windows
    for w in open_windows:
        if w.is_dalme or (not w.title and not w.wm_class):
            continue
        c = _window_candidate(w, "open")
        candidates.append(c)
        open_sigs.add((w.wm_class.lower(), (w.initial_title or w.title).lower()))
        open_matches.add(c.suggested_match.lower())

    # 2. Recently seen windows (not currently open)
    seen_offline: set[str] = set()
    for w in desktop.load_recent_windows():
        if w.is_dalme:
            continue
        sig = (w.wm_class.lower(), (w.initial_title or w.title).lower())
        if sig in open_sigs:
            continue
        c = _window_candidate(w, "recent")
        if c.suggested_match.lower() in open_matches:
            continue
        key = f"{c.suggested_match.lower()}|{c.label.lower()}"
        if key in seen_offline:
            continue
        seen_offline.add(key)
        candidates.append(c)

    # 3. Standalone AppImages
    for c in _discover_appimages():
        key = c.suggested_match.lower()
        if key in seen_offline:
            continue
        seen_offline.add(key)
        candidates.append(c)

    # 4. Installed Steam games
    from . import games
    for appid, name in games.list_steam_games():
        key = name.lower()
        if key in seen_offline:
            continue
        seen_offline.add(key)
        candidates.append(Candidate(
            label=name,
            subtitle=f"Steam game · AppID {appid}",
            source="steam",
            suggested_match=name,
            suggested_match_by="any",
            search_text=f"{name} steam_app_{appid} {appid}".lower(),
            icon_name="input-gaming-symbolic",
        ))

    # 5. Installed desktop applications
    for c in _discover_desktop_apps():
        key = f"{c.suggested_match.lower()}|{c.label.lower()}"
        if key in seen_offline or c.label.lower() in seen_offline:
            continue
        seen_offline.add(key)
        candidates.append(c)

    return candidates


_SOURCE_ORDER = {"open": 0, "recent": 1, "appimage": 2, "steam": 3, "app": 4}


def filter_candidates(candidates: list[Candidate], query: str) -> list[Candidate]:
    """Filter and rank candidates; supports hyphen/space-insensitive token search."""
    q = query.strip().lower()
    if not q:
        return sorted(candidates, key=lambda c: (_SOURCE_ORDER.get(c.source, 9), c.label.lower()))

    tokens = _TOKENS.findall(q)
    scored: list[tuple[int, int, str, Candidate]] = []
    for c in candidates:
        label_low = c.label.lower()
        sug_low = c.suggested_match.lower()
        if q == label_low or q == sug_low:
            rank = 0
        elif label_low.startswith(q) or sug_low.startswith(q):
            rank = 1
        elif q in label_low or q in sug_low:
            rank = 2
        elif q in c.search_text:
            rank = 3
        elif tokens and all(t in c.search_text for t in tokens):
            rank = 4
        else:
            continue
        scored.append((rank, _SOURCE_ORDER.get(c.source, 9), label_low, c))
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored]
