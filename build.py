"""Builds dist/Launcher.exe. Used by build.bat and by GitHub Actions."""
import os
from pathlib import Path

import PyInstaller.__main__

os.chdir(Path(__file__).resolve().parent)
PyInstaller.__main__.run([
    "launcher.py", "--noconfirm", "--onefile", "--noconsole", "--name", "Launcher",
    "--icon", "assets/icon.ico",
    "--collect-data", "minecraft_launcher_lib",
    "--hidden-import", "pypresence",
    "--collect-submodules", "pypresence",
    "--add-data", f"launcher_config.json{os.pathsep}.",
    "--add-data", f"ui{os.pathsep}ui",
])
