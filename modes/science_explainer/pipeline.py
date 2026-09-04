"""Science explainer orchestration using only free/local components."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from modes.ai_content.boring_risk import repair_high_risk_sections, validate_boring_risk
from modes.ai_content.content_engine import build_video_script
from modes.ai_content.models import AIContentInputs, ContentFormat, SourceMode
from modes.ai_content.planner import plan_retention
from modes.ai_content.storyboard import build_visual_storyboard
from modes.ai_content.reference_analyzer import analyze_reference_video

from .models import (ASPECT_RATIOS, AUDIENCE_LEVELS, SCIENCE_DOMAINS,
                     STORY_STRUCTURES, ScienceExplainerInputs)
from .planner import (apply_science_visual_grammar, condense_science_beats,
                      science_editorial_directives)
from .research import audit_science_claims, collect_science_sources, source_pack

logger = logging.getLogger(__name__)


def validate_science_explainer_inputs(inputs: ScienceExplainerInputs) -> None:
    if not inputs.topic.strip():
        raise ValueError("Science Explainer mode requires a topic.")
    if inputs.science_domain not in SCIENCE_DOMAINS:
        raise ValueError(f"Unknown science_domain: {inputs.science_domain}")
    if inputs.audience_level not in AUDIENCE_LEVELS:
        raise ValueError(f"Unknown audience_level: {inputs.audience_level}")
    if inputs.story_structure not in STORY_STRUCTURES:
        raise ValueError(f"Unknown story_structure: {inputs.story_structure}")
    if inputs.aspect_ratio not in ASPECT_RATIOS:
        raise ValueError(f"Unknown aspect_ratio: {inputs.aspect_ratio}")
    if not 0.0 <= float(inputs.music_volume) <= 0.30:
        raise ValueError("music_volume must be between 0.0 and 0.30.")
    SourceMode(inputs.source_mode)
    if not 30 <= inputs.target_duration_sec <= 1800:
        raise ValueError("target_duration_sec must be between 30 and 1800.")
    if inputs.reference_video_path and not Path(inputs.reference_video_path).is_file():
        raise FileNotFoundError(f"Reference video not found: {inputs.reference_video_path}")
    if inputs.source_mode in {"url", "multiple_urls", "pasted_material"} and not inputs.source_content.strip():
        raise ValueError(f"{inputs.source_mode} requires source_content.")
    if inputs.source_mode == "existing_script" and not (inputs.existing_script or inputs.source_content).strip():
        raise ValueError("existing_script requires a script.")


def _safe(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text).strip("_")[:50] or "science"


def run_science_explainer_pipeline(
    inputs: ScienceExplainerInputs,
    output_dir: str = "output",
    temp_dir: str = "temp",
) -> str:
    validate_science_explainer_inputs(inputs)
    os.makedirs(output_dir, exist_ok=True)

    logger.info("[Science 1/7] Reading the reference as style only...")
    profile = None
    if inputs.reference_video_path:
        # Keep this mode's cost contract deterministic: reference analysis is
        # local FFmpeg only, never an uploaded paid/credit-backed vision call.
        profile = analyze_reference_video(inputs.reference_video_path, "")

    logger.info("[Science 2/7] Collecting free, traceable factual sources...")
    sources = collect_science_sources(inputs, temp_dir)
    if inputs.strict_facts and inputs.source_mode != "existing_script" and not sources:
        raise RuntimeError(
            "Strict fact mode could not collect a source. Paste trusted material/URLs or retry when the network is available."
        )

    if inputs.source_mode == "existing_script":
        script_mode = SourceMode.EXISTING_SCRIPT.value
        material = inputs.existing_script or inputs.source_content
    elif sources:
        script_mode = SourceMode.PASTED_MATERIAL.value
        material = source_pack(sources)
    else:
        script_mode = SourceMode.AI_RESEARCH.value
        material = ""

    logger.info("[Science 3/7] Writing the mechanism-first documentary narration...")
    angle_parts = [part for part in (inputs.guiding_question, inputs.topic) if part.strip()]
    ai_inputs = AIContentInputs(
        topic=inputs.topic,
        angle=" — ".join(angle_parts),
        content_format=ContentFormat.EXPLAINER.value,
        source_mode=script_mode,
        source_content=material,
        existing_script=material if script_mode == SourceMode.EXISTING_SCRIPT.value else "",
        reference_video_path=inputs.reference_video_path,
        target_duration_sec=inputs.target_duration_sec,
        target_language=inputs.target_language,
        output_quality=inputs.output_quality,
        tts_voice=inputs.tts_voice,
        tts_rate=inputs.tts_rate,
        match_reference_voice=inputs.match_reference_voice,
        match_reference_narrative=inputs.match_reference_narrative,
        editorial_directives=science_editorial_directives(inputs),
        free_only_llm=True,
    )
    script, research_meta = build_video_script(ai_inputs, profile)
    visual_search_anchor = next(
        (source.search_title for source in sources if source.search_title.strip()),
        next((source.title for source in sources if source.title.strip()), inputs.topic),
    )

    logger.info("[Science 4/7] Building claim ledger and visual explanation beats...")
    claim_audit = audit_science_claims(script, sources)
    plan = plan_retention(
        script, inputs.topic, inputs.guiding_question,
        ContentFormat.EXPLAINER.value, inputs.source_mode,
        inputs.target_duration_sec, profile,
    )
    plan = apply_science_visual_grammar(
        plan, inputs.science_domain, inputs.story_structure, visual_search_anchor,
    )
    plan.metadata.update(research_meta)
    plan.metadata.update({
        "mode": "science_explainer",
        "guiding_question": inputs.guiding_question,
        "audience_level": inputs.audience_level,
        "story_structure": inputs.story_structure,
        "aspect_ratio": inputs.aspect_ratio,
        "caption_style": inputs.caption_style,
        "strict_facts": inputs.strict_facts,
        "style_reference_is_factual_source": False,
        "free_only": True,
        "free_components": [
            "Wikipedia Action API (no key)", "configured free-tier/local LLM",
            "Pexels/Pixabay/local B-roll", "Edge TTS", "FFmpeg",
        ],
        "sources": [source.public_dict() for source in sources],
        "claim_audit": claim_audit,
    })

    pre_condense_count = len(plan.beats)
    plan = condense_science_beats(plan, inputs.target_duration_sec, profile)
    if len(plan.beats) < pre_condense_count:
        logger.info(
            "[Science] Reference pacing condensed %d micro-beats to %d render shots.",
            pre_condense_count, len(plan.beats),
        )
    plan = apply_science_visual_grammar(
        plan, inputs.science_domain, inputs.story_structure, visual_search_anchor,
    )
    plan = build_visual_storyboard(
        plan, inputs.topic, "documentary_explainer_reference", visual_search_anchor,
    )
    logger.info("[Science 5/7] Auditing visual arguments and repairing only weak arcs...")
    initial = validate_boring_risk(plan)
    plan.metadata["initial_diagnostics"] = [diagnostic.__dict__ for diagnostic in initial]
    if any(diagnostic.severity >= 0.75 for diagnostic in initial):
        plan = repair_high_risk_sections(plan, 0.75)
    else:
        plan.diagnostics = initial

    plan_path = Path(output_dir) / f"science_explainer_plan_{_safe(inputs.topic)}.json"
    plan_path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[Science 6/7] Audited plan saved: %s", plan_path)
    if inputs.plan_only:
        return str(plan_path.resolve())

    logger.info("[Science 7/7] Rendering licensed/free visuals, voice and yellow captions...")
    from modes.ai_content.renderer import render_retention_plan
    output = render_retention_plan(
        plan, output_dir, temp_dir, inputs.output_quality,
        inputs.tts_voice, inputs.tts_rate, inputs.target_language,
        inputs.match_reference_voice,
        aspect_ratio=inputs.aspect_ratio,
        caption_style=inputs.caption_style,
        output_prefix="science_explainer",
        visual_theme="documentary_explainer_reference",
        allow_social_scrape=False,
        local_broll_dir="assets/science_broll",
        enable_background_music=inputs.background_music,
        background_music_volume=inputs.music_volume,
    )
    plan.diagnostics = validate_boring_risk(plan)
    plan_path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return output
