"""Okno launchera (interfejs w ui/index.html). Uruchomienie: python launcher.py"""
import json
import logging
import sys
import threading
import time
import webbrowser

import requests

from core import game, modpack, updater
from core.auth import Auth
from core.common import (LAUNCHER_VERSION, MINECRAFT_VERSION, LauncherError, data_dir,
                         fetch_manifest, load_config, read_json, resource_dir, write_json)


class Api:
    """Methods without a leading underscore can be called from the interface."""

    def __init__(self):
        self._config = load_config()
        self._home = data_dir(self._config["folder_name"])
        self._game_dir = self._home / "game"
        self._game_dir.mkdir(exist_ok=True)
        logging.basicConfig(filename=self._home / "launcher.log", level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
        self._settings_path = self._home / "settings.json"
        self._settings = read_json(self._settings_path, {"ram_mb": 6144})
        self._auth = Auth(self._config["client_id"], self._config["redirect_port"],
                          self._home / "account.dat")
        self._session = None
        self._window = None
        self._lock = threading.Lock()
        self._busy = False
        self._started = False
        self._last_progress = 0.0

    # ---------- messages to the interface ----------
    def _js(self, function: str, value) -> None:
        # json.dumps keeps remote text (pack name etc.) as data, never as code
        if self._window:
            self._window.evaluate_js(f"window.ui && window.ui.{function}({json.dumps(value)})")

    def _update(self, **state) -> None:
        self._js("update", state)

    def _status(self, text: str) -> None:
        self._update(status=text, progress=None)

    def _progress(self, done, total) -> None:
        now = time.monotonic()
        if total and (now - self._last_progress > 0.08 or done >= total):
            self._last_progress = now
            self._update(progress=min(done / total, 1))

    def _account(self) -> None:
        self._update(account=self._session["name"] if self._session else None)

    def _run(self, task) -> None:
        with self._lock:
            if self._busy:
                return
            self._busy = True
        self._update(busy=True)

        def worker():
            try:
                task()
            except LauncherError as exc:
                logging.warning("%s", exc)
                self._fail(str(exc))
            except requests.RequestException:
                logging.exception("network")
                self._fail("Problem z siecią. Sprawdź połączenie i spróbuj ponownie.")
            except Exception as exc:
                logging.exception("unexpected")
                self._fail(f"Nieoczekiwany błąd: {exc!r}\nSzczegóły: {self._home / 'launcher.log'}")
            finally:
                with self._lock:
                    self._busy = False
                self._account()
                self._update(busy=False, progress=None)

        threading.Thread(target=worker, daemon=True).start()

    def _fail(self, message: str) -> None:
        self._update(status="")
        self._js("error", message)

    # ---------- called by the interface ----------
    def ready(self):
        self._update(title=self._config["launcher_name"], version=LAUNCHER_VERSION,
                     ram=self._settings["ram_mb"] // 1024)
        if not self._started:
            self._started = True
            self._run(self._startup)

    def login(self):
        self._run(self._login)

    def logout(self):
        with self._lock:
            if self._busy:
                return
        self._auth.logout()
        self._session = None
        self._account()
        self._status("Wylogowano.")

    def play(self, ram_gb):
        if not self._session:
            self._run(lambda: self._play(0, start=False))
            return
        ram_mb = max(2, min(16, int(ram_gb))) * 1024
        self._settings["ram_mb"] = ram_mb
        write_json(self._settings_path, self._settings)
        self._run(lambda: self._play(ram_mb))

    def repair(self):
        self._run(lambda: self._play(0, force=True, start=False))

    def open_folder(self):
        webbrowser.open(self._game_dir.as_uri())

    # ---------- tasks ----------
    def _manifest(self) -> dict | None:
        """Online manifest, else the last good one, else None (no modpack yet)."""
        cache = self._home / "manifest.json"
        try:
            manifest = fetch_manifest(self._config["manifest_url"])
            write_json(cache, manifest)
        except (requests.RequestException, ValueError, LauncherError) as exc:
            logging.warning("cannot load manifest: %s", exc)
            manifest = read_json(cache, {}) or None
        if manifest:
            pack = manifest["pack"]
            title = f"{pack.get('name', 'Paczka modów')} {pack['version']}"
        else:
            title = "Paczka modów niedostępna"
        self._update(pack=f"{title}  ·  NeoForge {MINECRAFT_VERSION}")
        return manifest

    def _startup(self):
        """Nothing here may block the player from reaching the launcher."""
        self._status("Sprawdzanie aktualizacji...")
        try:
            manifest = self._manifest()
            if manifest and updater.update_and_restart(manifest, self._progress):
                self._window.destroy()
                return
        except Exception:
            logging.exception("startup update check")
            self._update(pack="Nie udało się sprawdzić aktualizacji")
        self._status("Logowanie...")
        try:
            self._session = self._auth.refresh()
        except Exception:
            logging.exception("automatic sign-in")
        self._status("Gotowe do gry" if self._session
                     else "Nie zalogowano. Możesz zainstalować grę teraz i zalogować się, żeby grać.")

    def _login(self):
        self._status("Dokończ logowanie w przeglądarce...")
        self._session = self._auth.login()
        self._status("Gotowe do gry")

    def _play(self, ram_mb, force=False, start=True):
        manifest = self._manifest()
        pack = manifest["pack"] if manifest else {}
        if start:
            # Minecraft tokens expire, so get a fresh one for every start
            self._session = self._auth.refresh()
            if not self._session:
                raise LauncherError("Sesja wygasła. Zaloguj się ponownie.")
        version_id = game.ensure_installed(pack, self._game_dir, self._status, self._progress)
        if manifest:
            modpack.sync(pack, self._game_dir, self._status, self._progress, force=force)
        if not start:
            done = ("Gra i paczka modów są zainstalowane." if manifest
                    else "Gra zainstalowana, bez paczki modów.")
            self._status(done if self._session else f"{done} Zaloguj się, żeby grać.")
            return
        self._status("Uruchamianie Minecrafta...")
        game.launch(version_id, self._game_dir, self._session, ram_mb, self._config, pack)
        self._status("Minecraft działa. Miłej gry!")
        self._window.minimize()


def main():
    import webview

    updater.cleanup()
    api = Api()
    api._window = webview.create_window(
        api._config["launcher_name"], str(resource_dir() / "ui" / "index.html"), js_api=api,
        width=1040, height=680, min_size=(920, 620), background_color="#0d0720")
    try:
        webview.start(gui="edgechromium" if sys.platform == "win32" else None)
    except Exception:
        logging.exception("window")
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, "Nie udało się otworzyć okna. Zainstaluj Microsoft Edge WebView2 Runtime "
                "i uruchom launcher ponownie.", api._config["launcher_name"], 0x10)


if __name__ == "__main__":
    main()
