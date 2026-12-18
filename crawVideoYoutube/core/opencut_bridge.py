"""Bridge between TubeCrawlerPro and the locally installed OpenCut editor (`d:\\ADS\\OpenCut`)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional

from .youtube_engine import YouTubeEngine, get_ffmpeg_path

logger = logging.getLogger(__name__)

DEFAULT_OPENCUT_BASE_URL = os.environ.get("OPENCUT_BASE_URL", "http://localhost:3000").rstrip("/")
DEFAULT_OPENCUT_HEALTH_URL = os.environ.get(
    "OPENCUT_HEALTH_URL", "http://127.0.0.1:3000/api/health"
)


def _subprocess_kwargs() -> Dict[str, Any]:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _resolve_opencut_dir(opencut_dir: Optional[str] = None) -> str:
    """Resolve and validate the `d:\\ADS\\OpenCut` directory."""
    candidates: List[Optional[str]] = []
    if opencut_dir is not None:
        candidates.append(opencut_dir)
    else:
        candidates.extend([
            os.environ.get("TUBE_CRAWLER_OPENCUT_DIR"),
            os.environ.get("OPENCUT_DIR"),
        ])
        if getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            cur = exe_dir
            for _ in range(4):
                candidates.append(os.path.join(cur, "OpenCut"))
                parent = os.path.dirname(cur)
                if parent == cur:
                    break
                cur = parent
        else:
            core_dir = os.path.dirname(os.path.abspath(__file__))
            candidates.append(os.path.abspath(os.path.join(core_dir, "..", "..", "OpenCut")))
            candidates.append(os.path.join(os.getcwd(), "OpenCut"))
        candidates.append(r"d:\ADS\OpenCut")

    for cand in candidates:
        if not cand:
            continue
        abs_cand = os.path.abspath(cand)
        web_pkg = os.path.join(abs_cand, "apps", "web", "package.json")
        root_pkg = os.path.join(abs_cand, "package.json")
        if os.path.isdir(abs_cand) and (os.path.isfile(web_pkg) or os.path.isfile(root_pkg)):
            return abs_cand

    target = os.path.abspath(opencut_dir) if opencut_dir else r"d:\ADS\OpenCut"
    raise FileNotFoundError(f"Invalid or missing OpenCut directory: {target}")


def _resolve_bun_executable() -> str:
    """Locate the `bun` executable on PATH or under `~/.bun/bin`."""
    found = shutil.which("bun")
    if found and os.path.isfile(found):
        return found

    home_bun = Path.home() / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun")
    if home_bun.is_file():
        return str(home_bun)

    raise FileNotFoundError("Could not locate 'bun' executable on PATH or ~/.bun/bin")


def build_opencut_editor_url(
    video_path: str,
    base_url: Optional[str] = None,
) -> str:
    """
    Build the OpenCut `/editor/new?importPath=<url-encoded-path>` URL.
    Preserves exact path characters (spaces, brackets, Unicode, &, #) on query round-trip.
    """
    if not video_path or not isinstance(video_path, str):
        raise ValueError("video_path must be a non-empty string")

    resolved_base = (base_url or DEFAULT_OPENCUT_BASE_URL or "http://localhost:3000").rstrip("/")
    encoded_path = urllib.parse.quote(video_path, safe="")
    return f"{resolved_base}/editor/new?importPath={encoded_path}"


def _check_health(health_url: str, timeout_s: float = 2.5) -> bool:
    try:
        req = urllib.request.Request(health_url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            return status == 200
    except Exception:
        return False


def ensure_opencut_running(
    opencut_dir: Optional[str] = None,
    timeout_s: float = 60.0,
) -> str:
    """
    Ensure the local OpenCut web server is reachable at `/api/health`.
    If not already running, starts `bun run start` (or `bun run dev`) in `apps/web`
    and waits up to `timeout_s` seconds for `/api/health` to return HTTP 200.
    Returns the base URL (e.g. `http://localhost:3000`).
    """
    health_url = DEFAULT_OPENCUT_HEALTH_URL
    parsed_health = urllib.parse.urlparse(health_url)
    port = parsed_health.port or 3000
    base_url = f"{parsed_health.scheme or 'http'}://localhost:{port}"

    if _check_health(health_url, timeout_s=min(2.5, max(0.5, float(timeout_s)))):
        return base_url

    resolved_dir = _resolve_opencut_dir(opencut_dir)
    web_dir = os.path.join(resolved_dir, "apps", "web")
    if not os.path.isdir(web_dir):
        web_dir = resolved_dir

    bun_exe = _resolve_bun_executable()
    next_build_id = os.path.join(web_dir, ".next", "BUILD_ID")
    script_name = "start" if os.path.isfile(next_build_id) else "dev"

    env = os.environ.copy()
    env.setdefault("PORT", str(port))
    env.setdefault("HOSTNAME", "127.0.0.1")
    if script_name == "start":
        env["NODE_ENV"] = "production"

    proc = subprocess.Popen(
        [bun_exe, "run", script_name],
        cwd=web_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        **_subprocess_kwargs(),
    )

    deadline = time.monotonic() + max(0.5, float(timeout_s))
    while time.monotonic() < deadline:
        if _check_health(health_url, timeout_s=1.5):
            return base_url
        if proc.poll() is not None:
            if _check_health(health_url, timeout_s=1.0):
                return base_url
            raise RuntimeError(
                f"OpenCut server process exited early with code {proc.returncode}"
            )
        time.sleep(0.35)

    if _check_health(health_url, timeout_s=1.5):
        return base_url

    raise TimeoutError(
        f"Timed out after {timeout_s}s waiting for OpenCut server at {health_url}"
    )


def ensure_browser_compatible_mp4(video_path: str) -> str:
    """
    Verify that `video_path` is an H.264/AAC `.mp4` suitable for WebCodecs/Chromium in OpenCut.
    If not (e.g. `.mkv`, `.webm`, VP9/MPEG4/PCM), transcode to a sidecar `<stem>_opencut_h264.mp4`.
    """
    if not video_path or not isinstance(video_path, str):
        raise ValueError("video_path must be a non-empty string")

    abs_path = os.path.abspath(video_path)
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Video file not found: {abs_path}")

    engine = YouTubeEngine()
    probe = engine.probe_video_file(abs_path)
    ext = os.path.splitext(abs_path)[1].lower()
    v_codec = (probe.get("video_codec") or "").lower()
    a_codec = (probe.get("audio_codec") or "").lower()
    has_audio = bool(probe.get("has_audio", False))

    is_compatible = (
        ext == ".mp4"
        and v_codec == "h264"
        and (not has_audio or a_codec == "aac")
    )
    if is_compatible:
        return abs_path

    parent_dir = os.path.dirname(abs_path)
    stem = os.path.splitext(os.path.basename(abs_path))[0]
    sidecar_path = os.path.join(parent_dir, f"{stem}_opencut_h264.mp4")

    ffmpeg_exe = engine.ffmpeg_path or get_ffmpeg_path()
    cmd = [
        ffmpeg_exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        abs_path,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
    ]
    if has_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.append("-an")
    cmd.extend(["-movflags", "+faststart", sidecar_path])

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        **_subprocess_kwargs(),
    )
    if proc.returncode != 0 or not os.path.isfile(sidecar_path):
        raise RuntimeError(
            f"Failed to transcode '{abs_path}' to H.264/AAC MP4: {proc.stderr}"
        )

    return os.path.abspath(sidecar_path)


def open_video_in_opencut(
    video_path: str,
    opencut_dir: Optional[str] = None,
    open_browser: bool = True,
    timeout_s: float = 60.0,
) -> Dict[str, Any]:
    """
    Ensure `video_path` exists and is browser-compatible (H.264/AAC `.mp4`),
    ensure the local OpenCut server is running, construct the `/editor/new?importPath=...` URL,
    and optionally open it in the system browser.
    """
    if not video_path or not isinstance(video_path, str):
        raise FileNotFoundError("No video path provided for OpenCut")

    abs_input = os.path.abspath(video_path)
    if not os.path.isfile(abs_input):
        raise FileNotFoundError(f"Video file does not exist: {abs_input}")

    compatible_path = ensure_browser_compatible_mp4(abs_input)
    transcoded = os.path.normcase(compatible_path) != os.path.normcase(abs_input)

    base_url = ensure_opencut_running(opencut_dir=opencut_dir, timeout_s=timeout_s)
    editor_url = build_opencut_editor_url(compatible_path, base_url=base_url)

    browser_opened = False
    if open_browser:
        try:
            browser_opened = bool(webbrowser.open(editor_url, new=2))
        except Exception as exc:
            logger.warning("Failed to launch browser for OpenCut URL %s: %s", editor_url, exc)

    return {
        "success": True,
        "url": editor_url,
        "base_url": base_url,
        "file_path": compatible_path,
        "original_file_path": abs_input,
        "transcoded": transcoded,
        "browser_opened": browser_opened,
    }
