"""Windows-specific helpers: app install, Start Menu, autostart, paths."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


APP_NAME = "The Wazy District Launcher"
APP_ID = "TheWazyDistrict.Launcher"


def is_windows() -> bool:
    return sys.platform == "win32"


def default_program_files() -> Path:
    """Default install dir for the launcher as a Windows app.

    Uses LocalAppData (no admin required) rather than Program Files.
    """
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "TheWazyDistrictLauncher"


def default_game_dir(folder_name: str = "FriendsLauncher") -> Path:
    if is_windows():
        return Path(os.environ.get("APPDATA", str(Path.home()))) / folder_name
    return Path.home() / ".local" / "share" / folder_name


def _powershell(script: str) -> None:
    """Run a short PowerShell snippet (best-effort)."""
    if not is_windows():
        return
    import subprocess
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        check=False, capture_output=True, timeout=30,
    )


def create_start_menu_shortcut(exe: Path, name: str = APP_NAME) -> Path | None:
    """Create a Start Menu .lnk pointing at exe. Returns the .lnk path."""
    if not is_windows() or not exe.is_file():
        return None
    programs = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs"
    programs.mkdir(parents=True, exist_ok=True)
    lnk = programs / f"{name}.lnk"
    # PowerShell COM object is the most reliable way without extra deps
    ps = (
        f'$ws = New-Object -ComObject WScript.Shell; '
        f'$s = $ws.CreateShortcut({str(lnk)!r}); '
        f'$s.TargetPath = {str(exe)!r}; '
        f'$s.WorkingDirectory = {str(exe.parent)!r}; '
        f'$s.Description = {name!r}; '
        f'$s.Save()'
    )
    _powershell(ps)
    return lnk if lnk.is_file() else None


def remove_start_menu_shortcut(name: str = APP_NAME) -> None:
    if not is_windows():
        return
    programs = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs"
    lnk = programs / f"{name}.lnk"
    lnk.unlink(missing_ok=True)


def install_as_app(target_dir: Path, source_exe: Path | None = None) -> Path:
    """
    Copy the running (or given) exe into target_dir and register a basic
    uninstall entry + Start Menu shortcut so it behaves like an installed app.
    Returns the installed exe path.
    """
    if not is_windows():
        raise RuntimeError("Instalacja jako aplikacja jest dostępna tylko na Windows.")

    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    src = Path(source_exe) if source_exe else Path(sys.executable)
    if not getattr(sys, "frozen", False) and source_exe is None:
        # Dev mode: just point the shortcut at the current python + script is not practical;
        # require a built exe.
        raise RuntimeError("Zbuduj Launcher.exe (PyInstaller), żeby zainstalować jako aplikację.")

    dest = target_dir / "Launcher.exe"
    if src.resolve() != dest.resolve():
        # Running exe can be copied on Windows
        shutil.copy2(src, dest)

    # Copy icon next to it if present (optional)
    try:
        from .common import resource_dir
        icon = resource_dir() / "assets" / "icon.ico"
        if icon.is_file():
            shutil.copy2(icon, target_dir / "icon.ico")
    except Exception:
        pass

    create_start_menu_shortcut(dest)

    # Uninstall registry key (per-user, no admin required)
    try:
        import winreg
        key_path = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "1.0")
            winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "The Wazy District")
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(target_dir))
            winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, str(dest))
            # Uninstall = delete folder + shortcut (simple self-cleanup batch)
            uninstall_cmd = (
                f'cmd /c del /f /q "{dest}" & '
                f'rmdir /s /q "{target_dir}" & '
                f'del /f /q "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\{APP_NAME}.lnk"'
            )
            winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, uninstall_cmd)
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
    except Exception:
        pass

    return dest


def set_autostart(enabled: bool, exe: Path | None = None, minimized: bool = True) -> None:
    """Toggle HKCU Run key so the launcher starts with Windows."""
    if not is_windows():
        return
    import winreg
    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    value_name = APP_ID
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                path = Path(exe) if exe else Path(sys.executable)
                # --minimized flag is handled by launcher.py on startup
                cmd = f'"{path}"'
                if minimized:
                    cmd += " --minimized"
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, value_name)
                except FileNotFoundError:
                    pass
    except OSError:
        pass


def is_autostart_enabled() -> bool:
    if not is_windows():
        return False
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0, winreg.KEY_READ,
        ) as key:
            winreg.QueryValueEx(key, APP_ID)
            return True
    except OSError:
        return False


def pick_folder(title: str = "Wybierz folder") -> str | None:
    """Native Windows folder picker. Returns path string or None if cancelled."""
    if not is_windows():
        return None
    try:
        import ctypes
        from ctypes import wintypes

        # Use the modern IFileDialog via PowerShell for simplicity
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$d.Description = {title!r}; "
            "$d.ShowNewFolderButton = $true; "
            "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
        )
        import subprocess
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True, text=True, timeout=120,
        )
        path = (r.stdout or "").strip()
        return path or None
    except Exception:
        return None
