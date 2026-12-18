"""Stage 2 FastAPI router: languages catalog, ASR/diarization analysis, manual overrides, and dubbing."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from webapp.config import ensure_pipeline_sys_path
from webapp.job_store import default_job_store
from webapp.services import omnivoice_tts, stage2_dubbing

ensure_pipeline_sys_path()
from core.language_resolver import get_language_catalog  # noqa: E402

router = APIRouter(prefix="/api/stage2", tags=["stage2"])


class Stage2AnalyzeRequest(BaseModel):
    job_id: str
    force: bool = False
    target_language: str = "vi"


class Stage2OverridesRequest(BaseModel):
    job_id: str
    target_language: Optional[str] = None
    audio_mode: Optional[Literal["keep_bgm", "mute_original"]] = None
    speaker_count: Optional[int] = None
    speakers: Optional[List[Dict[str, Any]]] = None
    segments: Optional[List[Dict[str, Any]]] = None


class Stage2DubRequest(BaseModel):
    job_id: str
    target_language: Optional[str] = None
    audio_mode: Optional[Literal["keep_bgm", "mute_original"]] = None
    speaker_count: Optional[int] = None
    speakers: Optional[List[Dict[str, Any]]] = None
    segments: Optional[List[Dict[str, Any]]] = None


@router.get("/languages")
async def get_languages(
    refresh: bool = Query(False, description="Force refresh Edge-TTS voice catalog"),
) -> Dict[str, Any]:
    try:
        languages = await asyncio.to_thread(get_language_catalog, refresh)
        enriched = []
        for lang in languages:
            item = dict(lang)
            base_voices = list(item.get("voices") or [])
            extra_voices = omnivoice_tts.get_extended_voices_for_language(item.get("code", ""))
            seen = {v.get("short_name") for v in base_voices if isinstance(v, dict)}
            for ev in extra_voices:
                if ev["short_name"] not in seen:
                    base_voices.append(ev)
                    seen.add(ev["short_name"])
            item["voices"] = base_voices
            enriched.append(item)
        return {
            "languages": enriched,
            "omnivoice_installed": omnivoice_tts.is_omnivoice_installed(),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load language catalog: {exc}") from exc


@router.post("/analyze")
async def analyze_stage2(payload: Stage2AnalyzeRequest) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(
            stage2_dubbing.analyze_job,
            payload.job_id,
            payload.force,
            payload.target_language,
            default_job_store,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Stage 2 analysis failed: {exc}") from exc


@router.put("/overrides")
async def update_stage2_overrides(payload: Stage2OverridesRequest) -> Dict[str, Any]:
    try:
        req = payload.model_dump(exclude={"job_id"}, exclude_none=True)
        return await asyncio.to_thread(
            stage2_dubbing.apply_overrides,
            payload.job_id,
            req,
            default_job_store,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Stage 2 overrides failed: {exc}") from exc


@router.post("/dub")
async def dub_stage2(payload: Stage2DubRequest) -> Dict[str, Any]:
    try:
        req = payload.model_dump(exclude={"job_id"}, exclude_none=True)
        return await asyncio.to_thread(
            stage2_dubbing.synthesize_dubbed_audio,
            payload.job_id,
            req,
            default_job_store,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Stage 2 dubbing failed: {exc}") from exc
