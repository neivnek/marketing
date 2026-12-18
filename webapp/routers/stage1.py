"""Stage 1 FastAPI router: keyword extraction, multi-source 9:16 search, proxy, and select/download."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import httpx
import yt_dlp
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from webapp.config import get_settings
from webapp.job_store import default_job_store
from webapp.services import stage1_search

router = APIRouter(prefix="/api/stage1", tags=["stage1"])

_ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB
_MAX_VIDEO_UPLOAD_BYTES = 250 * 1024 * 1024  # 250 MB


class Stage1SearchRequest(BaseModel):
    query: str
    sources: List[str] = Field(default_factory=lambda: ["youtube", "bilibili", "facebook_ads"])
    limit_per_source: int = 10
    country: str = "ALL"
    cookies: Dict[str, Any] = Field(default_factory=dict)
    allow_any_duration: bool = False
    multilingual_search: bool = False


class Stage1SelectRequest(BaseModel):
    job_id: Optional[str] = None
    item: Dict[str, Any]
    cookies: Optional[Dict[str, Any]] = None
    allow_any_duration: bool = False


@router.post("/extract-keywords")
async def extract_keywords(
    file: UploadFile = File(...),
    product_name: str = Form(""),
) -> Dict[str, Any]:
    filename = (file.filename or "").strip()
    ext = Path(filename).suffix.lower() if filename else ""
    content_type = (file.content_type or "").lower()

    if content_type and not content_type.startswith("image/") and content_type != "application/octet-stream":
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {content_type}")
    if ext and ext not in _ALLOWED_IMAGE_EXTENSIONS and not content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail=f"Unsupported image extension: {ext}")

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty.")
    if len(raw_bytes) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded image exceeds 20 MB limit.")

    scratch_dir = get_settings().scratch_tmp_dir
    scratch_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = scratch_dir / f"stage1_img_{uuid4().hex}{ext or '.png'}"

    try:
        tmp_path.write_bytes(raw_bytes)
        return await asyncio.to_thread(
            stage1_search.extract_keywords_from_image,
            tmp_path,
            product_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to extract keywords: {exc}") from exc
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


@router.post("/search")
async def search_videos(payload: Stage1SearchRequest) -> Dict[str, Any]:
    cleaned_query = (payload.query or "").strip()
    if not cleaned_query:
        raise HTTPException(status_code=400, detail="Search query must not be empty.")

    clamped_limit = max(1, min(int(payload.limit_per_source or 10), 50))
    try:
        return await stage1_search.search_all_sources(
            query=cleaned_query,
            sources=payload.sources,
            limit_per_source=clamped_limit,
            country=payload.country,
            cookies=payload.cookies,
            allow_any_duration=payload.allow_any_duration,
            multilingual_search=payload.multilingual_search,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/proxy")
async def proxy_media(
    request: Request,
    url: str = Query(..., description="Remote video URL to proxy"),
    source: str = Query("", description="Platform source (youtube/bilibili/facebook_ads)"),
    cookie: Optional[str] = Query(None, description="Optional raw cookie string"),
) -> Response:
    try:
        return await stage1_search.proxy_media_stream(
            url=url,
            source=source,
            range_header=request.headers.get("range"),
            cookie=cookie,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Media proxy failed: {exc}") from exc


@router.post("/select")
async def select_video(payload: Stage1SelectRequest) -> Dict[str, Any]:
    try:
        return await stage1_search.select_and_download_video(
            job_id=payload.job_id,
            item=payload.item,
            cookies=payload.cookies,
            job_store=default_job_store,
            allow_any_duration=payload.allow_any_duration,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (
        stage1_search.UpstreamDownloadError,
        yt_dlp.utils.YoutubeDLError,
        httpx.HTTPError,
        TimeoutError,
        OSError,
        RuntimeError,
    ) as exc:
        raise HTTPException(status_code=502, detail=f"Upstream video download failed: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Video select/download failed: {exc}") from exc


@router.post("/upload-video")
async def upload_local_video(
    file: UploadFile = File(...),
    job_id: Optional[str] = Form(None),
) -> Dict[str, Any]:
    filename = (file.filename or "upload.mp4").strip()
    ext = Path(filename).suffix.lower() if filename else ".mp4"
    content_type = (file.content_type or "").lower()

    if ext and ext not in _ALLOWED_VIDEO_EXTENSIONS and not content_type.startswith("video/"):
        raise HTTPException(
            status_code=400,
            detail=f"Định dạng video không hỗ trợ: {ext}. Hỗ trợ: {', '.join(sorted(_ALLOWED_VIDEO_EXTENSIONS))}",
        )

    scratch_dir = get_settings().scratch_tmp_dir
    scratch_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = scratch_dir / f"stage1_vid_{uuid4().hex}{ext or '.mp4'}"

    total_bytes = 0
    try:
        with tmp_path.open("wb") as out_f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > _MAX_VIDEO_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Video tải lên vượt quá giới hạn 250 MB.")
                out_f.write(chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="File video tải lên bị rỗng.")

        return await stage1_search.upload_local_video(
            temp_video_path=tmp_path,
            original_filename=filename,
            job_id=job_id,
            job_store=default_job_store,
        )
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tải video lên thất bại: {exc}") from exc
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
