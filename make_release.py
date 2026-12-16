"""Run this yourself to publish an update. It writes dist-release/ with the zip and manifest.json.

Example:
  python make_release.py --pack my-pack-folder --version 1.0 \
      --base-url https://github.com/YOU/REPO/releases/download/v1.0
"""
import argparse
import json
import shutil
import zipfile
from pathlib import Path

from core.common import (LAUNCHER_VERSION, MINECRAFT_VERSION, NEOFORGE_VERSION, LauncherError,
                         check_neoforge, sha256_file)
from core.modpack import ALLOWED_DIRS, ALLOWED_FILES, _entries


def zip_folder(folder: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            relative = path.relative_to(folder)
            if path.is_file() and (relative.parts[0] in ALLOWED_DIRS or relative.as_posix() in ALLOWED_FILES):
                archive.write(path, relative.as_posix())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pack", required=True, type=Path, help="folder with mods/ and config/, or a ready .zip")
    parser.add_argument("--version", required=True)
    parser.add_argument("--neoforge", default=NEOFORGE_VERSION,
                        help=f"NeoForge build for Minecraft {MINECRAFT_VERSION} (default {NEOFORGE_VERSION})")
    parser.add_argument("--base-url", required=True, help="HTTPS folder where you will upload the files")
    parser.add_argument("--name", default="Our Modpack")
    parser.add_argument("--exe", type=Path, help="launcher .exe to offer as a self-update")
    args = parser.parse_args()

    if not args.base_url.startswith("https://"):
        parser.error("--base-url must start with https://")
    try:
        check_neoforge(args.neoforge)
    except LauncherError as exc:
        parser.error(str(exc))
    base = args.base_url.rstrip("/")
    out = Path("dist-release")
    out.mkdir(exist_ok=True)
    zip_path = out / "modpack.zip"
    if args.pack.is_dir():
        zip_folder(args.pack, zip_path)
    else:
        shutil.copyfile(args.pack, zip_path)
    with zipfile.ZipFile(zip_path) as archive:
        names = _entries(archive)

    manifest = {"pack": {
        "name": args.name, "version": args.version, "neoforge": args.neoforge,
        "url": f"{base}/modpack.zip", "sha256": sha256_file(zip_path),
        "strict_mods": True,
    }}
    if args.exe:
        # no spaces: GitHub renames release files that have them
        target = out / "Launcher.exe"
        shutil.copyfile(args.exe, target)
        manifest["launcher"] = {"version": LAUNCHER_VERSION, "url": f"{base}/Launcher.exe",
                                "sha256": sha256_file(target)}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    mods = sum(name.startswith("mods/") for name in names)
    print(f"Done: {len(names)} files ({mods} in mods/). Upload everything in {out}/")


if __name__ == "__main__":
    main()
