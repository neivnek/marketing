"""AI Content Video orchestrator: source -> script -> plan -> audit -> render."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .boring_risk import repair_high_risk_sections, validate_boring_risk
from .content_engine import build_video_script
from .models import AIContentInputs, ContentFormat, SourceMode
from .planner import plan_retention
from .reference_analyzer import analyze_reference_video

logger = logging.getLogger(__name__)


def validate_ai_content_inputs(inputs: AIContentInputs) -> None:
    if not inputs.topic.strip():
        raise ValueError("AI Content mode requires a topic.")
    ContentFormat(inputs.content_format)
    SourceMode(inputs.source_mode)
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

    logger.info("[AIContent 3/6] Creating semantic visual beats and retention events...")
    plan = plan_retention(script, inputs.topic, inputs.angle, inputs.content_format,
                          inputs.source_mode, inputs.target_duration_sec, profile)
    plan.metadata.update(research_meta)
    plan.metadata["style_reference_is_factual_source"] = False
    plan.metadata["target_language"] = inputs.target_language
    plan.metadata["match_reference_voice"] = inputs.match_reference_voice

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
    )
    # Persist the final, real-duration/asset audit beside the video.
    plan.diagnostics = validate_boring_risk(plan)
    plan_path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def _safe(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text).strip("_")[:50] or "video"
