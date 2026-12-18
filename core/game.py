"""Install Minecraft, Java and the modloader, then start the game."""
import subprocess
import sys
import time
from pathlib import Path

from minecraft_launcher_lib import command, install, runtime
from minecraft_launcher_lib.mod_loader._neoforge import Neoforge

from .common import (LAUNCHER_VERSION, MINECRAFT_VERSION, NEOFORGE_VERSION, LauncherError,
                     check_neoforge)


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
           resolution: tuple[int, int] | None = None, fullscreen: bool = False):
    """Launch Minecraft. session may be online (Microsoft) or offline (testing).

    Offline sessions (token missing / "0" or offline=True) start the game without
    a real access token. Perfect for testing the launcher and singleplayer.
    Online-mode multiplayer servers will reject offline sessions.

    Optional server/port auto-joins a multiplayer server after the main menu.
    """
    is_offline = bool(session.get("offline") or session.get("token") in (None, "", "0"))
    jvm = [f"-Xmx{ram_mb}M", "-Xms1024M"] + list(pack.get("jvm_args") or []) + list(extra_jvm or [])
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
    for _ in range(20):
        if process.poll() is not None:
            break
        time.sleep(0.5)
    if process.poll() not in (None, 0):
        raise LauncherError(f"Minecraft zamknął się z błędem. Szczegóły w logu:\n{log_path}")
    return process
