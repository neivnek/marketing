"""Deterministic asset scoring shared by every AI-content format."""

from __future__ import annotations

import re
from typing import Any

from .models import VisualBeat


_SEARCH_NOISE = {
    "real", "video", "footage", "photo", "image", "visual", "shot", "stock",
    "diagram", "graphic", "documentary", "animation", "the", "and", "with",
}


def _tokens(text: str) -> set[str]:
    return {
        token for token in re.findall(r"[^\W_]{3,}", str(text).casefold(), re.UNICODE)
        if token not in _SEARCH_NOISE
    }


def score_asset_candidate(
    beat: VisualBeat,
    candidate: dict[str, Any],
    previous_asset_ids: list[str] | None = None,
    previous_visual_types: list[str] | None = None,
) -> tuple[float, dict[str, float]]:
    """Score relevance, usable quality, motion and diversity on a 0..1 scale."""
    previous_asset_ids = previous_asset_ids or []
    previous_visual_types = previous_visual_types or []
    candidate_text = " ".join(str(candidate.get(key, "")) for key in (
        "title", "description", "categories",
    ))
    wanted = _tokens(" ".join([beat.semantic_intent, beat.semantic_subject, *beat.queries]))
    found = _tokens(candidate_text)
    semantic = len(wanted & found) / max(1, min(8, len(wanted)))
    if not found and candidate.get("source") == "stock_api":
        # A stock API result is tied to the submitted query but provides no
        # searchable filename/description to this layer; keep confidence honest.
        semantic = 0.52

    width = float(candidate.get("width", 0) or 0)
    height = float(candidate.get("height", 0) or 0)
    quality = min(1.0, (width * height) / (1280 * 720)) if width and height else 0.65
    movement = 1.0 if candidate.get("media_kind") == "video" else (
        0.72 if beat.motion != "none" else 0.42
    )
    asset_id = str(candidate.get("id", candidate.get("local_path", "")))
    duplicate_penalty = 0.65 if asset_id and asset_id in previous_asset_ids else 0.0
    same_type_run = sum(1 for item in previous_visual_types[-2:] if item == beat.visual_type)
    diversity = max(0.15, 1.0 - same_type_run * 0.32)
    metadata_lower = candidate_text.casefold()
    watermark_penalty = 0.8 if any(mark in metadata_lower for mark in ("watermark", "getty", "shutterstock")) else 0.0
    cinematic_quality = .85 if any(mark in metadata_lower for mark in (
        "cinematic", "dramatic lighting", "depth of field", "close-up", "macro",
    )) else .55
    generic_stock_penalty = .48 if any(mark in metadata_lower for mark in (
        "generic corporate", "business team meeting", "person using laptop", "office handshake",
    )) else 0.0
    flat_graphic_penalty = .42 if any(mark in metadata_lower for mark in (
        "white background icon", "clipart", "presentation template", "flat icon",
    )) else 0.0
    anchor = _tokens(beat.semantic_subject)
    irrelevant_penalty = 0.55 if found and anchor and not (anchor & found) else 0.0

    components = {
        "semantic_match": round(min(1.0, semantic), 3),
        "visual_quality": round(quality, 3),
        "movement": round(movement, 3),
        "cinematic_quality": round(cinematic_quality, 3),
        "diversity": round(diversity, 3),
        "duplicate_penalty": round(duplicate_penalty, 3),
        "watermark_penalty": round(watermark_penalty, 3),
        "irrelevant_object_penalty": round(irrelevant_penalty, 3),
        "generic_stock_penalty": round(generic_stock_penalty, 3),
        "flat_graphic_penalty": round(flat_graphic_penalty, 3),
    }
    score = (
        semantic * .39 + quality * .14 + movement * .12 + diversity * .23
        + cinematic_quality * .12 - duplicate_penalty - watermark_penalty
        - irrelevant_penalty - generic_stock_penalty - flat_graphic_penalty
    )
    return round(max(0.0, min(1.0, score)), 3), components
