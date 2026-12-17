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
                         fetch_manifest, load_config, offline_uuid, read_json, resource_dir,
                         write_json)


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
        self._settings = read_json(self._settings_path, {
            "ram_mb": 6144,
            "offline_name": "Player",
            "prefer_offline": False,
        })
        self._auth = Auth(self._config["client_id"], self._config["redirect_port"],
                          self._home / "account.dat")
        self._session = None          # online Microsoft session
        self._offline = None          # offline session dict when active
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
        if self._session:
            self._update(account=self._session["name"], offline=False,
                         offline_name=self._settings.get("offline_name", "Player"))
        elif self._offline:
            self._update(account=self._offline["name"], offline=True,
                         offline_name=self._offline["name"])
        else:
            self._update(account=None, offline=False,
                         offline_name=self._settings.get("offline_name", "Player"))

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
        self._update(
            title=self._config["launcher_name"],
            version=LAUNCHER_VERSION,
            ram=self._settings["ram_mb"] // 1024,
            offline_name=self._settings.get("offline_name", "Player"),
            prefer_offline=bool(self._settings.get("prefer_offline")),
        )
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
        self._offline = None
        self._account()
        self._status("Wylogowano.")

    def set_offline_name(self, name: str):
        """Save offline username (for testing / offline mode)."""
        name = (name or "Player").strip()[:16] or "Player"
        # Minecraft usernames: 3-16 chars, alphanumeric + underscore
        clean = "".join(c for c in name if c.isalnum() or c == "_")[:16]
        if len(clean) < 3:
            clean = "Player"
        self._settings["offline_name"] = clean
        write_json(self._settings_path, self._settings)
        if self._offline:
            self._offline = self._make_offline(clean)
        self._account()
        return clean

    def enable_offline(self, enabled: bool = True):
        """Switch to offline session (or clear it)."""
        with self._lock:
            if self._busy:
                return
        if enabled:
            name = self._settings.get("offline_name", "Player")
            self._offline = self._make_offline(name)
            self._settings["prefer_offline"] = True
        else:
            self._offline = None
            self._settings["prefer_offline"] = False
        write_json(self._settings_path, self._settings)
        self._account()
        if enabled:
            self._status(f"Tryb offline: {self._offline['name']} (tylko testy / singleplayer)")
        else:
            self._status("Tryb offline wyłączony.")

    def play(self, ram_gb, offline: bool = False):
        """Install / launch. offline=True forces offline session even if logged in."""
        use_offline = offline or self._offline or (
            not self._session and self._settings.get("prefer_offline"))
        if not self._session and not use_offline:
            # No account and not requesting offline → just install
            self._run(lambda: self._play(0, start=False))
            return
        ram_mb = max(2, min(16, int(ram_gb))) * 1024
        self._settings["ram_mb"] = ram_mb
        write_json(self._settings_path, self._settings)
        self._run(lambda: self._play(ram_mb, offline=bool(use_offline)))

    def repair(self):
        self._run(lambda: self._play(0, force=True, start=False))

    def open_folder(self):
        webbrowser.open(self._game_dir.as_uri())

    def open_logs(self):
        webbrowser.open(self._home.as_uri())

    def check_updates(self):
        """Force re-check of modpack + launcher updates (called from Wersje tab)."""
        self._run(self._check_updates)

    def apply_launcher_update(self):
        """Download and install the newer Launcher.exe from the latest release."""
        self._run(self._apply_launcher_update)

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
        # Push version details for the Wersje tab
        info = updater.launcher_update_info(manifest)
        self._update(versions=info)
        return manifest

    def _make_offline(self, name: str) -> dict:
        return {
            "name": name,
            "uuid": offline_uuid(name),
            "token": "0",
            "offline": True,
        }

    def _check_updates(self):
        """Manual update check from the Wersje tab."""
        self._status("Sprawdzanie aktualizacji...")
        manifest = self._manifest()
        info = updater.launcher_update_info(manifest)
        if info.get("can_update_launcher"):
            self._status(f"Dostępna nowa wersja launchera: {info['remote_launcher']}")
        elif manifest:
            pack = info.get("pack") or {}
            self._status(f"Wszystko aktualne. Paczka: {pack.get('version', '?')}")
        else:
            self._status("Nie udało się pobrać informacji o aktualizacjach.")

    def _apply_launcher_update(self):
        """Download + install newer Launcher.exe and restart."""
        self._status("Pobieranie nowej wersji launchera...")
        manifest = self._manifest()
        if not manifest:
            raise LauncherError("Brak manifestu — nie można zaktualizować launchera.")
        info = updater.launcher_update_info(manifest)
        if not info.get("can_update_launcher"):
            self._status("Launcher jest już w najnowszej wersji.")
            return
        if updater.update_and_restart(manifest, self._progress):
            self._status("Uruchamianie nowej wersji...")
            self._window.destroy()
            return
        raise LauncherError("Aktualizacja launchera nie powiodła się (tylko Windows .exe).")

    def _startup(self):
        """Nothing here may block the player from reaching the launcher."""
        self._status("Sprawdzanie aktualizacji...")
        try:
            manifest = self._manifest()
            # Auto-update launcher if a newer one is published in the latest GitHub Release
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
        if not self._session and self._settings.get("prefer_offline"):
            self._offline = self._make_offline(self._settings.get("offline_name", "Player"))
        if self._session:
            self._status("Gotowe do gry")
        elif self._offline:
            self._status(f"Tryb offline: {self._offline['name']} — gotowe do testów")
        else:
            self._status("Nie zalogowano. Możesz zainstalować grę lub włączyć tryb offline.")

    def _login(self):
        self._status("Dokończ logowanie w przeglądarce...")
        self._session = self._auth.login()
        self._offline = None
        self._settings["prefer_offline"] = False
        write_json(self._settings_path, self._settings)
        self._status("Gotowe do gry")

    def _play(self, ram_mb, force=False, start=True, offline=False):
        manifest = self._manifest()
        pack = manifest["pack"] if manifest else {}
        session = None
        if start:
            if offline or self._offline:
                name = (self._offline or {}).get("name") or self._settings.get("offline_name", "Player")
                session = self._make_offline(name)
                self._offline = session
            else:
                # Minecraft tokens expire, so get a fresh one for every start
                self._session = self._auth.refresh()
                if not self._session:
                    raise LauncherError("Sesja wygasła. Zaloguj się ponownie lub użyj trybu offline.")
                session = self._session
        version_id = game.ensure_installed(pack, self._game_dir, self._status, self._progress)
        if manifest:
            modpack.sync(pack, self._game_dir, self._status, self._progress, force=force)
        if not start:
            done = ("Gra i paczka modów są zainstalowane." if manifest
                    else "Gra zainstalowana, bez paczki modów.")
            if self._session or self._offline:
                self._status(done)
            else:
                self._status(f"{done} Zaloguj się lub włącz tryb offline, żeby grać.")
            return
        mode = "offline" if session.get("offline") else "online"
        self._status(f"Uruchamianie Minecrafta ({mode})...")
        game.launch(version_id, self._game_dir, session, ram_mb, self._config, pack)
        self._status("Minecraft działa. Miłej gry!")
        self._window.minimize()


def main():
    import webview

    updater.cleanup()
    api = Api()
    api._window = webview.create_window(
        api._config["launcher_name"], str(resource_dir() / "ui" / "index.html"), js_api=api,
        width=1080, height=720, min_size=(940, 640), background_color="#0d0720")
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
