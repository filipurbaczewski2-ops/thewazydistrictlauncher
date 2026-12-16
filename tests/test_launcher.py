import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import auth, game, modpack, updater  # noqa: E402
from core.common import LauncherError, check_neoforge, require_https, sha256_file  # noqa: E402


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.game = self.tmp / "game"
        self.game.mkdir()

    def pack(self, version, files, **extra):
        source = self.tmp / f"{version}.zip"
        with zipfile.ZipFile(source, "w") as z:
            for name, text in files.items():
                z.writestr(name, text)
        return {"version": version, "url": str(source), "sha256": sha256_file(source), **extra}

    def sync(self, pack, **kw):
        with mock.patch.object(modpack, "download", lambda url, dest, *a: shutil.copyfile(url, dest)):
            modpack.sync(pack, self.game, **kw)

    def read(self, name):
        return (self.game / name).read_text()

    def test_install_update_and_player_files(self):
        self.sync(self.pack("1", {"mods/a.jar": "a", "mods/b.jar": "b", "config/x.toml": "1", "options.txt": "def"}))
        (self.game / "options.txt").write_text("mine")
        (self.game / "mods/extra.jar").write_text("e")
        (self.game / "saves").mkdir()
        (self.game / "saves/world").write_text("w")
        self.sync(self.pack("2", {"mods/a.jar": "a2", "config/x.toml": "2", "options.txt": "def2"}))
        self.assertEqual(self.read("mods/a.jar"), "a2")
        self.assertFalse((self.game / "mods/b.jar").exists())
        self.assertEqual(self.read("config/x.toml"), "2")
        self.assertEqual(self.read("options.txt"), "mine")
        self.assertEqual(self.read("mods-disabled/extra.jar"), "e")
        self.assertEqual(self.read("saves/world"), "w")

    def test_unchanged_pack_keeps_config_edits_and_repairs_mods(self):
        pack = self.pack("1", {"mods/a.jar": "a", "config/x.toml": "1"})
        self.sync(pack)
        (self.game / "config/x.toml").write_text("edited")
        self.sync(pack)
        self.assertEqual(self.read("config/x.toml"), "edited")
        (self.game / "mods/a.jar").unlink()
        self.sync(pack)
        self.assertEqual(self.read("mods/a.jar"), "a")

    def test_wrapper_folder_and_disallowed_locations(self):
        self.sync(self.pack("1", {"MyPack/mods/a.jar": "a", "MyPack/libraries/evil.jar": "x"}))
        self.assertEqual(self.read("mods/a.jar"), "a")
        self.assertFalse((self.game / "libraries").exists())

    def test_zip_slip_rejected(self):
        with self.assertRaises(LauncherError):
            self.sync(self.pack("1", {"mods/a.jar": "a", "mods/../../evil": "x"}))
        self.assertFalse((self.tmp / "evil").exists())


class OtherTests(unittest.TestCase):
    def test_only_26_3_neoforge(self):
        self.assertEqual(check_neoforge("26.3.0.119"), "26.3.0.119")
        for wrong in ("21.1.200", "26.4.0.1-beta", "26.3.0.119/../x"):
            with self.assertRaises(LauncherError):
                check_neoforge(wrong)

    def test_install_order_and_resume(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "versions/neoforge-26.3.0.119").mkdir(parents=True)
            with mock.patch.object(game.install, "install_minecraft_version") as vanilla, \
                 mock.patch.object(game, "_java_for", return_value="java"), \
                 mock.patch.object(game.Neoforge, "install") as neoforge:
                for _ in range(2):
                    version = game.ensure_installed({}, root, lambda t: None, lambda *a: None)
            self.assertEqual(version, "neoforge-26.3.0.119")
            self.assertEqual(neoforge.call_count, 1)
            self.assertEqual(vanilla.call_args_list[0].args[0], "26.3")

    def test_versions_and_https(self):
        self.assertTrue(updater.is_newer("1.10.0", "1.9.0"))
        self.assertFalse(updater.is_newer("1.0.0", "1.0.0"))
        with self.assertRaises(LauncherError):
            require_https("http://example.com")

    def test_exe_swap(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "Launcher.exe"
            exe.write_text("old")
            with mock.patch.object(updater, "download", lambda u, dest, *a: dest.write_text("new")):
                updater.apply_update({"url": "u", "sha256": "s"}, exe)
            self.assertEqual(exe.read_text(), "new")
            self.assertEqual(Path(f"{exe}.old").read_text(), "old")

    def test_login_callback_checks_state(self):
        def browser(_url):
            def hit():
                for query in ("code=bad&state=wrong", "code=good&state=s1"):
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:53999/callback?{query}").read()
                    except OSError:
                        pass
            threading.Thread(target=hit).start()

        with mock.patch.object(auth.webbrowser, "open", browser):
            self.assertEqual(auth._wait_for_code(53999, "s1", "x", timeout=10), "good")

    def test_token_roundtrip_and_xbox_error(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t"
            auth.save_token(path, "secret")
            self.assertEqual(auth.load_token(path), "secret")
        with mock.patch.object(auth.ms, "authenticate_with_xbl", lambda t: {"Token": "a"}), \
             mock.patch.object(auth.ms, "authenticate_with_xsts", lambda t: {"XErr": 2148916233}):
            with self.assertRaisesRegex(LauncherError, "nie ma profilu Xbox"):
                auth._minecraft_session({"access_token": "x"})


if __name__ == "__main__":
    unittest.main()
