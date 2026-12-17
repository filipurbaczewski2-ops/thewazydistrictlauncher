# The Wazy District Launcher

A small, non-commercial Minecraft: Java Edition launcher for a group of friends.
It keeps everyone on the same modpack: sign in, press **GRAJ**, and the launcher does the rest.

**Minecraft 26.3 with NeoForge. Windows.**

## Features

- Sign in with your own Microsoft account
- **Offline / testing mode** — play without logging in (singleplayer and launcher testing)
- Automatic installation of Minecraft, Java and NeoForge
- Automatic download and updates of the modpack (mods and configs)
- Automatic updates of the launcher itself
- Memory setting and a repair button
- Tabbed interface: **Graj** (Play), **Skórki** (Skins), **Ustawienia** (Settings)
- Skin preview for online accounts + offline username
- Animated interface in Polish

## How to play

1. Download `Launcher.exe` from the [latest release](../../releases/latest).
2. Run it. If Windows SmartScreen appears, click **More info** and then **Run anyway**.
3. Click **Zaloguj** and finish signing in in your web browser **or** open the **Skórki** tab and enable offline mode for testing.
4. Press **GRAJ**. The first start takes a while because the game has to download.

You need to own **Minecraft: Java Edition** for online play and multiplayer on online-mode servers.
Offline mode is for testing the launcher and singleplayer only.

## Sign-in and privacy

- Sign-in happens on Microsoft's own page in your browser (OAuth 2.0 authorization code flow with PKCE).
  The launcher never sees your password.
- The sign-in token is stored only on your computer, encrypted with Windows DPAPI.
  **Wyloguj** deletes it.
- The launcher has no analytics or tracking.
- It connects to Microsoft, Xbox and Minecraft services to sign you in, to Mojang and NeoForged to download
  the game, and to this GitHub repository for updates.

## Where the files come from

| Files | Source |
|---|---|
| Minecraft, libraries, assets, Java | Mojang's official servers |
| NeoForge | The official NeoForged repository |
| Modpack and launcher updates | Releases of this repository |

## Problems

Press **Napraw instalację** first. If it still fails, send the logs to whoever gave you the launcher.
They are in `%APPDATA%\FriendsLauncher\`: `launcher.log`, and in the `game` folder
`neoforge-install.log` and `launcher-game.log`.

## Disclaimer

NOT AN OFFICIAL MINECRAFT PRODUCT. NOT APPROVED BY OR ASSOCIATED WITH MOJANG OR MICROSOFT.
