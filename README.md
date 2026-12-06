# <img src="assets/k668.png" width="36" align="absmiddle" /> Redragon K668 Trundle — Open-Source RGB, Key/Fn & Macro Studio

[![Release](https://img.shields.io/github/v/release/somewhat69/k668-rgb?color=E11D48)](https://github.com/somewhat69/k668-rgb/releases/latest)
[![CI Tests](https://github.com/somewhat69/k668-rgb/actions/workflows/ci.yml/badge.svg)](https://github.com/somewhat69/k668-rgb/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-blue)](https://github.com/somewhat69/k668-rgb/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](#)

Cross-platform (**Windows**, **Linux**, and **macOS**) open-source PyQt6 control studio and single-binary driver for the **Redragon K668 Trundle** mechanical keyboard (`VID=0x258A`, `PID=0x0049`).

---

## Features

- **Full Hardware Flash RGB & Palettes**: Control all 22 hardware firmware modes (`0xB6`), edit per-mode 7-color palettes (`0xB8`), and paint `CM1..CM4` per-key presets saved directly in keyboard flash (`0xBC`/`0xC0`).
- **Live Per-Key Streaming (`COL08` ~25 FPS)**: Software animations, typing reactive ripples/meteors, foreground-app & modifier shortcut highlighting, and per-key painting without wearing out flash.
- **48-Slot Hardware `Fn` Layer + Unlimited 108-Key Layer-2**:
  - Edit Normal keys and all **48 hardware `Fn` indirection slots** (`0xD4`) stored right on the keyboard's flash memory.
  - Want more than 48 `Fn` keys? Bind a spare key (`Menu`, `Right Alt`, `CapsLock`, or `M4`) to `F24` in flash (`0` Fn slots used) and assign unlimited macros/remaps across **all 108 keys** via **Layer-2**.
- **Cross-Platform Macro Recorder & Automation**: Record/edit multi-step timelines (keys, combos, delays, mouse clicks, Unicode text snippets, URL/app launch commands) with optional foreground-app filters and playback modes (`once`, `loop`, `while_held`, `toggle`).
- **Single Self-Contained Executable + Auto-Start Minimized**: One portable binary handles both the Desktop Studio GUI and CLI subcommands, with native login auto-start directly into the system tray.
- **Hardware Flash Backup & Restore**: Automatic timestamped safety snapshots before flash writes so you can revert anytime.

---

## Installation Guide

Prebuilt standalone executables are published on the [Releases page](https://github.com/somewhat69/k668-rgb/releases/latest) — **no Python installation required**.

### Windows (10 / 11 `x86_64`)

1. Download **`RedragonK668Driver-windows-x86_64.zip`** from the [latest release](https://github.com/somewhat69/k668-rgb/releases/latest).
2. Extract the zip anywhere (for example, `C:\Tools\RedragonK668Driver\`).
3. Double-click **`RedragonK668Driver.exe`** to open the Studio.
   - *If Windows SmartScreen warns on an unsigned open-source binary, click **More info → Run anyway**.*
4. *(Optional)* Enable **Auto-Start Minimized to Tray**:
   - Open **Profiles & Startup** → check **Start automatically when you log in (minimized to system tray)**, **or** right-click the tray icon → **Start Minimized on Boot**, **or** run:
     ```powershell
     .\RedragonK668Driver.exe autostart enable
     ```

### Linux (`x86_64` & `arm64`)

1. Download **`RedragonK668Driver-linux-x86_64.tar.gz`** or **`RedragonK668Driver-linux-arm64.tar.gz`** from the [latest release](https://github.com/somewhat69/k668-rgb/releases/latest) and extract it:
   ```bash
   mkdir -p ~/RedragonK668Driver && tar -xzf RedragonK668Driver-linux-*.tar.gz -C ~/RedragonK668Driver
   cd ~/RedragonK668Driver
   chmod +x RedragonK668Driver
   ```
2. Install non-root USB HID permissions (`udev` rule):
   ```bash
   sudo cp linux/99-redragon-k668.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```
   *(Replug your K668 once after reloading rules.)*
3. *(Optional, for global macros / reactive keystroke hooks / Layer-2)* Add your user to the `input` group (then log out & back in):
   ```bash
   sudo usermod -aG input "$USER"
   ```
4. Launch Studio (or start minimized to tray):
   ```bash
   ./RedragonK668Driver
   # Optional login autostart (~/.config/autostart/redragon-k668-driver.desktop):
   ./RedragonK668Driver autostart enable
   ```

### macOS (Apple Silicon `arm64` & Intel `x86_64`)

1. Download **`RedragonK668Driver-macos-arm64.zip`** (M1–M4) or **`RedragonK668Driver-macos-x86_64.zip`** (Intel) from the [latest release](https://github.com/somewhat69/k668-rgb/releases/latest).
2. Unzip and move **`RedragonK668Driver.app`** into `/Applications`.
3. On first launch of an unsigned open-source `.app`, clear the Gatekeeper quarantine attribute (or Right-click → **Open**):
   ```bash
   xattr -cr /Applications/RedragonK668Driver.app
   ```
4. Grant permissions for global macro hooks, reactive RGB, and Layer-2 under **System Settings → Privacy & Security**:
   - **Accessibility** → enable `RedragonK668Driver`
   - **Input Monitoring** → enable `RedragonK668Driver`
5. *(Optional)* CLI & login LaunchAgent from Terminal:
   ```bash
   /Applications/RedragonK668Driver.app/Contents/MacOS/RedragonK668Driver status
   /Applications/RedragonK668Driver.app/Contents/MacOS/RedragonK668Driver autostart enable
   ```

### Install from Source (Python 3.10+)

```bash
git clone https://github.com/somewhat69/k668-rgb.git
cd k668-rgb
pip install -r requirements.txt

python RedragonK668Driver.pyw                  # Open PyQt6 Desktop Studio
python RedragonK668Driver.pyw --minimized      # Start minimized in system tray
python RedragonK668Driver.pyw status           # Run any CLI subcommand
python RedragonK668Driver.pyw autostart enable # Register boot auto-start (--minimized)
```

---

## Single-Binary CLI Reference

The same executable powers both the GUI and CLI:

```powershell
# Inspect connected K668 & free Fn slots
RedragonK668Driver.exe status

# Apply hardware RGB mode in flash (0xB6)
RedragonK668Driver.exe rgb sine_wave --speed 3 --brightness 4 --rainbow

# Remap top-right M1..M4 hardware keys to F13..F16 (or restore factory)
RedragonK668Driver.exe mkeys f13

# Remap any Normal or Fn-layer key in flash (0xD4)
RedragonK668Driver.exe remap caps lctrl --layer normal
RedragonK668Driver.exe remap q "Ctrl+Shift+T" --layer fn

# Bind a spare key -> F24 to unlock 108-key Software Layer-2
RedragonK668Driver.exe layer2 menu

# Backup or restore keyboard flash blocks
RedragonK668Driver.exe backup --tag before-edit
RedragonK668Driver.exe restore path/to/k668-backup.json

# Configure login auto-start (minimized to tray)
RedragonK668Driver.exe autostart enable
RedragonK668Driver.exe autostart status
RedragonK668Driver.exe autostart disable
```

---

## Platform Support Matrix

| Platform | HID RGB / Flash Transport | Global Macro Hooks & Playback | Notes |
|---|---|---|---|
| **Windows 10/11 (`x86_64`)** | Native Win32 `setupapi` + `hid.dll` | Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` + `SendInput` | Tested live on physical `258A:0049` hardware |
| **Linux (`x86_64` & `arm64`)** | `/dev/hidraw*` `HIDIOCSFEATURE`/`HIDIOCGFEATURE` | `/dev/input/event*` + `/dev/uinput` (`xdotool`/`ydotool` fallback) | CI tested; requires `udev` rules & `input` group for hooks |
| **macOS (`arm64` & `x86_64`)** | IOKit `IOHIDManager`/`IOHIDDevice` + `hidapi` fallback | Quartz `CGEventTap` + `CGEventPost` | CI tested; requires Accessibility & Input Monitoring permissions |

---

## Hardware Flash vs. Software Persistence

| Setting | Stored Where | Survives Unplug / No Software Running |
|---|---|---|
| Normal 108 keys & 48 `Fn` hardware slots (`0xD4`) | K668 Flash (`1 KB`) | Yes |
| Hardware RGB mode (`0xB6`), palettes (`0xB8`), `CM1..CM4` (`0xBC`/`0xC0`) | K668 Flash | Yes |
| `Fn + Key → F13..F24` & Layer-2 hold key (`Menu → F24`) | K668 Flash (`0xD4`) | Trigger key yes; multi-step macros run via PC daemon |
| Software Layer-2 maps, multi-step macros, live reactive RGB (`COL08`) | Host PC (`macros.json` / `live_config.json`) | Requires Studio / daemon running |

On-board hardware macro buffers (`0x85` at `0xDC`, `0xE0`, `0xE4`, `0xE8`) total `4 KB` (`4,096` bytes), and the stock `0xD4` keymap hard-caps hardware `Fn` slots at `48`.

---

## Building Locally & Running Tests

Run the offline unit & GUI test suite (uses simulated HID & isolated temp directories — safe with a live keyboard plugged in):

```bash
python -m unittest discover -s tests -v
```

Build a single self-contained binary locally:

- **Windows**:
  ```powershell
  pyinstaller --noconfirm --clean --onefile --windowed --icon assets/k668.ico --exclude-module tkinter --exclude-module _tkinter --add-data "assets;assets" --add-data "ui;ui" --name RedragonK668Driver RedragonK668Driver.pyw
  ```
- **Linux**:
  ```bash
  pyinstaller --noconfirm --clean --onefile --windowed --exclude-module tkinter --exclude-module _tkinter --add-data "assets:assets" --add-data "ui:ui" --name RedragonK668Driver RedragonK668Driver.pyw
  ```
- **macOS**:
  ```bash
  pyinstaller --noconfirm --clean --windowed --onedir --icon assets/k668.icns --exclude-module tkinter --exclude-module _tkinter --add-data "assets:assets" --add-data "ui:ui" --name RedragonK668Driver --osx-bundle-identifier io.github.redragon-k668.driver RedragonK668Driver.pyw
  ```
