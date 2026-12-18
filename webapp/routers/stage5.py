"""Stage 5 API routes: Direct master download, Smart Cloning, and batch ZIP download."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from webapp.job_store import default_job_store
from webapp.services import stage5_cloner

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/stage5", tags=["stage5"])


class Stage5CloneRequest(BaseModel):
    job_id: str
    num_variants: int = Field(default=2, ge=1, le=stage5_cloner.MAX_CLONE_VARIANTS)
    force_scene_detect: bool = False


class Stage5BatchDownloadRequest(BaseModel):
    job_id: str
    variant_ids: List[int] = Field(..., min_length=1)


def _cleanup_file(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


@router.get("/download-master/{job_id}")
def download_master(job_id: str) -> FileResponse:
    try:
        master_path = stage5_cloner.get_master_download_path(job_id, job_store=default_job_store)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Stage 5 download_master failed for job_id=%s", job_id)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return FileResponse(
        path=str(master_path),
        media_type="video/mp4",
        filename=f"{job_id}_master.mp4",
        content_disposition_type="attachment",
    )


@router.post("/clone")
async def clone_stage5(payload: Stage5CloneRequest) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(
            stage5_cloner.clone_variants,
            payload.job_id,
            payload.num_variants,
            payload.force_scene_detect,
            default_job_store,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Stage 5 clone failed for job_id=%s", payload.job_id)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/batch-download")
async def batch_download_stage5(payload: Stage5BatchDownloadRequest) -> FileResponse:
    try:
        zip_path = await asyncio.to_thread(
            stage5_cloner.build_batch_zip,
            payload.job_id,
            payload.variant_ids,
            default_job_store,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Stage 5 batch_download failed for job_id=%s", payload.job_id)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return FileResponse(
        path=str(zip_path),
        media_type="application/zip",
        filename=f"{payload.job_id}_variants.zip",
        content_disposition_type="attachment",
        background=BackgroundTask(_cleanup_file, zip_path),
    )
