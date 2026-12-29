"""Lifecycle manager for quarkdrive-webdav.exe with live log streaming."""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
import socket
from copy import copy
import subprocess
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

import psutil

from .config import AppConfig, VaultSecrets


def _is_port_open(host: str, port: int) -> bool:
    check_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((check_host, port)) == 0


def get_lan_ip() -> str:
    # Prefer real private LAN IPv4 addresses and skip virtual/TUN fake-IP ranges (e.g. 198.18.0.0/15, 169.254.x.x)
    try:
        candidates: list[tuple[int, str]] = []
        for if_name, addrs in psutil.net_if_addrs().items():
            lower_name = if_name.lower()
            is_virtual = any(k in lower_name for k in ("clash", "mihomo", "tun", "tap", "vpn", "vethernet", "wsl", "vmware", "virtualbox", "docker", "loopback"))
            for addr in addrs:
                if addr.family == socket.AF_INET:
                    ip = addr.address
                    if ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                        continue
                    score = 0
                    if ip.startswith("192.168."):
                        score = 30
                    elif ip.startswith("10."):
                        score = 20
                    elif ip.startswith("172."):
                        try:
                            second = int(ip.split(".")[1])
                            if 16 <= second <= 31:
                                score = 20
                        except Exception:
                            pass
                    if not is_virtual:
                        score += 10
                    if score > 0:
                        candidates.append((score, ip))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            return candidates[0][1]
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if not ip.startswith(("198.18.", "198.19.")):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


class WebDAVRunner:
    """Starts, monitors, and stops quarkdrive-webdav.exe cleanly."""

    def __init__(self, event_cb: Callable[[dict[str, Any]], Awaitable[None]] | None = None) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task | None = None
        self._wait_task: asyncio.Task | None = None
        self._started_at: float | None = None
        self._last_error: str = ""
        self._logs: deque[dict[str, str]] = deque(maxlen=600)
        self._event_cb = event_cb
        self._lock = asyncio.Lock()
        self.active_config: AppConfig | None = None
        self.active_secrets: VaultSecrets | None = None
        self._secret_patterns: list[str] = []

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self.is_running and self._proc else None

    @property
    def started_at(self) -> float | None:
        return self._started_at if self.is_running else None

    @property
    def last_error(self) -> str:
        return self._last_error

    def get_logs(self) -> list[dict[str, str]]:
        return list(self._logs)

    def clear_logs(self) -> None:
        self._logs.clear()

    def _sanitize(self, text: str) -> str:
        out = text
        for secret in self._secret_patterns:
            if secret:
                out = out.replace(secret, "***")
        out = re.sub(r"(?i)((?:__puus|__pus|__kp|__kps|__uid|__puus2)=)[^;\s]+", r"\1***", out)
        return out

    async def append_log(self, source: str, level: str, message: str) -> None:
        entry = {
            "ts": dt.datetime.now().strftime("%H:%M:%S"),
            "source": source,
            "level": level,
            "message": self._sanitize(message.rstrip()),
        }
        self._logs.append(entry)
        if self._event_cb:
            await self._event_cb({"type": "log", "entry": entry})

    def build_command_and_env(self, cfg: AppConfig, secrets: VaultSecrets) -> tuple[list[str], dict[str, str]]:
        exe = Path(cfg.exe_path)
        cmd = [
            str(exe),
            "--host",
            cfg.host or "0.0.0.0",
            "-p",
            str(int(cfg.port)),
            "--root",
            cfg.root or "/",
            "--chunk-cache-mb",
            str(max(16, int(cfg.chunk_cache_mb))),
            "-S",
            str(max(1, int(cfg.read_buffer_mb)) * 1024 * 1024),
            "--upload-buffer-size",
            str(max(1, int(cfg.upload_buffer_mb)) * 1024 * 1024),
            "--cache-size",
            str(max(100, int(cfg.cache_size))),
            "--cache-ttl",
            str(max(10, int(cfg.cache_ttl))),
            "--refresh-cache-secs-interval",
            str(max(30, int(cfg.refresh_cache_secs_interval))),
            "--upload-wait-timeout",
            str(max(0, int(cfg.upload_wait_timeout))),
        ]
        if cfg.auto_index:
            cmd.append("--auto-index")
        if cfg.read_only:
            cmd.append("--read-only")
        if cfg.no_trash:
            cmd.append("--no-trash")
        if cfg.redirect:
            cmd.append("--redirect")
        if cfg.prefer_http_download:
            cmd.append("--prefer-http-download")
        if cfg.skip_upload_same_size:
            cmd.append("--skip-upload-same-size")
        if cfg.no_self_upgrade:
            cmd.append("--no-self-upgrade")
        if cfg.debug:
            cmd.append("--debug")

        env = os.environ.copy()
        # Pass sensitive credentials via env vars instead of CLI args
        env["QUARK_COOKIE"] = secrets.quark_cookie.strip()
        if cfg.webdav_auth_enabled and secrets.webdav_auth_user:
            env["WEBDAV_AUTH_USER"] = secrets.webdav_auth_user
            env["WEBDAV_AUTH_PASSWORD"] = secrets.webdav_auth_password
        else:
            env.pop("WEBDAV_AUTH_USER", None)
            env.pop("WEBDAV_AUTH_PASSWORD", None)
        return cmd, env

    async def start(self, cfg: AppConfig, secrets: VaultSecrets) -> tuple[bool, str]:
        async with self._lock:
            if self.is_running:
                return True, "WebDAV 服务已在运行中"

            exe = Path(cfg.exe_path)
            if not exe.is_file():
                msg = f"找不到 quarkdrive-webdav.exe：{exe}"
                self._last_error = msg
                await self.append_log("system", "error", msg)
                return False, msg

            if not secrets.quark_cookie.strip():
                msg = "尚未获取夸克 Cookie，请先点击登录"
                self._last_error = msg
                await self.append_log("system", "warn", msg)
                return False, msg

            if cfg.webdav_auth_enabled and not (secrets.webdav_auth_user.strip() and secrets.webdav_auth_password):
                return False, "请先设置完整的 WebDAV 认证用户名和密码"
            if cfg.host != "127.0.0.1" and (not cfg.webdav_auth_enabled or secrets.webdav_auth_password == "123456"):
                return False, "开启局域网访问前，请启用认证并更换默认密码"
            if await asyncio.to_thread(_is_port_open, cfg.host, int(cfg.port)):
                msg = f"端口 {cfg.port} 已被其他程序占用，请在“服务参数”中更换端口"
                self._last_error = msg
                await self.append_log("system", "error", msg)
                return False, msg

            self._secret_patterns = [
                secrets.quark_cookie.strip(),
                secrets.webdav_auth_password,
                secrets.quark_password,
            ]
            cmd, env = self.build_command_and_env(cfg, secrets)
            creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

            await self.append_log(
                "system",
                "info",
                f"启动 WebDAV 服务：{cfg.host}:{cfg.port} (根目录 {cfg.root}, 认证={'开启' if cfg.webdav_auth_enabled else '关闭'})",
            )
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    env=env,
                    creationflags=creationflags,
                )
            except Exception as exc:
                msg = f"启动进程失败: {exc}"
                self._last_error = msg
                await self.append_log("system", "error", msg)
                return False, msg

            self._started_at = dt.datetime.now().timestamp()
            self._last_error = ""
            self.active_config = copy(cfg)
            self.active_secrets = copy(secrets)

            self._reader_task = asyncio.create_task(self._read_output(self._proc))
            self._wait_task = asyncio.create_task(self._watch_exit(self._proc))

            proc = self._proc
            deadline = asyncio.get_running_loop().time() + 12
            while asyncio.get_running_loop().time() < deadline:
                if proc.returncode is not None or self._proc is not proc:
                    self._last_error = f"WebDAV 进程意外退出 (code={proc.returncode})"
                    return False, self._last_error
                if await asyncio.to_thread(_is_port_open, cfg.host, cfg.port):
                    if proc.returncode is None and self._proc is proc:
                        break
                await asyncio.sleep(0.15)
            else:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    await proc.wait()
                self._last_error = f"WebDAV 启动超时，端口 {cfg.port} 未开始监听"
                await self.append_log("system", "error", self._last_error)
                return False, self._last_error

            if self._event_cb:
                await self._event_cb({"type": "status_changed"})
            return True, f"WebDAV 服务已启动 (http://127.0.0.1:{cfg.port})"

    async def stop(self) -> tuple[bool, str]:
        async with self._lock:
            if not self._proc:
                return True, "WebDAV 服务未运行"
            proc = self._proc
            pid = proc.pid
            await self.append_log("system", "info", f"正在停止 WebDAV 服务 (PID={pid})...")
            try:
                parent = psutil.Process(pid)
                for child in parent.children(recursive=True):
                    try:
                        child.terminate()
                    except Exception:
                        pass
                parent.terminate()
                _, alive = psutil.wait_procs([parent], timeout=3)
                for p in alive:
                    try:
                        p.kill()
                    except Exception:
                        pass
            except psutil.NoSuchProcess:
                pass
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

            self._proc = None
            await proc.wait()
            self.active_config = self.active_secrets = None
            self._started_at = None
            if self._event_cb:
                await self._event_cb({"type": "status_changed"})
            await self.append_log("system", "info", "WebDAV 服务已停止")
            return True, "WebDAV 服务已停止"

    async def restart(self, cfg: AppConfig, secrets: VaultSecrets) -> tuple[bool, str]:
        if self.is_running:
            await self.stop()
            await asyncio.sleep(0.3)
        return await self.start(cfg, secrets)

    async def _read_output(self, proc: asyncio.subprocess.Process) -> None:
        if not proc.stdout:
            return
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                level = "info"
                upper = text.upper()
                if "ERROR" in upper or "PANIC" in upper:
                    level = "error"
                elif "WARN" in upper:
                    level = "warn"
                await self.append_log("webdav", level, text)
                if "PANICKED AT" in upper and self._event_cb:
                    await self._event_cb({"type": "webdav_panic", "message": text})
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _watch_exit(self, proc: asyncio.subprocess.Process) -> None:
        try:
            code = await proc.wait()
            if self._proc is proc:
                self._proc = None
                self.active_config = self.active_secrets = None
                self._started_at = None
                if code != 0:
                    self._last_error = f"进程异常退出 (exit={code})"
                    await self.append_log("system", "warn", f"WebDAV 进程已退出 (code={code})")
                if self._event_cb:
                    await self._event_cb({"type": "status_changed"})
        except asyncio.CancelledError:
            pass

    def force_kill_sync(self) -> None:
        """Synchronous cleanup for process exit / tray quit."""
        if self._proc and self._proc.returncode is None:
            try:
                p = psutil.Process(self._proc.pid)
                for c in p.children(recursive=True):
                    c.kill()
                p.kill()
            except Exception:
                pass
            self._proc = None
