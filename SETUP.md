# The Wazy District Launcher: setup guide

Microsoft login, automatic Minecraft + Java + modloader install, modpack sync and self-update.
**Always Minecraft 26.3 with NeoForge.**

Minecraft, libraries, assets and Java are downloaded from Mojang's (Microsoft's) own servers, NeoForge from
the official NeoForged repository. Only your mods/configs zip comes from your own hosting.

## 1. Azure app (do this first)

1. Go to https://portal.azure.com -> "App registrations" -> "New registration".
2. Supported account types: **Personal Microsoft accounts only**.
3. Open "Authentication" -> add the platform **Mobile and desktop applications** with the redirect URI
   `http://localhost:53682/callback`, and turn on **Allow public client flows**.
4. Copy the **Application (client) ID**. You do not need a client secret; never put one in the launcher.
5. Apply for Minecraft API access: https://aka.ms/mce-reviewappid
   Until Mojang approves the app, login ends with "rejected this launcher".

## 2. Configure

Edit `launcher_config.json`: your `client_id`, launcher name, and `manifest_url`.

With a **public** GitHub repository, keep the `releases/latest/download/manifest.json` form and put in your
user and repository names. That address never changes, so friends never need a new config.

## 3. Build the .exe

**On GitHub (nothing to install):** upload this folder's contents, including `.github`, to your repository.
Open **Actions** -> **Build Launcher.exe** -> **Run workflow**. When it turns green, open the run and download
**Launcher** under "Artifacts". Unzip it to get `Launcher.exe`.

**On your PC:** install Python 3.10+ from python.org, then double-click `build.bat`.
The result is `dist\Launcher.exe`.

`launcher_config.json` is packed into the .exe, so rebuild after changing it (for example after adding your
client ID). Friends need only the .exe.

Before Microsoft approves the app, or before a modpack is published, the launcher still opens and
**ZAINSTALUJ** downloads Minecraft and NeoForge. Playing needs a successful sign-in.

## 4. Publish the modpack

Make a folder with `mods\`, `config\` and, if wanted, `resourcepacks\`, `shaderpacks\`, `options.txt`,
`servers.dat`. Then:

    py make_release.py --pack my-pack --version 1.0 --neoforge 26.3.0.119 ^
      --base-url https://github.com/YOU/REPO/releases/download/v1.0 ^
      --exe dist\Launcher.exe

Create a GitHub release tagged `v1.0` and upload everything in `dist-release\`.
A ready-made zip works too: `--pack mods.zip`.

## Updating

* **NeoForge build:** publish with a different `--neoforge 26.3.0.N`. Without the flag it is 26.3.0.119.
  Moving to another Minecraft version means editing `core/common.py` and rebuilding.
* **Mods/configs:** new `--version` and tag (`v1.1`), run `make_release.py`, publish the release.
  Friends get it the next time they press GRAJ.
* **Launcher:** raise `LAUNCHER_VERSION` in `core/common.py`, run `build.bat`, publish with `--exe`.
  Include `--exe` in every release so the manifest keeps offering the newest launcher.

## How updates treat player files

* Mods you removed from the pack are removed for your friends.
* Extra mods a friend added are moved to `mods-disabled` (set `"strict_mods": false` in manifest.json to allow them).
* Pack configs are overwritten on each pack update.
* `options.txt` and `servers.dat` are written once and then left alone.
* Worlds and screenshots are never touched.

## Good to know

* All mods in the zip must be NeoForge mods for 26.3.
* Every player needs their own copy of Minecraft: Java Edition for online play.
  The launcher includes an offline/testing mode (custom username, no Microsoft login)
  for singleplayer and launcher development. Online-mode servers will reject offline sessions.
* Only send the .exe to people you trust, and protect your GitHub account: whoever can edit the
  release can run code on your friends' PCs.
* Some mods do not allow re-uploading their files. Check their licences if the repository is public.
* Windows SmartScreen may warn about an unsigned .exe ("More info" -> "Run anyway").
* Logs are in `%APPDATA%\FriendsLauncher\`.
