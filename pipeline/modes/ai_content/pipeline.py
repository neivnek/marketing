"""AI Content Video orchestrator: source -> script -> plan -> audit -> render."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .boring_risk import repair_high_risk_sections, validate_boring_risk
from .content_engine import build_video_script
from .hook_engine import score_hook, strengthen_hook
from .models import AIContentInputs, ContentFormat, EditingStyle, SourceMode
from .planner import apply_visual_search_anchor, plan_retention
from .reference_analyzer import analyze_reference_video
from .storyboard import build_visual_storyboard

logger = logging.getLogger(__name__)
PLATFORM_ASPECT = {
    "youtube": "16:9", "tiktok": "9:16", "reels": "9:16",
    "shorts": "9:16", "square": "1:1",
}


def validate_ai_content_inputs(inputs: AIContentInputs) -> None:
    if not inputs.topic.strip():
        raise ValueError("AI Content mode requires a topic.")
    ContentFormat(inputs.content_format)
    SourceMode(inputs.source_mode)
    EditingStyle(inputs.editing_style)
    if inputs.platform not in {"auto", *PLATFORM_ASPECT}:
        raise ValueError(f"Unsupported platform: {inputs.platform}")
    if not 0.0 <= float(inputs.music_volume) <= 0.30:
        raise ValueError("music_volume must be between 0.0 and 0.30.")
    if not 15 <= inputs.target_duration_sec <= 3600:
        raise ValueError("target_duration_sec must be between 15 and 3600.")
    if inputs.reference_video_path and not Path(inputs.reference_video_path).is_file():
        raise FileNotFoundError(f"Reference video not found: {inputs.reference_video_path}")


def run_ai_content_pipeline(inputs: AIContentInputs, output_dir: str = "output",
                            temp_dir: str = "temp") -> str:
    validate_ai_content_inputs(inputs)
    os.makedirs(output_dir, exist_ok=True)
    profile = None
    if inputs.reference_video_path:
        logger.info("[AIContent 1/6] Measuring editing, voice and narrative style from the reference...")
        profile = analyze_reference_video(inputs.reference_video_path, os.getenv("GEMINI_API_KEY", ""))
    else:
        logger.info("[AIContent 1/6] No style reference supplied; using format-aware ranges.")

    logger.info("[AIContent 2/6] Building a reference-aware, research-backed video script...")
    script, research_meta = build_video_script(inputs, profile)
    hook_before = score_hook(script)
    hook_rewritten = False
    if hook_before["score"] < .46 and SourceMode(inputs.source_mode) != SourceMode.EXISTING_SCRIPT:
        script = strengthen_hook(script, inputs.topic, inputs.target_language)
        hook_rewritten = True
    research_meta["hook_engine"] = {
        "before": hook_before,
        "after": score_hook(script),
        "rewritten": hook_rewritten,
        "repair_policy": "fact_neutral_question_only",
    }

    logger.info("[AIContent 3/6] Creating semantic visual beats and retention events...")
    plan = plan_retention(script, inputs.topic, inputs.angle, inputs.content_format,
                          inputs.source_mode, inputs.target_duration_sec, profile,
                          inputs.editing_style)
    plan.metadata.update(research_meta)
    plan.metadata["style_reference_is_factual_source"] = False
    plan.metadata["target_language"] = inputs.target_language
    plan.metadata["match_reference_voice"] = inputs.match_reference_voice
    plan.metadata["platform"] = inputs.platform
    visual_search_anchor = str(
        research_meta.get("visual_search_anchor", inputs.topic)
    ).strip()
    plan = apply_visual_search_anchor(plan, visual_search_anchor)
    plan = build_visual_storyboard(
        plan, inputs.topic, str(plan.metadata.get("editing_style", inputs.editing_style)),
        visual_search_anchor,
    )

    logger.info("[AIContent 4/6] Running boring-risk validation and local repair...")
    initial = validate_boring_risk(plan)
    plan.metadata["initial_diagnostics"] = [d.__dict__ for d in initial]
    if any(d.severity >= .75 for d in initial):
        plan = repair_high_risk_sections(plan, .75)
    else:
        plan.diagnostics = initial

    plan_path = Path(output_dir) / f"ai_content_plan_{_safe(inputs.topic)}.json"
    plan_path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[AIContent 5/6] Plan saved: %s", plan_path)
    if inputs.plan_only:
        logger.info("[AIContent 6/6] Plan-only run complete.")
        return str(plan_path.resolve())

    logger.info("[AIContent 6/6] Sourcing assets and rendering validated timeline...")
    from .renderer import render_retention_plan
    output = render_retention_plan(
        plan, output_dir, temp_dir, inputs.output_quality,
        inputs.tts_voice, inputs.tts_rate, inputs.target_language,
        inputs.match_reference_voice,
        aspect_ratio=(
            ("9:16" if inputs.target_duration_sec <= 90 else "16:9")
            if inputs.platform == "auto" else PLATFORM_ASPECT[inputs.platform]
        ),
        caption_style=(
            "science_yellow" if plan.metadata.get("editing_style") == "documentary_explainer_reference" else ""
        ),
        visual_theme=(
            "documentary_explainer_reference"
            if plan.metadata.get("editing_style") == "documentary_explainer_reference"
            else "general_editor"
        ),
        allow_social_scrape=False,
        enable_background_music=inputs.background_music,
        background_music_volume=inputs.music_volume,
    )
    # Persist the final, real-duration/asset audit beside the video.
    plan.diagnostics = validate_boring_risk(plan)
    plan_path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def _safe(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text).strip("_")[:50] or "video"
