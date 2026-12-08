"""Start or reuse both local AgentHub services, then open the workspace dashboard."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler
import webbrowser


BACKEND = Path(__file__).resolve().parent
FRONTEND = BACKEND.parent / "frontend"
API_URL = "http://127.0.0.1:8012"
WEB_URL = "http://127.0.0.1:3000"
LANDING = WEB_URL + "/"
local_http = build_opener(ProxyHandler({}))


def matches(url, predicate):
    try:
        with local_http.open(url, timeout=3) as response:
            return predicate(response.read(512_000))
    except (OSError, URLError, ValueError):
        return False


def api_ready():
    return matches(API_URL + "/", lambda body: json.loads(body) == {"message": "AgentHub API is running"})


def page_ready():
    return matches(LANDING, lambda body: b"<title>AgentHub</title>" in body)


def proxy_ready():
    def agenthub_services(body):
        data = json.loads(body)
        return isinstance(data, list) and any(isinstance(s, dict) and s.get("id") == "antigravity" for s in data)

    return matches(WEB_URL + "/api/services", agenthub_services)


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except ConnectionRefusedError:
        return False
    except TimeoutError:
        return False
    except PermissionError as exc:
        raise RuntimeError(f"Windows denied access to 127.0.0.1:{port} ({exc}).") from exc


def wait_ready(label, ready, children, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for child in children:
            if child.poll() is not None:
                raise RuntimeError(f"{label}: a server exited with code {child.returncode}. See its output above.")
        if ready():
            return
        time.sleep(0.4)
    raise RuntimeError(f"{label} did not respond. Check the server output and port shown above.")


def ensure_service(label, port, ready, command, cwd, children, env=None):
    if listening(port):
        print(f"Checking the service already on port {port}...", flush=True)
    else:
        print(f"Starting {label} on port {port}...", flush=True)
        children.append(subprocess.Popen(command, cwd=cwd, env=env))
    wait_ready(f"{label} (port {port})", ready, children)


def run():
    node = shutil.which("node")
    next_cli = FRONTEND / "node_modules/next/dist/bin/next"
    children = []
    try:
        ensure_service("AgentHub API", 8012, api_ready, [sys.executable, "start_local.py"], BACKEND, children)
        if not (node and next_cli.is_file()) and not listening(3000):
            raise RuntimeError("Install Node.js and run npm ci in the frontend folder before starting AgentHub.")
        ensure_service("AgentHub web", 3000, page_ready,
                       [node or "node", str(next_cli), "dev", "--hostname", "127.0.0.1", "--port", "3000"],
                       FRONTEND, children, {**os.environ, "AGENTHUB_BACKEND_URL": API_URL})
        wait_ready("AgentHub web API (/api/services)", proxy_ready, children)
        print(f"AgentHub is ready: {LANDING}", flush=True)
        if "--no-browser" not in sys.argv:
            webbrowser.open(LANDING)
        if children:
            print("Keep this window open. Press Ctrl+C to stop.", flush=True)
        while children:
            for child in children:
                if child.poll() is not None:
                    raise RuntimeError(f"A server stopped (exit code {child.returncode}).")
            time.sleep(1)
    finally:
        for child in reversed(children):
            if child.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], capture_output=True)
                else:
                    child.terminate()


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as exc:
        sys.exit(f"AgentHub startup failed: {exc}")
