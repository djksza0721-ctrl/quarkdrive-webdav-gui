"""Manual Windows smoke test. Uses an unused letter and a local read-only fixture."""
import sys
import os
if len(sys.argv) == 3 and sys.argv[1] == "--interrupt-mount" and sys.argv[2].isdecimal():
    from backend.mount_signal import interrupt_child
    sys.exit(interrupt_child(int(sys.argv[2])))


import socket
import subprocess
import tempfile
import tkinter as tk
from pathlib import Path

import win32file
import win32api

sandbox = tempfile.TemporaryDirectory()
os.environ["QUARK_GUI_DATA_DIR"] = sandbox.name
from backend import drive_mount as dm

root = tk.Tk()
root.title("QuarkDrive Mount Check")
root.geometry("540x310")
status = tk.StringVar(value="Ready")
tk.Label(root, textvariable=status, wraplength=515, font=("Segoe UI", 12)).pack(pady=10)
fixture = Path(sandbox.name) / "fixture"
fixture.mkdir()
(fixture / "check.txt").write_bytes(b"local fixture")
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
service = subprocess.Popen([str(dm.find_rclone_executable()), "serve", "webdav", str(fixture),
                            "--addr", f"127.0.0.1:{port}", "--read-only", "--config", "NUL"],
                           creationflags=subprocess.CREATE_NO_WINDOW)
manager = dm.RcloneMountManager()
letter = next(d for d in ("Z:", "Y:", "X:") if dm._letter_free(d))
mode = ""


def log(txt):
    status.set(txt)


def run(action):
    global mode
    try:
        if action == "Remove":
            if mode == "WinFsp":
                proc = manager._proc
                ok, msg = manager.unmount()
                msg += f" exit={proc.poll()}"
            elif mode == "WebClient":
                ok, msg = dm.unmount_windows_drive(letter, port)
            else:
                return
            if ok:
                mode = ""
            log(f"{msg} free={dm._letter_free(letter)}")
        elif not mode:
            if not dm._letter_free(letter):
                return log("Drive already in use")
            if action == "WinFsp":
                ok, msg = manager.mount(letter, port, False, read_only=True)
            else:
                ok, msg = dm.mount_windows_drive(letter, port, False)
            if ok:
                mode = action
                path = Path(letter + "/check.txt")
                assert path.read_bytes() == b"local fixture"
                msg += f" read OK, type={win32file.GetDriveType(letter + chr(92))}"
            log(msg)
    except Exception as exc:
        status.set(repr(exc))


def close():
    if mode == "WebClient":
        run("Remove")
    manager.force_kill_sync()
    service.terminate()
    service.wait(timeout=5)
    root.destroy()


for button in ("WinFsp", "WebClient", "Remove"):
    tk.Button(root, text=button, command=lambda b=button: run(b), width=24, height=2).pack(pady=2)
tk.Button(root, text="Exit", command=close, width=24, height=2).pack(pady=2)
root.protocol("WM_DELETE_WINDOW", close)
root.mainloop()
