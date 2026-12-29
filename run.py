"""Entrypoint for QuarkDrive WebDAV Desktop Manager."""
from __future__ import annotations

import argparse
import atexit
import ctypes
import http.client
import json
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

if len(sys.argv) == 3 and sys.argv[1] == "--interrupt-mount" and sys.argv[2].isdecimal():
    from backend.mount_signal import interrupt_child
    sys.exit(interrupt_child(int(sys.argv[2])))


ROOT_DIR = Path(__file__).resolve().parent
from backend.config import DATA_DIR, load_config
DATA_DIR.mkdir(parents=True, exist_ok=True)
APP_LOG_FILE = DATA_DIR / "app.log"

# Crucial for pythonw.exe (no console): sys.stdout/sys.stderr are None,
# which makes uvicorn's default logging crash on .isatty().
if sys.stdout is None or sys.stderr is None:
    _log_fh = open(APP_LOG_FILE, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _log_fh  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = _log_fh  # type: ignore[assignment]

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import uvicorn  # noqa: E402

from backend.server import create_app  # noqa: E402
from backend.tray import WindowsTrayIcon, open_desktop_window  # noqa: E402


def _is_already_running(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_manager(port: int) -> bool:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        return response.status == 200 and json.loads(response.read(256)).get("app") == "quarkdrive-webdav-gui"
    except Exception:
        return False
    finally:
        conn.close()


def _show_error_box(title: str, message: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="QuarkDrive WebDAV GUI Manager")
    parser.add_argument("--port", type=int, default=0, help="Override local UI server port")
    parser.add_argument("--silent-start", action="store_true", help="Start in tray without opening desktop window")
    parser.add_argument("--no-tray", action="store_true", help="Disable Windows system tray icon")
    parser.add_argument("--no-window", action="store_true", help="Do not auto-open desktop window")
    args = parser.parse_args()

    cfg = load_config()
    port = args.port or cfg.ui_port or 18680
    ui_url = f"http://127.0.0.1:{port}"

    # Single-instance guard: if already running, just bring up the desktop UI window!
    if _is_already_running(port):
        if not args.silent_start and not args.no_window:
            if _is_manager(port):
                open_desktop_window(ui_url)
            else:
                _show_error_box("管理端口占用", f"本机端口 {port} 已占用，请先退出旧版管理器或使用 --port 指定其他端口。")
        return

    app, controller = create_app()
    server_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
        access_log=False,
        ws="none",
        timeout_graceful_shutdown=4,
    )
    server = uvicorn.Server(server_config)

    tray: WindowsTrayIcon | None = None

    def _graceful_quit() -> None:
        server.should_exit = True
        if controller._loop and not controller._loop.is_closed():
            controller._loop.call_soon_threadsafe(controller.request_shutdown)
        if tray:
            tray.stop()

    controller.set_quit_callback(_graceful_quit)
    atexit.register(controller.rclone_mounter.force_kill_sync)
    atexit.register(controller.runner.force_kill_sync)

    if not args.no_tray:
        tray = WindowsTrayIcon(ui_url=ui_url, on_quit=_graceful_quit)
        tray.start()

    if not args.silent_start and not args.no_window:
        def _open_when_ready() -> None:
            for _ in range(50):
                if server.started and _is_manager(port):
                    open_desktop_window(ui_url)
                    return
                time.sleep(0.15)

        threading.Thread(target=_open_when_ready, daemon=True).start()

    server.run()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        tb = traceback.format_exc()
        try:
            with open(APP_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] FATAL:\n{tb}\n")
        except Exception:
            pass
        _show_error_box("夸克 WebDAV 启动失败", f"程序启动异常，详情已写入 {APP_LOG_FILE}：\n\n{tb[-600:]}")
        raise
