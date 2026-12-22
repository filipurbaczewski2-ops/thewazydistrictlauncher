"""Install Minecraft, Java and the modloader, then start the game."""
import subprocess
import sys
import time
from pathlib import Path

from minecraft_launcher_lib import command, install, runtime
from minecraft_launcher_lib.mod_loader._neoforge import Neoforge

from .common import (LAUNCHER_VERSION, MINECRAFT_VERSION, NEOFORGE_VERSION, LauncherError,
                     check_neoforge)

# Client JVM profiles (safe; not server Aikar flags)
OPTIMIZER_PROFILES = {
    "balanced": [
        "-XX:+UseG1GC",
        "-XX:+ParallelRefProcEnabled",
        "-XX:MaxGCPauseMillis=200",
        "-XX:+UnlockExperimentalVMOptions",
        "-XX:+DisableExplicitGC",
        "-XX:G1NewSizePercent=20",
        "-XX:G1ReservePercent=20",
        "-XX:G1HeapRegionSize=32M",
        "-XX:+PerfDisableSharedMem",
        "-XX:MaxTenuringThreshold=1",
        "-Dfml.ignoreInvalidMinecraftCertificates=true",
        "-Dfml.ignorePatchDiscrepancies=true",
    ],
    "performance": [
        "-XX:+UseG1GC",
        "-XX:+ParallelRefProcEnabled",
        "-XX:MaxGCPauseMillis=100",
        "-XX:+UnlockExperimentalVMOptions",
        "-XX:+DisableExplicitGC",
        "-XX:G1NewSizePercent=20",
        "-XX:G1ReservePercent=20",
        "-XX:G1HeapRegionSize=32M",
        "-XX:G1HeapWastePercent=5",
        "-XX:G1MixedGCCountTarget=4",
        "-XX:InitiatingHeapOccupancyPercent=15",
        "-XX:G1MixedGCLiveThresholdPercent=90",
        "-XX:G1RSetUpdatingPauseTimePercent=5",
        "-XX:SurvivorRatio=32",
        "-XX:+PerfDisableSharedMem",
        "-XX:MaxTenuringThreshold=1",
        "-XX:+AlwaysPreTouch",
        "-XX:+UseStringDeduplication",
        "-Dfml.ignoreInvalidMinecraftCertificates=true",
        "-Dfml.ignorePatchDiscrepancies=true",
    ],
    "low_latency": [
        "-XX:+UseG1GC",
        "-XX:+ParallelRefProcEnabled",
        "-XX:MaxGCPauseMillis=50",
        "-XX:+UnlockExperimentalVMOptions",
        "-XX:+DisableExplicitGC",
        "-XX:G1NewSizePercent=30",
        "-XX:G1MaxNewSizePercent=40",
        "-XX:G1ReservePercent=15",
        "-XX:G1HeapRegionSize=16M",
        "-XX:+PerfDisableSharedMem",
        "-XX:MaxTenuringThreshold=1",
        "-XX:+AlwaysPreTouch",
        "-Dfml.ignoreInvalidMinecraftCertificates=true",
        "-Dfml.ignorePatchDiscrepancies=true",
    ],
}

# Windows priority classes
PRIORITY_CLASSES = {
    "normal": 0x00000020,       # NORMAL_PRIORITY_CLASS
    "above_normal": 0x00008000, # ABOVE_NORMAL_PRIORITY_CLASS
    "high": 0x00000080,         # HIGH_PRIORITY_CLASS
}



def _callbacks(status, progress) -> dict:
    total = {"max": 0}
    return {
        "setStatus": lambda text: None,  # the library's messages are English; ours stay
        "setMax": lambda value: total.update(max=value),
        "setProgress": lambda value: progress(value, total["max"]) if total["max"] else None,
    }


def _java_for(version_id: str, game_dir: Path) -> str:
    """The Java that Mojang ships for this version, so friends need not install any."""
    info = runtime.get_version_runtime_information(version_id, str(game_dir))
    name = info["name"] if info else "jre-legacy"
    path = runtime.get_executable_path(name, str(game_dir))
    if path is None:
        runtime.install_jvm_runtime(name, str(game_dir))
        path = runtime.get_executable_path(name, str(game_dir))
    if path is None:
        raise LauncherError("Nie udało się zainstalować Javy dla tej wersji Minecrafta.")
    return path


def ensure_installed(pack: dict, game_dir: Path, status, progress) -> str:
    """Install or repair Minecraft + NeoForge. Returns the version id to launch.

    Minecraft, its libraries, assets and Java come from Mojang's (Microsoft's) own servers,
    NeoForge from the official NeoForged repository.
    """
    build = check_neoforge(pack.get("neoforge", NEOFORGE_VERSION))
    callback = _callbacks(status, progress)
    directory = str(game_dir)

    status(f"Sprawdzanie plików Minecrafta {MINECRAFT_VERSION}...")
    install.install_minecraft_version(MINECRAFT_VERSION, directory, callback=callback)
    java = _java_for(MINECRAFT_VERSION, game_dir)

    # Used directly: the generic wrapper in library 8.0 assumes Minecraft versions start with "1."
    neoforge = Neoforge()
    version_id = neoforge.get_installed_version(MINECRAFT_VERSION, build)

    # Written only after a successful install, so a half-finished one is redone
    marker = game_dir / "versions" / version_id / ".installed"
    if not marker.exists():
        status(f"Instalowanie NeoForge {build} (to może potrwać kilka minut)...")
        try:
            neoforge.install(MINECRAFT_VERSION, directory, callback, java, build)
        except subprocess.CalledProcessError as exc:
            log_path = game_dir / "neoforge-install.log"
            log_path.write_bytes((exc.stdout or b"") + (exc.stderr or b""))
            raise LauncherError(f"Instalator NeoForge zakończył się błędem. Szczegóły w logu:\n{log_path}") from exc

    install.install_minecraft_version(version_id, directory, callback=callback)
    marker.touch()
    return version_id


def is_installed(game_dir: Path, pack: dict | None = None) -> bool:
    """True if Minecraft + NeoForge look present for this pack."""
    build = check_neoforge((pack or {}).get("neoforge", NEOFORGE_VERSION))
    neoforge = Neoforge()
    version_id = neoforge.get_installed_version(MINECRAFT_VERSION, build)
    marker = game_dir / "versions" / version_id / ".installed"
    return marker.is_file()


def launch(version_id: str, game_dir: Path, session: dict, ram_mb: int, config: dict, pack: dict,
           server: str | None = None, port: int | None = None, extra_jvm: list | None = None,
           resolution: tuple[int, int] | None = None, fullscreen: bool = False,
           stable_wait: float = 10.0):
    """Launch Minecraft. session may be online (Microsoft) or offline (testing).

    Offline sessions (token missing / "0" or offline=True) start the game without
    a real access token. Perfect for testing the launcher and singleplayer.
    Online-mode multiplayer servers will reject offline sessions.

    Optional server/port auto-joins a multiplayer server after the main menu.
    """
    is_offline = bool(session.get("offline") or session.get("token") in (None, "", "0"))
    # If optimizer preallocate passed -Xms in extra_jvm, don't force 1024M
    extra = list(pack.get("jvm_args") or []) + list(extra_jvm or [])
    has_xms = any(str(a).startswith("-Xms") for a in extra)
    jvm = [f"-Xmx{ram_mb}M"]
    if not has_xms:
        jvm.append("-Xms1024M")
    jvm += extra
    options = {
        "username": session["name"],
        "uuid": session["uuid"],
        "token": "0" if is_offline else session["token"],
        "launcherName": config["launcher_name"],
        "launcherVersion": LAUNCHER_VERSION,
        "gameDirectory": str(game_dir),
        "executablePath": _java_for(version_id, game_dir),
        "jvmArguments": jvm,
    }
    if server:
        host = str(server).strip()
        p = str(int(port) if port not in (None, "") else 25565)
        # Classic args (older versions) + Quick Play (1.20+ / modern clients)
        options["server"] = host
        options["port"] = p
        options["quickPlayMultiplayer"] = f"{host}:{p}"
    if resolution:
        options["customResolution"] = True
        options["resolutionWidth"] = str(resolution[0])
        options["resolutionHeight"] = str(resolution[1])
    if fullscreen:
        options["fullscreen"] = True
    args = command.get_minecraft_command(version_id, str(game_dir), options)
    log_path = game_dir / "launcher-game.log"
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    with open(log_path, "wb") as log:
        process = subprocess.Popen(args, cwd=game_dir, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
    # Catch immediate crashes (bad mod, too much RAM...)
    # stable_wait=0 → return immediately (cinematic mode polls the window itself)
    loops = int(max(0.0, stable_wait) / 0.5)
    for _ in range(loops):
        if process.poll() is not None:
            break
        time.sleep(0.5)
    if loops and process.poll() not in (None, 0):
        raise LauncherError(f"Minecraft zamknął się z błędem. Szczegóły w logu:\n{log_path}")
    return process


def set_priority(process: subprocess.Popen, level: str = "high") -> None:
    """Set Minecraft process priority on Windows."""
    if process is None or sys.platform != "win32":
        return
    value = PRIORITY_CLASSES.get(level, PRIORITY_CLASSES["high"])
    try:
        import ctypes
        # PROCESS_SET_INFORMATION | PROCESS_QUERY_INFORMATION
        handle = ctypes.windll.kernel32.OpenProcess(0x0200 | 0x0400, False, int(process.pid))
        if handle:
            ctypes.windll.kernel32.SetPriorityClass(handle, value)
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


# One-time graphics presets applied during setup (not re-applied on every launch)
GRAPHICS_PRESETS = {
    "low": {
        "graphicsMode": "fast",
        "particles": "minimal",
        "entityShadows": "false",
        "cloudStatus": "false",
        "biomeBlendRadius": "1",
        "entityDistanceScaling": "0.5",
        "renderDistance": "6",
        "simulationDistance": "4",
        "ao": "false",
        "enableVsync": "false",
        "maxFps": "60",
        "mipmapLevels": "0",
    },
    "medium": {
        "graphicsMode": "fast",
        "particles": "decreased",
        "entityShadows": "true",
        "cloudStatus": "fast",
        "biomeBlendRadius": "2",
        "entityDistanceScaling": "0.75",
        "renderDistance": "10",
        "simulationDistance": "6",
        "ao": "true",
        "enableVsync": "false",
        "maxFps": "120",
        "mipmapLevels": "2",
    },
    "high": {
        "graphicsMode": "fancy",
        "particles": "all",
        "entityShadows": "true",
        "cloudStatus": "fancy",
        "biomeBlendRadius": "3",
        "entityDistanceScaling": "1.0",
        "renderDistance": "14",
        "simulationDistance": "8",
        "ao": "true",
        "enableVsync": "false",
        "maxFps": "240",
        "mipmapLevels": "4",
    },
    "ultra": {
        "graphicsMode": "fancy",
        "particles": "all",
        "entityShadows": "true",
        "cloudStatus": "fancy",
        "biomeBlendRadius": "5",
        "entityDistanceScaling": "1.25",
        "renderDistance": "20",
        "simulationDistance": "12",
        "ao": "true",
        "enableVsync": "false",
        "maxFps": "0",
        "mipmapLevels": "4",
    },
}


def _read_options(path: Path) -> dict:
    current = {}
    if path.is_file():
        try:
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ":" in line:
                    k, _, v = line.partition(":")
                    current[k.strip()] = v.strip()
        except Exception:
            pass
    return current


def _write_options(path: Path, current: dict) -> None:
    try:
        lines = [f"{k}:{v}" for k, v in sorted(current.items())]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass


def apply_mc_options(game_dir: Path, opts: dict) -> None:
    """Merge lightweight performance tweaks into Minecraft options.txt."""
    if not opts:
        return
    path = game_dir / "options.txt"
    current = _read_options(path)
    if "vsync" in opts:
        current["enableVsync"] = "true" if opts["vsync"] else "false"
    if "max_fps" in opts and opts["max_fps"]:
        current["maxFps"] = str(int(opts["max_fps"]))
    if opts.get("fast_graphics"):
        current["graphicsMode"] = "fast"
        current["particles"] = "minimal"
        current["entityShadows"] = "false"
        current["cloudStatus"] = "false"
        current["biomeBlendRadius"] = "1"
        current["entityDistanceScaling"] = "0.75"
    if "render_distance" in opts and opts["render_distance"]:
        current["renderDistance"] = str(int(opts["render_distance"]))
    if "simulation_distance" in opts and opts["simulation_distance"]:
        current["simulationDistance"] = str(int(opts["simulation_distance"]))
    if "render_api" in opts:
        api = str(opts["render_api"]).lower()
        if api in ("vulkan", "opengl"):
            current["renderer"] = "vulkan" if api == "vulkan" else "opengl"
            current["preferVulkan"] = "true" if api == "vulkan" else "false"
    _write_options(path, current)


def apply_graphics_preset(game_dir: Path, preset: str, render_api: str | None = None) -> None:
    """One-time application of a named graphics preset (+ optional render API)."""
    preset = (preset or "high").lower()
    values = dict(GRAPHICS_PRESETS.get(preset) or GRAPHICS_PRESETS["high"])
    path = game_dir / "options.txt"
    current = _read_options(path)
    current.update(values)
    if render_api:
        api = render_api.lower()
        if api in ("vulkan", "opengl"):
            current["renderer"] = "vulkan" if api == "vulkan" else "opengl"
            current["preferVulkan"] = "true" if api == "vulkan" else "false"
    _write_options(path, current)


def optimizer_jvm(profile: str, ram_mb: int, preallocate: bool) -> list[str]:
    """Build JVM arg list from profile + optional Xms=Xmx."""
    flags = list(OPTIMIZER_PROFILES.get(profile) or OPTIMIZER_PROFILES["balanced"])
    if preallocate and ram_mb > 0:
        # Remove any existing Xms; launch() already sets Xmx/Xms defaults — caller merges
        flags.append(f"-Xms{ram_mb}M")
    return flags


def find_minecraft_window(pid: int | None = None, include_hidden: bool = True):
    """Return HWND of a Minecraft/LWJGL window.

    include_hidden=True is required after we SW_HIDE the window — otherwise we
    can never find it again to show it.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        if not include_hidden and not user32.IsWindowVisible(hwnd):
            return True
        # Skip tool windows / invisible owner-less noise when possible
        if not user32.IsWindow(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        class_name = cls.value or ""
        low = title.lower()
        clow = class_name.lower()
        match = (
            "minecraft" in low
            or "lwjgl" in low
            or "twd" in low
            or "glfw" in clow
            or "lwjgl" in clow
            or "sunawt" in clow  # older Java
        )
        if not match:
            return True
        if pid:
            proc_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            if proc_id.value and proc_id.value != int(pid):
                # Also accept child processes of the java launcher tree by title
                if "minecraft" not in low and "lwjgl" not in low:
                    return True
        found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else None


def find_windows_for_pid(pid: int):
    """All top-level windows owned by pid (visible or not)."""
    if sys.platform != "win32" or not pid:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        proc_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value == int(pid):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def hide_window(hwnd) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    import ctypes
    try:
        ctypes.windll.user32.ShowWindow(int(hwnd), 0)  # SW_HIDE
    except Exception:
        pass


def show_window(hwnd) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    import ctypes
    try:
        ctypes.windll.user32.ShowWindow(int(hwnd), 9)  # SW_RESTORE
    except Exception:
        pass


def focus_window(hwnd) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    import ctypes
    user32 = ctypes.windll.user32
    try:
        user32.ShowWindow(int(hwnd), 9)  # SW_RESTORE
        user32.SetForegroundWindow(int(hwnd))
    except Exception:
        pass


def make_borderless_fullscreen(hwnd) -> None:
    """Strip chrome and stretch the game window to the primary monitor."""
    if sys.platform != "win32" or not hwnd:
        return
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    GWL_STYLE = -16
    GWL_EXSTYLE = -20
    WS_POPUP = 0x80000000
    WS_VISIBLE = 0x10000000
    WS_MINIMIZEBOX = 0x00020000
    SWP_FRAMECHANGED = 0x0020
    SWP_SHOWWINDOW = 0x0040
    try:
        hwnd = int(hwnd)
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        # popup + visible
        user32.SetWindowLongW(hwnd, GWL_STYLE, WS_POPUP | WS_VISIBLE | WS_MINIMIZEBOX)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, 0)
        w = user32.GetSystemMetrics(0)
        h = user32.GetSystemMetrics(1)
        user32.SetWindowPos(hwnd, 0, 0, 0, w, h, SWP_FRAMECHANGED | SWP_SHOWWINDOW)
    except Exception:
        pass
