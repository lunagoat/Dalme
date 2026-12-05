# Dalme

Instant replay clipping for Linux. Dalme keeps the last moments of your screen
in memory. When something cool happens, press **F8** and it saves a clip,
named after the game you're playing. Then trim it, compress it to fit
Discord, and drag it wherever you want.

Built for CachyOS and Arch, and works best on **KDE Plasma**. It also works on
GNOME 48+, Hyprland and other desktops, with AMD, Intel and NVIDIA GPUs.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/lunagoat/Dalme/main/install.sh | bash
```

This installs any missing dependencies with pacman (it asks for your password
once), then installs Dalme into `~/.local`. Run the same command again to
update.

Open **Dalme** from your app menu. The first time, KDE asks you to confirm the
**F8** shortcut. Click OK and you're set.

To uninstall (your clips and settings are kept):

```sh
curl -fsSL https://raw.githubusercontent.com/lunagoat/Dalme/main/install.sh | bash -s -- --uninstall
```

## What it does

- **Replay buffer**: records continuously with
  [gpu-screen-recorder](https://git.dec05eba.com/gpu-screen-recorder/about/),
  which encodes on the GPU, so the performance cost is tiny. Clip length: 15 s to 5 min.
- **Hotkeys**: F8 saves a clip, Alt+F8 starts or stops a full recording. They
  work while a fullscreen game has focus.
- **Knows your game**: detects Steam (native and Proton), Wine, Lutris and
  Heroic games, plus custom per-window/per-app folder rules (e.g. map a capture
  window, emulator, or native app to a folder name), then names clips and sorts
  them into a folder per game.
- **Records the right monitor**: with several screens, it records the one
  you're playing on.
- **Only while gaming** (optional): the buffer starts when a game launches and
  stops when it closes.
- **Library**: thumbnails, a sidebar per game, favorites and search.
- **Editor**: drag the trim handles (or press **I** / **O**), then save a
  frame-accurate copy.
- **Share**: "Compress for sharing" fits a clip under 10 MB (or your Nitro
  limit) and copies it to the clipboard, ready to paste into Discord. You can
  also drag clips straight out of Dalme.
- **Tray icon** with quick actions, and a notification with a preview every
  time a clip is saved.

Clips are saved to `~/Videos/Dalme` by default.

## Hotkeys on each desktop

| Desktop | How |
|---|---|
| **KDE Plasma** | Automatic. Confirm the dialog once; change keys later in *System Settings → Shortcuts → Dalme* or in *Dalme → Settings → General → Change…* |
| **GNOME 48+** | Automatic. Confirm the dialog once. |
| **Hyprland** | *Dalme → Settings → General* shows the lines to paste into your config (Lua or classic). |
| **Anything else** | Bind a key to `dalme save` in your desktop's keyboard settings. |

## Command line

```
dalme                 open the window
dalme --background    start hidden (used by autostart)
dalme save [SECONDS]  save a clip (optionally just the last N seconds)
dalme record          start/stop a full recording
dalme toggle          turn the replay buffer on/off
dalme open FILE       open any video in the editor
dalme status          show the replay buffer state
dalme quit            stop and quit
```

## Troubleshooting

- **"Replay buffer stopped"**: run `dalme quit; dalme --background` in a
  terminal to see gpu-screen-recorder's error.
- **Black or wrong screen**: pick the monitor under *Settings → Recording → Screen*.
  If nothing else works, choose "Choose with the desktop's screen picker".
- **Two recorders running**: if you also use gpu-screen-recorder's own UI
  (`gsr-ui`) with its replay feature turned on, turn one of them off.
- **NVIDIA**: Dalme turns off GTK's OpenGL video path on the proprietary
  driver, which otherwise crashes during playback. Set `DALME_KEEP_GL=1` to
  override this.

## Building a package

```sh
cd packaging && makepkg -si
```

## License

MIT
