"""Configuration management and Windows DPAPI encrypted credential vault."""
from __future__ import annotations

import json
import os
import sys
import winreg
import secrets as random_secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import win32crypt

BASE_DIR = Path(__file__).resolve().parent.parent
FROZEN = getattr(sys, "frozen", False)
DEFAULT_DATA = Path(os.environ["LOCALAPPDATA"]) / "QuarkDriveWebDAV" if FROZEN else BASE_DIR / "data"
DATA_DIR = Path(os.environ.get("QUARK_GUI_DATA_DIR") or DEFAULT_DATA).resolve()
BIN_DIR = BASE_DIR / "bin"
CONFIG_FILE = DATA_DIR / "config.json"
VAULT_FILE = DATA_DIR / "vault.bin"
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"
UI_PROFILE_DIR = DATA_DIR / "ui_profile"

STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_REG_NAME = "QuarkDriveWebDAVGUI"


def default_exe_path() -> str:
    return str(BIN_DIR / "quarkdrive-webdav.exe")


@dataclass
class AppConfig:
    exe_path: str = ""
    host: str = "127.0.0.1"
    port: int = 8080
    root: str = "/"
    webdav_auth_enabled: bool = True
    auto_index: bool = True
    read_only: bool = False
    no_trash: bool = False
    redirect: bool = False
    prefer_http_download: bool = False
    skip_upload_same_size: bool = False
    no_self_upgrade: bool = True
    debug: bool = False
    chunk_cache_mb: int = 128
    read_buffer_mb: int = 10
    upload_buffer_mb: int = 16
    cache_size: int = 1000
    cache_ttl: int = 600
    refresh_cache_secs_interval: int = 300
    upload_wait_timeout: int = 280
    # Auto-login & mounting options
    auto_login_on_start: bool = True
    auto_refresh_cookie: bool = True
    cookie_check_interval_min: int = 30
    auto_fill_login: bool = True
    preferred_login_tab: str = "qr"  # "qr" or "phone"
    auto_mount_drive: bool = False
    drive_letter: str = "Q:"
    mount_mode: str = "winfsp"  # "winfsp" (streaming, recommended) or "webclient" (built-in net use)
    minimize_to_tray: bool = True
    theme: str = "dark"
    ui_port: int = 18680

    def __post_init__(self) -> None:
        if not self.exe_path:
            self.exe_path = default_exe_path()


@dataclass
class VaultSecrets:
    cache_id: str = field(default_factory=lambda: random_secrets.token_hex(12))
    quark_cookie: str = ""
    quark_account: str = ""
    quark_password: str = ""
    webdav_auth_user: str = "admin"
    webdav_auth_password: str = field(default_factory=lambda: random_secrets.token_urlsafe(16))
    last_account_info: dict[str, Any] | None = None


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    UI_PROFILE_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> AppConfig:
    ensure_data_dirs()
    if not CONFIG_FILE.exists():
        cfg = AppConfig()
        save_config(cfg)
        return cfg
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        valid_fields = AppConfig.__dataclass_fields__.keys()
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        cfg = AppConfig(**filtered)
        if not cfg.exe_path or not Path(cfg.exe_path).exists():
            fallback = default_exe_path()
            if Path(fallback).exists():
                cfg.exe_path = fallback
        return cfg
    except Exception:
        cfg = AppConfig()
        save_config(cfg)
        return cfg


def save_config(cfg: AppConfig) -> None:
    ensure_data_dirs()
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_FILE)


def load_vault() -> VaultSecrets:
    ensure_data_dirs()
    if not VAULT_FILE.exists():
        secrets = VaultSecrets()
        save_vault(secrets)
        return secrets
    try:
        encrypted = VAULT_FILE.read_bytes()
        if not encrypted:
            raise ValueError("凭据文件为空")
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        _, decrypted = win32crypt.CryptUnprotectData(encrypted, None, None, None, 0x1)
        data = json.loads(decrypted.decode("utf-8"))
        valid_fields = VaultSecrets.__dataclass_fields__.keys()
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return VaultSecrets(**filtered)
    except Exception as exc:
        raise RuntimeError("无法解密凭据，已保留原文件，请检查当前 Windows 账户或还原备份") from exc


def save_vault(secrets: VaultSecrets) -> None:
    ensure_data_dirs()
    payload = json.dumps(asdict(secrets), ensure_ascii=False).encode("utf-8")
    encrypted = win32crypt.CryptProtectData(
        payload,
        "QuarkDriveWebDAVVault",
        None,
        None,
        None,
        0x1,
    )
    tmp = VAULT_FILE.with_suffix(".bin.tmp")
    tmp.write_bytes(encrypted)
    tmp.replace(VAULT_FILE)


def mask_cookie(cookie: str) -> str:
    if not cookie:
        return ""
    parts = [p.strip() for p in cookie.split(";") if "=" in p]
    keys = [p.split("=", 1)[0].strip() for p in parts]
    has_puus = "__puus" in keys
    tag = "含 __puus" if has_puus else "缺少 __puus"
    return f"已加密保存 ({len(parts)} 项, {tag})"


def get_windows_autostart() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, STARTUP_REG_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_windows_autostart(enabled: bool) -> tuple[bool, str]:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            STARTUP_REG_PATH,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                python_dir = Path(sys.executable).parent
                pythonw = python_dir / "pythonw.exe"
                exe = str(pythonw) if pythonw.exists() else sys.executable
                run_script = str(BASE_DIR / "run.py")
                cmd = f'"{exe}" "{run_script}" --silent-start'
                if FROZEN:
                    cmd = f'"{sys.executable}" --silent-start'
                winreg.SetValueEx(key, STARTUP_REG_NAME, 0, winreg.REG_SZ, cmd)
                return True, "已开启开机自动启动（后台托盘运行并自动挂载）"
            else:
                try:
                    winreg.DeleteValue(key, STARTUP_REG_NAME)
                except FileNotFoundError:
                    pass
                return True, "已关闭开机自动启动"
    except Exception as exc:
        return False, f"设置开机自启失败: {exc}"
