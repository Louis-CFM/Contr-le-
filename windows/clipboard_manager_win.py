#!/usr/bin/env python3
"""Control+C - Clipboard History Manager (Windows port)."""

import os
import re
import sys
import json
import time
import sqlite3
import winreg
import winsound
import subprocess
import threading
from datetime import datetime, timedelta
from urllib.parse import quote
from pathlib import Path
from tkinter import Tk, simpledialog, filedialog, messagebox

import pyperclip
import pystray
from pystray import Menu, MenuItem
from PIL import Image

APP_NAME      = "Control+C"
APP_PATH      = os.path.abspath(__file__)
APP_DIR       = os.path.dirname(APP_PATH)
DB_PATH       = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), ".controlc_history.db")
ICON_PATH     = os.path.join(APP_DIR, "icon_win.png")
MUTEX_NAME    = "Global\\ControlC_Singleton_Mutex"
REG_RUN_PATH  = r"Software\Microsoft\Windows\CurrentVersion\Run"
REG_RUN_NAME  = "ControlC"

EXCLUDED_EXES = {
    "1password.exe",
    "1passwordcli.exe",
    "keepass.exe",
    "keepassxc.exe",
    "lastpass.exe",
    "bitwarden.exe",
    "dashlane.exe",
}

AUTO_CLEAR_OPTIONS = [
    ("Desactive", 0),
    ("1 jour",    1),
    ("7 jours",   7),
    ("30 jours",  30),
]

SECRET_OPTIONS = [
    ("5 minutes",  5),
    ("10 minutes", 10),
    ("30 minutes", 30),
    ("1 heure",    60),
]

VISIBLE_OPTIONS  = [3, 5, 8, 10, 15]
PREVIEW_OPTIONS  = [30, 50, 80, 120]

TRANSFORMS = [
    ("MAJUSCULES",        str.upper),
    ("minuscules",        str.lower),
    ("Supprimer espaces", str.strip),
    ("Encoder URL",       lambda s: quote(s, safe="")),
]


def detect_type(content: str) -> str:
    c = content.strip()
    if re.match(r"https?://", c):
        return "url"
    if re.match(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$", c):
        return "mail"
    if re.search(r"\b(def |class |function |import |#include|var |const |let )\b", c):
        return "code"
    return "text"


def frontmost_exe() -> str:
    """Return the executable name (lowercase, with .exe) of the foreground window."""
    try:
        import win32gui, win32process, psutil
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name().lower()
    except Exception:
        return ""


def frontmost_app_name() -> str:
    """Return a friendly app name (executable name without .exe)."""
    exe = frontmost_exe()
    if exe.endswith(".exe"):
        exe = exe[:-4]
    return exe


def _run_tk_dialog(fn):
    """Run a tk dialog on a fresh hidden root, return the result."""
    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return fn(root)
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def ask_string(title: str, prompt: str, default: str = "") -> str | None:
    return _run_tk_dialog(lambda r: simpledialog.askstring(title, prompt, initialvalue=default, parent=r))


def ask_open_file(title: str, filetypes=(("JSON files", "*.json"), ("All files", "*.*"))) -> str | None:
    return _run_tk_dialog(lambda r: filedialog.askopenfilename(title=title, filetypes=filetypes, parent=r))


def alert(title: str, message: str):
    _run_tk_dialog(lambda r: messagebox.showinfo(title, message, parent=r))


class ControlC:
    def __init__(self):
        self._ensure_icon()
        self._icon         = None
        self._db_init()
        self._last         = ""
        self._paused       = False
        self._secret_until = None
        self._title_suffix = ""

        self._auto_clear_days = self._load_setting("auto_clear_days", 0)
        self._max_visible     = self._load_setting("max_visible",     5)
        self._preview_len     = self._load_setting("preview_len",     50)
        self._show_count      = self._load_setting("show_count",      0)
        self._play_sound      = self._load_setting("play_sound",      0)

        try:
            self._last = pyperclip.paste() or ""
        except Exception:
            pass

        self._auto_clear()
        threading.Thread(target=self._poll_loop, daemon=True).start()
        self._start_hotkey_listener()

    # -- Icon ------------------------------------------------------------------

    def _ensure_icon(self):
        if os.path.exists(ICON_PATH):
            return
        script = os.path.join(APP_DIR, "make_icon_win.py")
        if os.path.exists(script):
            try:
                subprocess.run(
                    [sys.executable, script],
                    cwd=APP_DIR,
                    capture_output=True,
                    timeout=10,
                )
            except Exception:
                pass
        if not os.path.exists(ICON_PATH):
            from PIL import ImageDraw
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.rectangle([10, 10, 54, 54], outline=(255, 255, 255, 255), width=4)
            img.save(ICON_PATH)

    def _load_icon_image(self) -> Image.Image:
        return Image.open(ICON_PATH)

    # -- DB --------------------------------------------------------------------

    def _db_init(self):
        with sqlite3.connect(DB_PATH) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    content    TEXT UNIQUE NOT NULL,
                    ts         TEXT NOT NULL,
                    pinned     INTEGER NOT NULL DEFAULT 0,
                    ctype      TEXT NOT NULL DEFAULT 'text',
                    source_app TEXT NOT NULL DEFAULT '',
                    tags       TEXT NOT NULL DEFAULT ''
                )
            """)
            for col, dfn in [
                ("pinned",     "INTEGER NOT NULL DEFAULT 0"),
                ("ctype",      "TEXT NOT NULL DEFAULT 'text'"),
                ("source_app", "TEXT NOT NULL DEFAULT ''"),
                ("tags",       "TEXT NOT NULL DEFAULT ''"),
            ]:
                try:
                    db.execute(f"ALTER TABLE history ADD COLUMN {col} {dfn}")
                except Exception:
                    pass
            db.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)

    def _load_setting(self, key, default):
        with sqlite3.connect(DB_PATH) as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            if row:
                try:
                    return type(default)(row[0])
                except Exception:
                    pass
        return default

    def _save_setting(self, key, value):
        with sqlite3.connect(DB_PATH) as db:
            db.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, str(value)),
            )

    def _get_history(self):
        with sqlite3.connect(DB_PATH) as db:
            return db.execute(
                """SELECT content, pinned, ctype, source_app, tags
                   FROM history ORDER BY pinned DESC, ts DESC LIMIT ?""",
                (200,),
            ).fetchall()

    def _save(self, content: str, source: str = ""):
        if not content or not content.strip():
            return
        now = datetime.now().isoformat()
        with sqlite3.connect(DB_PATH) as db:
            db.execute(
                """INSERT INTO history (content, ts, ctype, source_app)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(content) DO UPDATE
                   SET ts=excluded.ts, ctype=excluded.ctype, source_app=excluded.source_app""",
                (content, now, detect_type(content), source),
            )
            max_items = self._load_setting("max_items", 100)
            db.execute(
                """DELETE FROM history WHERE pinned=0 AND id NOT IN (
                       SELECT id FROM history WHERE pinned=0 ORDER BY ts DESC LIMIT ?
                   )""",
                (max_items,),
            )

    def _auto_clear(self):
        if self._auto_clear_days <= 0:
            return
        cutoff = (datetime.now() - timedelta(days=self._auto_clear_days)).isoformat()
        with sqlite3.connect(DB_PATH) as db:
            db.execute("DELETE FROM history WHERE ts < ? AND pinned=0", (cutoff,))

    # -- Poll ------------------------------------------------------------------

    def _poll_loop(self):
        while True:
            try:
                self._poll()
            except Exception:
                pass
            time.sleep(0.5)

    def _poll(self):
        if self._paused or self._is_secret():
            return
        if frontmost_exe() in EXCLUDED_EXES:
            return
        try:
            clip = pyperclip.paste()
        except Exception:
            return
        if clip and clip != self._last:
            source = frontmost_app_name()
            self._last = clip
            self._save(clip, source)
            self._refresh_menu()
            if self._play_sound:
                threading.Thread(
                    target=lambda: winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC),
                    daemon=True,
                ).start()

    # -- Menu builder ----------------------------------------------------------

    def _fmt(self, content: str, source: str = "", tags: str = "") -> str:
        body = content[: self._preview_len].replace("\n", " ").replace("\r", "")
        tail = "..." if len(content) > self._preview_len else ""
        suffix = ""
        if source:
            suffix += f"  [{source}]"
        if tags:
            suffix += f"  #{tags.replace(',', ' #')}"
        return f"{body}{tail}{suffix}"

    def _pick_item(self, content):
        def cb(_icon, _item):
            self._copy(content)
        return cb

    def _copy(self, content: str):
        pyperclip.copy(content)
        self._last = content

    def _copy_notify(self, content: str):
        self._copy(content)
        if self._icon:
            try:
                self._icon.notify(content[:80], "Control+C - Copie")
            except Exception:
                pass

    def _build_menu(self) -> Menu:
        rows          = self._get_history()
        pinned_rows   = [(c, t, s, tg) for c, p, t, s, tg in rows if p]
        unpinned_rows = [(c, t, s, tg) for c, p, t, s, tg in rows if not p]

        total = len(unpinned_rows) + len(pinned_rows)
        self._title_suffix = f" ({total})" if self._show_count and total else ""

        items: list = []

        # Secret mode banner
        if self._is_secret():
            remaining = int((self._secret_until - datetime.now()).total_seconds() / 60) + 1
            items.append(MenuItem(f"Mode secret actif ({remaining} min)", None, enabled=False))
            items.append(MenuItem("Desactiver le mode secret", self._cancel_secret))
            items.append(Menu.SEPARATOR)

        # Pause banner
        if self._paused:
            items.append(MenuItem("Capture suspendue", None, enabled=False))
            items.append(MenuItem("Reprendre", self._toggle_pause))
            items.append(Menu.SEPARATOR)

        # Pinned
        if pinned_rows:
            for i, (content, _ct, source, tags) in enumerate(pinned_rows, 1):
                label = f"* {i}. {self._fmt(content, source, tags)}"
                items.append(MenuItem(label, self._pick_item(content)))
            items.append(Menu.SEPARATOR)

        # Recent
        if not pinned_rows and not unpinned_rows:
            items.append(MenuItem("(vide)", None, enabled=False))
        else:
            visible = unpinned_rows[: self._max_visible]
            rest    = unpinned_rows[self._max_visible :]
            base    = len(pinned_rows) + 1

            for i, (content, _ct, source, tags) in enumerate(visible, base):
                label = f"  {i}. {self._fmt(content, source, tags)}"
                items.append(MenuItem(label, self._pick_item(content)))

            if rest:
                sub_items = []
                for i, (content, _ct, source, tags) in enumerate(rest, base + len(visible)):
                    label = f"{i}. {self._fmt(content, source, tags)}"
                    sub_items.append(MenuItem(label, self._pick_item(content)))
                items.append(MenuItem(f"  {len(rest)} autres...", Menu(*sub_items)))

        # Actions
        items.append(Menu.SEPARATOR)
        items.append(MenuItem("Rechercher...", self._search))
        items.append(Menu.SEPARATOR)
        items.append(MenuItem("Epingler", self._pin_current))
        items.append(MenuItem("Tagger...", self._tag_current))

        transform_items = []
        for label, fn in TRANSFORMS:
            transform_items.append(MenuItem(label, self._make_transform(fn)))
        items.append(MenuItem("Transformer", Menu(*transform_items)))

        # Export / Import
        items.append(Menu.SEPARATOR)
        items.append(MenuItem("Exporter (JSON)", self._export_json))
        items.append(MenuItem("Importer (JSON)...", self._import_json))

        # Settings
        items.append(Menu.SEPARATOR)
        items.append(MenuItem("Parametres", self._build_settings(pinned_rows)))

        # Footer
        items.append(Menu.SEPARATOR)
        items.append(MenuItem("Vider l'historique", self._clear))
        items.append(Menu.SEPARATOR)
        items.append(MenuItem("Quitter", self._quit))

        return Menu(*items)

    def _build_settings(self, pinned_rows) -> Menu:
        sub = []

        pause_label = "Reprendre la capture" if self._paused else "Suspendre la capture"
        sub.append(MenuItem(pause_label, self._toggle_pause))

        secret_items = [
            MenuItem(label, self._make_set_secret(minutes))
            for label, minutes in SECRET_OPTIONS
        ]
        sub.append(MenuItem("Mode secret", Menu(*secret_items)))

        sub.append(Menu.SEPARATOR)

        sub.append(MenuItem(
            "Demarrer au login",
            self._toggle_login,
            checked=lambda _i: self._is_launch_at_login(),
        ))

        sub.append(Menu.SEPARATOR)

        ac_items = [
            MenuItem(
                label,
                self._make_set_autoclear(days),
                checked=self._make_check_autoclear(days),
                radio=True,
            )
            for label, days in AUTO_CLEAR_OPTIONS
        ]
        sub.append(MenuItem(f"Auto-clear : {self._autoclear_label()}", Menu(*ac_items)))

        vis_items = [
            MenuItem(
                str(n),
                self._make_set_visible(n),
                checked=self._make_check_visible(n),
                radio=True,
            )
            for n in VISIBLE_OPTIONS
        ]
        sub.append(MenuItem(f"Items visibles : {self._max_visible}", Menu(*vis_items)))

        prev_items = [
            MenuItem(
                str(n),
                self._make_set_preview(n),
                checked=self._make_check_preview(n),
                radio=True,
            )
            for n in PREVIEW_OPTIONS
        ]
        sub.append(MenuItem(f"Apercu : {self._preview_len} car.", Menu(*prev_items)))

        sub.append(Menu.SEPARATOR)

        sub.append(MenuItem(
            "Compteur dans le titre",
            self._toggle_count,
            checked=lambda _i: bool(self._show_count),
        ))
        sub.append(MenuItem(
            "Son a la copie",
            self._toggle_sound,
            checked=lambda _i: bool(self._play_sound),
        ))

        if pinned_rows:
            sub.append(Menu.SEPARATOR)
            pin_items = []
            for content, _ct, _s, _tg in pinned_rows:
                preview = content[:40].replace("\n", " ") + ("..." if len(content) > 40 else "")
                pin_items.append(MenuItem(f"Desepingler : {preview}", self._make_unpin(content)))
            sub.append(MenuItem("Gerer les epingles", Menu(*pin_items)))

        return Menu(*sub)

    def _refresh_menu(self):
        if not self._icon:
            return
        self._icon.menu = self._build_menu()
        try:
            self._icon.title = f"{APP_NAME}{self._title_suffix}"
        except Exception:
            pass
        try:
            self._icon.update_menu()
        except Exception:
            pass

    # -- Callback factories ----------------------------------------------------

    def _make_transform(self, fn):
        def cb(_i, _it):
            try:
                content = pyperclip.paste()
                if not content:
                    return
                result = fn(content)
                pyperclip.copy(result)
                self._last = result
                self._save(result, frontmost_app_name())
                self._refresh_menu()
            except Exception:
                pass
        return cb

    def _make_set_secret(self, minutes):
        def cb(_i, _it):
            self._secret_until = datetime.now() + timedelta(minutes=minutes)
            self._refresh_menu()
        return cb

    def _make_set_autoclear(self, days):
        def cb(_i, _it):
            self._auto_clear_days = days
            self._save_setting("auto_clear_days", days)
            if days > 0:
                self._auto_clear()
            self._refresh_menu()
        return cb

    def _make_check_autoclear(self, days):
        return lambda _it: self._auto_clear_days == days

    def _make_set_visible(self, n):
        def cb(_i, _it):
            self._max_visible = n
            self._save_setting("max_visible", n)
            self._refresh_menu()
        return cb

    def _make_check_visible(self, n):
        return lambda _it: self._max_visible == n

    def _make_set_preview(self, n):
        def cb(_i, _it):
            self._preview_len = n
            self._save_setting("preview_len", n)
            self._refresh_menu()
        return cb

    def _make_check_preview(self, n):
        return lambda _it: self._preview_len == n

    def _make_unpin(self, content):
        def cb(_i, _it):
            with sqlite3.connect(DB_PATH) as db:
                db.execute("UPDATE history SET pinned=0 WHERE content=?", (content,))
            self._refresh_menu()
        return cb

    # -- Direct callbacks ------------------------------------------------------

    def _pin_current(self, _i=None, _it=None):
        try:
            content = pyperclip.paste()
            if not content or not content.strip():
                return
            with sqlite3.connect(DB_PATH) as db:
                db.execute(
                    """INSERT INTO history (content, ts, pinned, ctype, source_app)
                       VALUES (?, ?, 1, ?, ?)
                       ON CONFLICT(content) DO UPDATE SET pinned=1""",
                    (content, datetime.now().isoformat(), detect_type(content), frontmost_app_name()),
                )
            self._refresh_menu()
        except Exception:
            pass

    def _tag_current(self, _i=None, _it=None):
        content = pyperclip.paste()
        if not content or not content.strip():
            return
        tags = ask_string("Tagger", "Tags (separes par virgule) :", "")
        if tags is None:
            return
        tags = tags.strip()
        with sqlite3.connect(DB_PATH) as db:
            db.execute(
                """INSERT INTO history (content, ts, ctype, tags) VALUES (?, ?, ?, ?)
                   ON CONFLICT(content) DO UPDATE SET tags=excluded.tags""",
                (content, datetime.now().isoformat(), detect_type(content), tags),
            )
        self._refresh_menu()

    def _search(self, _i=None, _it=None):
        query = ask_string("Recherche", "Rechercher (contenu ou tag) :", "")
        if query is None:
            return
        query = query.strip().lower()
        if not query:
            return
        with sqlite3.connect(DB_PATH) as db:
            rows = db.execute(
                """SELECT content FROM history
                   WHERE LOWER(content) LIKE ? OR LOWER(tags) LIKE ?
                   ORDER BY pinned DESC, ts DESC LIMIT 20""",
                (f"%{query}%", f"%{query}%"),
            ).fetchall()
        if not rows:
            alert("Aucun resultat", f"Rien trouve pour : {query}")
            return
        items = [c for (c,) in rows]
        if len(items) == 1:
            self._copy_notify(items[0])
            return
        lines = "\n".join(
            f"{i+1}. " + c[:60].replace("\n", " ") + ("..." if len(c) > 60 else "")
            for i, c in enumerate(items)
        )
        choice = ask_string(
            f"{len(items)} resultats",
            f"{lines}\n\nNumero a copier :",
            "1",
        )
        if choice is None:
            return
        try:
            n = int(choice.strip()) - 1
            if 0 <= n < len(items):
                self._copy_notify(items[n])
        except ValueError:
            pass

    def _clear(self, _i=None, _it=None):
        with sqlite3.connect(DB_PATH) as db:
            db.execute("DELETE FROM history WHERE pinned=0")
        self._last = ""
        self._refresh_menu()

    def _toggle_pause(self, _i=None, _it=None):
        self._paused = not self._paused
        self._refresh_menu()

    def _is_secret(self):
        return self._secret_until is not None and datetime.now() < self._secret_until

    def _cancel_secret(self, _i=None, _it=None):
        self._secret_until = None
        self._refresh_menu()

    def _toggle_count(self, _i=None, _it=None):
        self._show_count = 0 if self._show_count else 1
        self._save_setting("show_count", self._show_count)
        self._refresh_menu()

    def _toggle_sound(self, _i=None, _it=None):
        self._play_sound = 0 if self._play_sound else 1
        self._save_setting("play_sound", self._play_sound)
        self._refresh_menu()

    # -- Export / Import -------------------------------------------------------

    def _export_json(self, _i=None, _it=None):
        try:
            with sqlite3.connect(DB_PATH) as db:
                rows = db.execute(
                    "SELECT content, ts, pinned, ctype, source_app, tags FROM history ORDER BY ts DESC"
                ).fetchall()
            data = [
                {"content": c, "ts": t, "pinned": bool(p), "type": ct, "source": s, "tags": tg}
                for c, t, p, ct, s, tg in rows
            ]
            desktop = Path(os.environ.get("USERPROFILE", os.path.expanduser("~"))) / "Desktop"
            if not desktop.exists():
                desktop = Path(os.path.expanduser("~"))
            path = desktop / f"controlc_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            if self._icon:
                try:
                    self._icon.notify(str(path), "Control+C - Export OK")
                except Exception:
                    pass
        except Exception as e:
            alert("Erreur export", str(e))

    def _import_json(self, _i=None, _it=None):
        try:
            path = ask_open_file("Choisir un export JSON")
            if not path:
                return
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            imported = 0
            with sqlite3.connect(DB_PATH) as db:
                for item in data:
                    try:
                        db.execute(
                            """INSERT INTO history (content, ts, pinned, ctype, source_app, tags)
                               VALUES (?, ?, ?, ?, ?, ?)
                               ON CONFLICT(content) DO NOTHING""",
                            (
                                item["content"],
                                item.get("ts", datetime.now().isoformat()),
                                1 if item.get("pinned") else 0,
                                item.get("type", "text"),
                                item.get("source", ""),
                                item.get("tags", ""),
                            ),
                        )
                        imported += 1
                    except Exception:
                        pass
            self._refresh_menu()
            if self._icon:
                try:
                    self._icon.notify(f"{imported} elements importes", "Control+C - Import OK")
                except Exception:
                    pass
        except Exception as e:
            alert("Erreur import", str(e))

    def _autoclear_label(self):
        for label, days in AUTO_CLEAR_OPTIONS:
            if days == self._auto_clear_days:
                return label
        return "Desactive"

    # -- Launch at login (Windows registry) ------------------------------------

    def _is_launch_at_login(self) -> bool:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_READ) as key:
                winreg.QueryValueEx(key, REG_RUN_NAME)
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return False

    def _toggle_login(self, _i=None, _it=None):
        if self._is_launch_at_login():
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, REG_RUN_NAME)
            except OSError:
                pass
        else:
            pyw = sys.executable
            if pyw.lower().endswith("python.exe"):
                candidate = pyw[:-10] + "pythonw.exe"
                if os.path.exists(candidate):
                    pyw = candidate
            cmd = f'"{pyw}" "{APP_PATH}"'
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, REG_RUN_NAME, 0, winreg.REG_SZ, cmd)
            except OSError as e:
                alert("Erreur", f"Impossible d'ecrire dans le registre : {e}")
        self._refresh_menu()

    # -- Hotkeys ---------------------------------------------------------------

    def _hotkey_pick(self, idx: int):
        rows     = self._get_history()
        unpinned = [c for c, p, *_ in rows if not p]
        if idx < len(unpinned):
            self._copy_notify(unpinned[idx])

    def _start_hotkey_listener(self):
        try:
            from pynput import keyboard

            hotkeys = {
                "<ctrl>+<shift>+v": lambda: self._hotkey_pick(1),
                "<ctrl>+<shift>+1": lambda: self._hotkey_pick(0),
                "<ctrl>+<shift>+2": lambda: self._hotkey_pick(1),
                "<ctrl>+<shift>+3": lambda: self._hotkey_pick(2),
                "<ctrl>+<shift>+4": lambda: self._hotkey_pick(3),
                "<ctrl>+<shift>+5": lambda: self._hotkey_pick(4),
            }
            h = keyboard.GlobalHotKeys(hotkeys)
            h.daemon = True
            h.start()
        except Exception:
            pass

    # -- Quit ------------------------------------------------------------------

    def _quit(self, _i=None, _it=None):
        try:
            if self._icon:
                self._icon.stop()
        finally:
            os._exit(0)

    # -- Run -------------------------------------------------------------------

    def run(self):
        self._icon = pystray.Icon(
            "ControlC",
            self._load_icon_image(),
            APP_NAME,
            menu=self._build_menu(),
        )
        self._icon.run()


def _acquire_singleton() -> bool:
    """Return True if we are the only instance, False if another is already running."""
    try:
        import win32event
        import win32api
        import winerror
        win32event.CreateMutex(None, False, MUTEX_NAME)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            return False
        return True
    except Exception:
        return True


if __name__ == "__main__":
    if not _acquire_singleton():
        sys.exit(0)
    ControlC().run()
