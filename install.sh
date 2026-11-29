#!/usr/bin/env bash
# Install Dalme for the current user (~/.local). Installs missing
# dependencies with pacman first, so this works on a fresh CachyOS / Arch
# install. (For a system package, use packaging/PKGBUILD instead.)
#
#   ./install.sh             install for this user
#   ./install.sh --uninstall remove the user install (keeps clips and settings)
#
# Or without cloning:
#   curl -fsSL https://raw.githubusercontent.com/lunagoat/Dalme/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/lunagoat/Dalme/main/install.sh | bash -s -- --uninstall
set -euo pipefail

REPO="lunagoat/Dalme"
BRANCH="${DALME_BRANCH:-main}"

# Piped from curl: there's no checkout next to us, so fetch one and run its
# installer.   curl -fsSL https://raw.githubusercontent.com/lunagoat/Dalme/main/install.sh | bash
here="$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" 2>/dev/null && pwd)"
if [[ ! -f "$here/dalme/app.py" ]]; then
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    echo "Downloading Dalme ($BRANCH)…"
    curl -fsSL "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" | tar -xz -C "$tmp" --strip-components=1
    bash "$tmp/install.sh" "$@"
    exit $?
fi
prefix="${PREFIX:-$HOME/.local}"
app_id="dev.dalme.Dalme"

deps=(python python-gobject gtk4 libadwaita gpu-screen-recorder ffmpeg
      gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav)

if [[ "${1:-}" == "--uninstall" ]]; then
    "$prefix/bin/dalme" quit 2>/dev/null || true
    rm -rf "$prefix/lib/dalme" "$prefix/bin/dalme" \
           "$prefix/share/applications/$app_id.desktop" \
           "$prefix/share/icons/hicolor/scalable/apps/$app_id.svg" \
           "$prefix/share/icons/hicolor/scalable/apps/$app_id-idle.svg" \
           "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$app_id.desktop"
    echo "Dalme removed. Your clips and ~/.config/dalme were left alone."
    exit 0
fi

missing=()
for p in "${deps[@]}"; do
    pacman -Qq "$p" &>/dev/null || missing+=("$p")
done
if (( ${#missing[@]} )); then
    echo "Installing dependencies: ${missing[*]}"
    if ! command -v pacman >/dev/null; then
        echo "Dalme's installer needs pacman (CachyOS / Arch). Install these yourself: ${missing[*]}" >&2
        exit 1
    fi
    # Read the confirmation from the terminal, not from a `curl | bash` pipe.
    if [[ -r /dev/tty ]]; then
        sudo pacman -S --needed "${missing[@]}" < /dev/tty
    else
        sudo pacman -S --needed --noconfirm "${missing[@]}"
    fi
fi

install -d "$prefix/lib/dalme" "$prefix/bin" \
           "$prefix/share/applications" "$prefix/share/icons/hicolor/scalable/apps"
rm -rf "$prefix/lib/dalme/dalme"
cp -r "$here/dalme" "$prefix/lib/dalme/"
find "$prefix/lib/dalme" -name __pycache__ -prune -exec rm -rf {} +
install -m755 "$here/bin/dalme" "$prefix/bin/dalme"
install -m644 "$here"/data/icons/hicolor/scalable/apps/*.svg "$prefix/share/icons/hicolor/scalable/apps/"
sed "s|^Exec=dalme|Exec=$prefix/bin/dalme|" "$here/data/$app_id.desktop" \
    > "$prefix/share/applications/$app_id.desktop"
update-desktop-database "$prefix/share/applications" &>/dev/null || true
gtk-update-icon-cache -q -t "$prefix/share/icons/hicolor" &>/dev/null || true

if "$prefix/bin/dalme" status &>/dev/null; then
    echo "Restarting the running Dalme…"
    "$prefix/bin/dalme" quit || true
    sleep 2
    (setsid "$prefix/bin/dalme" --background >/dev/null 2>&1 &)
fi

echo
echo "Dalme installed to $prefix."
case ":$PATH:" in *":$prefix/bin:"*) ;; *) echo "Note: $prefix/bin is not on your PATH." ;; esac
echo "Start it from your app menu or run: dalme"
if [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]]; then
    echo
    echo "Hyprland: hotkeys and autostart need lines in your config;"
    echo "open Dalme → Settings → General to copy them."
fi
