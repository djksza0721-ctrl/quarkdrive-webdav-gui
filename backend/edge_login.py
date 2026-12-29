"""Edge/Chrome CDP login window controller, HttpOnly Cookie extractor, and silent refresher."""
from __future__ import annotations

import asyncio
import json
import shutil
import socket
from urllib.parse import urlsplit
import subprocess
from pathlib import Path
from typing import Awaitable, Callable

import aiohttp
import psutil

from .config import BROWSER_PROFILE_DIR, ensure_data_dirs
from .quark_api import QuarkAccountStatus, verify_quark_cookie

QUARK_LOGIN_URL = "https://pan.quark.cn/"

EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
]


def find_browser_executable() -> Path | None:
    for path in EDGE_CANDIDATES:
        if path.exists():
            return path
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _kill_process_tree(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except Exception:
                pass
        try:
            parent.terminate()
        except Exception:
            pass
        _, alive = psutil.wait_procs([parent, *children], timeout=3)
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


async def _close_login_browser(proc: subprocess.Popen, endpoint: str | None) -> None:
    """Ask the dedicated browser to flush its profile before terminating it."""
    if endpoint:
        try:
            async with asyncio.timeout(4), aiohttp.ClientSession() as session:
                async with session.ws_connect(endpoint) as ws:
                    await ws.send_json({"id": 1, "method": "Browser.close"})
                    await ws.receive(timeout=1.5)
        except (TimeoutError, aiohttp.ClientError, OSError, RuntimeError):
            pass
        if proc.poll() is not None:
            return
        try:
            await asyncio.to_thread(proc.wait, timeout=3)
            return
        except subprocess.TimeoutExpired:
            pass
    await asyncio.to_thread(_kill_process_tree, proc)


def _build_quark_cookie_string(raw_cookies: list[dict]) -> tuple[str, bool]:
    """Filter .quark.cn cookies (including HttpOnly) and assemble Cookie header."""
    selected: dict[str, tuple[int, str]] = {}
    for item in raw_cookies:
        domain = str(item.get("domain") or "").lower().lstrip(".")
        if not (domain == "quark.cn" or domain.endswith(".quark.cn")):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "").strip()
        if not name or not value:
            continue
        # Prefer pan.quark.cn / drive-pc.quark.cn / .quark.cn cookies
        priority = 1
        if domain == "quark.cn":
            priority = 3
        elif domain in ("pan.quark.cn", "drive-pc.quark.cn", "drive.quark.cn"):
            priority = 2
        prev = selected.get(name)
        if prev is None or priority >= prev[0]:
            selected[name] = (priority, value)

    if not selected:
        return "", False

    has_auth_key = "__puus" in selected or "__pus" in selected
    cookie_str = "; ".join(f"{k}={v}" for k, (_, v) in selected.items())
    return cookie_str, has_auth_key


async def _cdp_get_version(session: aiohttp.ClientSession, port: int, retries: int = 40) -> dict | None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(1.5, retries * 0.35)
    for _ in range(retries):
        if loop.time() >= deadline:
            break
        try:
            async with session.get(
                f"http://127.0.0.1:{port}/json/version",
                timeout=aiohttp.ClientTimeout(total=1.2),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception:
            pass
        await asyncio.sleep(0.25)
    return None


async def _login_window_alive(proc, session, port: int, endpoint: str) -> bool:
    """Edge may transfer its window to a child and exit the launcher."""
    if proc.poll() is None:
        return True
    version = await _cdp_get_version(session, port, retries=1)
    # A different instance reusing the port is not our login window.
    return bool(version and version.get("webSocketDebuggerUrl") == endpoint)


async def _cdp_get_all_cookies(session: aiohttp.ClientSession, browser_ws_url: str) -> list[dict]:
    async with session.ws_connect(browser_ws_url, heartbeat=15) as ws:
        await ws.send_json({"id": 1, "method": "Storage.getCookies"})
        for _ in range(10):
            msg = await ws.receive_json(timeout=5)
            if msg.get("id") == 1:
                return msg.get("result", {}).get("cookies", [])
    return []


def _trusted_login_page(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.port in (None, 443)
                and parsed.hostname in {"pan.quark.cn", "uop.quark.cn", "passport.quark.cn", "uop.uc.cn"})
    except ValueError:
        return False


async def _cdp_try_autofill(
    session: aiohttp.ClientSession,
    port: int,
    account: str,
    password: str,
    preferred_tab: str,
    switched_tab: bool,
) -> tuple[bool, bool]:
    """Best-effort autofill of saved phone/account (and password if a password input exists).

    Never attempts to solve or bypass CAPTCHA/SMS checks.
    Returns (did_switch_tab, did_fill_account).
    """
    if not account:
        return switched_tab, False
    try:
        async with session.get(
            f"http://127.0.0.1:{port}/json/list",
            timeout=aiohttp.ClientTimeout(total=1.5),
        ) as resp:
            if resp.status != 200:
                return switched_tab, False
            targets = await resp.json()
    except Exception:
        return switched_tab, False

    did_fill = False

    # 1. Optionally switch pan.quark.cn to the phone login tab if user preferred phone login
    if preferred_tab == "phone" and not switched_tab:
        pan_target = next(
            (t for t in targets if t.get("type") == "page" and _trusted_login_page(t.get("url") or "")),
            None,
        )
        if pan_target and pan_target.get("webSocketDebuggerUrl"):
            try:
                async with session.ws_connect(pan_target["webSocketDebuggerUrl"], heartbeat=15) as ws:
                    click_js = """(() => {
                        const el = Array.from(document.querySelectorAll('div, span, button'))
                            .find(e => e.children.length === 0 && (e.innerText || '').trim() === '手机登录');
                        if (el) { el.click(); return true; }
                        return false;
                    })()"""
                    await ws.send_json(
                        {
                            "id": 11,
                            "method": "Runtime.evaluate",
                            "params": {"expression": click_js, "returnByValue": True},
                        }
                    )
                    res = await ws.receive_json(timeout=2)
                    if res.get("result", {}).get("result", {}).get("value") is True:
                        switched_tab = True
            except Exception:
                pass

    # 2. Fill phone/account/password inside any quark login page or iframe (using Target.attachToTarget on browser WS)
    fill_js = f"""(() => {{
        if (!["https://pan.quark.cn", "https://uop.quark.cn", "https://passport.quark.cn", "https://uop.uc.cn"].includes(location.origin)) return false;
        const acc = {json.dumps(account)};
        const pwd = {json.dumps(password)};
        const setVal = (el, val) => {{
            if (!el || !val || el.dataset.__agyFilled) return false;
            const proto = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
            if (proto && proto.set) proto.set.call(el, val);
            else el.value = val;
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            el.dataset.__agyFilled = '1';
            return true;
        }};
        let filled = false;
        const accInput = document.querySelector('#login_name, input[name="login_name"], input[type="tel"], input[placeholder*="手机"], input[placeholder*="账号"]');
        if (accInput && !accInput.value) {{
            filled = setVal(accInput, acc) || filled;
        }}
        if (pwd) {{
            const pwdInput = document.querySelector('input[type="password"]');
            if (pwdInput && !pwdInput.value) {{
                filled = setVal(pwdInput, pwd) || filled;
            }}
        }}
        return filled;
    }})()"""

    # Try filling in matching page/iframe targets directly
    for t in targets:
        url = t.get("url") or ""
        ws_url = t.get("webSocketDebuggerUrl")
        if ws_url and _trusted_login_page(url):
            try:
                async with session.ws_connect(ws_url, heartbeat=15) as ws:
                    # Also check nested OOPIF / iframe sessions via Target.getTargets
                    await ws.send_json(
                        {
                            "id": 21,
                            "method": "Runtime.evaluate",
                            "params": {"expression": fill_js, "returnByValue": True},
                        }
                    )
                    res = await ws.receive_json(timeout=2)
                    if res.get("result", {}).get("result", {}).get("value") is True:
                        did_fill = True
            except Exception:
                pass

    # Also attach to cross-origin iframes (like uop.quark.cn inside pan.quark.cn) via browser WS
    if not did_fill:
        try:
            ver = await _cdp_get_version(session, port, retries=1)
            if ver and ver.get("webSocketDebuggerUrl"):
                async with session.ws_connect(ver["webSocketDebuggerUrl"], heartbeat=15) as ws:
                    await ws.send_json({"id": 30, "method": "Target.getTargets"})
                    t_res = await ws.receive_json(timeout=2)
                    for info in t_res.get("result", {}).get("targetInfos", []):
                        t_url = info.get("url") or ""
                        if info.get("type") == "iframe" and _trusted_login_page(t_url):
                            await ws.send_json(
                                {
                                    "id": 31,
                                    "method": "Target.attachToTarget",
                                    "params": {"targetId": info["targetId"], "flatten": True},
                                }
                            )
                            session_id = None
                            for _ in range(5):
                                m = await ws.receive_json(timeout=2)
                                if m.get("id") == 31:
                                    session_id = m.get("result", {}).get("sessionId")
                                    break
                            if session_id:
                                await ws.send_json(
                                    {
                                        "id": 32,
                                        "sessionId": session_id,
                                        "method": "Runtime.evaluate",
                                        "params": {"expression": fill_js, "returnByValue": True},
                                    }
                                )
                                for _ in range(5):
                                    m = await ws.receive_json(timeout=2)
                                    if m.get("id") == 32:
                                        if m.get("result", {}).get("result", {}).get("value") is True:
                                            did_fill = True
                                        break
        except Exception:
            pass

    return switched_tab, did_fill


class EdgeLoginManager:
    """Manages isolated Edge CDP login popups and silent headless Cookie refresh."""

    def __init__(self, log_cb: Callable[[str, str], Awaitable[None]] | None = None) -> None:
        self._lock = asyncio.Lock()
        self._active_proc: subprocess.Popen | None = None
        self._login_in_progress = False
        self._cancel_requested = False
        self._log_cb = log_cb

    @property
    def is_logging_in(self) -> bool:
        return self._login_in_progress

    async def _log(self, level: str, msg: str) -> None:
        if self._log_cb:
            await self._log_cb(level, msg)

    async def cancel_login(self) -> None:
        self._cancel_requested = True
        if self._active_proc is not None:
            _kill_process_tree(self._active_proc)
            self._active_proc = None

    async def clear_browser_session(self) -> tuple[bool, str]:
        async with self._lock:
            if self._active_proc is not None:
                _kill_process_tree(self._active_proc)
                self._active_proc = None
            try:
                if BROWSER_PROFILE_DIR.exists():
                    shutil.rmtree(BROWSER_PROFILE_DIR)
                BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                return True, "已清除浏览器持久化登录会话"
            except Exception as exc:
                return False, f"清除会话失败: {exc}"

    async def refresh_cookie_silently(self, timeout_sec: int = 16) -> tuple[str | None, QuarkAccountStatus | None]:
        """Use the persistent browser profile in headless mode to silently renew Quark Cookie."""
        browser = find_browser_executable()
        if not browser:
            await self._log("error", "未检测到 Microsoft Edge 或 Chrome，无法执行静默续期")
            return None, None

        async with self._lock:
            ensure_data_dirs()
            port = _pick_free_port()
            cmd = [
                str(browser),
                "--headless=new",
                f"--user-data-dir={BROWSER_PROFILE_DIR}",
                f"--remote-debugging-port={port}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-sync",
                "--disable-fre",
                QUARK_LOGIN_URL,
            ]
            await self._log("info", "正在尝试利用持久化会话静默刷新夸克 Cookie...")
            creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            self._active_proc = proc
            ws_url = None
            try:
                async with aiohttp.ClientSession() as session:
                    ver = await _cdp_get_version(session, port, retries=30)
                    if not ver or not ver.get("webSocketDebuggerUrl"):
                        await self._log("warn", "静默刷新浏览器 CDP 启动超时")
                        return None, None

                    ws_url = ver["webSocketDebuggerUrl"]
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + timeout_sec
                    last_checked_cookie = ""

                    # Give pan.quark.cn a moment to execute session refresh redirects
                    await asyncio.sleep(2.0)

                    while loop.time() < deadline:
                        if not await _login_window_alive(proc, session, port, ws_url):
                            break
                        try:
                            raw_cookies = await _cdp_get_all_cookies(session, ws_url)
                            cookie_str, has_auth = _build_quark_cookie_string(raw_cookies)
                            if has_auth and cookie_str and cookie_str != last_checked_cookie:
                                last_checked_cookie = cookie_str
                                status = await verify_quark_cookie(cookie_str)
                                if status.valid:
                                    await self._log("info", f"静默刷新 Cookie 成功（账号：{status.nickname}）")
                                    return cookie_str, status
                        except Exception:
                            pass
                        await asyncio.sleep(1.2)

                    await self._log("warn", "本次未能通过浏览器续期，原有登录信息已保留")
                    return None, None
            finally:
                await _close_login_browser(proc, ws_url)
                self._active_proc = None

    async def interactive_login(
        self,
        account: str = "",
        password: str = "",
        auto_fill: bool = True,
        preferred_tab: str = "qr",
        timeout_sec: int = 300,
    ) -> tuple[str | None, QuarkAccountStatus | None, str]:
        """Launch visible Edge popup to pan.quark.cn, auto-fill optional account, capture HttpOnly Cookie."""
        browser = find_browser_executable()
        if not browser:
            return None, None, "未检测到 Microsoft Edge 或 Chrome 浏览器"

        if self._login_in_progress:
            return None, None, "登录窗口已在运行中，请在弹出的窗口中完成登录"

        async with self._lock:
            self._cancel_requested = False
            ensure_data_dirs()
            port = _pick_free_port()

            cmd = [
                str(browser),
                f"--user-data-dir={BROWSER_PROFILE_DIR}",
                f"--remote-debugging-port={port}",
                f"--app={QUARK_LOGIN_URL}",
                "--window-size=1080,760",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-sync",
                "--disable-fre",
            ]
            await self._log("info", "正在弹出夸克网盘登录窗口，请扫码或使用手机号登录...")
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._active_proc = proc
            ws_url = None
            self._login_in_progress = True

            try:
                async with aiohttp.ClientSession() as session:
                    ver = await _cdp_get_version(session, port, retries=40)
                    if not ver or not ver.get("webSocketDebuggerUrl"):
                        return None, None, "无法连接登录窗口的调试接口（CDP），请关闭占用浏览器后重试"

                    ws_url = ver["webSocketDebuggerUrl"]
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + timeout_sec
                    last_failed_cookie = ""
                    switched_tab = False
                    autofilled = False

                    while loop.time() < deadline:
                        if self._cancel_requested:
                            return None, None, "已取消登录"
                        if not await _login_window_alive(proc, session, port, ws_url):
                            return None, None, "登录窗口已关闭，未完成登录"

                        # Best-effort autofill if user saved account/phone
                        if auto_fill and account and not autofilled:
                            switched_tab, did_fill = await _cdp_try_autofill(
                                session,
                                port,
                                account=account,
                                password=password,
                                preferred_tab=preferred_tab,
                                switched_tab=switched_tab,
                            )
                            if did_fill:
                                autofilled = True
                                await self._log("info", "已自动填充保存的夸克账号信息，请完成验证并登录")

                        # Poll cookies (including HttpOnly __puus / __pus)
                        try:
                            raw_cookies = await _cdp_get_all_cookies(session, ws_url)
                            cookie_str, has_auth = _build_quark_cookie_string(raw_cookies)
                            if has_auth and cookie_str and cookie_str != last_failed_cookie:
                                status = await verify_quark_cookie(cookie_str)
                                if status.valid:
                                    await self._log(
                                        "info",
                                        f"已自动捕获有效 Cookie！欢迎回来，{status.nickname}，正在关闭登录窗口...",
                                    )
                                    # Brief pause so browser flushes persistent cookies to disk
                                    await asyncio.sleep(0.8)
                                    return cookie_str, status, "登录成功并已获取 Cookie"
                                else:
                                    last_failed_cookie = cookie_str
                        except Exception:
                            pass

                        await asyncio.sleep(1.0)

                    return None, None, "登录超时，请重试"
            finally:
                await _close_login_browser(proc, ws_url)
                self._active_proc = None
                self._login_in_progress = False
