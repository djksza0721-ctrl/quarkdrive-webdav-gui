"""Starlette ASGI backend: REST API, SSE real-time hub, auto-login & watchdog."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import secrets
import webbrowser
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.datastructures import Headers
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .config import (
    BASE_DIR,
    AppConfig,
    VaultSecrets,
    get_windows_autostart,
    load_config,
    load_vault,
    mask_cookie,
    save_config,
    save_vault,
    set_windows_autostart,
)
from .drive_mount import (
    RcloneMountManager,
    get_drive_letters_info,
    get_webclient_diagnostics,
    mount_windows_drive,
    matches_webclient,
    open_drive_in_explorer,
    repair_webclient_elevated,
    unmount_windows_drive,
)
from .edge_login import EdgeLoginManager, find_browser_executable
from .quark_api import QuarkAccountStatus, verify_quark_cookie
from .webdav_runner import WebDAVRunner, get_lan_ip

FRONTEND_DIR = BASE_DIR / "frontend"


class LocalOnly:
    """Only accept the loopback UI host and same-origin browser actions."""

    def __init__(self, app):
        self.app = app
        self.actions = asyncio.Lock()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        port = scope["server"][1]
        host = "127.0.0.1" + (f":{port}" if port != 80 else "")
        post = scope["method"] == "POST"
        if (headers.get("host") != host
                or headers.get("origin", "http://" + host) != "http://" + host
                or headers.get("sec-fetch-site") == "cross-site"
                or (post and headers.get("x-quark-gui") != "1")):
            return await JSONResponse({"ok": False, "message": "请从本机管理窗口操作"}, 403)(scope, receive, send)

        async def secure_send(message):
            if message["type"] == "http.response.start":
                message["headers"].extend([
                    (b"x-frame-options", b"DENY"), (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"content-security-policy", b"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https:; frame-ancestors 'none'; base-uri 'none'"),
                ])
                if scope["path"].startswith("/api/"):
                    message["headers"].append((b"cache-control", b"no-store"))
            await send(message)

        if post:
            async with self.actions:
                return await self.app(scope, receive, secure_send)
        return await self.app(scope, receive, secure_send)


def validated_config(config: AppConfig, body: dict, ui_port: int) -> AppConfig:
    ranges = {
        "port": (1, 65535), "cookie_check_interval_min": (5, 1440),
        "chunk_cache_mb": (16, 4096), "read_buffer_mb": (1, 256),
        "upload_buffer_mb": (1, 256), "cache_size": (100, 50000),
        "cache_ttl": (10, 86400), "upload_wait_timeout": (0, 3600),
        "refresh_cache_secs_interval": (30, 86400),
    }
    choices = {"host": ("127.0.0.1", "0.0.0.0"), "theme": ("dark", "light"),
               "mount_mode": ("winfsp", "webclient"), "preferred_login_tab": ("qr", "phone")}
    updated = replace(config)
    for key, val in body.items():
        if key == "windows_autostart" and type(val) is bool:
            continue
        if key not in AppConfig.__dataclass_fields__ or key == "ui_port" or type(val) is not type(getattr(config, key)):
            raise ValueError(f"不支持的参数或类型：{key}")
        if key in ranges and not ranges[key][0] <= val <= ranges[key][1]:
            raise ValueError(f"{key} 必须在 {ranges[key][0]} 到 {ranges[key][1]} 之间")
        if key in choices and val not in choices[key]:
            raise ValueError(f"无效的选项：{key}")
        if key == "drive_letter" and not re.fullmatch("[A-Z]:", val):
            raise ValueError("盘符格式错误")
        if key == "exe_path" and (Path(val).name.lower() != "quarkdrive-webdav.exe" or not Path(val).is_file()):
            raise ValueError("请指定有效的 quarkdrive-webdav.exe")
        if key == "root" and not val.startswith("/"):
            raise ValueError("根目录必须以 / 开头")
        setattr(updated, key, val)
    if updated.port in (ui_port, updated.ui_port):
        raise ValueError("WebDAV 端口不能和管理界面端口相同")
    return updated


class AppController:
    """Central state coordinator for QuarkDrive WebDAV GUI."""

    def __init__(self) -> None:
        self.config: AppConfig = load_config()
        self.secrets: VaultSecrets = load_vault()
        self.account_status: QuarkAccountStatus = QuarkAccountStatus(valid=False, message="未检测")
        self.account_checked_at: str = ""
        self._sse_clients: set[asyncio.Queue] = set()
        self._login_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._startup_task: asyncio.Task | None = None
        self.shutdown_event: asyncio.Event = asyncio.Event()
        self._quit_callback: Any = None
        self._drive_lock = asyncio.Lock()
        self._webclient: tuple[str, int] | None = None
        self._recovering = False
        self._epoch = 0
        self._login_complete = False

        self.runner = WebDAVRunner(event_cb=self._on_runner_event)
        self.login_mgr = EdgeLoginManager(log_cb=self._on_login_log)
        self._loop: asyncio.AbstractEventLoop | None = None
        self.rclone_mounter = RcloneMountManager(log_cb=self._on_rclone_log)

        if self.secrets.last_account_info:
            info = self.secrets.last_account_info
            self.account_status = QuarkAccountStatus(
                valid=False,
                message="待验证（缓存信息）",
                nickname=str(info.get("nickname") or ""),
                avatar_url=str(info.get("avatar_url") or ""),
                member_type=str(info.get("member_type") or ""),
                used_bytes=int(info.get("used_bytes") or 0),
                total_bytes=int(info.get("total_bytes") or 0),
                exp_at=int(info.get("exp_at") or 0),
            )

    def set_quit_callback(self, cb: Any) -> None:
        self._quit_callback = cb

    async def _on_login_log(self, level: str, msg: str) -> None:
        await self.runner.append_log("login", level, msg)

    def _on_rclone_log(self, level: str, msg: str) -> None:
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.runner.append_log("drive", level, msg), self._loop)

    async def _on_runner_event(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "log":
            await self.broadcast(payload)
        elif payload.get("type") == "status_changed":
            await self.broadcast_state()
        elif payload.get("type") == "webdav_panic" and not self._recovering and not self.shutdown_event.is_set():
            self._recovering = True
            asyncio.create_task(self._recover_from_webdav_panic())

    async def _recover_from_webdav_panic(self) -> None:
        await self.runner.append_log("system", "warn", "检测到 WebDAV 内核线程异常 panic，正在自动重启恢复服务...")
        try:
            ok, msg = await self.reload_service()
        finally:
            self._recovering = False
        await self.runner.append_log("system", "info" if ok else "error", f"自动恢复结果：{msg}")
        await self.broadcast_toast("warn" if ok else "error", f"WebDAV 自动恢复结果：{msg}")
        await self.broadcast_state()

    async def broadcast(self, message: dict[str, Any]) -> None:
        payload = f"data: {json.dumps(message, ensure_ascii=False)}\n\n"
        for q in list(self._sse_clients):
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(payload)
            except Exception:
                self._sse_clients.discard(q)

    async def broadcast_toast(self, level: str, text: str) -> None:
        await self.broadcast({"type": "toast", "level": level, "text": text})

    async def broadcast_state(self) -> None:
        await self.broadcast({"type": "state", "data": self.get_state_snapshot()})

    def get_state_snapshot(self) -> dict[str, Any]:
        cfg = self.config
        sec = self.secrets
        browser = find_browser_executable()
        drive_info = get_drive_letters_info()
        webclient_diag = get_webclient_diagnostics()
        lan_ip = get_lan_ip()

        active = self.runner.active_config if self.runner.is_running else None
        live = active or cfg
        target_drive = self.rclone_mounter.mounted_drive or (self._webclient[0] if self._webclient else cfg.drive_letter.upper())
        if len(target_drive) == 1:
            target_drive += ":"
        mounted_remote = ""
        active_mount_mode = ""
        if self.rclone_mounter.mounted_drive == target_drive:
            mounted_remote = self.rclone_mounter.remote_url
            active_mount_mode = "winfsp"
        else:
            for nd in drive_info.get("network_drives", []):
                if (self._webclient and nd.get("drive") == target_drive
                        and matches_webclient(nd.get("remote", ""), self._webclient[1])):
                    mounted_remote = nd.get("remote", "")
                    active_mount_mode = "webclient"
                    break

        cfg_dict = asdict(cfg)
        cfg_dict["windows_autostart"] = get_windows_autostart()

        return {
            "config": cfg_dict,
            "credentials": {
                "has_cookie": bool(sec.quark_cookie.strip()),
                "cookie_masked": mask_cookie(sec.quark_cookie),
                "quark_account": sec.quark_account,
                "has_quark_password": bool(sec.quark_password),
                "webdav_auth_user": sec.webdav_auth_user,
                "has_webdav_auth_password": bool(sec.webdav_auth_password),
                "webdav_auth_enabled": cfg.webdav_auth_enabled,
            },
            "account": {
                **self.account_status.to_dict(),
                "checked_at": self.account_checked_at,
            },
            "webdav": {
                "running": self.runner.is_running,
                "pid": self.runner.pid,
                "started_at": self.runner.started_at,
                "last_error": self.runner.last_error,
                "host": live.host,
                "read_only": live.read_only,
                "port": live.port,
                "local_url": f"http://127.0.0.1:{live.port}",
                "lan_url": f"http://{lan_ip}:{live.port}" if live.host == "0.0.0.0" else "未开启局域网访问",
                "exe_exists": Path(cfg.exe_path).is_file(),
            },
            "login": {
                "in_progress": self.login_mgr.is_logging_in or bool(self._login_task and not self._login_task.done() and not self._login_complete),
                "browser_found": browser is not None,
                "browser_path": str(browser) if browser else "",
            },
            "drive": {
                **drive_info,
                "webclient": webclient_diag,
                "target_drive": target_drive,
                "target_mounted": bool(mounted_remote),
                "target_remote": mounted_remote,
                "active_mount_mode": active_mount_mode,
                "rclone_mounted_drive": self.rclone_mounter.mounted_drive,
            },
        }

    async def verify_saved_cookie(self) -> QuarkAccountStatus:
        epoch = self._epoch
        status = await verify_quark_cookie(self.secrets.quark_cookie)
        if epoch != self._epoch:
            return QuarkAccountStatus(valid=False, message="登录会话已更改")
        self.account_status = status
        self.account_checked_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if status.valid:
            self.secrets.last_account_info = status.to_dict()
            save_vault(self.secrets)
        await self.broadcast_state()
        return status

    async def ensure_valid_cookie_or_refresh(self) -> tuple[bool, str]:
        epoch = self._epoch
        if self.secrets.quark_cookie.strip():
            status = await self.verify_saved_cookie()
            if epoch != self._epoch:
                return False, "登录会话已更改"
            if status.valid:
                return True, f"Cookie 有效（{status.nickname}）"
            await self.runner.append_log("system", "warn", f"已保存的 Cookie 校验未通过：{status.message}")

        if self.config.auto_refresh_cookie and self.secrets.quark_cookie.strip():
            cookie_str, refreshed_status = await self.login_mgr.refresh_cookie_silently()
            if epoch != self._epoch:
                return False, "登录会话已更改"
            if cookie_str and refreshed_status and refreshed_status.valid:
                self.secrets.quark_cookie = cookie_str
                self.secrets.last_account_info = refreshed_status.to_dict()
                save_vault(self.secrets)
                self.account_status = refreshed_status
                self.account_checked_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                await self.broadcast_state()
                return True, f"已通过持久化会话静默刷新 Cookie（{refreshed_status.nickname}）"

        return False, "Cookie 无效或已过期，请点击“弹出登录并挂载”完成登录"

    async def mount_configured_drive(self, drive_letter: str | None = None, mode: str | None = None) -> tuple[bool, str]:
        async with self._drive_lock:
            letter = (drive_letter or self.config.drive_letter).strip().upper()
            if len(letter) == 1:
                letter += ":"
            mode = mode or self.config.mount_mode
            if not re.fullmatch("[A-Z]:", letter) or mode not in ("winfsp", "webclient"):
                return False, "无效的盘符或挂载方式"
            cfg, sec = self.runner.active_config, self.runner.active_secrets
            if not self.runner.is_running or not cfg or not sec or self.shutdown_event.is_set():
                return False, "请先启动 WebDAV"
            if self.rclone_mounter.is_running or self._webclient:
                return False, "请先卸载当前磁盘再更换盘符或挂载方式"
            mount = self.rclone_mounter.mount if mode == "winfsp" else mount_windows_drive
            options = {"cache_id": sec.cache_id, "read_only": cfg.read_only} if mode == "winfsp" else {}
            ok, msg = await asyncio.to_thread(mount, letter, cfg.port, cfg.webdav_auth_enabled,
                                              sec.webdav_auth_user, sec.webdav_auth_password, **options)
            if ok:
                if mode == "webclient":
                    self._webclient = (letter, cfg.port)
                self.config.drive_letter, self.config.mount_mode = letter, mode
                save_config(self.config)
            return ok, msg

    async def unmount_configured_drive(self, drive_letter: str | None = None) -> tuple[bool, str]:
        async with self._drive_lock:
            if self.rclone_mounter.is_running:
                if drive_letter and drive_letter != self.rclone_mounter.mounted_drive:
                    return False, "该盘符不属于本服务"
                return await asyncio.to_thread(self.rclone_mounter.unmount)
            if self._webclient and (not drive_letter or drive_letter == self._webclient[0]):
                result = await asyncio.to_thread(unmount_windows_drive, *self._webclient)
                if result[0]:
                    self._webclient = None
                return result
            return (False, "该盘符不属于本服务") if drive_letter else (True, "没有活动映射")

    async def stop_service(self) -> tuple[bool, str]:
        ok, msg = await self.unmount_configured_drive()
        if not ok:
            return False, msg
        return await self.runner.stop()

    async def reload_service(self) -> tuple[bool, str]:
        remount = self.config.auto_mount_drive or self.rclone_mounter.is_running or bool(self._webclient)
        ok, msg = await self.stop_service()
        if not ok or self.shutdown_event.is_set():
            return False, msg
        ok, msg = await self.runner.start(self.config, self.secrets)
        if ok and remount:
            mounted, details = await self.mount_configured_drive()
            await self.runner.append_log("drive", "info" if mounted else "warn", details)
            return mounted, f"{msg}；{details}"
        return ok, msg

    async def start_webdav_flow(self, auto_mount_if_enabled: bool = True) -> tuple[bool, str]:
        ok, msg = await self.ensure_valid_cookie_or_refresh()
        if not ok:
            return False, msg

        if self.shutdown_event.is_set():
            return False, "程序正在退出"
        started, start_msg = await self.runner.start(self.config, self.secrets)
        if not started:
            return False, start_msg

        if auto_mount_if_enabled and self.config.auto_mount_drive:
            m_ok, m_msg = await self.mount_configured_drive()
            await self.runner.append_log("drive", "info" if m_ok else "warn", m_msg)
            await self.broadcast_state()
            return m_ok, f"{start_msg}；{m_msg}"

        return True, start_msg

    async def run_popup_login_and_mount(self, auto_start: bool = True) -> None:
        try:
            await self._popup_flow(auto_start)
        except Exception as exc:
            await self.broadcast_toast("error", f"登录失败：{exc}")
        finally:
            self._login_task = None
            await self.broadcast_state()

    async def _popup_flow(self, auto_start: bool) -> None:
        await self.broadcast_state()
        cookie_str, status, message = await self.login_mgr.interactive_login(
            account=self.secrets.quark_account,
            password=self.secrets.quark_password,
            auto_fill=self.config.auto_fill_login,
            preferred_tab=self.config.preferred_login_tab,
        )
        if cookie_str and status and status.valid:
            self._login_complete = True
            self._epoch += 1
            self.secrets.cache_id = secrets.token_hex(12)
            self.secrets.quark_cookie = cookie_str
            self.secrets.last_account_info = status.to_dict()
            save_vault(self.secrets)
            self.account_status = status
            self.account_checked_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            await self.broadcast_toast("success", f"登录成功：{status.nickname}")
            await self.broadcast_state()

            if auto_start:
                ok, msg = await self.reload_service()
                await self.broadcast_toast("success" if ok else "error", msg)
        else:
            await self.runner.append_log("login", "warn", message)
            await self.broadcast_toast("warn", message)

        await self.broadcast_state()

    async def _startup_auto_flow(self) -> None:
        await asyncio.sleep(0.8)
        await self.runner.append_log("system", "info", "夸克 WebDAV 管理器已启动")
        if self.config.auto_login_on_start:
            if self.secrets.quark_cookie.strip():
                await self.runner.append_log("system", "info", "检测到已开启“启动自动登录并挂载”，正在校验登录状态...")
                ok, msg = await self.start_webdav_flow(auto_mount_if_enabled=True)
                if ok:
                    await self.broadcast_toast("success", f"自动挂载完成：{msg}")
                else:
                    await self.runner.append_log("system", "warn", f"自动挂载未完成：{msg}")
        elif self.secrets.quark_cookie.strip():
            await self.verify_saved_cookie()

    async def _cookie_watchdog_loop(self) -> None:
        while not self.shutdown_event.is_set():
            interval_sec = max(5, int(self.config.cookie_check_interval_min or 30)) * 60
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=interval_sec)
                break
            except asyncio.TimeoutError:
                pass

            if not self.config.auto_refresh_cookie or not self.runner.is_running:
                continue

            epoch = self._epoch
            status = await verify_quark_cookie(self.secrets.quark_cookie)
            if epoch != self._epoch or not self.runner.is_running:
                continue
            self.account_status = status
            self.account_checked_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if status.valid:
                self.secrets.last_account_info = status.to_dict()
                save_vault(self.secrets)
                await self.broadcast_state()
                continue

            await self.runner.append_log("system", "warn", "后台巡检发现 Cookie 已失效，正在尝试静默续期...")
            cookie_str, refreshed = await self.login_mgr.refresh_cookie_silently()
            if epoch != self._epoch or not self.runner.is_running:
                continue
            if cookie_str and refreshed and refreshed.valid:
                self.secrets.quark_cookie = cookie_str
                self.secrets.last_account_info = refreshed.to_dict()
                save_vault(self.secrets)
                self.account_status = refreshed
                self.account_checked_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                ok, msg = await self.reload_service()
                await self.runner.append_log("system", "info" if ok else "error", f"静默续期后重载服务：{msg}")
                await self.broadcast_state()
            else:
                await self.broadcast_toast("warn", "夸克 Cookie 已失效且静默续期失败，请重新点击登录")
                await self.broadcast_state()

    async def start_background_tasks(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._startup_task = asyncio.create_task(self._startup_auto_flow())
        self._watchdog_task = asyncio.create_task(self._cookie_watchdog_loop())

    def request_shutdown(self) -> None:
        self.shutdown_event.set()
        for queue in list(self._sse_clients):
            if not queue.full():
                queue.put_nowait(": closing\n\n")

    async def cancel_popup(self) -> None:
        task = self._login_task
        if task and not task.done():
            if not self._login_complete:
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._login_task = None
        await self.login_mgr.cancel_login()

    async def shutdown(self) -> None:
        self.request_shutdown()
        for task in (self._startup_task, self._watchdog_task):
            if task and not task.done():
                task.cancel()
        await self.cancel_popup()
        await self.stop_service()


def create_app(controller: AppController | None = None) -> tuple[Starlette, AppController]:
    ctrl = controller or AppController()

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        await ctrl.start_background_tasks()
        try:
            yield
        finally:
            await ctrl.shutdown()

    async def index(_req: Request):
        return FileResponse(FRONTEND_DIR / "index.html")

    async def health(_req: Request):
        return JSONResponse({"app": "quarkdrive-webdav-gui"})

    async def api_state(_req: Request):
        return JSONResponse(ctrl.get_state_snapshot())

    async def api_logs(_req: Request):
        return JSONResponse({"logs": ctrl.runner.get_logs()})

    async def api_logs_clear(_req: Request):
        ctrl.runner.clear_logs()
        return JSONResponse({"ok": True})

    async def api_login_popup(req: Request):
        body = {}
        try:
            body = await req.json()
        except Exception:
            pass
        if ctrl.login_mgr.is_logging_in or (ctrl._login_task and not ctrl._login_task.done()):
            return JSONResponse({"ok": False, "message": "登录窗口已打开，请直接在弹窗中完成登录"}, status_code=409)
        auto_start = bool(body.get("auto_start", True))
        ctrl._login_complete = False
        ctrl._login_task = asyncio.create_task(ctrl.run_popup_login_and_mount(auto_start=auto_start))
        return JSONResponse({"ok": True, "message": "正在弹出夸克登录窗口..."})

    async def api_login_cancel(_req: Request):
        await ctrl.cancel_popup()
        await ctrl.broadcast_state()
        return JSONResponse({"ok": True, "message": "已取消登录"})

    async def api_login_verify(_req: Request):
        status = await ctrl.verify_saved_cookie()
        return JSONResponse({"ok": status.valid, "account": status.to_dict(), "message": status.message})

    async def api_login_refresh(_req: Request):
        epoch = ctrl._epoch
        cookie_str, status = await ctrl.login_mgr.refresh_cookie_silently()
        if epoch != ctrl._epoch:
            return JSONResponse({"ok": False, "message": "登录会话已改变，已忽略本次刷新"}, status_code=409)
        if cookie_str and status and status.valid:
            changed = cookie_str != ctrl.secrets.quark_cookie
            ctrl.secrets.quark_cookie = cookie_str
            ctrl.secrets.last_account_info = status.to_dict()
            save_vault(ctrl.secrets)
            ctrl.account_status = status
            ctrl.account_checked_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            restart_msg = ""
            if ctrl.runner.is_running and changed:
                ok, restart_msg = await ctrl.reload_service()
                if not ok:
                    await ctrl.broadcast_state()
                    return JSONResponse({"ok": False, "message": restart_msg}, status_code=409)
            await ctrl.broadcast_state()
            return JSONResponse(
                {
                    "ok": True,
                    "refreshed": changed,
                    "message": ("已更新浏览器会话" if changed else "浏览器会话仍有效，无需重启") + (f"，{restart_msg}" if restart_msg else ""),
                    "account": status.to_dict(),
                }
            )
        if ctrl.secrets.quark_cookie and (await ctrl.verify_saved_cookie()).valid:
            return JSONResponse({
                "ok": False, "refreshed": False, "session_valid": True,
                "message": "浏览器未能续期。已在线确认当前登录仍有效，原有挂载未中断。",
            }, status_code=409)
        return JSONResponse(
            {"ok": False, "message": "未能验证当前会话或完成续期，请检查网络或重新登录"},
            status_code=400,
        )

    async def api_login_logout(_req: Request):
        ctrl._epoch += 1
        if ctrl._startup_task and not ctrl._startup_task.done():
            ctrl._startup_task.cancel()
            await asyncio.gather(ctrl._startup_task, return_exceptions=True)
        await ctrl.cancel_popup()
        stopped, details = await ctrl.stop_service()
        if not stopped:
            return JSONResponse({"ok": False, "message": details}, status_code=409)
        ctrl.secrets.cache_id = secrets.token_hex(12)
        ctrl.secrets.quark_cookie = ""
        ctrl.secrets.last_account_info = None
        save_vault(ctrl.secrets)
        ctrl.account_checked_at = ""
        ctrl.account_status = QuarkAccountStatus(valid=False, message="已退出登录")
        ok, msg = await ctrl.login_mgr.clear_browser_session()
        await ctrl.runner.append_log("login", "info", f"已退出当前夸克账号：{msg}")
        await ctrl.broadcast_state()
        return JSONResponse({"ok": ok, "message": "已退出登录并清除持久化会话，可重新登录切换账号" if ok else msg}, status_code=200 if ok else 409)

    async def api_cookie_manual(req: Request):
        body = await req.json()
        cookie = str(body.get("cookie") or "").strip()
        auto_start = bool(body.get("auto_start", False))
        if not cookie:
            return JSONResponse({"ok": False, "message": "Cookie 不能为空"}, status_code=400)
        status = await verify_quark_cookie(cookie)
        if not status.valid:
            return JSONResponse({"ok": False, "message": f"Cookie 校验失败：{status.message}"}, status_code=400)
        ctrl._epoch += 1
        ctrl.secrets.cache_id = secrets.token_hex(12)
        ctrl.secrets.quark_cookie = cookie
        ctrl.secrets.last_account_info = status.to_dict()
        save_vault(ctrl.secrets)
        ctrl.account_status = status
        ctrl.account_checked_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        await ctrl.runner.append_log("login", "info", f"手动导入 Cookie 成功（账号：{status.nickname}）")
        msg = f"Cookie 有效（{status.nickname}），已加密保存"
        if auto_start:
            ok, s_msg = await ctrl.reload_service()
            msg = f"{msg}；{s_msg}"
            if not ok:
                await ctrl.broadcast_state()
                return JSONResponse({"ok": False, "message": msg}, status_code=409)
        await ctrl.broadcast_state()
        return JSONResponse({"ok": True, "message": msg})

    async def api_webdav_start(_req: Request):
        ok, msg = await ctrl.start_webdav_flow(auto_mount_if_enabled=True)
        await ctrl.broadcast_state()
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    async def api_webdav_stop(_req: Request):
        ok, msg = await ctrl.stop_service()
        await ctrl.broadcast_state()
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 409)

    async def api_webdav_restart(_req: Request):
        ok, msg = await ctrl.ensure_valid_cookie_or_refresh()
        if not ok:
            return JSONResponse({"ok": False, "message": msg}, status_code=400)
        ok, msg = await ctrl.reload_service()
        await ctrl.broadcast_state()
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    async def api_drive_mount(req: Request):
        body = {}
        try:
            body = await req.json()
        except Exception:
            pass
        letter = str(body.get("drive_letter") or ctrl.config.drive_letter or "Q:").upper()
        mode = str(body.get("mount_mode") or ctrl.config.mount_mode or "winfsp").lower()
        if not ctrl.runner.is_running:
            return JSONResponse({"ok": False, "message": "请先启动 WebDAV 服务，再映射本地磁盘"}, status_code=400)
        ok, msg = await ctrl.mount_configured_drive(letter, mode)
        await ctrl.runner.append_log("drive", "info" if ok else "error", msg)
        await ctrl.broadcast_state()
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    async def api_drive_unmount(req: Request):
        body = {}
        try:
            body = await req.json()
        except Exception:
            pass
        letter = str(body.get("drive_letter") or ctrl.config.drive_letter or "Q:").upper()
        ok, msg = await ctrl.unmount_configured_drive(letter)
        await ctrl.runner.append_log("drive", "info" if ok else "warn", msg)
        await ctrl.broadcast_state()
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    async def api_drive_open(req: Request):
        body = {}
        try:
            body = await req.json()
        except Exception:
            pass
        letter = str(body.get("drive_letter") or ctrl.config.drive_letter or "Q:").upper()
        if letter != ctrl.rclone_mounter.mounted_drive and not (ctrl._webclient and letter == ctrl._webclient[0]):
            return JSONResponse({"ok": False, "message": "没有对应的本机映射"}, status_code=400)
        ok, msg = await asyncio.to_thread(open_drive_in_explorer, letter)
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    async def api_drive_repair(_req: Request):
        ok, msg = await asyncio.to_thread(repair_webclient_elevated)
        await ctrl.runner.append_log("drive", "info" if ok else "warn", msg)
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    async def api_save_config(req: Request):
        body = await req.json()
        try:
            updated = validated_config(ctrl.config, body, req.scope["server"][1])
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)
        autostart_msg = ""
        if "windows_autostart" in body:
            ok_as, autostart_msg = set_windows_autostart(bool(body["windows_autostart"]))
            if not ok_as:
                return JSONResponse({"ok": False, "message": autostart_msg}, status_code=400)

        save_config(updated)
        ctrl.config = updated
        await ctrl.runner.append_log("system", "info", "已保存配置" + (f"（{autostart_msg}）" if autostart_msg else ""))
        await ctrl.broadcast_state()
        return JSONResponse({"ok": True, "message": autostart_msg or "配置已保存"})

    async def api_save_credentials(req: Request):
        body = await req.json()
        if body.get("webdav_auth_enabled", ctrl.config.webdav_auth_enabled) and not (
            str(body.get("webdav_auth_user", ctrl.secrets.webdav_auth_user) or "").strip()
            and body.get("webdav_auth_password", ctrl.secrets.webdav_auth_password)
        ):
            return JSONResponse({"ok": False, "message": "启用认证时用户名和密码不能为空"}, status_code=400)
        if "quark_account" in body:
            ctrl.secrets.quark_account = str(body["quark_account"] or "").strip()
        if "quark_password" in body and body["quark_password"] is not None:
            ctrl.secrets.quark_password = str(body["quark_password"])
        if "webdav_auth_user" in body:
            ctrl.secrets.webdav_auth_user = str(body["webdav_auth_user"] or "").strip()
        if "webdav_auth_password" in body and body["webdav_auth_password"] is not None:
            ctrl.secrets.webdav_auth_password = str(body["webdav_auth_password"])
        if "webdav_auth_enabled" in body:
            ctrl.config.webdav_auth_enabled = bool(body["webdav_auth_enabled"])
            save_config(ctrl.config)

        save_vault(ctrl.secrets)
        await ctrl.runner.append_log("system", "info", "账号与密码凭据已通过 Windows DPAPI 加密保存")
        await ctrl.broadcast_state()
        return JSONResponse({"ok": True, "message": "凭据已加密保存（若 WebDAV 正在运行，重启服务后生效）"})

    async def api_reveal_credentials(req: Request):
        field = (await req.json()).get("field")
        if field not in ("quark_password", "webdav_auth_password"):
            return JSONResponse({"ok": False, "message": "无效字段"}, status_code=400)
        return JSONResponse({"ok": True, field: getattr(ctrl.secrets, field)})

    async def api_open_url(req: Request):
        body = await req.json()
        url = str(body.get("url") or "").strip()
        if url in (ctrl.get_state_snapshot()["webdav"]["local_url"], "https://pan.quark.cn/"):
            webbrowser.open(url)
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": False, "message": "不允许打开该地址"}, status_code=400)

    async def api_app_quit(_req: Request):
        await ctrl.runner.append_log("system", "info", "收到退出指令，正在安全关闭服务...")

        async def _delayed_exit():
            await asyncio.sleep(0.3)
            ctrl.request_shutdown()
            if ctrl._quit_callback:
                ctrl._quit_callback()
            else:
                await ctrl.shutdown()

        asyncio.create_task(_delayed_exit())
        return JSONResponse({"ok": True, "message": "正在退出..."})

    async def api_events(req: Request):
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=200)
        ctrl._sse_clients.add(queue)

        async def event_stream():
            try:
                init_payload = {
                    "type": "init",
                    "state": ctrl.get_state_snapshot(),
                    "logs": ctrl.runner.get_logs(),
                }
                yield f"data: {json.dumps(init_payload, ensure_ascii=False)}\n\n"
                while not ctrl.shutdown_event.is_set():
                    if await req.is_disconnected():
                        break
                    try:
                        chunk = await asyncio.wait_for(queue.get(), timeout=15.0)
                        yield chunk
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                ctrl._sse_clients.discard(queue)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    routes = [
        Route("/", index),
        Route("/api/health", health),
        Route("/api/state", api_state),
        Route("/api/events", api_events),
        Route("/api/logs", api_logs),
        Route("/api/logs/clear", api_logs_clear, methods=["POST"]),
        Route("/api/login/popup", api_login_popup, methods=["POST"]),
        Route("/api/login/cancel", api_login_cancel, methods=["POST"]),
        Route("/api/login/verify", api_login_verify, methods=["POST"]),
        Route("/api/login/refresh", api_login_refresh, methods=["POST"]),
        Route("/api/login/logout", api_login_logout, methods=["POST"]),
        Route("/api/cookie/manual", api_cookie_manual, methods=["POST"]),
        Route("/api/webdav/start", api_webdav_start, methods=["POST"]),
        Route("/api/webdav/stop", api_webdav_stop, methods=["POST"]),
        Route("/api/webdav/restart", api_webdav_restart, methods=["POST"]),
        Route("/api/drive/mount", api_drive_mount, methods=["POST"]),
        Route("/api/drive/unmount", api_drive_unmount, methods=["POST"]),
        Route("/api/drive/open", api_drive_open, methods=["POST"]),
        Route("/api/drive/repair-webclient", api_drive_repair, methods=["POST"]),
        Route("/api/config", api_save_config, methods=["POST"]),
        Route("/api/credentials", api_save_credentials, methods=["POST"]),
        Route("/api/credentials/reveal", api_reveal_credentials, methods=["POST"]),
        Route("/api/open-url", api_open_url, methods=["POST"]),
        Route("/api/app/quit", api_app_quit, methods=["POST"]),
        Mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static"),
    ]

    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(LocalOnly)
    return app, ctrl
