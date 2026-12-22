"""Self-update for the packaged .exe (from the launcher-latest GitHub Release)."""
import os
import subprocess
import sys
from pathlib import Path

import requests

from .common import LAUNCHER_VERSION, NEOFORGE_VERSION, download

# Dedicated release tag produced by .github/workflows/build.yml (not the modpack tag)
LAUNCHER_RELEASE_TAG = "launcher-latest"
DEFAULT_REPO = "filipurbaczewski2-ops/thewazydistrictlauncher"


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
    # Allow override: "github_repo": "owner/name"
    repo = (config.get("github_repo") or "").strip()
    if repo:
        return repo
    # Infer from manifest_url if present
    url = config.get("manifest_url") or ""
    if "github.com/" in url:
        try:
            part = url.split("github.com/")[1]
            owner, name, *_ = part.split("/")
            return f"{owner}/{name}"
        except Exception:
            pass
    return DEFAULT_REPO


def fetch_launcher_manifest(config: dict | None = None, timeout: int = 15) -> dict | None:
    """Download launcher-manifest.json from the launcher-latest release."""
    repo = _repo_from_config(config)
    urls = [
        f"https://github.com/{repo}/releases/download/{LAUNCHER_RELEASE_TAG}/launcher-manifest.json",
        f"https://github.com/{repo}/releases/latest/download/launcher-manifest.json",
    ]
    headers = {"User-Agent": f"TWD-Launcher/{LAUNCHER_VERSION}", "Accept": "application/json"}
    for url in urls:
        try:
            r = requests.get(url, headers=headers, timeout=timeout)
            if r.status_code != 200:
                continue
            data = r.json()
            if isinstance(data, dict) and data.get("version") and data.get("url"):
                return data
        except Exception:
            continue
    # Fallback: GitHub API for the release assets
    try:
        api = f"https://api.github.com/repos/{repo}/releases/tags/{LAUNCHER_RELEASE_TAG}"
        r = requests.get(api, headers={**headers, "Accept": "application/vnd.github+json"}, timeout=timeout)
        if r.status_code == 200:
            assets = {a["name"]: a for a in r.json().get("assets") or []}
            meta = assets.get("launcher-manifest.json")
            exe = assets.get("Launcher.exe")
            if meta:
                m = requests.get(meta["browser_download_url"], headers=headers, timeout=timeout)
                if m.status_code == 200:
                    data = m.json()
                    if data.get("version"):
                        if not data.get("url") and exe:
                            data["url"] = exe["browser_download_url"]
                        return data
            if exe:
                # Version unknown — use release name / updated_at marker
                return {
                    "version": None,
                    "url": exe["browser_download_url"],
                    "sha256": None,
                }
    except Exception:
        pass
    return None


def apply_update(info: dict, exe: Path, progress=None) -> None:
    """Swap in the new exe. Windows lets a running exe be renamed, but not overwritten."""
    new, old = Path(f"{exe}.new"), Path(f"{exe}.old")
    download(info["url"], new, info.get("sha256"), progress)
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
    exe = Path(sys.executable)
    apply_update(info, exe, progress)
    subprocess.Popen([str(exe)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    return True


def launcher_update_info(pack_manifest: dict | None = None, config: dict | None = None) -> dict:
    """Return structured info about launcher + pack versions for the UI.

    Launcher version is resolved from the dedicated ``launcher-latest`` GitHub
    Release (published by Actions), not from the modpack release.
    """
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

    remote_pack = None
    if pack_manifest:
        pack = pack_manifest.get("pack") or {}
        remote_pack = {
            "name": pack.get("name"),
            "version": pack.get("version"),
            # Manifest may omit neoforge — fall back to the launcher default
            "neoforge": pack.get("neoforge") or NEOFORGE_VERSION,
        }
    else:
        # Still show the default NeoForge version even without a manifest
        remote_pack = {"name": None, "version": None, "neoforge": NEOFORGE_VERSION}

    return {
        "local_launcher": local,
        "remote_launcher": remote_launcher or ("brak danych" if not remote else "dostępny"),
        "can_update_launcher": can_update_launcher,
        "launcher_info": launcher_info,
        "pack": remote_pack,
    }
