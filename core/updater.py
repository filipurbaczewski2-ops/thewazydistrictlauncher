"""Self-update for the packaged .exe."""
import os
import subprocess
import sys
from pathlib import Path

from .common import LAUNCHER_VERSION, download


def _parse(version: str) -> tuple:
    return tuple(int(part) for part in version.split("."))


def is_newer(remote: str, local: str = LAUNCHER_VERSION) -> bool:
    return _parse(remote) > _parse(local)


def cleanup() -> None:
    if getattr(sys, "frozen", False):
        try:
            Path(sys.executable + ".old").unlink(missing_ok=True)
        except OSError:
            pass  # old process still closing; removed next time


def apply_update(info: dict, exe: Path, progress=None) -> None:
    """Swap in the new exe. Windows lets a running exe be renamed, but not overwritten."""
    new, old = Path(f"{exe}.new"), Path(f"{exe}.old")
    download(info["url"], new, info["sha256"], progress)
    old.unlink(missing_ok=True)
    os.replace(exe, old)
    try:
        os.replace(new, exe)
    except OSError:
        os.replace(old, exe)
        raise


def update_and_restart(manifest: dict, progress=None) -> bool:
    """Returns True if a new launcher was started and this one should exit."""
    info = manifest.get("launcher")
    if not info or sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    if not is_newer(info["version"]):
        return False
    exe = Path(sys.executable)
    apply_update(info, exe, progress)
    subprocess.Popen([str(exe)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    return True
