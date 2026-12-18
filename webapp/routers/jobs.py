"""Job workspace CRUD and HTTP Range-capable artifact media streaming."""

from __future__ import annotations

import asyncio
import mimetypes
import re
from pathlib import Path
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from webapp.job_store import default_job_store

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK_SIZE = 65536


class CreateJobRequest(BaseModel):
    job_id: Optional[str] = None
    source_meta: Dict[str, Any] = Field(default_factory=dict)
    config: Dict[str, Any] = Field(default_factory=dict)


class SkipStageRequest(BaseModel):
    from_stage: Literal[2, 3]


@router.post("/{job_id}/skip-stage")
async def skip_stage(job_id: str, payload: SkipStageRequest) -> Dict[str, Any]:
    """Skip Stage 2 (keep original audio) or Stage 3 (no subtitle masking, build master.mp4 directly)."""
    try:
        job = default_job_store.get_job_payload(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    source_path = default_job_store.artifact_path(job_id, "source")
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise HTTPException(status_code=400, detail="Chưa có video nguồn (source.mp4) trong Job.")

    if payload.from_stage == 2:
        updated = default_job_store.update_job(
            job_id,
            current_stage=max(3, int(job.get("current_stage") or 2)),
            status="stage2_skipped",
        )
        return {"job_id": job_id, "skipped_stage": 2, "next_stage": 3, "job": updated}

    # Skipping Stage 3: produce master.mp4 with empty mask regions (muxing dubbed_audio.wav if present, else source audio)
    from webapp.services import stage3_masker

    try:
        render_res = await asyncio.to_thread(
            stage3_masker.render_master_video,
            job_id,
            [],
            default_job_store,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Không thể bỏ qua Stage 3: {exc}") from exc

    updated = default_job_store.update_job(
        job_id,
        current_stage=max(4, int(job.get("current_stage") or 3)),
        status="stage3_skipped",
    )
    return {
        "job_id": job_id,
        "skipped_stage": 3,
        "next_stage": 4,
        "master_url": render_res.get("master_url"),
        "job": updated,
    }


@router.post("")
def create_job(payload: Optional[CreateJobRequest] = None) -> Dict[str, Any]:
    req = payload or CreateJobRequest()
    try:
        return default_job_store.create_job(
            source_meta=req.source_meta,
            config=req.config,
            job_id=req.job_id,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("")
def list_jobs() -> Dict[str, Any]:
    return {"jobs": default_job_store.list_jobs()}


@router.get("/{job_id}")
def get_job(job_id: str) -> Dict[str, Any]:
    try:
        return default_job_store.get_job_payload(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{job_id}")
def delete_job(job_id: str) -> Dict[str, Any]:
    try:
        deleted = default_job_store.delete_job(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
    return {"deleted": True, "job_id": job_id}


def _resolve_job_media_path(job_id: str, file_path: str) -> Path:
    if not file_path or "\x00" in file_path or ":" in file_path:
        raise HTTPException(status_code=400, detail="Invalid media path")
    normalized = file_path.replace("\\", "/")
    if normalized.startswith("/"):
        raise HTTPException(status_code=403, detail="Absolute paths are forbidden")
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise HTTPException(status_code=403, detail="Path traversal is forbidden")

    try:
        job_dir = default_job_store.job_dir(job_id).resolve()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not (job_dir / "job.json").is_file():
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    candidate = (job_dir / Path(*parts)).resolve()
    if not candidate.is_relative_to(job_dir):
        raise HTTPException(status_code=403, detail="Path traversal is forbidden")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail=f"Artifact not found: {file_path}")
    return candidate


def _iter_file_range(path: Path, start: int, end: int):
    remaining = end - start + 1
    with open(path, "rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@router.get("/{job_id}/media/{file_path:path}")
def stream_job_media(job_id: str, file_path: str, request: Request) -> Response:
    target = _resolve_job_media_path(job_id, file_path)
    file_size = target.stat().st_size
    content_type, _ = mimetypes.guess_type(str(target))
    media_type = content_type or "application/octet-stream"
    if target.suffix.lower() == ".mp4":
        media_type = "video/mp4"
    elif target.suffix.lower() == ".wav":
        media_type = "audio/wav"

    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }

    range_header = request.headers.get("range")
    if not range_header:
        headers = {**base_headers, "Content-Length": str(file_size)}
        return StreamingResponse(
            _iter_file_range(target, 0, max(0, file_size - 1)) if file_size > 0 else iter(()),
            status_code=200,
            media_type=media_type,
            headers=headers,
        )

    match = _RANGE_RE.match(range_header.strip())
    if not match or file_size == 0:
        return JSONResponse(
            status_code=416,
            content={"detail": "Invalid Range header"},
            headers={"Content-Range": f"bytes */{file_size}", **base_headers},
        )

    raw_start, raw_end = match.group(1), match.group(2)
    if not raw_start and not raw_end:
        return JSONResponse(
            status_code=416,
            content={"detail": "Empty Range specification"},
            headers={"Content-Range": f"bytes */{file_size}", **base_headers},
        )

    if raw_start == "":
        suffix_len = int(raw_end)
        if suffix_len <= 0:
            return JSONResponse(
                status_code=416,
                content={"detail": "Range Not Satisfiable"},
                headers={"Content-Range": f"bytes */{file_size}", **base_headers},
            )
        start = max(0, file_size - suffix_len)
        end = file_size - 1
    else:
        start = int(raw_start)
        end = int(raw_end) if raw_end else file_size - 1
        end = min(end, file_size - 1)

    if start >= file_size or start > end:
        return JSONResponse(
            status_code=416,
            content={"detail": "Range Not Satisfiable"},
            headers={"Content-Range": f"bytes */{file_size}", **base_headers},
        )

    content_length = end - start + 1
    headers = {
        **base_headers,
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Content-Length": str(content_length),
    }
    return StreamingResponse(
        _iter_file_range(target, start, end),
        status_code=206,
        media_type=media_type,
        headers=headers,
    )
