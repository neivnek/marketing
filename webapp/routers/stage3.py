"""Stage 3 FastAPI router: OCR scanning, mask region persistence, preview frame, and master render."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from webapp.job_store import default_job_store
from webapp.services import stage3_masker, stage3_ocr

router = APIRouter(prefix="/api/stage3", tags=["stage3"])


class Stage3ScanRequest(BaseModel):
    job_id: str
    sample_fps: float = Field(default=1.0, gt=0.0)
    force: bool = False


class MaskRegionModel(BaseModel):
    region_id: str = "reg_1"
    type: Literal["hardsub", "channel_logo", "watermark"] = "hardsub"
    x: int
    y: int
    w: int = Field(gt=0)
    h: int = Field(gt=0)
    start: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    end: Optional[float] = Field(default=None, ge=0.0, allow_inf_nan=False)
    text_sample: str = ""
    method: Literal["boxblur", "delogo", "drawbox"] = "boxblur"
    enabled: bool = True


class Stage3RegionsRequest(BaseModel):
    job_id: str
    regions: List[MaskRegionModel]


class Stage3RenderRequest(BaseModel):
    job_id: str
    regions: Optional[List[MaskRegionModel]] = None


@router.post("/scan")
async def scan_stage3(payload: Stage3ScanRequest) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(
            stage3_ocr.scan_job_ocr,
            payload.job_id,
            payload.sample_fps,
            payload.force,
            default_job_store,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Stage 3 OCR scan failed: {exc}") from exc


@router.put("/regions")
async def update_stage3_regions(payload: Stage3RegionsRequest) -> Dict[str, Any]:
    try:
        region_dicts = [r.model_dump() for r in payload.regions]
        return await asyncio.to_thread(
            stage3_masker.save_regions,
            payload.job_id,
            region_dicts,
            default_job_store,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Stage 3 regions save failed: {exc}") from exc


@router.post("/render")
async def render_stage3(payload: Stage3RenderRequest) -> Dict[str, Any]:
    try:
        region_dicts = [r.model_dump() for r in payload.regions] if payload.regions is not None else None
        return await asyncio.to_thread(
            stage3_masker.render_master,
            payload.job_id,
            region_dicts,
            default_job_store,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Stage 3 render failed: {exc}") from exc


@router.get("/preview-frame/{job_id}")
async def get_stage3_preview_frame(job_id: str) -> FileResponse:
    try:
        frame_path = await asyncio.to_thread(
            stage3_ocr.get_preview_frame_path,
            job_id,
            default_job_store,
            False,
        )
        return FileResponse(str(frame_path), media_type="image/jpeg")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load preview frame: {exc}") from exc
