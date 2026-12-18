"""Single-command local launcher for the Short Video 9:16 Unified Web Studio."""

from __future__ import annotations

import argparse
import atexit
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

ADS_ROOT = Path(__file__).resolve().parent
DEFAULT_PY312 = Path(r"C:\Users\ACER\AppData\Local\Programs\Python\Python312\python.exe")
_REQUIRED_WEB_MODULES = ("fastapi", "uvicorn", "multipart")


def _can_import_web_deps(python_exe: str) -> bool:
    try:
        proc = subprocess.run(
            [
                python_exe,
                "-c",
                "import sys, fastapi, uvicorn, multipart; assert sys.version_info[:2] == (3, 12)",
            ],
            capture_output=True,
            timeout=15,
        )
        return proc.returncode == 0
    except Exception:
        return False


def resolve_python312() -> str:
    if (
        sys.version_info[:2] == (3, 12)
        and os.path.isfile(sys.executable)
        and all(importlib.util.find_spec(pkg) is not None for pkg in _REQUIRED_WEB_MODULES)
    ):
        return sys.executable

    candidates = []
    if sys.version_info[:2] == (3, 12):
        candidates.append(sys.executable)
    if DEFAULT_PY312.is_file():
        candidates.append(str(DEFAULT_PY312))

    seen = set()
    for cand in candidates:
        norm = os.path.normcase(os.path.abspath(cand))
        if norm in seen or not os.path.isfile(cand):
            continue
        seen.add(norm)
        if _can_import_web_deps(cand):
            return cand

    py_launcher = shutil.which("py")
    if py_launcher:
        try:
            res = subprocess.run(
                [py_launcher, "-3.12", "-c", "import sys; print(sys.executable)"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and res.stdout.strip():
                cand = res.stdout.strip()
                norm = os.path.normcase(os.path.abspath(cand))
                if norm not in seen and os.path.isfile(cand) and _can_import_web_deps(cand):
                    return cand
        except Exception:
            pass

    raise RuntimeError(
        "Could not locate Python 3.12 with fastapi & uvicorn installed. "
        f"Expected {DEFAULT_PY312}."
    )


def _check_health_once(url: str, timeout_s: float = 2.0) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout_s) as resp:
            return getattr(resp, "status", None) == 200
    except Exception:
        return False


def wait_for_health(url: str, timeout_s: float = 45.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _check_health_once(url, timeout_s=3.0):
            return True
        time.sleep(0.35)
    return False


def _terminate_child(proc: subprocess.Popen[Any]) -> int:
    if proc.poll() is not None:
        return int(proc.returncode or 0)
    try:
        proc.terminate()
        return proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        return 1
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        return 1


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Launch Short Video 9:16 Unified Web Studio")
    parser.add_argument("--host", default=os.getenv("WEB_STUDIO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("WEB_STUDIO_PORT", "8000")))
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    args = parser.parse_args(argv)

    py_exe = resolve_python312()
    base_url = f"http://{args.host}:{args.port}"
    health_url = f"{base_url}/api/health"

    if _check_health_once(health_url, timeout_s=1.5):
        print(f"[WebStudio] Server is already running at {base_url}")
        if not args.no_browser:
            webbrowser.open(base_url, new=2)
        return 0

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ADS_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )

    cmd = [
        py_exe,
        "-m",
        "uvicorn",
        "webapp.server:app",
        "--host",
        args.host,
        "--port",
        str(args.port),
    ]
    print(f"[WebStudio] Starting server at {base_url} using {py_exe} ...")
    proc = subprocess.Popen(cmd, cwd=str(ADS_ROOT), env=env)
    shutting_down = False
    prev_handlers: dict[int, Any] = {}

    def _handle_signal(_signum: int, _frame: Any) -> None:
        nonlocal shutting_down
        if not shutting_down:
            shutting_down = True
            print("\n[WebStudio] Shutting down...")
        _terminate_child(proc)
        raise SystemExit(1)

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                prev_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass

    atexit.register(_terminate_child, proc)
    try:
        if wait_for_health(health_url, timeout_s=45.0):
            print(f"[WebStudio] Server is ready at {base_url}")
            if not args.no_browser:
                webbrowser.open(base_url, new=2)
        else:
            print(f"[WebStudio] Warning: health check at {health_url} did not respond in 45s.")
        return proc.wait()
    except (KeyboardInterrupt, SystemExit):
        if not shutting_down:
            shutting_down = True
            print("\n[WebStudio] Shutting down...")
        return _terminate_child(proc)
    finally:
        _terminate_child(proc)
        atexit.unregister(_terminate_child)
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError):
                pass


if __name__ == "__main__":
    raise SystemExit(main())
