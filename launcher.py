"""Okno launchera (interfejs w ui/index.html). Uruchomienie: python launcher.py"""
import json
import logging
import sys
import threading
import time
import webbrowser

import requests

from core import game, modpack, updater
from core.discord_rpc import DiscordRPC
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
            "server_host": "",
            "server_port": 25565,
            "jvm_args": "",
            "resolution_w": 1920,
            "resolution_h": 1080,
            "fullscreen": False,
            "theme": "violet",
            "optimizer": True,
            "optimizer_profile": "performance",
            "preallocate_ram": True,
            "process_priority": "high",
            "opt_mc_settings": True,
            "opt_vsync": False,
            "opt_max_fps": 120,
            "opt_fast_graphics": True,
            "opt_render_distance": 12,
            "opt_simulation_distance": 8,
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
        self._game_proc = None        # running Minecraft process
        self._watch_stop = threading.Event()
        self._rpc = DiscordRPC(self._config.get("discord_client_id"))
        self._maximized = False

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
            self._update(
                account=self._session["name"],
                uuid=self._session.get("uuid") or "",
                offline=False,
                offline_name=self._settings.get("offline_name", "Player"),
            )
        elif self._offline:
            self._update(
                account=self._offline["name"],
                uuid=self._offline.get("uuid") or "",
                offline=True,
                offline_name=self._offline["name"],
            )
        else:
            self._update(
                account=None,
                uuid="",
                offline=False,
                offline_name=self._settings.get("offline_name", "Player"),
            )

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
        self._push_settings()
        self._update(
            title=self._config["launcher_name"],
            version=LAUNCHER_VERSION,
            installed=self._is_installed(),
            running=self._is_running(),
        )
        if not self._started:
            self._started = True
            try:
                self._rpc.connect()
            except Exception:
                logging.exception("discord rpc")
            self._run(self._startup)
            threading.Thread(target=self._watch_game, daemon=True).start()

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

    def play(self, ram_gb, offline: bool = False, join: bool = False):
        """Install / launch. offline=True forces offline session even if logged in.
        join=True auto-connects to the server configured in settings.
        """
        if self._is_running():
            self.terminate_game()
            return
        use_offline = offline or self._offline or (
            not self._session and self._settings.get("prefer_offline"))
        if not self._session and not use_offline:
            # No account and not requesting offline → just install
            self._run(lambda: self._play(0, start=False))
            return
        ram_mb = max(2, min(16, int(ram_gb))) * 1024
        self._settings["ram_mb"] = ram_mb
        write_json(self._settings_path, self._settings)
        self._run(lambda: self._play(ram_mb, offline=bool(use_offline), join=bool(join)))

    def repair(self):
        self._run(lambda: self._play(0, force=True, start=False))

    def open_folder(self):
        webbrowser.open(self._game_dir.as_uri())

    def open_logs(self):
        webbrowser.open(self._home.as_uri())

    def minimize_window(self):
        if self._window:
            self._window.minimize()

    def toggle_maximize(self):
        if not self._window:
            return
        try:
            if self._maximized:
                self._window.restore()
                self._maximized = False
            else:
                self._window.maximize()
                self._maximized = True
        except Exception:
            logging.debug("maximize/restore failed", exc_info=True)
            self._maximized = False

    def _hwnd(self):
        """Best-effort Win32 HWND for the launcher window."""
        if sys.platform != "win32" or not self._window:
            return None
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        candidates = []
        for attr in ("native_handle", "hwnd", "_hwnd", "handle"):
            val = getattr(self._window, attr, None)
            if val:
                candidates.append(val)
        native = getattr(self._window, "native", None)
        if native is not None:
            for attr in ("Handle", "hwnd", "HandleRef"):
                val = getattr(native, attr, None)
                if val:
                    candidates.append(getattr(val, "Handle", val))
        # Match by window title
        title = (self._config.get("launcher_name") or "").encode("utf-16le")
        found = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def enum_cb(hwnd, _lparam):
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            if self._config.get("launcher_name", "") in buf.value:
                found.append(hwnd)
            return True

        try:
            user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
        except Exception:
            pass
        candidates.extend(found)
        candidates.append(user32.GetForegroundWindow())
        for c in candidates:
            try:
                h = int(c)
                if h and user32.IsWindow(h):
                    return h
            except Exception:
                continue
        return None

    def start_resize(self):
        """Begin native resize from bottom-right (Windows)."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            hwnd = self._hwnd()
            if not hwnd:
                return
            user32.ReleaseCapture()
            # WM_NCLBUTTONDOWN = 0x00A1, HTBOTTOMRIGHT = 17
            user32.SendMessageW(wintypes.HWND(hwnd), 0x00A1, 17, 0)
        except Exception:
            logging.debug("start_resize failed", exc_info=True)

    def start_drag(self):
        """Begin a native window drag (Windows). Called from the titlebar."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            hwnd = self._hwnd()
            if not hwnd:
                return
            user32.ReleaseCapture()
            # WM_NCLBUTTONDOWN = 0x00A1, HTCAPTION = 2
            user32.SendMessageW(wintypes.HWND(hwnd), 0x00A1, 2, 0)
        except Exception:
            logging.debug("start_drag failed", exc_info=True)

    def close_window(self):
        if self._window:
            self._window.destroy()

    def save_settings(self, data: dict):
        """Persist launcher settings from the UI."""
        s = self._settings
        if "ram_gb" in data:
            s["ram_mb"] = max(2, min(16, int(data["ram_gb"]))) * 1024
        if "server_host" in data:
            s["server_host"] = str(data["server_host"] or "").strip()
        if "server_port" in data:
            try:
                s["server_port"] = max(1, min(65535, int(data["server_port"])))
            except (TypeError, ValueError):
                s["server_port"] = 25565
        if "jvm_args" in data:
            s["jvm_args"] = str(data["jvm_args"] or "").strip()
        if "resolution_w" in data:
            try:
                s["resolution_w"] = max(640, min(7680, int(data["resolution_w"])))
            except (TypeError, ValueError):
                pass
        if "resolution_h" in data:
            try:
                s["resolution_h"] = max(480, min(4320, int(data["resolution_h"])))
            except (TypeError, ValueError):
                pass
        if "fullscreen" in data:
            s["fullscreen"] = bool(data["fullscreen"])
        if "theme" in data and data["theme"] in ("violet", "emerald", "sunset", "midnight"):
            s["theme"] = data["theme"]
        if "optimizer" in data:
            s["optimizer"] = bool(data["optimizer"])
        if "optimizer_profile" in data and data["optimizer_profile"] in ("balanced", "performance", "low_latency"):
            s["optimizer_profile"] = data["optimizer_profile"]
        if "preallocate_ram" in data:
            s["preallocate_ram"] = bool(data["preallocate_ram"])
        if "process_priority" in data and data["process_priority"] in ("normal", "above_normal", "high"):
            s["process_priority"] = data["process_priority"]
        if "opt_mc_settings" in data:
            s["opt_mc_settings"] = bool(data["opt_mc_settings"])
        if "opt_vsync" in data:
            s["opt_vsync"] = bool(data["opt_vsync"])
        if "opt_max_fps" in data:
            try:
                s["opt_max_fps"] = max(30, min(260, int(data["opt_max_fps"])))
            except (TypeError, ValueError):
                pass
        if "opt_fast_graphics" in data:
            s["opt_fast_graphics"] = bool(data["opt_fast_graphics"])
        if "opt_render_distance" in data:
            try:
                s["opt_render_distance"] = max(2, min(32, int(data["opt_render_distance"])))
            except (TypeError, ValueError):
                pass
        if "opt_simulation_distance" in data:
            try:
                s["opt_simulation_distance"] = max(2, min(32, int(data["opt_simulation_distance"])))
            except (TypeError, ValueError):
                pass
        write_json(self._settings_path, s)
        self._push_settings()
        return True

    def _official_server(self):
        """Locked server from launcher_config.json (IP / PORT)."""
        host = str(self._config.get("IP") or self._config.get("server_ip") or "").strip()
        try:
            port = int(self._config.get("PORT") or self._config.get("server_port") or 25565)
        except (TypeError, ValueError):
            port = 25565
        return host, max(1, min(65535, port))

    def join_server(self, ram_gb, host=None, port=None):
        """Launch and auto-connect to the official server (IP/PORT from launcher_config)."""
        # Always locked to config — UI cannot override
        host, port = self._official_server()
        if not host or host.startswith("PUT_"):
            self._fail("Brak oficjalnego serwera w konfiguracji (ustaw IP i PORT w launcher_config.json).")
            return
        self._settings["server_host"] = host
        self._settings["server_port"] = port

        offline = bool(self._offline or (not self._session and self._settings.get("prefer_offline")))
        if self._is_running():
            self.terminate_game()
            return
        if not self._session and not offline:
            self._fail("Zaloguj się lub włącz tryb offline, żeby dołączyć do serwera.")
            return
        if offline:
            logging.info("joining official server in offline mode — online-mode will refuse")
        ram_mb = max(2, min(16, int(ram_gb))) * 1024
        self._settings["ram_mb"] = ram_mb
        write_json(self._settings_path, self._settings)
        self._push_settings()
        self._run(lambda: self._play(ram_mb, offline=offline, join=True))

    def cinematic_play(self, ram_gb, offline: bool = False, join: bool = False):
        """Launch with fullscreen cinematic overlay + handoff to the game window."""
        if self._is_running():
            self.terminate_game()
            return
        use_offline = offline or self._offline or (
            not self._session and self._settings.get("prefer_offline"))
        if not self._session and not use_offline:
            self._fail("Zaloguj się lub włącz tryb offline, żeby uruchomić tryb kinowy.")
            return
        ram_mb = max(2, min(16, int(ram_gb))) * 1024
        self._settings["ram_mb"] = ram_mb
        write_json(self._settings_path, self._settings)
        self._run(lambda: self._cinematic_play(ram_mb, offline=bool(use_offline), join=bool(join)))

    def _cinematic_play(self, ram_mb, offline=False, join=False):
        self._update(cinematic=True, cinematic_stage="boot", cinematic_detail="Inicjalizacja...")
        time.sleep(0.25)
        original_status = self._status
        hidden_hwnd = {"hwnd": None}
        stop_watch = threading.Event()

        def cstatus(msg):
            original_status(msg)
            stage = "assets"
            low = (msg or "").lower()
            if "neoforge" in low or "forge" in low:
                stage = "mods"
            elif "urucham" in low or "launch" in low:
                stage = "launch"
            elif "pacz" in low or "mod" in low:
                stage = "mods"
            self._update(cinematic_stage=stage, cinematic_detail=msg)

        def hide_watcher():
            """Hide the game window the instant it appears (poll ~10x/s)."""
            while not stop_watch.is_set():
                proc = self._game_proc
                pid = proc.pid if proc and proc.poll() is None else None
                hwnd = None
                if pid:
                    hwnd = game.find_minecraft_window(pid, include_hidden=True)
                    if not hwnd:
                        for h in game.find_windows_for_pid(pid):
                            hwnd = h
                            break
                if not hwnd:
                    hwnd = game.find_minecraft_window(None, include_hidden=True)
                if hwnd:
                    game.hide_window(hwnd)
                    hidden_hwnd["hwnd"] = int(hwnd)
                    self._update(
                        cinematic_stage="wait_window",
                        cinematic_detail="Okno gry ukryte — ładowanie w tle...",
                    )
                time.sleep(0.1)

        self._status = cstatus
        watcher = threading.Thread(target=hide_watcher, daemon=True)
        watcher.start()
        try:
            # Return from launch immediately so the watcher can hide the window ASAP
            self._play(ram_mb, offline=offline, join=join, stable_wait=0.5)
        finally:
            self._status = original_status

        # Wait until we have a hwnd (or timeout / process death)
        self._update(cinematic_stage="wait_window", cinematic_detail="Oczekiwanie na okno Minecraft...")
        hwnd = hidden_hwnd.get("hwnd")
        for _ in range(200):  # up to 20s
            if not self._is_running():
                stop_watch.set()
                self._update(cinematic=False, cinematic_stage="error",
                             cinematic_detail="Minecraft zakończył się przed otwarciem okna.")
                return
            hwnd = hidden_hwnd.get("hwnd") or game.find_minecraft_window(
                self._game_proc.pid if self._game_proc else None, include_hidden=True
            )
            if hwnd:
                game.hide_window(hwnd)
                hidden_hwnd["hwnd"] = int(hwnd)
                break
            time.sleep(0.1)

        if not hwnd:
            stop_watch.set()
            self._update(cinematic_stage="handoff",
                         cinematic_detail="Nie znaleziono okna — gra działa w tle.")
            time.sleep(1.0)
            self._update(cinematic=False)
            return

        # Keep hidden a bit while the client finishes booting
        self._update(cinematic_detail="Ładowanie ukończone — przygotowanie obrazu...")
        for _ in range(15):
            if not self._is_running():
                stop_watch.set()
                self._update(cinematic=False, cinematic_stage="error",
                             cinematic_detail="Minecraft zakończył się podczas ładowania.")
                return
            h = hidden_hwnd.get("hwnd") or hwnd
            if h:
                game.hide_window(h)
            time.sleep(0.2)

        stop_watch.set()
        hwnd = hidden_hwnd.get("hwnd") or hwnd
        self._update(cinematic_stage="handoff", cinematic_detail="Odsłanianie Minecraft...")
        time.sleep(0.4)
        try:
            game.make_borderless_fullscreen(hwnd)
            game.show_window(hwnd)
            game.focus_window(hwnd)
            # ensure shown again if something stole focus
            time.sleep(0.3)
            game.show_window(hwnd)
            game.focus_window(hwnd)
        except Exception:
            logging.debug("cinematic handoff", exc_info=True)

        time.sleep(0.7)
        self._update(cinematic=False, cinematic_stage="done")
        time.sleep(0.5)
        try:
            if self._window:
                self._window.minimize()
        except Exception:
            pass


    def set_fullscreen_launcher(self, enabled: bool = True):
        if not self._window:
            return
        try:
            if enabled:
                self._window.maximize()
                self._maximized = True
            else:
                self._window.restore()
                self._maximized = False
        except Exception:
            pass

    def terminate_game(self):
        """Kill the running Minecraft process."""
        proc = self._game_proc
        if not proc or proc.poll() is not None:
            self._game_proc = None
            self._update(running=False)
            self._status("Minecraft nie działa.")
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        except Exception as exc:
            logging.warning("terminate: %s", exc)
        self._game_proc = None
        self._update(running=False)
        try:
            self._rpc.set_launcher()
        except Exception:
            pass
        self._status("Minecraft został zamknięty.")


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
        info = updater.launcher_update_info(manifest, self._config)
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
        info = updater.launcher_update_info(manifest, self._config)
        self._update(versions=info)
        if info.get("can_update_launcher"):
            self._status(f"Dostępna nowa wersja launchera: {info['remote_launcher']}")
        elif info.get("launcher_info"):
            pack = info.get("pack") or {}
            pv = pack.get("version") or "?"
            self._status(f"Launcher aktualny ({info.get('local_launcher')}). Paczka: {pv}")
        else:
            self._status("Brak danych o launcherze (release launcher-latest). Paczka sprawdzona osobno.")

    def _apply_launcher_update(self):
        """Download + install newer Launcher.exe from launcher-latest release and restart."""
        self._status("Pobieranie nowej wersji launchera...")
        info = updater.launcher_update_info(None, self._config)
        self._update(versions=info)
        if not info.get("can_update_launcher"):
            self._status("Launcher jest już w najnowszej wersji lub brak danych z GitHub.")
            return
        remote = info.get("launcher_info") or {}
        if updater.update_and_restart(remote, self._progress):
            self._status("Uruchamianie nowej wersji...")
            self._window.destroy()
            return
        raise LauncherError("Aktualizacja launchera nie powiodła się (tylko Windows .exe).")

    def _startup(self):
        """Nothing here may block the player from reaching the launcher."""
        self._status("Sprawdzanie aktualizacji...")
        try:
            manifest = self._manifest()
            # Auto-update from dedicated launcher-latest release (Actions publishes it)
            info = updater.launcher_update_info(manifest, self._config)
            remote = info.get("launcher_info")
            if remote and info.get("can_update_launcher") and updater.update_and_restart(remote, self._progress):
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

    def _is_installed(self) -> bool:
        try:
            cache = self._home / "manifest.json"
            manifest = read_json(cache, {}) or None
            pack = (manifest or {}).get("pack") or {}
            return game.is_installed(self._game_dir, pack)
        except Exception:
            return False

    def _is_running(self) -> bool:
        proc = self._game_proc
        if proc is None:
            return False
        if proc.poll() is not None:
            self._game_proc = None
            return False
        return True

    def _push_settings(self):
        s = self._settings
        self._update(
            ram=s["ram_mb"] // 1024,
            offline_name=s.get("offline_name", "Player"),
            prefer_offline=bool(s.get("prefer_offline")),
            server_host=self._official_server()[0],
            server_port=self._official_server()[1],
            jvm_args=s.get("jvm_args", ""),
            resolution_w=s.get("resolution_w", 1920),
            resolution_h=s.get("resolution_h", 1080),
            fullscreen=bool(s.get("fullscreen")),
            theme=s.get("theme", "violet"),
            optimizer=bool(s.get("optimizer", True)),
            optimizer_profile=s.get("optimizer_profile", "performance"),
            preallocate_ram=bool(s.get("preallocate_ram", True)),
            process_priority=s.get("process_priority", "high"),
            opt_mc_settings=bool(s.get("opt_mc_settings", True)),
            opt_vsync=bool(s.get("opt_vsync", False)),
            opt_max_fps=int(s.get("opt_max_fps") or 120),
            opt_fast_graphics=bool(s.get("opt_fast_graphics", True)),
            opt_render_distance=int(s.get("opt_render_distance") or 12),
            opt_simulation_distance=int(s.get("opt_simulation_distance") or 8),
            installed=self._is_installed(),
            running=self._is_running(),
        )

    def _watch_game(self):
        """Poll the game process so the UI can switch GRAJ ↔ TERMINUJ."""
        was_running = False
        last_installed = None
        while not self._watch_stop.is_set():
            running = self._is_running()
            installed = self._is_installed()
            if was_running and not running:
                try:
                    self._rpc.set_launcher()
                except Exception:
                    pass
            if running != was_running or installed != last_installed:
                self._update(running=running, installed=installed)
            was_running = running
            last_installed = installed
            time.sleep(2.0)

    def _play(self, ram_mb, force=False, start=True, offline=False, join=False, stable_wait=10.0):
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
        self._update(installed=True)
        if not start:
            done = ("Gra i paczka modów są zainstalowane." if manifest
                    else "Gra zainstalowana, bez paczki modów.")
            if self._session or self._offline:
                self._status(done)
            else:
                self._status(f"{done} Zaloguj się lub włącz tryb offline, żeby grać.")
            return
        mode = "offline" if session.get("offline") else "online"
        host = (self._settings.get("server_host") or "").strip() if join else ""
        port = int(self._settings.get("server_port") or 25565) if host else None
        extra_jvm = [a for a in (self._settings.get("jvm_args") or "").split() if a]
        if self._settings.get("optimizer", True):
            profile = self._settings.get("optimizer_profile") or "performance"
            pre = bool(self._settings.get("preallocate_ram", True))
            for flag in game.optimizer_jvm(profile, ram_mb if pre else 0, pre):
                if flag not in extra_jvm:
                    extra_jvm.append(flag)
        if self._settings.get("opt_mc_settings", True):
            game.apply_mc_options(self._game_dir, {
                "vsync": bool(self._settings.get("opt_vsync", False)),
                "max_fps": int(self._settings.get("opt_max_fps") or 120),
                "fast_graphics": bool(self._settings.get("opt_fast_graphics", True)),
                "render_distance": int(self._settings.get("opt_render_distance") or 12),
                "simulation_distance": int(self._settings.get("opt_simulation_distance") or 8),
            })
        res = (int(self._settings.get("resolution_w") or 1920),
               int(self._settings.get("resolution_h") or 1080))
        fullscreen = bool(self._settings.get("fullscreen"))
        if host:
            self._status(f"Uruchamianie Minecrafta ({mode}) → {host}:{port}...")
        else:
            self._status(f"Uruchamianie Minecrafta ({mode})...")
        proc = game.launch(
            version_id, self._game_dir, session, ram_mb, self._config, pack,
            server=host or None, port=port, extra_jvm=extra_jvm,
            resolution=res, fullscreen=fullscreen,
            stable_wait=stable_wait,
        )
        prio = self._settings.get("process_priority") or "high"
        if prio != "normal":
            game.set_priority(proc, prio)
        self._game_proc = proc
        self._update(running=True)
        try:
            host = (self._settings.get("server_host") or "").strip() if join else ""
            self._rpc.set_playing((session or {}).get("name"), host or None)
        except Exception:
            pass
        self._status("Minecraft działa. Miłej gry!")
        try:
            self._window.minimize()
        except Exception:
            pass


def main():
    import webview

    updater.cleanup()
    api = Api()
    api._window = webview.create_window(
        api._config["launcher_name"], str(resource_dir() / "ui" / "index.html"), js_api=api,
        width=1080, height=720, min_size=(940, 640), background_color="#0d0720",
        frameless=True, easy_drag=True, text_select=False, shadow=True, resizable=True)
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
