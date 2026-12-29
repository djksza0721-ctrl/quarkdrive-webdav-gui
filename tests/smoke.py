"""Windows offline integration checks. Only use a fresh temporary profile."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


def run(exe):
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        url = f"http://127.0.0.1:{port}"
        env = dict(os.environ, QUARK_GUI_DATA_DIR=tmp, PATH=os.environ["SystemRoot"] + r"\System32")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def request(path, data=None, code=200, **headers):
            req = urllib.request.Request(url + path, headers={"X-Quark-GUI": "1", **headers},
                                         data=json.dumps(data).encode() if data is not None else None)
            try:
                response = opener.open(req, timeout=5)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                body = response.read()
                assert response.code == code, (response.code, path, body[:200])
                return json.loads(body) if path.startswith("/api/") else body

        proc = subprocess.Popen([exe, "--no-window", "--port", str(port)], env=env, cwd=tmp)
        try:
            for _ in range(60):
                try:
                    if request("/"):
                        break
                except OSError:
                    time.sleep(.2)
            else:
                log = Path(tmp) / "app.log"
                raise RuntimeError(log.read_text(encoding="utf-8") if log.exists() else f"Exit: {proc.poll()}")
            state = request("/api/state")
            assert state["webdav"]["exe_exists"] and state["drive"]["webclient"]["rclone_available"]
            assert not state["credentials"]["has_cookie"] and not state["webdav"]["running"]
            for file in ("app.js", "app.svg", "app.ico", "styles.css"):
                assert request("/static/" + file)
            request("/api/state", code=403, Host="example.org")
            request("/api/config", {"port": 0}, code=400)
            request("/api/config", {"port": port}, code=400)
            request("/api/config", {"port": 8765}, code=403, Origin="https://example.org")
            request("/api/config", {"upload_wait_timeout": 0, "theme": "light"}, Origin=url)
            assert request("/api/state")["config"]["upload_wait_timeout"] == 0
            request("/api/drive/unmount", {"drive_letter": "*"}, code=400)
            request("/api/webdav/start", {}, code=400)
            request("/api/credentials", {"webdav_auth_password": "local-test-only"})
            assert b"local-test-only" not in (Path(tmp)/"vault.bin").read_bytes()
            assert request("/api/credentials/reveal", {"field": "webdav_auth_password"}) == {
                "ok": True, "webdav_auth_password": "local-test-only"}
            with opener.open(url+"/api/events", timeout=4) as events:
                assert json.loads(events.readline()[6:])["type"] == "init"
                request("/api/app/quit", {})
                assert proc.wait(timeout=9) == 0
            print("PASS: UI, assets, runtime, SSE, config, validation, guard, vault, drive safety, exit")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            log = Path(tmp)/"app.log"
            if log.exists() and log.stat().st_size:
                print(log.read_text(encoding="utf-8")[-1800:])


if __name__ == "__main__":
    run(str(Path(sys.argv[1]).resolve()))
