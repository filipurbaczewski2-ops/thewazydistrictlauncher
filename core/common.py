"""Version, config, paths, settings and verified downloads."""
import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path

import requests

LAUNCHER_VERSION = "0.9-e523814ab"

# This launcher installs exactly this: Minecraft 26.3 with NeoForge. Nothing online can change that.
MINECRAFT_VERSION = "26.3"
# Default NeoForge build. manifest.json may move to another 26.3 build ("neoforge": "26.3.0.N").
NEOFORGE_VERSION = "26.3.0.119"


class LauncherError(Exception):
    """An error whose message is safe to show to the player."""


def offline_uuid(name: str) -> str:
    """Minecraft offline UUID (version 3, OfflinePlayer namespace)."""
    return str(uuid.uuid3(uuid.NAMESPACE_DNS, f"OfflinePlayer:{name}"))


def resource_dir() -> Path:
    # PyInstaller unpacks bundled files into sys._MEIPASS
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def load_config() -> dict:
    return json.loads((resource_dir() / "launcher_config.json").read_text(encoding="utf-8"))


def data_dir(folder_name: str) -> Path:
    if sys.platform == "win32":
        base = Path(os.environ["APPDATA"])
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".local" / "share"
    path = base / folder_name
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_json(path: Path, default: dict) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(default)


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def require_https(url: str) -> str:
    if not url.lower().startswith("https://"):
        raise LauncherError(f"Odrzucono adres bez HTTPS: {url}")
    return url


def download(url: str, dest: Path, sha256: str, progress=None) -> None:
    """Download to a temp file, verify the checksum, then move into place."""
    require_https(url)
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with requests.get(url, stream=True, timeout=30) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            done = 0
            with open(part, "wb") as f:
                for block in response.iter_content(1 << 18):
                    f.write(block)
                    done += len(block)
                    if progress and total:
                        progress(done, total)
        if sha256_file(part) != sha256.lower():
            raise LauncherError("Pobrany plik jest uszkodzony lub nie zgadza się z manifestem. Spróbuj ponownie.")
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)


def check_neoforge(version: str) -> str:
    if not re.fullmatch(re.escape(MINECRAFT_VERSION) + r"\.0\.\d+(-beta)?", version):
        raise LauncherError(f"'{version}' to nie jest wersja NeoForge dla Minecrafta {MINECRAFT_VERSION}.")
    return version


def fetch_manifest(url: str) -> dict:
    require_https(url)
    response = requests.get(url, timeout=15, headers={"Cache-Control": "no-cache"})
    response.raise_for_status()
    manifest = response.json()
    try:
        pack = manifest["pack"]
        for key in ("version", "url", "sha256"):
            pack[key]
        check_neoforge(pack.get("neoforge", NEOFORGE_VERSION))
    except (KeyError, TypeError, AttributeError) as exc:
        raise LauncherError(f"W manifest.json brakuje pola lub jest błędne: {exc}") from exc
    return manifest
