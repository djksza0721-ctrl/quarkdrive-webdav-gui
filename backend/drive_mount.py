"""Windows drive letter mounting: WinFsp+Rclone streaming mount (recommended) & Windows WebClient fallback."""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import string
import subprocess
import threading
import time
import winreg
from collections import deque
from pathlib import Path
from typing import Any, Callable

import psutil
import win32wnet
import win32netcon

from .config import BIN_DIR, DATA_DIR

WEBCLIENT_REG_PATH = r"SYSTEM\CurrentControlSet\Services\WebClient\Parameters"
RCLONE_CACHE_DIR = DATA_DIR / "rclone_cache"

WINFSP_CANDIDATES = [
    Path(r"C:\Program Files (x86)\WinFsp\bin\winfsp-x64.dll"),
    Path(r"C:\Program Files\WinFsp\bin\winfsp-x64.dll"),
    Path(r"C:\Program Files (x86)\WinFsp\bin\winfsp-x86.dll"),
]


def find_rclone_executable() -> Path | None:
    bundled = BIN_DIR / "rclone.exe"
    if bundled.exists():
        return bundled
    found = shutil.which("rclone")
    if found:
        return Path(found)
    return None


def is_winfsp_installed() -> bool:
    return any(p.exists() for p in WINFSP_CANDIDATES)


def _run_hidden(cmd: list[str], timeout: int = 15, input_text: str | None = None) -> subprocess.CompletedProcess:
    creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    return subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="gbk",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
    )


def _normalize_drive(drive_letter: str) -> str:
    drive = (drive_letter or "Q:").strip().upper()
    if len(drive) == 1:
        drive += ":"
    return drive


def get_drive_letters_info() -> dict[str, Any]:
    used: set[str] = set()
    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        for idx, letter in enumerate(string.ascii_uppercase):
            if bitmask & (1 << idx):
                used.add(f"{letter}:")
    except Exception:
        pass

    net_drives_map: dict[str, dict[str, str]] = {}

    # 1. OS-native WNetGetConnection (locale-independent, handles blank `net use` Status column)
    for drive in sorted(used):
        try:
            remote = win32wnet.WNetGetConnection(drive)
            if remote:
                net_drives_map[drive] = {
                    "status": "OK",
                    "drive": drive,
                    "remote": str(remote),
                }
        except Exception:
            pass

    # 2. Fallback: parse `net use`
    if not net_drives_map:
        try:
            res = _run_hidden(["net", "use"])
            pat = re.compile(r"^\s*(?:(\S+)\s+)?([A-Za-z]:)\s+(\\\\[^\s]+)")
            for line in res.stdout.splitlines():
                m = pat.match(line)
                if m:
                    net_drives_map[m.group(2).upper()] = {
                        "status": m.group(1) or "OK",
                        "drive": m.group(2).upper(),
                        "remote": m.group(3),
                    }
        except Exception:
            pass

    available = [f"{ch}:" for ch in reversed(string.ascii_uppercase[3:]) if f"{ch}:" not in used]
    return {
        "used": sorted(used),
        "available": available,
        "network_drives": list(net_drives_map.values()),
    }


def get_webclient_diagnostics() -> dict[str, Any]:
    service_status = "Unknown"
    try:
        res = _run_hidden(["sc", "query", "WebClient"])
        for line in res.stdout.splitlines():
            if "STATE" in line:
                if "RUNNING" in line:
                    service_status = "Running"
                elif "STOPPED" in line:
                    service_status = "Stopped"
                else:
                    service_status = line.strip()
                break
    except Exception:
        pass

    basic_auth_level = 1
    file_size_limit = 50000000
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, WEBCLIENT_REG_PATH, 0, winreg.KEY_READ) as key:
            try:
                basic_auth_level, _ = winreg.QueryValueEx(key, "BasicAuthLevel")
            except FileNotFoundError:
                pass
            try:
                file_size_limit, _ = winreg.QueryValueEx(key, "FileSizeLimitInBytes")
            except FileNotFoundError:
                pass
    except Exception:
        pass

    rclone_exe = find_rclone_executable()
    winfsp_ok = is_winfsp_installed()

    return {
        "service_status": service_status,
        "basic_auth_level": int(basic_auth_level),
        "http_basic_auth_ok": int(basic_auth_level) >= 2,
        "file_size_limit_bytes": int(file_size_limit),
        "large_file_ok": int(file_size_limit) >= 0x80000000,
        "ready_for_http_mount": service_status == "Running" and int(basic_auth_level) >= 2,
        "winfsp_installed": winfsp_ok,
        "rclone_available": rclone_exe is not None,
        "rclone_path": str(rclone_exe) if rclone_exe else "",
        "winfsp_ready": winfsp_ok and (rclone_exe is not None),
    }


def _obscure_rclone_password(rclone_exe: Path, password: str) -> str:
    if not password:
        return ""
    creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    res = subprocess.run(
        [str(rclone_exe), "obscure", "-"],
        input=password,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=creationflags,
    )
    if res.returncode != 0:
        raise RuntimeError(f"rclone obscure 失败: {res.stderr.strip()}")
    return res.stdout.strip()


class RcloneMountManager:
    """Manages a WinFsp-backed `rclone mount` process for smooth streaming in Windows Explorer."""

    def __init__(self, log_cb: Callable[[str, str], None] | None = None) -> None:
        self._proc: subprocess.Popen | None = None
        self._drive: str = ""
        self._remote_url: str = ""
        self._lock = threading.Lock()
        self._log_cb = log_cb
        self._recent_output: deque[str] = deque(maxlen=50)
        self._drain_thread: threading.Thread | None = None

    def _drain_stdout(self, proc: subprocess.Popen) -> None:
        """Continuously drain rclone stdout/stderr so the Windows 4KB pipe NEVER deadlocks."""
        if not proc.stdout:
            return
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                # WinFsp probes the root on startup. Do not enable symlink
                # translation for remote files just to silence this probe.
                if line.endswith("symlinks not supported without the --links flag: /"):
                    line = "根目录探测：未启用符号链接转换（普通文件不受影响）"
                self._recent_output.append(line)
                if self._log_cb:
                    lvl = "error" if "ERROR" in line else "warn" if "NOTICE" in line or "WARN" in line else "info"
                    try:
                        self._log_cb(lvl, f"[rclone] {line}")
                    except Exception:
                        pass
        except Exception:
            pass

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def mounted_drive(self) -> str:
        if self.is_running and self._drive and os.path.exists(f"{self._drive}\\"):
            return self._drive
        return ""

    @property
    def remote_url(self) -> str:
        return self._remote_url if self.is_running else ""

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self.is_running and self._proc else None

    def mount(
        self,
        drive_letter: str,
        port: int,
        auth_enabled: bool,
        username: str = "",
        password: str = "",
        cache_id: str = "default",
        read_only: bool = False,
    ) -> tuple[bool, str]:
        with self._lock:
            drive = _normalize_drive(drive_letter)
            if len(drive) != 2 or drive[1] != ":" or drive[0] not in string.ascii_uppercase:
                return False, f"无效的盘符: {drive_letter}"

            rclone_exe = find_rclone_executable()
            if not rclone_exe:
                return False, "未找到 rclone.exe（请确认 bin\\rclone.exe 存在）"
            if not is_winfsp_installed():
                return False, "未检测到 WinFsp 驱动，请先安装 WinFsp 或切换到 Windows 内置 WebClient 模式"

            if self.is_running:
                return False, "请先卸载当前挂载的磁盘"
            if drive in get_drive_letters_info()["used"]:
                return False, f"盘符 {drive} 已被占用，请更换其他盘符"

            remote_url = f"http://127.0.0.1:{int(port)}"
            if not re.fullmatch("[a-zA-Z0-9_-]+", cache_id):
                return False, "缓存目录标识无效"
            cache_dir = RCLONE_CACHE_DIR / cache_id / ("ro" if read_only else "rw")
            cache_dir.mkdir(parents=True, exist_ok=True)
            self._recent_output.clear()

            env = os.environ.copy()
            env["RCLONE_CONFIG_QUARK_TYPE"] = "webdav"
            env["RCLONE_CONFIG_QUARK_URL"] = remote_url
            env["RCLONE_CONFIG_QUARK_VENDOR"] = "other"
            if auth_enabled and username:
                env["RCLONE_CONFIG_QUARK_USER"] = username
                try:
                    env["RCLONE_CONFIG_QUARK_PASS"] = _obscure_rclone_password(rclone_exe, password)
                except Exception as exc:
                    return False, str(exc)
            else:
                env.pop("RCLONE_CONFIG_QUARK_USER", None)
                env.pop("RCLONE_CONFIG_QUARK_PASS", None)

            # Use full VFS cache for Explorer's out-of-order reads. Preserve pending writes.
            cmd = [
                str(rclone_exe),
                "mount",
                "--config", "NUL",
                "quark:",
                drive,
                "--network-mode",
                "--volname",
                f"\\\\quark-{drive[0].lower()}\\夸克网盘",
                "--vfs-cache-mode",
                "full",
                "--cache-dir",
                str(cache_dir),
                "--vfs-cache-max-size",
                "4G",
                "--vfs-cache-max-age",
                "2m",
                "--vfs-cache-poll-interval",
                "30s",
                "--vfs-read-chunk-size",
                "64M",
                "--vfs-read-chunk-size-limit",
                "off",
                "--vfs-read-chunk-streams",
                "0",
                "--vfs-read-ahead",
                "128M",
                "--buffer-size",
                "0",
                "--vfs-fast-fingerprint",
                "--dir-cache-time",
                "5m",
                "--attr-timeout",
                "30s",
                "--no-modtime",
                "--no-checksum",
                "--transfers",
                "2",
                "--contimeout",
                "15s",
                "--timeout",
                "60s",
                "--low-level-retries",
                "3",
                "--log-level",
                "ERROR",
            ]

            if read_only:
                cmd.append("--read-only")

            creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            try:
                proc = subprocess.Popen(
                    cmd,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    creationflags=creationflags,
                )
            except Exception as exc:
                return False, f"启动 rclone 挂载进程失败: {exc}"

            self._proc = proc
            self._drive = drive
            self._remote_url = f"WinFsp 流式挂载 ({remote_url})"
            self._drain_thread = threading.Thread(
                target=self._drain_stdout,
                args=(proc,),
                name="RcloneLogDrain",
                daemon=True,
            )
            self._drain_thread.start()

            # Wait up to 8 seconds for WinFsp drive letter to become accessible
            for _ in range(40):
                if proc.poll() is not None:
                    time.sleep(0.1)
                    out = " | ".join(list(self._recent_output)[-5:])
                    self._proc = None
                    self._drive = ""
                    self._remote_url = ""
                    return False, f"WinFsp 挂载失败（rclone 提前退出）：{out[:300] or f'code={proc.returncode}'}"
                output = " | ".join(list(self._recent_output)[-5:]).lower()
                if "status=c0000022" in output or "status=80070050" in output:
                    reason = ("Windows 拒绝创建挂载点，请检查当前用户的 WinFsp 权限"
                              if "c0000022" in output else "网络共享名已占用，请更换盘符")
                    self._unmount_unlocked()
                    return False, reason
                if os.path.exists(f"{drive}\\"):
                    mode_label = "只读" if read_only else "读写"
                    return True, f"已通过 WinFsp 挂载夸克网盘到 {drive}（{mode_label}，使用本机 VFS 缓存）"
                time.sleep(0.2)

            details = " | ".join(list(self._recent_output)[-4:])
            self._unmount_unlocked()
            return False, f"等待 WinFsp 挂载盘符 {drive} 超时。{details[:300]}"

    def _unmount_unlocked(self) -> tuple[bool, str]:
        drive = self._drive
        if not self._proc or self._proc.poll() is not None:
            self._proc = None
            self._drive = self._remote_url = ""
            return True, f"磁盘 {drive or ''} 当前未通过 WinFsp 挂载"
        proc = self._proc
        try:
            parent = psutil.Process(proc.pid)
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
        self._drive = ""
        self._remote_url = ""
        for _ in range(15):
            if not drive or not os.path.exists(f"{drive}\\"):
                break
            time.sleep(0.15)
        if drive:
            try:
                ctypes.windll.shell32.SHChangeNotify(0x00000080, 0x1005, f"{drive}\\", None)
            except Exception:
                pass
        return True, f"已卸载 WinFsp 磁盘 {drive}" if drive else "已卸载 WinFsp 磁盘"

    def unmount(self) -> tuple[bool, str]:
        with self._lock:
            return self._unmount_unlocked()

    def force_kill_sync(self) -> None:
        drive = self._drive
        if self._proc and self._proc.poll() is None:
            try:
                p = psutil.Process(self._proc.pid)
                for c in p.children(recursive=True):
                    c.kill()
                p.kill()
            except Exception:
                pass
            self._proc = None
            self._drive = ""
            self._remote_url = ""
        if drive:
            try:
                ctypes.windll.shell32.SHChangeNotify(0x00000080, 0x1005, f"{drive}\\", None)
            except Exception:
                pass


def mount_windows_drive(
    drive_letter: str,
    port: int,
    auth_enabled: bool,
    username: str = "",
    password: str = "",
) -> tuple[bool, str]:
    """Mount via Windows built-in WebClient (net use)."""
    drive = _normalize_drive(drive_letter)
    if len(drive) != 2 or drive[1] != ":" or drive[0] not in string.ascii_uppercase:
        return False, f"无效的盘符: {drive_letter}"

    diag = get_webclient_diagnostics()
    if diag["service_status"] != "Running":
        return (
            False,
            "Windows WebClient 服务未启动。请先点击下方“一键修复 Windows WebDAV 环境”启用 WebClient 服务，再映射磁盘。",
        )
    if auth_enabled and not diag["http_basic_auth_ok"]:
        return (
            False,
            "Windows 默认禁止 HTTP Basic 认证挂载（BasicAuthLevel=1）。请点击“一键修复 Windows WebDAV 环境”或暂时关闭 WebDAV 认证。",
        )

    remote_url = f"http://127.0.0.1:{int(port)}/"
    if drive in get_drive_letters_info()["used"]:
        return False, f"盘符 {drive} 已被占用，请更换其他盘符"
    resource = win32wnet.NETRESOURCE()
    resource.dwType = win32netcon.RESOURCETYPE_DISK
    resource.lpLocalName = drive
    resource.lpRemoteName = remote_url
    try:
        win32wnet.WNetAddConnection2(resource, password if auth_enabled else None,
                                     username if auth_enabled else None, 0)
        return True, f"已通过 Windows WebClient 映射为本地磁盘 {drive} ({remote_url})"
    except Exception as exc:
        return False, f"WebClient 映射失败: {exc}"


def matches_webclient(remote: str, port: int) -> bool:
    server = "127.0.0.1" + (f"@{port}" if port != 80 else "")
    return remote.lower().rstrip("\\/") in {
        f"http://127.0.0.1:{port}", "\\\\" + server, "\\\\" + server + "\\davwwwroot",
    }


def unmount_windows_drive(drive_letter: str, port: int) -> tuple[bool, str]:
    drive = _normalize_drive(drive_letter)
    try:
        remote = win32wnet.WNetGetConnection(drive)
        if not matches_webclient(remote, port):
            return False, f"盘符 {drive} 不属于本服务，未卸载"
        win32wnet.WNetCancelConnection2(drive, 0, False)
        return True, f"已卸载磁盘 {drive}"
    except Exception as exc:
        if getattr(exc, "winerror", None) == 2250:
            return True, f"磁盘 {drive} 当前未映射"
        return False, f"卸载失败：{exc}"


def open_drive_in_explorer(drive_letter: str) -> tuple[bool, str]:
    drive = _normalize_drive(drive_letter)
    if not re.fullmatch("[A-Z]:", drive):
        return False, "无效的盘符"
    target = f"{drive}\\"
    if not os.path.exists(target):
        return False, f"磁盘 {drive} 尚未挂载"
    try:
        os.startfile(target)  # type: ignore[attr-defined]
        return True, f"已在资源管理器中打开 {drive}"
    except Exception as exc:
        return False, f"打开资源管理器失败: {exc}"


def repair_webclient_elevated() -> tuple[bool, str]:
    """Trigger UAC-elevated PowerShell script to configure Windows WebClient for local HTTP WebDAV."""
    ps_script = (
        "$p='HKLM:\\SYSTEM\\CurrentControlSet\\Services\\WebClient\\Parameters';"
        "Set-ItemProperty -Path $p -Name BasicAuthLevel -Value 2 -Type DWord;"
        "Set-ItemProperty -Path $p -Name FileSizeLimitInBytes -Value 4294967295 -Type DWord;"
        "Set-Service -Name WebClient -StartupType Automatic;"
        "Restart-Service -Name WebClient -Force;"
    )
    params = f'-NoProfile -ExecutionPolicy Bypass -Command "{ps_script}"'
    try:
        ret = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            "powershell.exe",
            params,
            None,
            0,  # SW_HIDE
        )
        if ret > 32:
            return True, "已请求管理员权限修复 WebClient 服务（请在弹出的 UAC 提示中点击“是”，稍候 2 秒刷新状态）"
        return False, "未能启动管理员权限修复（可能已被取消）"
    except Exception as exc:
        return False, f"启动修复脚本失败: {exc}"
