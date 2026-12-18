"""Stage 4 OpenCut (:3000) bridge service reusing `crawVideoYoutube.core.opencut_bridge`."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from webapp.config import ensure_craw_namespace, get_settings
from webapp.job_store import JobStore, default_job_store
from webapp.media_utils import ensure_standard_mp4

ensure_craw_namespace()

import crawVideoYoutube.core.opencut_bridge as opencut_bridge  # noqa: E402


def get_stage4_status(job_id: str, job_store: JobStore = default_job_store) -> Dict[str, Any]:
    """Return Stage 4 readiness, master video URL, and OpenCut health status."""
    job_store.get_job_payload(job_id)  # validates job exists
    settings = get_settings()
    master_path = job_store.artifact_path(job_id, "master")
    master_ready = master_path.is_file() and master_path.stat().st_size > 0
    opencut_running = bool(opencut_bridge._check_health(settings.opencut_health_url, timeout_s=1.5))
    return {
        "job_id": job_id,
        "master_ready": master_ready,
        "master_url": f"/api/jobs/{job_id}/media/master.mp4" if master_ready else "",
        "opencut_running": opencut_running,
        "opencut_url": settings.opencut_url,
    }


def open_job_in_opencut(
    job_id: str,
    job_store: JobStore = default_job_store,
    open_browser: bool = False,
    timeout_s: float = 60.0,
) -> Dict[str, Any]:
    """
    Ensure `master.mp4` is browser-compatible H.264/AAC MP4, ensure OpenCut `:3000` is running,
    and return the `/editor/new?importPath=...` URL.
    """
    job_store.get_job_payload(job_id)
    master_path = job_store.artifact_path(job_id, "master")
    if not master_path.is_file() or master_path.stat().st_size == 0:
        raise FileNotFoundError(f"master.mp4 not found for job {job_id}")

    # Guarantee standard MP4 (H.264 + AAC + yuv420p + faststart) before handing off to OpenCut.
    try:
        ensure_standard_mp4(master_path)
    except (ValueError, RuntimeError) as exc:
        raise ValueError(f"Invalid master.mp4 for job {job_id}: {exc}") from exc

    settings = get_settings()
    result = opencut_bridge.open_video_in_opencut(
        video_path=str(master_path),
        opencut_dir=str(settings.opencut_dir),
        open_browser=open_browser,
        timeout_s=timeout_s,
    )

    job_store.update_job(job_id, status="stage4_opencut_opened")

    return {
        "job_id": job_id,
        "editor_url": result["url"],
        "import_path": result["file_path"],
        "original_file_path": result.get("original_file_path", str(master_path)),
        "transcoded": bool(result.get("transcoded", False)),
        "browser_opened": bool(result.get("browser_opened", False)),
        "opencut_running": True,
    }


def complete_stage4(
    job_id: str,
    job_store: JobStore = default_job_store,
    edited_video_path: Optional[str] = None,
    uploaded_temp_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Finalize Stage 4 (either Finish Now using existing `master.mp4` or importing an edited MP4
    exported from OpenCut) and advance `current_stage` to 5.
    """
    job_store.get_job_payload(job_id)
    master_path = job_store.artifact_path(job_id, "master")

    if uploaded_temp_path is not None:
        src = Path(uploaded_temp_path).resolve()
        if not src.is_file() or src.stat().st_size == 0:
            raise FileNotFoundError("Uploaded edited video is empty or missing")
        try:
            probe = ensure_standard_mp4(src, master_path)
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"Invalid uploaded edited video: {exc}") from exc
        job_store.invalidate_from_stage(job_id, 5)
        stage4_mode = "opencut_upload"
    elif edited_video_path and edited_video_path.strip():
        src = Path(edited_video_path.strip()).resolve()
        if not src.is_file() or src.stat().st_size == 0:
            raise FileNotFoundError(f"Edited video file not found: {src}")
        try:
            probe = ensure_standard_mp4(src, master_path)
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"Invalid edited video path {src}: {exc}") from exc
        job_store.invalidate_from_stage(job_id, 5)
        stage4_mode = "opencut_local_path"
    else:
        if not master_path.is_file() or master_path.stat().st_size == 0:
            raise FileNotFoundError(f"master.mp4 not found for job {job_id}")
        try:
            probe = ensure_standard_mp4(master_path)
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"Invalid master.mp4 for job {job_id}: {exc}") from exc
        stage4_mode = "finish_now"

    updated_job = job_store.update_job(
        job_id,
        current_stage=5,
        status="stage4_completed",
        config={"stage4_mode": stage4_mode},
    )

    return {
        "job_id": job_id,
        "current_stage": 5,
        "stage4_mode": stage4_mode,
        "master_url": f"/api/jobs/{job_id}/media/master.mp4",
        "probe": probe,
        "job": updated_job,
    }
