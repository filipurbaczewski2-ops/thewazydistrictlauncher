"""Keep the game folder in step with the modpack zip."""
import os
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath

from .common import LauncherError, download, read_json, sha256_file, write_json

# Player-owned files: written on first install, never overwritten afterwards
DEFAULT_KEEP = ["options.txt", "optionsof.txt", "optionsshaders.txt", "servers.dat"]
# The pack may only write inside these (a zip can never touch libraries, versions, java...)
ALLOWED_DIRS = {"mods", "config", "defaultconfigs", "kubejs", "scripts", "resourcepacks", "shaderpacks"}
ALLOWED_FILES = set(DEFAULT_KEEP)


def _entries(archive: zipfile.ZipFile) -> dict:
    """Map of safe relative path -> zip entry."""
    infos = [i for i in archive.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")]
    names = [i.filename.replace("\\", "/") for i in infos]
    # Accept zips that wrap everything in one folder, e.g. MyPack/mods/...
    tops = {n.split("/", 1)[0] for n in names}
    strip = 0
    if len(tops) == 1 and all("/" in n for n in names):
        top = next(iter(tops))
        if top.lower() not in ALLOWED_DIRS:
            strip = len(top) + 1
    result = {}
    for info, name in zip(infos, names):
        name = name[strip:]
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or ":" in name:
            raise LauncherError(f"Paczka modów zawiera niebezpieczną ścieżkę: {name}")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise LauncherError(f"Paczka modów zawiera dowiązanie: {name}")
        allowed = (len(path.parts) > 1 and path.parts[0] in ALLOWED_DIRS) or name in ALLOWED_FILES
        if allowed:
            result[path.as_posix()] = info
    if not result:
        raise LauncherError("W paczce modów brakuje folderu mods/ lub config/ na najwyższym poziomie.")
    return result


def _is_intact(game_dir: Path, state: dict) -> bool:
    """Are all the pack's mods still there and unchanged? (configs are allowed to change)"""
    for name, digest in state.get("files", {}).items():
        if name.startswith("mods/"):
            path = game_dir / name
            if not path.is_file() or sha256_file(path) != digest:
                return False
    return True


def _remove_extra_mods(game_dir: Path, wanted: set) -> None:
    mods = game_dir / "mods"
    if not mods.is_dir():
        return
    for jar in mods.glob("*.jar"):
        if f"mods/{jar.name}" not in wanted:
            # moved aside rather than deleted, so nothing of the player's is lost
            aside = game_dir / "mods-disabled"
            aside.mkdir(exist_ok=True)
            os.replace(jar, aside / jar.name)


def sync(pack: dict, game_dir: Path, status=lambda text: None, progress=None, force=False,
         use_recommended_options: bool = True) -> None:
    """Install or update the pack. `pack` is the "pack" object from manifest.json.

    use_recommended_options=False skips writing options.txt from the pack so the
    player's (or setup-preset) options stay intact.
    """
    state_path = game_dir / "pack_state.json"
    state = read_json(state_path, {})
    strict = pack.get("strict_mods", True)

    if not force and state.get("sha256") == pack["sha256"].lower() and _is_intact(game_dir, state):
        if strict:
            _remove_extra_mods(game_dir, set(state["files"]))
        return

    zip_path = game_dir / "modpack.zip"
    status("Pobieranie paczki modów...")
    download(pack["url"], zip_path, pack["sha256"], progress)

    status("Instalowanie modów i konfiguracji...")
    keep = set(DEFAULT_KEEP) | set(pack.get("keep", []))
    if not use_recommended_options:
        keep |= {"options.txt", "optionsof.txt", "optionsshaders.txt"}
    old_files = state.get("files", {})
    new_files = {}
    root = game_dir.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        entries = _entries(archive)
        for name in old_files:
            if name not in entries and name not in keep:
                target = (game_dir / name).resolve()
                if target.is_relative_to(root):
                    target.unlink(missing_ok=True)
        for name, info in entries.items():
            target = game_dir / name
            if not target.resolve().is_relative_to(root):
                raise LauncherError(f"Niebezpieczna ścieżka w paczce modów: {name}")
            if name in ("options.txt", "optionsof.txt", "optionsshaders.txt") and not use_recommended_options:
                if target.exists():
                    new_files[name] = sha256_file(target)
                continue
            if name in keep and target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, open(target, "wb") as out:
                shutil.copyfileobj(source, out)
            new_files[name] = sha256_file(target)

    if strict:
        _remove_extra_mods(game_dir, set(new_files))
    zip_path.unlink()
    write_json(state_path, {"version": pack["version"], "sha256": pack["sha256"].lower(), "files": new_files})
