# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Layout

The repo holds two parallel implementations of the same clipboard-manager app:

- `mac/`     — macOS version, uses `rumps`, LaunchAgent, NSWorkspace, `fcntl` lock.
- `windows/` — Windows version, uses `pystray`, registry Run key, win32gui, named mutex.

They share the same SQLite schema (`~/.controlc_history.db`) and JSON export/import format, so history can move between platforms.

## macOS (`mac/`)

Activate the venv before running:
```bash
source "/Users/louis/Documents/Projets/Control C/venv/bin/activate"
```

Install deps:
```bash
pip install -r mac/requirements.txt
```

Run:
```bash
python3 mac/clipboard_manager.py
```

Regenerate the menu bar icon:
```bash
cd mac && python3 make_icon.py
```

**Architecture** — single-file (`mac/clipboard_manager.py`), one `ControlC(rumps.App)` class. `_poll` (500ms) checks frontmost bundle against `EXCLUDED_BUNDLE_IDS` via NSWorkspace, compares clipboard, saves + rebuilds menu on change. `_refresh_menu` rebuilds the entire NSMenu from scratch. `pynput.GlobalHotKeys` in a daemon thread (Cmd+Shift+V = paste previous).

**Launch at login** — writes `~/Library/LaunchAgents/com.controlc.app.plist`, loads with `launchctl bootstrap gui/UID`. Detection via `launchctl list`. Disable with `launchctl bootout gui/UID`.

**Icon** (`mac/icon.png`) — 44x44 RGBA, pure black + transparent (macOS template image). `template=True` in rumps makes macOS auto-tint white/black per menu bar style.

## Windows (`windows/`)

Install (creates venv, installs deps, generates icon):
```bat
windows\install.bat
```

Run silently (no console window):
```bat
venv\Scripts\pythonw.exe windows\clipboard_manager_win.py
```

Regenerate the tray icon:
```bat
cd windows && ..\venv\Scripts\python.exe make_icon_win.py
```

**Architecture** — `windows/clipboard_manager_win.py`, one `ControlC` class (no rumps base — pure pystray driver). Clipboard poll runs in a daemon thread (0.5s). `_refresh_menu` rebuilds a fresh `pystray.Menu` and calls `icon.update_menu()`. Foreground-app detection via `win32gui.GetForegroundWindow` → `win32process.GetWindowThreadProcessId` → `psutil.Process(pid).name()`. Hotkeys (`pynput`): Ctrl+Shift+V = previous, Ctrl+Shift+1..5 = direct pick.

**Launch at login** — writes value `ControlC` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` pointing at `pythonw.exe <script>`. Detection by `winreg.QueryValueEx`. Disable = `winreg.DeleteValue`.

**Singleton** — named mutex `Global\ControlC_Singleton_Mutex` via `win32event.CreateMutex` + `GetLastError == ERROR_ALREADY_EXISTS`.

**Dialogs** — fresh hidden Tk root per dialog (`tkinter.simpledialog`, `filedialog`, `messagebox`); always topmost so they appear above the foreground app.

**Notifications** — `pystray.Icon.notify(message, title)` (Win32 balloon / toast).

**Sound** — `winsound.PlaySound("SystemAsterisk", SND_ALIAS | SND_ASYNC)`.

**Excluded apps** — executable names (lowercase, with `.exe`): `1password.exe`, `keepass.exe`, `bitwarden.exe`, etc. Compared against `psutil.Process.name()`.

**Icon** (`windows/icon_win.png`) — 64x64 RGBA, white strokes on transparent (visible on Win11 dark tray).

## Shared schema

`~/.controlc_history.db`:
- `history` — `id, content (UNIQUE), ts, pinned, ctype, source_app, tags`
- `settings` — `key/value` (auto_clear_days, max_visible, preview_len, show_count, play_sound, max_items)

Pinned items are never auto-deleted. Unpinned capped at `max_items` (default 100).

## Key constraints

- No emoji in menu labels (user preference).
- macOS icon interior must be opaque (not transparent) to prevent desktop bleed-through under template rendering.
- macOS: `launchctl load/unload` is deprecated — use `bootstrap/bootout gui/UID`.
- Windows: launch the app with `pythonw.exe`, not `python.exe`, to avoid a leftover console window.
