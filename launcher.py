"""Window and worker thread. Run: python launcher.py"""
import logging
import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

import requests

from core import game, modpack, updater
from core.auth import Auth
from core.common import (LAUNCHER_VERSION, MINECRAFT_VERSION, LauncherError, data_dir, fetch_manifest,
                         load_config, read_json, write_json)

BG, CARD, FG, MUTED, GREEN = "#14171c", "#1e232b", "#f2f4f7", "#8b95a5", "#3ba55d"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.config_data = load_config()
        self.home = data_dir(self.config_data["folder_name"])
        self.game_dir = self.home / "game"
        self.game_dir.mkdir(exist_ok=True)
        logging.basicConfig(filename=self.home / "launcher.log", level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
        self.settings_path = self.home / "settings.json"
        self.settings = read_json(self.settings_path, {"ram_mb": 4096})
        self.auth = Auth(self.config_data["client_id"], self.config_data["redirect_port"],
                         self.home / "account.dat")
        self.session = None
        self.busy = False
        self.events = queue.Queue()
        self._build()
        updater.cleanup()
        self.after(100, self._poll)
        self.run_task(self._startup)

    # ---------- interface ----------
    def _build(self):
        name = self.config_data["launcher_name"]
        self.title(name)
        self.geometry("520x430")
        self.resizable(False, False)
        self.configure(bg=BG)
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TProgressbar", troughcolor=CARD, background=GREEN, borderwidth=0)

        def label(parent, text="", size=10, color=FG, bold=False, bg=BG):
            return tk.Label(parent, text=text, bg=bg, fg=color,
                            font=("Segoe UI", size, "bold" if bold else "normal"))

        def button(parent, text, command, bg=CARD, size=10):
            return tk.Button(parent, text=text, command=command, bg=bg, fg=FG, relief="flat",
                             activebackground=bg, activeforeground=FG, cursor="hand2",
                             disabledforeground=MUTED, font=("Segoe UI", size, "bold"), padx=14, pady=6)

        label(self, name, 22, bold=True).pack(pady=(24, 0))
        self.pack_label = label(self, "Checking for updates...", color=MUTED)
        self.pack_label.pack()

        card = tk.Frame(self, bg=CARD, padx=16, pady=12)
        card.pack(fill="x", padx=32, pady=18)
        self.account_label = label(card, "Not signed in", 11, bg=CARD)
        self.account_label.pack(side="left")
        self.account_button = button(card, "Sign in", self.on_account, bg="#2b323d")
        self.account_button.pack(side="right")

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", padx=32)
        label(row, "Memory (GB)", color=MUTED).pack(side="left")
        self.ram = tk.Scale(row, from_=2, to=16, orient="horizontal", bg=BG, fg=FG, troughcolor=CARD,
                            highlightthickness=0, borderwidth=0, length=300)
        self.ram.set(self.settings["ram_mb"] // 1024)
        self.ram.pack(side="right")

        self.play_button = button(self, "PLAY", self.on_play, bg=GREEN, size=15)
        self.play_button.pack(fill="x", padx=32, pady=(20, 10))
        self.bar = ttk.Progressbar(self, maximum=100)
        self.bar.pack(fill="x", padx=32)
        self.status_label = label(self, "", color=MUTED)
        self.status_label.config(wraplength=450)
        self.status_label.pack(pady=6)

        foot = tk.Frame(self, bg=BG)
        foot.pack(side="bottom", fill="x", padx=32, pady=10)
        label(foot, f"v{LAUNCHER_VERSION}", 8, MUTED).pack(side="left")
        for text, command in (("Repair", self.on_repair), ("Open game folder", self.on_folder)):
            link = label(foot, text, 9, MUTED)
            link.config(cursor="hand2")
            link.bind("<Button-1>", lambda _e, c=command: c())
            link.pack(side="right", padx=(12, 0))

    def _refresh_controls(self):
        self.play_button.config(state="disabled" if self.busy else "normal",
                                text="PLAY" if self.session else "INSTALL GAME")
        self.account_button.config(state="disabled" if self.busy else "normal",
                                   text="Sign out" if self.session else "Sign in")
        self.account_label.config(text=self.session["name"] if self.session else "Not signed in")

    # ---------- threading: workers only talk to the UI through the queue ----------
    def ui(self, func, *args):
        self.events.put((func, args))

    def status(self, text):
        self.ui(self.status_label.config, {"text": text})

    def progress(self, done, total):
        self.ui(self.bar.config, {"value": done * 100 / total})

    def _poll(self):
        while not self.events.empty():
            func, args = self.events.get()
            func(*args)
        self.after(100, self._poll)

    def run_task(self, task):
        if self.busy:
            return
        self.busy = True
        self._refresh_controls()

        def worker():
            try:
                task()
            except LauncherError as exc:
                logging.warning("%s", exc)
                self.ui(self._fail, str(exc))
            except requests.RequestException:
                logging.exception("network")
                self.ui(self._fail, "Network problem. Check your connection and try again.")
            except Exception as exc:
                logging.exception("unexpected")
                self.ui(self._fail, f"Unexpected error: {exc!r}\nDetails: {self.home / 'launcher.log'}")
            finally:
                self.ui(self._done)

        threading.Thread(target=worker, daemon=True).start()

    def _fail(self, message):
        self.status_label.config(text="")
        messagebox.showerror(self.config_data["launcher_name"], message)

    def _done(self):
        self.busy = False
        self.bar.config(value=0)
        self._refresh_controls()

    # ---------- tasks ----------
    def _manifest(self) -> dict | None:
        """Online manifest, else the last good one, else None (no modpack yet)."""
        cache = self.home / "manifest.json"
        try:
            manifest = fetch_manifest(self.config_data["manifest_url"])
            write_json(cache, manifest)
        except (requests.RequestException, ValueError, LauncherError) as exc:
            logging.warning("cannot load manifest: %s", exc)
            manifest = read_json(cache, {}) or None
        if manifest:
            pack = manifest["pack"]
            title = f"{pack.get('name', 'Modpack')} {pack['version']}  ·  NeoForge {MINECRAFT_VERSION}"
        else:
            title = f"Modpack not available  ·  NeoForge {MINECRAFT_VERSION}"
        self.ui(self.pack_label.config, {"text": title})
        return manifest

    def _startup(self):
        """Nothing here may block the player from reaching the launcher."""
        try:
            manifest = self._manifest()
            if manifest and updater.update_and_restart(manifest, self.progress):
                self.ui(self.quit)
                return
        except Exception:
            logging.exception("startup update check")
            self.ui(self.pack_label.config, {"text": "Could not check for updates"})
        self.status("Signing in...")
        try:
            self.session = self.auth.refresh()
        except Exception:
            logging.exception("automatic sign-in")
        self.status("Ready" if self.session else "Not signed in. You can install now and sign in to play.")

    def _login(self):
        self.status("Finish signing in in your web browser...")
        self.session = self.auth.login()
        self.status("Ready")

    def _play(self, ram_mb, force=False, start=True):
        manifest = self._manifest()
        pack = manifest["pack"] if manifest else {}
        if start:
            # Minecraft tokens expire, so get a fresh one for every start
            self.session = self.auth.refresh()
            if not self.session:
                raise LauncherError("Your sign-in expired. Please sign in again.")
        version_id = game.ensure_installed(pack, self.game_dir, self.status, self.progress)
        if manifest:
            modpack.sync(pack, self.game_dir, self.status, self.progress, force=force)
        if not start:
            done = "Game and modpack are installed." if manifest else "Game installed, without a modpack."
            self.status(done if self.session else f"{done} Sign in to play.")
            return
        self.status("Starting Minecraft...")
        game.launch(version_id, self.game_dir, self.session, ram_mb, self.config_data, pack)
        self.status("Minecraft is running")
        self.ui(self.iconify)

    # ---------- clicks ----------
    def on_account(self):
        if self.session:
            self.auth.logout()
            self.session = None
            self._refresh_controls()
        else:
            self.run_task(self._login)

    def on_play(self):
        if not self.session:
            self.run_task(lambda: self._play(0, start=False))
            return
        ram_mb = self.ram.get() * 1024
        self.settings["ram_mb"] = ram_mb
        write_json(self.settings_path, self.settings)
        self.run_task(lambda: self._play(ram_mb))

    def on_repair(self):
        if messagebox.askyesno("Repair", "Reinstall the modpack? Pack configs are reset to default."):
            self.run_task(lambda: self._play(0, force=True, start=False))

    def on_folder(self):
        webbrowser.open(self.game_dir.as_uri())


if __name__ == "__main__":
    App().mainloop()
