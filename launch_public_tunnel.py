"""1-Click Free Public HTTPS Launcher for Short Video 9:16 Web Studio via Cloudflare Quick Tunnel."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLOUDFLARED = ROOT / "portable_tools" / "cloudflared.exe"
PUBLIC_URL_FILE = ROOT / "output" / "public_url.txt"
URL_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


def _parse_port() -> int:
    for idx, arg in enumerate(sys.argv[1:], start=1):
        if arg == "--port" and idx + 1 < len(sys.argv):
            return int(sys.argv[idx + 1])
        if arg.startswith("--port="):
            return int(arg.split("=", 1)[1])
    return int(os.getenv("WEB_STUDIO_PORT", "8000"))


def _is_healthy(health_url: str) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(health_url, timeout=2.0) as resp:
            return getattr(resp, "status", 0) == 200
    except Exception:
        return False


def main() -> int:
    if not CLOUDFLARED.is_file():
        print(f"[PublicTunnel] ERROR: Missing {CLOUDFLARED}")
        return 1

    port = _parse_port()
    local_url = f"http://127.0.0.1:{port}"
    health_url = f"{local_url}/api/health"

    server_proc = None
    if not _is_healthy(health_url):
        print(f"[PublicTunnel] Starting Web Studio server at {local_url} ...")
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        server_proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "webapp.server:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(ROOT),
            env=env,
        )
        deadline = time.time() + 45
        while time.time() < deadline:
            if _is_healthy(health_url):
                break
            if server_proc.poll() is not None:
                print("[PublicTunnel] ERROR: Web Studio exited prematurely.")
                return 1
            time.sleep(0.5)
        if not _is_healthy(health_url):
            print("[PublicTunnel] ERROR: Web Studio health check timed out.")
            return 1
        print("[PublicTunnel] Web Studio is healthy (200 OK).")
    else:
        print(f"[PublicTunnel] Web Studio already running at {local_url}.")

    print("[PublicTunnel] Starting free Cloudflare Quick Tunnel (no account required)...")
    tunnel_proc = subprocess.Popen(
        [str(CLOUDFLARED), "tunnel", "--protocol", "http2", "--url", local_url, "--no-autoupdate"],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    public_url = None
    try:
        assert tunnel_proc.stdout is not None
        for line in tunnel_proc.stdout:
            if "Registered tunnel connection" in line or " ERR " in line:
                print(line.rstrip(), flush=True)
            m = URL_RE.search(line)
            if m and not public_url:
                public_url = m.group(0)
                PUBLIC_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
                PUBLIC_URL_FILE.write_text(public_url + "\n", encoding="utf-8")
                print("\n" + "=" * 68)
                print(f"  PUBLIC HTTPS URL (100% FREE): {public_url}")
                print(f"  Saved to: {PUBLIC_URL_FILE}")
                print("  Keep this window open to stay online. Press Ctrl+C to stop.")
                print("=" * 68 + "\n", flush=True)
        return tunnel_proc.wait()
    except KeyboardInterrupt:
        print("\n[PublicTunnel] Stopping tunnel...")
        return 0
    finally:
        if tunnel_proc.poll() is None:
            tunnel_proc.terminate()
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
