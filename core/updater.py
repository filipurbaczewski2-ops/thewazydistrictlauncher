"""Self-update for the packaged .exe (from the launcher-latest GitHub Release)."""
import os
import subprocess
import sys
from pathlib import Path

import requests

from .common import LAUNCHER_VERSION, NEOFORGE_VERSION, MINECRAFT_VERSION, download

# Dedicated release tag produced by .github/workflows/build.yml (not the modpack tag)
LAUNCHER_RELEASE_TAG = "launcher-latest"
DEFAULT_REPO = "filipurbaczewski2-ops/thewazydistrictlauncher"
EXE_NAMES = ("Launcher.exe", "TWD.exe")


def _parse(version: str) -> tuple:
    parts = []
    for part in (version or "").split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def is_newer(remote: str, local: str = LAUNCHER_VERSION) -> bool:
    return _parse(remote) > _parse(local)


def cleanup() -> None:
    if getattr(sys, "frozen", False):
        try:
            Path(sys.executable + ".old").unlink(missing_ok=True)
        except OSError:
            pass


def _repo_from_config(config: dict | None) -> str:
    if not config:
        return DEFAULT_REPO
    repo = (config.get("github_repo") or "").strip()
    if repo:
        return repo
    url = config.get("manifest_url") or ""
    if "github.com/" in url:
        try:
            part = url.split("github.com/")[1]
            owner, name, *_ = part.split("/")
            return f"{owner}/{name}"
        except Exception:
            pass
    return DEFAULT_REPO


def _headers() -> dict:
    return {"User-Agent": f"TWD-Launcher/{LAUNCHER_VERSION}", "Accept": "application/json"}


def fetch_latest_neoforge(timeout: int = 10) -> str:
    """Query NeoForged Maven for the newest build matching our Minecraft version."""
    try:
        url = (
            "https://maven.neoforged.net/api/maven/latest/version/releases/"
            f"net/neoforged/neoforge?filter={MINECRAFT_VERSION}"
        )
        r = requests.get(url, headers=_headers(), timeout=timeout)
        if r.status_code == 200:
            data = r.json()
            ver = (data.get("version") or "").strip()
            if ver.startswith(MINECRAFT_VERSION):
                return ver
    except Exception:
        pass
    return NEOFORGE_VERSION


def _head_ok(url: str, headers: dict, timeout: int) -> bool:
    try:
        r = requests.head(url, headers=headers, timeout=timeout, allow_redirects=True)
        return r.status_code == 200
    except Exception:
        return False


def fetch_launcher_manifest(config: dict | None = None, timeout: int = 15) -> dict | None:
    """Resolve the newest launcher build without depending on the GitHub API.

    Order:
      1. launcher-manifest.json on the launcher-latest tag
      2. launcher-manifest.json on /releases/latest
      3. Direct exe URLs: launcher-latest then /releases/latest (Launcher.exe, TWD.exe)
    """
    repo = _repo_from_config(config)
    headers = _headers()

    # 1–2: dedicated manifest file (has version + sha256)
    for url in (
        f"https://github.com/{repo}/releases/download/{LAUNCHER_RELEASE_TAG}/launcher-manifest.json",
        f"https://github.com/{repo}/releases/latest/download/launcher-manifest.json",
    ):
        try:
            r = requests.get(url, headers=headers, timeout=timeout)
            if r.status_code != 200:
                continue
            data = r.json()
            if isinstance(data, dict) and data.get("version") and data.get("url"):
                return data
        except Exception:
            continue

    # 3: direct exe download URLs (works even when the API is rate-limited)
    for tag in (LAUNCHER_RELEASE_TAG, "latest"):
        base = f"https://github.com/{repo}/releases/download/{tag}"
        if tag == "latest":
            base = f"https://github.com/{repo}/releases/latest/download"
        for name in EXE_NAMES:
            url = f"{base}/{name}"
            if _head_ok(url, headers, timeout):
                # No version metadata on the bare exe — UI shows the filename
                return {
                    "version": None,
                    "url": url,
                    "sha256": None,
                    "name": name,
                }

    # 4: GitHub API fallbacks (may be rate-limited for anonymous clients)
    api_headers = {**headers, "Accept": "application/vnd.github+json"}
    try:
        api = f"https://api.github.com/repos/{repo}/releases/tags/{LAUNCHER_RELEASE_TAG}"
        r = requests.get(api, headers=api_headers, timeout=timeout)
        if r.status_code == 200:
            assets = {a["name"]: a for a in (r.json().get("assets") or []) if a.get("name")}
            for name in EXE_NAMES:
                if name in assets:
                    return {
                        "version": None,
                        "url": assets[name]["browser_download_url"],
                        "sha256": None,
                        "name": name,
                    }
    except Exception:
        pass

    return None


def apply_update(info: dict, exe: Path, progress=None) -> None:
    """Swap in the new exe. Windows lets a running exe be renamed, but not overwritten."""
    new, old = Path(f"{exe}.new"), Path(f"{exe}.old")
    # sha256 may be None when we only discovered a bare exe on a release
    sha = info.get("sha256")
    if sha:
        download(info["url"], new, sha, progress)
    else:
        # Download without checksum verification
        from .common import require_https
        require_https(info["url"])
        part = Path(str(new) + ".part")
        new.parent.mkdir(parents=True, exist_ok=True)
        try:
            with requests.get(info["url"], stream=True, timeout=60, headers=_headers()) as response:
                response.raise_for_status()
                total = int(response.headers.get("content-length", 0))
                done = 0
                with open(part, "wb") as f:
                    for block in response.iter_content(1 << 18):
                        f.write(block)
                        done += len(block)
                        if progress and total:
                            progress(done, total)
            os.replace(part, new)
        finally:
            part.unlink(missing_ok=True)
    old.unlink(missing_ok=True)
    os.replace(exe, old)
    try:
        os.replace(new, exe)
    except OSError:
        os.replace(old, exe)
        raise


def update_and_restart(info: dict, progress=None) -> bool:
    """Returns True if a new launcher was started and this one should exit."""
    if not info or sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    ver = info.get("version")
    if ver and not is_newer(ver):
        return False
    if not info.get("url"):
        return False
    # If we only found a bare exe with no version, do not auto-update (could be older TWD.exe).
    # Manual "Aktualizuj launcher" still works via apply_launcher_update.
    if not ver and progress is None:
        return False
    exe = Path(sys.executable)
    apply_update(info, exe, progress)
    subprocess.Popen([str(exe)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    return True


def launcher_update_info(pack_manifest: dict | None = None, config: dict | None = None) -> dict:
    """Return structured info about launcher + pack versions for the UI."""
    local = LAUNCHER_VERSION
    remote_launcher = None
    can_update_launcher = False
    launcher_info = None

    remote = fetch_launcher_manifest(config)
    if remote:
        launcher_info = remote
        remote_launcher = remote.get("version")
        if remote_launcher:
            can_update_launcher = is_newer(remote_launcher)
        elif remote.get("url"):
            # Exe found but version unknown — show the asset name, not "brak danych"
            remote_launcher = remote.get("name") or "dostępny"

    # Always show the newest NeoForge for our Minecraft version
    try:
        nf = fetch_latest_neoforge()
    except Exception:
        nf = NEOFORGE_VERSION

    if pack_manifest:
        pack = pack_manifest.get("pack") or {}
        remote_pack = {
            "name": pack.get("name"),
            "version": pack.get("version"),
            "neoforge": pack.get("neoforge") or nf,
        }
    else:
        remote_pack = {"name": None, "version": None, "neoforge": nf}

    return {
        "local_launcher": local,
        "remote_launcher": remote_launcher or ("brak danych" if not remote else "dostępny"),
        "can_update_launcher": can_update_launcher,
        "launcher_info": launcher_info,
        "pack": remote_pack,
    }
