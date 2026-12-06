# <img src="assets/k668.png" width="32" align="absmiddle" /> Redragon K668 Trundle — Open-Source Cross-Platform Driver (PyQt6)

Cross-platform (**Windows**, **Linux**, and **macOS**) open-source RGB, Key/Fn Remapper, and Macro Studio for the **Redragon K668 Trundle** mechanical keyboard (`VID=0x258A`, `PID=0x0049`).

> Repository: https://github.com/somewhat69/k668-rgb

## Platform Support Matrix

| Platform | HID RGB / Flash Transport | Global Macro Hooks & Playback |
|---|---|---|
| **Windows 10/11** | Native Win32 `setupapi` + `hid.dll` *(tested live on `258A:0049`)* | Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` + `SendInput` |
| **Linux (x86_64 & ARM64)** | `/dev/hidraw*` `HIDIOCSFEATURE`/`HIDIOCGFEATURE` *(with udev rules)* | `/dev/input/event*` + `/dev/uinput` (`xdotool`/`ydotool` fallback) |
| **macOS (Apple Silicon & Intel)** | IOKit `IOHIDManager`/`IOHIDDevice` + `hidapi` fallback | Quartz `CGEventTap` + `CGEventPost` *(requires Accessibility / Input Monitoring)* |

## Hardware 48-Slot Fn Layer + Unlimited Software Layer-2

- **Hardware Fn Layer**: Your keyboard's `0xD4` EEPROM stores **48 hardware Fn-layer slots** (`31` factory defaults + `17` free slots). Assigning an Fn action to any free key automatically allocates a hardware slot, and clicking **Create Fn+Key Macro** binds `Fn + Key` to an unused `F13..F24` macro trigger cleanly.
- **Unlimited Layer-2 (108 Keys)**: Hardware flash is fixed at 48 slots in factory ROM. To go beyond 48 keys, bind any spare key (`Menu`, `Right Alt`, `CapsLock`, or `M4`) as your **Layer-2 Hold Key** (`F24`, uses `0` Fn slots) and map shortcuts/macros across **all 108 keys** under **Keys & Fn Layer → Unlimited Layer-2**.

## Quick Start

### From Source
```bash
pip install -r requirements.txt
python RedragonK668Driver.pyw              # Launch Desktop Studio
python RedragonK668Driver.pyw --minimized  # Start minimized to system tray
python RedragonK668Driver.pyw status       # CLI mode (or: python k668ctl.py status)
python RedragonK668Driver.pyw autostart enable  # Auto-start minimized on login
```

### Single Self-Contained Executable (`RedragonK668Driver.exe`)
One single standalone executable handles both the **PyQt6 Desktop Studio GUI** and all **CLI subcommands**:
- Double-click `RedragonK668Driver.exe` → Opens Desktop Studio (minimizes to system tray on close)
- `RedragonK668Driver.exe --minimized` → Boots silently into the system tray
- `RedragonK668Driver.exe status` / `rgb` / `layer2 menu` / `autostart enable` → Runs CLI commands

Enable **Start automatically when you log in (minimized to system tray)** directly inside **Profiles & Startup** in the GUI, from the **System Tray menu**, or via `autostart enable`.

### Linux USB Permissions (Non-Root)
```bash
sudo cp linux/99-redragon-k668.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```

### macOS Permissions
When first running macros/live hooks on macOS, enable your terminal or `RedragonK668Driver.app` under:
- **System Settings → Privacy & Security → Accessibility**
- **System Settings → Privacy & Security → Input Monitoring**

### Build Single Self-Contained Executable Locally
Windows:
```powershell
pyinstaller --noconfirm --clean --onefile --windowed --icon assets/k668.ico --exclude-module tkinter --exclude-module _tkinter --add-data "assets;assets" --add-data "ui;ui" --name RedragonK668Driver RedragonK668Driver.pyw
```
Linux:
```bash
pyinstaller --noconfirm --clean --onefile --windowed --icon assets/k668.png --exclude-module tkinter --exclude-module _tkinter --add-data "assets:assets" --add-data "ui:ui" --name RedragonK668Driver RedragonK668Driver.pyw
```
macOS:
```bash
pyinstaller --noconfirm --clean --windowed --onedir --icon assets/k668.icns --exclude-module tkinter --exclude-module _tkinter --add-data "assets:assets" --add-data "ui:ui" --name RedragonK668Driver --osx-bundle-identifier io.github.redragon-k668.driver RedragonK668Driver.pyw
```

Or push a git tag (e.g. `v1.1.0`) to trigger `.github/workflows/release.yml` to build single-binary releases for Windows (`x86_64`), Linux (`x86_64`, `arm64`), and macOS (`arm64`, `x86_64`) automatically.

## Tests
```bash
python -m unittest discover -s tests -v
```
