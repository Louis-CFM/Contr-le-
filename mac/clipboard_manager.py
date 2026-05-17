#!/usr/bin/env python3
"""Control+C — Clipboard History Manager"""

import rumps
import pyperclip
import sqlite3
import os
import re
import json
import fcntl
import sys
import plistlib
import subprocess
from datetime import datetime, timedelta
from threading import Thread
from urllib.parse import quote

DB_PATH            = os.path.expanduser("~/.controlc_history.db")
LOCK_PATH          = os.path.expanduser("~/.controlc.lock")
APP_PATH           = os.path.abspath(__file__)
VENV_PYTHON        = os.path.join(os.path.dirname(APP_PATH), "venv", "bin", "python3")
LAUNCH_AGENT_LABEL = "com.controlc.app"
LAUNCH_AGENT_PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LAUNCH_AGENT_LABEL}.plist")

EXCLUDED_BUNDLE_IDS = {
    "com.agilebits.onepassword7",
    "com.agilebits.onepassword-osx",
    "com.agilebits.onepassword8",
    "com.apple.keychainaccess",
    "com.lastpass.lastpass",
    "com.dashlane.Dashlane",
    "com.bitwarden.desktop",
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


def frontmost_app() -> str:
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return app.localizedName() or "" if app else ""
    except Exception:
        return ""


def frontmost_bundle() -> str:
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return app.bundleIdentifier() or "" if app else ""
    except Exception:
        return ""


class ControlC(rumps.App):
    def __init__(self):
        icon_path = os.path.join(os.path.dirname(APP_PATH), "icon.png")
        super().__init__("", icon=icon_path, template=True, quit_button=None)
        self._db_init()
        self._last         = ""
        self._paused       = False
        self._secret_until = None

        # Settings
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
        self._refresh_menu()
        rumps.Timer(self._poll, 0.5).start()
        self._start_hotkey_listener()

    # ── DB ───────────────────────────────────────────────────────────────────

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

    # ── Poll ─────────────────────────────────────────────────────────────────

    def _poll(self, _):
        try:
            if self._paused or self._is_secret():
                return
            if frontmost_bundle() in EXCLUDED_BUNDLE_IDS:
                return
            clip = pyperclip.paste()
            if clip and clip != self._last:
                source = frontmost_app()
                self._last = clip
                self._save(clip, source)
                self._refresh_menu()
                if self._play_sound:
                    Thread(
                        target=lambda: subprocess.run(
                            ["afplay", "/System/Library/Sounds/Pop.aiff"],
                            capture_output=True,
                        ),
                        daemon=True,
                    ).start()
        except Exception:
            pass

    # ── Menu builder ─────────────────────────────────────────────────────────

    def _fmt(self, content: str, source: str = "", tags: str = "") -> str:
        body = content[: self._preview_len].replace("\n", " ").replace("\r", "")
        tail = "..." if len(content) > self._preview_len else ""
        suffix = ""
        if source:
            suffix += f"  [{source}]"
        if tags:
            suffix += f"  #{tags.replace(',', ' #')}"
        return f"{body}{tail}{suffix}"

    def _make_item(self, idx, content, source="", tags="", pinned=False):
        prefix = "* " if pinned else "  "
        label  = f"{prefix}{idx}. {self._fmt(content, source, tags)}"
        btn = rumps.MenuItem(label, callback=self._pick)
        btn._data = content
        return btn

    def _refresh_menu(self):
        rows          = self._get_history()
        pinned_rows   = [(c, t, s, tg) for c, p, t, s, tg in rows if p]
        unpinned_rows = [(c, t, s, tg) for c, p, t, s, tg in rows if not p]

        # Status bar counter
        total = len(unpinned_rows) + len(pinned_rows)
        self.title = f" {total}" if self._show_count and total else ""

        self.menu.clear()

        # Secret mode banner
        if self._is_secret():
            remaining = int((self._secret_until - datetime.now()).total_seconds() / 60) + 1
            self.menu.add(rumps.MenuItem(f"Mode secret actif ({remaining} min)", callback=None))
            self.menu.add(rumps.MenuItem("Desactiver le mode secret", callback=self._cancel_secret))
            self.menu.add(None)

        # Pause banner
        if self._paused:
            self.menu.add(rumps.MenuItem("Capture suspendue", callback=None))
            self.menu.add(rumps.MenuItem("Reprendre", callback=self._toggle_pause))
            self.menu.add(None)

        # Pinned
        if pinned_rows:
            for i, (content, ctype, source, tags) in enumerate(pinned_rows, 1):
                self.menu.add(self._make_item(i, content, source, tags, pinned=True))
            self.menu.add(None)

        # Recent
        if not pinned_rows and not unpinned_rows:
            self.menu.add(rumps.MenuItem("(vide)"))
        else:
            visible = unpinned_rows[: self._max_visible]
            rest    = unpinned_rows[self._max_visible :]
            base    = len(pinned_rows) + 1

            for i, (content, ctype, source, tags) in enumerate(visible, base):
                self.menu.add(self._make_item(i, content, source, tags))

            if rest:
                more = rumps.MenuItem(f"  {len(rest)} autres...")
                for i, (content, ctype, source, tags) in enumerate(rest, base + len(visible)):
                    more.add(self._make_item(i, content, source, tags))
                self.menu.add(more)

        # Actions
        self.menu.add(None)
        self.menu.add(rumps.MenuItem("Rechercher...", callback=self._search))
        self.menu.add(None)
        self.menu.add(rumps.MenuItem("Epingler", callback=self._pin_current))
        self.menu.add(rumps.MenuItem("Tagger...", callback=self._tag_current))

        transform_menu = rumps.MenuItem("Transformer")
        for label, fn in TRANSFORMS:
            btn = rumps.MenuItem(label, callback=self._transform)
            btn._transform_fn = fn
            transform_menu.add(btn)
        self.menu.add(transform_menu)

        # Export / Import
        self.menu.add(None)
        self.menu.add(rumps.MenuItem("Exporter (JSON)", callback=self._export_json))
        self.menu.add(rumps.MenuItem("Importer (JSON)...", callback=self._import_json))

        # Settings
        self.menu.add(None)
        settings = rumps.MenuItem("Parametres")

        # Pause
        pause_label = "Reprendre la capture" if self._paused else "Suspendre la capture"
        settings.add(rumps.MenuItem(pause_label, callback=self._toggle_pause))

        # Mode secret
        secret_menu = rumps.MenuItem("Mode secret")
        for label, minutes in SECRET_OPTIONS:
            btn = rumps.MenuItem(label, callback=self._set_secret)
            btn._minutes = minutes
            secret_menu.add(btn)
        settings.add(secret_menu)

        settings.add(None)

        # Launch at login
        login_check = "  (on)" if self._is_launch_at_login() else ""
        settings.add(rumps.MenuItem(f"Demarrer au login{login_check}", callback=self._toggle_login))

        settings.add(None)

        # Auto-clear
        ac_menu = rumps.MenuItem(f"Auto-clear : {self._autoclear_label()}")
        for label, days in AUTO_CLEAR_OPTIONS:
            check = "> " if days == self._auto_clear_days else "  "
            btn = rumps.MenuItem(f"{check}{label}", callback=self._set_autoclear)
            btn._days = days
            ac_menu.add(btn)
        settings.add(ac_menu)

        # Visible count
        vis_menu = rumps.MenuItem(f"Items visibles : {self._max_visible}")
        for n in VISIBLE_OPTIONS:
            check = "> " if n == self._max_visible else "  "
            btn = rumps.MenuItem(f"{check}{n}", callback=self._set_visible)
            btn._n = n
            vis_menu.add(btn)
        settings.add(vis_menu)

        # Preview length
        prev_menu = rumps.MenuItem(f"Apercu : {self._preview_len} car.")
        for n in PREVIEW_OPTIONS:
            check = "> " if n == self._preview_len else "  "
            btn = rumps.MenuItem(f"{check}{n}", callback=self._set_preview)
            btn._n = n
            prev_menu.add(btn)
        settings.add(prev_menu)

        settings.add(None)

        # Show count toggle
        count_check = "  (on)" if self._show_count else ""
        settings.add(rumps.MenuItem(f"Compteur dans la barre{count_check}", callback=self._toggle_count))

        # Sound toggle
        sound_check = "  (on)" if self._play_sound else ""
        settings.add(rumps.MenuItem(f"Son a la copie{sound_check}", callback=self._toggle_sound))

        # Manage pins
        if pinned_rows:
            settings.add(None)
            pins_menu = rumps.MenuItem("Gerer les epingles")
            for content, _, _, _ in pinned_rows:
                preview = content[:40].replace("\n", " ") + ("..." if len(content) > 40 else "")
                btn = rumps.MenuItem(f"Desepingler : {preview}", callback=self._unpin)
                btn._data = content
                pins_menu.add(btn)
            settings.add(pins_menu)

        self.menu.add(settings)

        # Footer
        self.menu.add(None)
        self.menu.add(rumps.MenuItem("Vider l'historique", callback=self._clear))
        self.menu.add(None)
        self.menu.add(rumps.MenuItem("Quitter", callback=lambda _: rumps.quit_application()))

    # ── Callbacks ────────────────────────────────────────────────────────────

    def _pick(self, sender):
        pyperclip.copy(sender._data)
        self._last = sender._data

    def _pick_content(self, content):
        pyperclip.copy(content)
        self._last = content
        rumps.notification("Control+C", "Copie", content[:80])

    def _pin_current(self, _):
        try:
            content = pyperclip.paste()
            if not content or not content.strip():
                return
            with sqlite3.connect(DB_PATH) as db:
                db.execute(
                    """INSERT INTO history (content, ts, pinned, ctype, source_app)
                       VALUES (?, ?, 1, ?, ?)
                       ON CONFLICT(content) DO UPDATE SET pinned=1""",
                    (content, datetime.now().isoformat(), detect_type(content), frontmost_app()),
                )
            self._refresh_menu()
        except Exception:
            pass

    def _unpin(self, sender):
        with sqlite3.connect(DB_PATH) as db:
            db.execute("UPDATE history SET pinned=0 WHERE content=?", (sender._data,))
        self._refresh_menu()

    def _tag_current(self, _):
        content = pyperclip.paste()
        if not content or not content.strip():
            return
        win = rumps.Window(
            "Tags (separes par virgule) :",
            "Tagger",
            default_text="",
            ok="Sauvegarder",
            cancel="Annuler",
            dimensions=(300, 24),
        )
        r = win.run()
        if not r.clicked:
            return
        tags = r.text.strip()
        with sqlite3.connect(DB_PATH) as db:
            db.execute(
                """INSERT INTO history (content, ts, ctype, tags) VALUES (?, ?, ?, ?)
                   ON CONFLICT(content) DO UPDATE SET tags=excluded.tags""",
                (content, datetime.now().isoformat(), detect_type(content), tags),
            )
        self._refresh_menu()

    def _search(self, _):
        win = rumps.Window(
            "Rechercher (contenu ou tag) :",
            "Recherche",
            default_text="",
            ok="Chercher",
            cancel="Annuler",
            dimensions=(300, 24),
        )
        r = win.run()
        if not r.clicked or not r.text.strip():
            return
        query = r.text.strip().lower()
        with sqlite3.connect(DB_PATH) as db:
            rows = db.execute(
                """SELECT content FROM history
                   WHERE LOWER(content) LIKE ? OR LOWER(tags) LIKE ?
                   ORDER BY pinned DESC, ts DESC LIMIT 20""",
                (f"%{query}%", f"%{query}%"),
            ).fetchall()
        if not rows:
            rumps.alert("Aucun resultat", f"Rien trouve pour : {query}")
            return
        items = [c for (c,) in rows]
        if len(items) == 1:
            self._pick_content(items[0])
            return
        lines = "\n".join(
            f"{i+1}. " + c[:60].replace("\n", " ") + ("..." if len(c) > 60 else "")
            for i, c in enumerate(items)
        )
        win2 = rumps.Window(
            f"{lines}\n\nNumero a copier :",
            f"{len(items)} resultats",
            default_text="1",
            ok="Copier",
            cancel="Annuler",
            dimensions=(300, 24),
        )
        r2 = win2.run()
        if r2.clicked:
            try:
                n = int(r2.text.strip()) - 1
                if 0 <= n < len(items):
                    self._pick_content(items[n])
            except ValueError:
                pass

    def _transform(self, sender):
        try:
            content = pyperclip.paste()
            if not content:
                return
            result = sender._transform_fn(content)
            pyperclip.copy(result)
            self._last = result
            self._save(result, frontmost_app())
            self._refresh_menu()
        except Exception:
            pass

    def _clear(self, _):
        with sqlite3.connect(DB_PATH) as db:
            db.execute("DELETE FROM history WHERE pinned=0")
        self._last = ""
        self._refresh_menu()

    # ── Pause / Secret mode ──────────────────────────────────────────────────

    def _toggle_pause(self, _):
        self._paused = not self._paused
        self._refresh_menu()

    def _is_secret(self):
        return self._secret_until is not None and datetime.now() < self._secret_until

    def _set_secret(self, sender):
        self._secret_until = datetime.now() + timedelta(minutes=sender._minutes)
        self._refresh_menu()

    def _cancel_secret(self, _):
        self._secret_until = None
        self._refresh_menu()

    # ── Export / Import ──────────────────────────────────────────────────────

    def _export_json(self, _):
        try:
            with sqlite3.connect(DB_PATH) as db:
                rows = db.execute(
                    "SELECT content, ts, pinned, ctype, source_app, tags FROM history ORDER BY ts DESC"
                ).fetchall()
            data = [
                {"content": c, "ts": t, "pinned": bool(p), "type": ct, "source": s, "tags": tg}
                for c, t, p, ct, s, tg in rows
            ]
            path = os.path.expanduser(
                f"~/Desktop/controlc_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            )
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            rumps.notification("Control+C", "Export OK", path)
        except Exception as e:
            rumps.alert("Erreur export", str(e))

    def _import_json(self, _):
        try:
            result = subprocess.run(
                ["osascript", "-e",
                 'POSIX path of (choose file with prompt "Choisir un export JSON :" of type {"json"})'],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                return
            path = result.stdout.strip()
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
            rumps.notification("Control+C", "Import OK", f"{imported} elements importes")
        except Exception as e:
            rumps.alert("Erreur import", str(e))

    # ── Settings callbacks ───────────────────────────────────────────────────

    def _autoclear_label(self):
        for label, days in AUTO_CLEAR_OPTIONS:
            if days == self._auto_clear_days:
                return label
        return "Desactive"

    def _set_autoclear(self, sender):
        self._auto_clear_days = sender._days
        self._save_setting("auto_clear_days", sender._days)
        if sender._days > 0:
            self._auto_clear()
        self._refresh_menu()

    def _set_visible(self, sender):
        self._max_visible = sender._n
        self._save_setting("max_visible", sender._n)
        self._refresh_menu()

    def _set_preview(self, sender):
        self._preview_len = sender._n
        self._save_setting("preview_len", sender._n)
        self._refresh_menu()

    def _toggle_count(self, _):
        self._show_count = 0 if self._show_count else 1
        self._save_setting("show_count", self._show_count)
        self._refresh_menu()

    def _toggle_sound(self, _):
        self._play_sound = 0 if self._play_sound else 1
        self._save_setting("play_sound", self._play_sound)
        self._refresh_menu()

    # ── Launch at login ──────────────────────────────────────────────────────

    def _is_launch_at_login(self):
        return subprocess.run(
            ["launchctl", "list", LAUNCH_AGENT_LABEL],
            capture_output=True,
        ).returncode == 0

    def _toggle_login(self, _):
        uid = str(os.getuid())
        if self._is_launch_at_login():
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", LAUNCH_AGENT_PLIST], capture_output=True)
            if os.path.exists(LAUNCH_AGENT_PLIST):
                os.remove(LAUNCH_AGENT_PLIST)
        else:
            self._create_launch_agent()
        self._refresh_menu()

    def _create_launch_agent(self):
        plist = {
            "Label":            LAUNCH_AGENT_LABEL,
            "ProgramArguments": [VENV_PYTHON, APP_PATH],
            "RunAtLoad":        False,
            "KeepAlive":        False,
            "StandardOutPath":  os.path.expanduser("~/.controlc.log"),
            "StandardErrorPath":os.path.expanduser("~/.controlc.log"),
        }
        os.makedirs(os.path.dirname(LAUNCH_AGENT_PLIST), exist_ok=True)
        with open(LAUNCH_AGENT_PLIST, "wb") as f:
            plistlib.dump(plist, f)
        subprocess.run(
            ["launchctl", "bootstrap", f"gui/{os.getuid()}", LAUNCH_AGENT_PLIST],
            capture_output=True,
        )

    # ── Hotkeys ──────────────────────────────────────────────────────────────

    def _hotkey_pick(self, idx: int):
        rows     = self._get_history()
        unpinned = [c for c, p, *_ in rows if not p]
        if idx < len(unpinned):
            self._pick_content(unpinned[idx])

    def _start_hotkey_listener(self):
        try:
            from pynput import keyboard

            hotkeys = {
                "<cmd>+<shift>+v": lambda: self._hotkey_pick(1),  # precedent
                "<cmd>+<shift>+1": lambda: self._hotkey_pick(0),
                "<cmd>+<shift>+2": lambda: self._hotkey_pick(1),
                "<cmd>+<shift>+3": lambda: self._hotkey_pick(2),
                "<cmd>+<shift>+4": lambda: self._hotkey_pick(3),
                "<cmd>+<shift>+5": lambda: self._hotkey_pick(4),
            }
            h = keyboard.GlobalHotKeys(hotkeys)
            Thread(target=h.run, daemon=True).start()
        except Exception:
            pass


if __name__ == "__main__":
    # Singleton lock — une seule instance autorisee
    _lock_fd = open(LOCK_PATH, "w")
    try:
        fcntl.flock(_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except IOError:
        sys.exit(0)  # instance deja en cours, on quitte silencieusement
    ControlC().run()
