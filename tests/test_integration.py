"""Run with python -m unittest discover -s tests on Windows."""
import asyncio
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

temp = tempfile.TemporaryDirectory()
os.environ["QUARK_GUI_DATA_DIR"] = temp.name
from backend import config, drive_mount, server
from backend.edge_login import _trusted_login_page
from backend.webdav_runner import WebDAVRunner


class Integration(unittest.IsolatedAsyncioTestCase):
    def test_contract(self):
        html = Path("frontend/index.html").read_text(encoding="utf-8")
        js = Path("frontend/app.js").read_text(encoding="utf-8")
        ids = re.findall('id="([^"]+)"', html)
        self.assertEqual(len(set(ids)), len(ids))
        self.assertFalse(set(re.findall(r'\$\("([^"]+)"\)', js)) - set(ids))
        app, _ = server.create_app()
        paths = {r.path for r in app.routes}
        self.assertFalse(set(re.findall(r'"(/api/[^"]+)"', js)) - paths)

    def test_cli_flags(self):
        cfg = config.AppConfig(debug=True, no_trash=True, read_only=True, redirect=True,
                               prefer_http_download=True, skip_upload_same_size=True, upload_wait_timeout=0)
        vault = config.VaultSecrets(quark_cookie="dummy-cookie")
        args, env = WebDAVRunner().build_command_and_env(cfg, vault)
        self.assertNotIn(vault.quark_cookie, args)
        self.assertNotIn(vault.webdav_auth_password, args)
        self.assertEqual(args[args.index("--upload-wait-timeout")+1], "0")
        self.assertEqual(env["QUARK_COOKIE"], vault.quark_cookie)
        if Path(args[0]).exists():
            help_text = subprocess.check_output([args[0], "--help"]).decode("utf-8")
            for flag in args[1:]:
                if flag.startswith("-"):
                    self.assertIn(flag, help_text)

    def test_vault(self):
        value = config.VaultSecrets(quark_cookie="__puus=not-a-real-cookie")
        config.save_vault(value)
        self.assertEqual(config.load_vault(), value)
        self.assertNotIn(value.quark_cookie.encode(), config.VAULT_FILE.read_bytes())
        self.assertNotIn("not-a-real", config.mask_cookie(value.quark_cookie))

    def test_autofill_scope(self):
        self.assertTrue(_trusted_login_page("https://pan.quark.cn/"))
        self.assertFalse(_trusted_login_page("https://example.org/?q=quark.cn"))
        self.assertFalse(_trusted_login_page("http://pan.quark.cn/"))

    def test_config(self):
        cfg = config.AppConfig()
        for bad in [{"port": 18680}, {"port": 65536}, {"drive_letter": "*"}, {"read_only": "false"}]:
            with self.assertRaises(ValueError):
                server.validated_config(cfg, bad, 18680)
        updated = server.validated_config(cfg, {"upload_wait_timeout": 0}, 18680)
        self.assertEqual(updated.upload_wait_timeout, 0)
        self.assertEqual(cfg.upload_wait_timeout, 280)

    def test_foreign_drive(self):
        with patch.object(drive_mount.win32wnet, "WNetGetConnection", return_value=r"\\files\other"), \
             patch.object(drive_mount.win32wnet, "WNetCancelConnection2") as cancel:
            self.assertFalse(drive_mount.unmount_windows_drive("Q:", 8080)[0])
            cancel.assert_not_called()
        self.assertTrue(drive_mount.matches_webclient(r"\\127.0.0.1@8080\DavWWWRoot", 8080))

    async def test_popup_cancel(self):
        ctrl = server.AppController()
        ready = asyncio.Event()
        async def wait(**kwargs):
            ready.set()
            await asyncio.Event().wait()
        ctrl.login_mgr.interactive_login = wait
        ctrl._login_task = asyncio.create_task(ctrl.run_popup_login_and_mount())
        await ready.wait()
        self.assertTrue(ctrl.get_state_snapshot()["login"]["in_progress"])
        await ctrl.cancel_popup()
        self.assertFalse(ctrl.get_state_snapshot()["login"]["in_progress"])

    async def test_process_exits_during_start(self):
        runner = WebDAVRunner()
        cfg = config.AppConfig(exe_path=os.environ["COMSPEC"])
        async def fail(*args, **kwargs):
            return await original(os.environ["COMSPEC"], "/c", "exit 7", **kwargs)
        original = asyncio.create_subprocess_exec
        with patch.object(asyncio, "create_subprocess_exec", fail), \
             patch("backend.webdav_runner._is_port_open", return_value=False):
            ok, msg = await runner.start(cfg, config.VaultSecrets(quark_cookie="dummy"))
        self.assertFalse(ok)
        self.assertIn("7", msg)
        self.assertFalse(runner.is_running)

    async def test_active_settings(self):
        ctrl = server.AppController()
        with patch.object(ctrl.runner, "active_config", config.AppConfig(port=8111)), \
             patch.object(ctrl.runner, "active_secrets", config.VaultSecrets()), \
             patch.object(ctrl.runner, "_proc") as proc, \
             patch.object(ctrl.rclone_mounter, "mount", return_value=(False, "occupied")) as mount:
            proc.returncode = None
            ctrl.config.port = 8112
            self.assertEqual(ctrl.get_state_snapshot()["webdav"]["port"], 8111)
            old = ctrl.config.drive_letter
            self.assertFalse((await ctrl.mount_configured_drive("V:", "winfsp"))[0])
            self.assertEqual(mount.call_args.args[1], 8111)
            self.assertEqual(ctrl.config.drive_letter, old)

    def test_read_only_mount_command(self):
        from unittest.mock import Mock
        fake = Mock()
        fake.poll.return_value = None
        manager = drive_mount.RcloneMountManager()
        with patch.object(drive_mount, "find_rclone_executable", return_value=Path("rclone.exe")), \
             patch.object(drive_mount, "is_winfsp_installed", return_value=True), \
             patch.object(drive_mount, "_letter_free", return_value=True), \
             patch.object(drive_mount.threading, "Thread"), \
             patch.object(drive_mount.os.path, "exists", return_value=True), \
             patch.object(drive_mount.subprocess, "Popen", return_value=fake) as popen:
            ok, _ = manager.mount("V:", 8111, False, read_only=True)
            self.assertTrue(ok)
            args = popen.call_args.args[0]
            self.assertIn("--read-only", args)
            self.assertIn("--network-mode", args)
            self.assertEqual(args[args.index("--volname")+1], r"\\quark-v\夸克网盘")
            self.assertEqual(Path(args[args.index("--cache-dir")+1]).name, "ro")

    def test_root_probe_is_not_a_failed_mount(self):
        from types import SimpleNamespace
        messages = []
        manager = drive_mount.RcloneMountManager(lambda level, message: messages.append(level))
        manager._drain_stdout(SimpleNamespace(stdout=[
            b"ERROR : symlinks not supported without the --links flag: /\n",
            b"ERROR : failed to read file\n",
        ]))
        self.assertEqual(messages, ["info", "error"])

    async def test_refresh_failure_is_distinct_from_login_failure(self):
        from unittest.mock import AsyncMock
        ctrl = server.AppController()
        ctrl.secrets.quark_cookie = "local-test"
        ctrl.login_mgr.refresh_cookie_silently = AsyncMock(return_value=(None, None))
        ctrl.verify_saved_cookie = AsyncMock(return_value=server.QuarkAccountStatus(valid=True))
        ctrl.reload_service = AsyncMock()
        app, _ = server.create_app(ctrl)
        handler = next(r.endpoint for r in app.routes if r.path == "/api/login/refresh")
        result = await handler(None)
        self.assertEqual(result.status_code, 409)
        self.assertIn(b'"session_valid":true', result.body)
        ctrl.reload_service.assert_not_called()

    async def test_login_window_survives_browser_launcher_handoff(self):
        from unittest.mock import AsyncMock, Mock
        from backend import edge_login
        launcher = Mock()
        launcher.poll.return_value = 0
        with patch.object(edge_login, "_cdp_get_version", new_callable=AsyncMock) as check:
            check.return_value = {"webSocketDebuggerUrl": "original"}
            self.assertTrue(await edge_login._login_window_alive(launcher, None, 1234, "original"))
            check.return_value = {"webSocketDebuggerUrl": "different"}
            self.assertFalse(await edge_login._login_window_alive(launcher, None, 1234, "original"))
            check.return_value = None
            self.assertFalse(await edge_login._login_window_alive(launcher, None, 1234, "original"))

    def test_letter_free_checks_all_windows_layers(self):
        not_found = OSError()
        not_found.winerror = 2
        not_connected = OSError()
        not_connected.winerror = 2250
        with patch.object(drive_mount.win32api, "GetLogicalDriveStrings", return_value="C:\\\0D:\\\0"), \
             patch.object(drive_mount.win32file, "QueryDosDevice", side_effect=not_found), \
             patch.object(drive_mount.win32wnet, "WNetGetConnection", side_effect=not_connected):
            self.assertTrue(drive_mount._letter_free("Z:"))
            self.assertFalse(drive_mount._letter_free("C:"))
        with patch.object(drive_mount.win32api, "GetLogicalDriveStrings", return_value="C:\\\0"), \
             patch.object(drive_mount.win32file, "QueryDosDevice", return_value=r"\Device\WinFsp"):
            self.assertFalse(drive_mount._letter_free("Z:"))

    def test_unmount_uses_graceful_interrupt_and_confirms_removal(self):
        from unittest.mock import Mock
        fake = Mock()
        fake.poll.return_value = None
        fake.pid = 43210
        manager = drive_mount.RcloneMountManager()
        manager._proc = fake
        manager._job = object()
        manager._drive = "Z:"
        manager._remote_url = "WinFsp"
        with patch.object(drive_mount, "_interrupt_mount", return_value=True) as intr, \
             patch.object(drive_mount, "_confirm_removal", return_value=(True, "已卸载磁盘 Z:")) as confirm:
            ok, msg = manager.unmount()
        self.assertTrue(ok)
        self.assertIn("Z:", msg)
        intr.assert_called_once_with(fake)
        fake.wait.assert_called_once_with(timeout=8)
        confirm.assert_called_once_with("Z:", force_dos_cleanup=False)
        self.assertEqual(manager.mounted_drive, "")
        self.assertIsNone(manager._job)

    def test_mount_signal_refuses_foreign_process(self):
        from backend import mount_signal
        self.assertEqual(mount_signal.interrupt_child(os.getpid()), 1)
