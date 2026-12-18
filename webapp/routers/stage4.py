"""Stage 4 API routes: OpenCut (:3000) status, launch bridge, and completion handoff."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel

from webapp.config import get_settings
from webapp.job_store import default_job_store
from webapp.services import opencut_service

router = APIRouter(prefix="/api/stage4", tags=["stage4"])
_MAX_VIDEO_UPLOAD_BYTES = 250 * 1024 * 1024  # 250 MB


class OpenCutOpenRequest(BaseModel):
    job_id: str
    open_browser: bool = False
    timeout_s: float = 60.0


@router.get("/status")
def stage4_status(job_id: str = Query(...)) -> Dict[str, Any]:
    try:
        return opencut_service.get_stage4_status(job_id, default_job_store)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/open-opencut")
async def stage4_open_opencut(payload: OpenCutOpenRequest) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(
            opencut_service.open_job_in_opencut,
            payload.job_id,
            default_job_store,
            payload.open_browser,
            payload.timeout_s,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/complete")
async def stage4_complete(request: Request) -> Dict[str, Any]:
    content_type = (request.headers.get("content-type") or "").lower()
    tmp_upload_path: Optional[Path] = None

    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            job_id = str(form.get("job_id") or "").strip()
            edited_video_path_raw = form.get("edited_video_path")
            edited_video_path = str(edited_video_path_raw).strip() if edited_video_path_raw else None
            uploaded = form.get("file")

            if not job_id:
                raise HTTPException(status_code=400, detail="job_id is required")

            if isinstance(uploaded, UploadFile) or (uploaded is not None and hasattr(uploaded, "file")):
                filename = getattr(uploaded, "filename", None) or "edited.mp4"
                suffix = (Path(filename).suffix or ".mp4").lower()
                if not suffix.startswith(".") or not suffix[1:].isalnum():
                    suffix = ".mp4"
                tmp_dir = get_settings().scratch_tmp_dir
                tmp_dir.mkdir(parents=True, exist_ok=True)
                tmp_upload_path = tmp_dir / f"stage4_upload_{uuid4().hex}{suffix}"
                total_bytes = 0
                with tmp_upload_path.open("wb") as out_fh:
                    while True:
                        if hasattr(uploaded, "read") and asyncio.iscoroutinefunction(uploaded.read):
                            chunk = await uploaded.read(1024 * 1024)
                        else:
                            chunk = uploaded.file.read(1024 * 1024)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > _MAX_VIDEO_UPLOAD_BYTES:
                            raise HTTPException(
                                status_code=413,
                                detail="Uploaded video exceeds 250 MB limit.",
                            )
                        out_fh.write(chunk)
                if total_bytes == 0:
                    raise HTTPException(status_code=400, detail="Uploaded video file is empty.")
        else:
            body = await request.json()
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Invalid JSON payload")
            job_id = str(body.get("job_id") or "").strip()
            raw_path = body.get("edited_video_path")
            edited_video_path = str(raw_path).strip() if raw_path else None
            if not job_id:
                raise HTTPException(status_code=400, detail="job_id is required")

        return await asyncio.to_thread(
            opencut_service.complete_stage4,
            job_id,
            default_job_store,
            edited_video_path,
            tmp_upload_path,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        if tmp_upload_path is not None and tmp_upload_path.exists():
            try:
                tmp_upload_path.unlink()
            except OSError:
                pass
