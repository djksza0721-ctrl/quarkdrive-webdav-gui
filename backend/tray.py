"""Native Windows System Tray icon (pywin32) and Edge --app desktop window launcher."""
from __future__ import annotations

import subprocess
import threading
import webbrowser
from typing import Callable

import win32api
import win32con
import win32gui

from .config import BASE_DIR, UI_PROFILE_DIR, ensure_data_dirs
from .edge_login import find_browser_executable

WM_TRAYICON = win32con.WM_USER + 20
ID_OPEN_UI = 1001
ID_QUIT_APP = 1002


def open_desktop_window(url: str) -> None:
    """Open the frontend in Edge/Chrome --app mode for a clean native desktop look."""
    browser = find_browser_executable()
    if browser:
        ensure_data_dirs()
        cmd = [
            str(browser),
            f"--user-data-dir={UI_PROFILE_DIR}",
            f"--app={url}",
            "--window-size=1140,780",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-fre",
        ]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except Exception:
            pass
    webbrowser.open(url)


class WindowsTrayIcon:
    """Lightweight Windows system tray icon running on a daemon thread."""

    def __init__(self, ui_url: str, on_quit: Callable[[], None]) -> None:
        self.ui_url = ui_url
        self.on_quit = on_quit
        self._hwnd = None
        self._nid = None
        self._taskbar_created_msg = win32gui.RegisterWindowMessage("TaskbarCreated")
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="WindowsTray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._hwnd:
            try:
                win32gui.PostMessage(self._hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass

    def _run(self) -> None:
        wc = win32gui.WNDCLASS()
        hinst = wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "QuarkDriveWebDAVTrayClass"
        wc.lpfnWndProc = self._wnd_proc
        try:
            class_atom = win32gui.RegisterClass(wc)
        except Exception:
            class_atom = wc.lpszClassName

        style = win32con.WS_OVERLAPPED | win32con.WS_SYSMENU
        self._hwnd = win32gui.CreateWindow(
            class_atom,
            "QuarkDrive WebDAV",
            style,
            0,
            0,
            win32con.CW_USEDEFAULT,
            win32con.CW_USEDEFAULT,
            0,
            0,
            hinst,
            None,
        )
        win32gui.UpdateWindow(self._hwnd)

        try:
            hicon = win32gui.LoadImage(0, str(BASE_DIR / "frontend" / "app.ico"),
                                       win32con.IMAGE_ICON, 0, 0,
                                       win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
        except Exception:
            hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        self._nid = (self._hwnd, 0, flags, WM_TRAYICON, hicon, "夸克网盘 WebDAV 管理器（双击打开）")
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, self._nid)
        except Exception:
            return

        win32gui.PumpMessages()

    def _show_menu(self) -> None:
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_OPEN_UI, "打开夸克 WebDAV 管理界面")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_QUIT_APP, "停止挂载并退出")
        pos = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(self._hwnd)
        win32gui.TrackPopupMenu(
            menu,
            win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN,
            pos[0],
            pos[1],
            0,
            self._hwnd,
            None,
        )
        win32gui.PostMessage(self._hwnd, win32con.WM_NULL, 0, 0)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == self._taskbar_created_msg and self._nid is not None:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, self._nid)
            except Exception:
                pass
            return 0
        if msg == WM_TRAYICON:
            if lparam == win32con.WM_LBUTTONDBLCLK:
                open_desktop_window(self.ui_url)
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_menu()
            return 0
        elif msg == win32con.WM_COMMAND:
            cmd_id = win32api.LOWORD(wparam)
            if cmd_id == ID_OPEN_UI:
                open_desktop_window(self.ui_url)
            elif cmd_id == ID_QUIT_APP:
                self._cleanup_icon()
                self.on_quit()
            return 0
        elif msg == win32con.WM_CLOSE:
            self._cleanup_icon()
            win32gui.DestroyWindow(hwnd)
            return 0
        elif msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _cleanup_icon(self) -> None:
        if self._hwnd:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._hwnd, 0))
            except Exception:
                pass
