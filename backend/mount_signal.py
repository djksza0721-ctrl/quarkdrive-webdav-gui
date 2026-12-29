"""Short-lived helper: never attach the GUI to the mount's console."""
import ctypes
import os
import sys

import psutil
import pywintypes
import win32console


def interrupt_child(pid: int) -> int:
    try:
        child = psutil.Process(pid)
        if child.ppid() != os.getppid() or child.name().lower() != "rclone.exe":
            return 1
        if child.cmdline()[1:2] != ["mount"]:
            return 1
        win32console.AttachConsole(pid)
        # Never broadcast to other sessions or to the desktop manager.
        if set(win32console.GetConsoleProcessList()) != {pid, os.getpid()}:
            return 1
        if not ctypes.windll.kernel32.SetConsoleCtrlHandler(None, True):
            return 1
        win32console.GenerateConsoleCtrlEvent(0, 0)
        # Keep the ignore handler for the lifetime of this helper.
        try:
            child.wait(timeout=2)
        except psutil.TimeoutExpired:
            pass
        return 0
    except (psutil.Error, pywintypes.error, OSError):
        return 1


if __name__ == "__main__":
    sys.exit(interrupt_child(int(sys.argv[1])))
