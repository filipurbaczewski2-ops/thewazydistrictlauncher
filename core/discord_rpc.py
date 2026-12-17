"""Optional Discord Rich Presence for The Wazy District Launcher."""
from __future__ import annotations

import logging
import time
from typing import Optional

log = logging.getLogger(__name__)

# Set your Discord Application ID in launcher_config.json as "discord_client_id".
# Create an app at https://discord.com/developers/applications
# Under Rich Presence → Art Assets, upload a large image named "twd" (or change LARGE_IMAGE).
LARGE_IMAGE = "twd"
LARGE_TEXT = "The Wazy District"


class DiscordRPC:
    def __init__(self, client_id: str | None):
        self.client_id = (client_id or "").strip()
        self._rpc = None
        self._connected = False
        self._started = time.time()

    def connect(self) -> None:
        cid = (self.client_id or "").strip()
        if not cid or cid.startswith("PUT") or not cid.isdigit():
            log.info("Discord RPC skipped: set discord_client_id in launcher_config.json (numeric Application ID)")
            return
        try:
            from pypresence import Presence
        except ImportError:
            log.warning("Discord RPC skipped: pypresence not installed in this build")
            return
        # Try default IPC + a few alternate pipes (PTB/Canary/multi-instance)
        last_err = None
        for pipe in (None, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9):
            try:
                self._rpc = Presence(cid, pipe=pipe) if pipe is not None else Presence(cid)
                self._rpc.connect()
                self._connected = True
                self.set_launcher()
                log.info("Discord RPC connected (app %s, pipe=%s)", cid, pipe)
                return
            except Exception as exc:
                last_err = exc
                self._rpc = None
                self._connected = False
        log.warning(
            "Discord RPC unavailable: %s — open the Discord desktop app (not only the browser), "
            "wait until it fully starts, then restart the launcher.",
            last_err,
        )

    def _update(self, **kwargs) -> None:
        if not self._connected or not self._rpc:
            return
        try:
            payload = {
                "large_image": LARGE_IMAGE,
                "large_text": LARGE_TEXT,
                "start": int(self._started),
            }
            payload.update(kwargs)
            self._rpc.update(**payload)
        except Exception as exc:
            log.debug("Discord RPC update failed: %s", exc)

    def set_launcher(self) -> None:
        self._update(
            details="The Wazy District",
            state="W launcherze",
        )

    def set_playing(self, username: str | None = None, server: str | None = None) -> None:
        state = "Na serwerze" if server else "W grze"
        if username:
            state = f"{state} · {username}"
        self._update(
            details="The Wazy District",
            state=state[:128],
        )

    def clear(self) -> None:
        if not self._connected or not self._rpc:
            return
        try:
            self._rpc.clear()
        except Exception:
            pass

    def close(self) -> None:
        if not self._rpc:
            return
        try:
            self._rpc.close()
        except Exception:
            pass
        self._connected = False
        self._rpc = None
