"""Microsoft -> Xbox Live -> XSTS -> Minecraft login, with encrypted token storage."""
import base64
import os
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from minecraft_launcher_lib import microsoft_account as ms

from .common import LauncherError

XSTS_ERRORS = {
    2148916233: "To konto Microsoft nie ma profilu Xbox. Zaloguj się raz na xbox.com i spróbuj ponownie.",
    2148916235: "Xbox Live nie jest dostępny w kraju tego konta.",
    2148916236: "To konto wymaga weryfikacji pełnoletności na xbox.com.",
    2148916237: "To konto wymaga weryfikacji pełnoletności na xbox.com.",
    2148916238: "To konto dziecka. Rodzic musi najpierw dodać je do rodziny Microsoft.",
}


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Encrypt/decrypt with the Windows user's own key."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = Blob()
    crypt = ctypes.windll.crypt32
    func = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not func(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


def save_token(path: Path, token: str) -> None:
    raw = token.encode()
    if sys.platform == "win32":
        raw = _dpapi(raw, True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(base64.b64encode(raw))


def load_token(path: Path) -> str | None:
    try:
        raw = base64.b64decode(path.read_bytes())
        if sys.platform == "win32":
            raw = _dpapi(raw, False)
        return raw.decode()
    except (OSError, ValueError):
        return None


def _wait_for_code(port: int, state: str, url: str, timeout: int = 300) -> str:
    """Open the browser and catch Microsoft's redirect on localhost."""
    result: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path != "/callback" or query.get("state", [None])[0] != state:
                self.send_error(404)
                return
            if "code" in query:
                result["code"] = query["code"][0]
                text = "Zalogowano. Możesz zamknąć tę kartę i wrócić do launchera."
            else:
                result["error"] = query.get("error", ["unknown"])[0]
                text = "Logowanie przerwane lub nieudane. Wróć do launchera."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *args):  # never log URLs that contain codes
            pass

    try:
        server = HTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise LauncherError(f"Port {port} jest zajęty. Zamknij inne kopie launchera.") from exc
    with server:
        server.timeout = 1
        webbrowser.open(url)
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in result:
        raise LauncherError("Logowanie nie zostało dokończone.")
    return result["code"]


def _minecraft_session(token: dict) -> dict:
    """Turn a Microsoft token into a Minecraft session."""
    xbl = ms.authenticate_with_xbl(token["access_token"])
    xsts = ms.authenticate_with_xsts(xbl["Token"])
    if "Token" not in xsts:
        code = xsts.get("XErr")
        raise LauncherError(XSTS_ERRORS.get(code, f"Logowanie do Xbox nie powiodło się (kod {code})."))
    account = ms.authenticate_with_minecraft(xbl["DisplayClaims"]["xui"][0]["uhs"], xsts["Token"])
    if "access_token" not in account:
        raise LauncherError(
            "Usługi Minecraft odrzuciły ten launcher. Aplikacja Azure prawdopodobnie nie została jeszcze "
            "zatwierdzona (https://aka.ms/mce-reviewappid)."
        )
    profile = ms.get_profile(account["access_token"])
    if "id" not in profile:
        raise LauncherError("To konto nie ma Minecraft: Java Edition (albo nie ma jeszcze nazwy gracza).")
    return {"name": profile["name"], "uuid": profile["id"], "token": account["access_token"]}


class Auth:
    def __init__(self, client_id: str, port: int, token_path: Path):
        self.client_id = client_id
        self.port = port
        self.redirect_uri = f"http://localhost:{port}/callback"
        self.token_path = token_path

    def _finish(self, token: dict) -> dict:
        session = _minecraft_session(token)
        save_token(self.token_path, token["refresh_token"])
        return session

    def login(self) -> dict:
        if self.client_id.startswith("PUT-"):
            raise LauncherError("Nie ustawiono Client ID w launcher_config.json.")
        url, state, verifier = ms.get_secure_login_data(self.client_id, self.redirect_uri)
        code = _wait_for_code(self.port, state, url + "&prompt=select_account")
        token = ms.get_authorization_token(self.client_id, None, self.redirect_uri, code, verifier)
        if "access_token" not in token:
            raise LauncherError(f"Logowanie Microsoft nie powiodło się: {token.get('error', 'nieznany błąd')}")
        return self._finish(token)

    def refresh(self) -> dict | None:
        """Silent login. Returns None if the player has to sign in again."""
        saved = load_token(self.token_path)
        if not saved:
            return None
        token = ms.refresh_authorization_token(self.client_id, None, None, saved)
        if "access_token" not in token:
            if token.get("error") == "invalid_grant":
                self.logout()
                return None
            raise LauncherError(f"Logowanie Microsoft nie powiodło się: {token.get('error', 'nieznany błąd')}")
        return self._finish(token)

    def logout(self) -> None:
        self.token_path.unlink(missing_ok=True)
