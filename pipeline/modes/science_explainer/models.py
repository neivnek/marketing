"""Typed inputs for the science explainer mode."""

from __future__ import annotations

from dataclasses import dataclass


SCIENCE_DOMAINS = (
    "daily_life",
    "animals",
    "human_body",
    "space",
    "earth",
    "technology",
    "food",
    "general_science",
)

AUDIENCE_LEVELS = ("easy", "general", "advanced")

STORY_STRUCTURES = (
    "mystery_to_mechanism",
    "scale_and_comparison",
    "cause_and_effect",
    "myth_vs_evidence",
    "journey_of_discovery",
)

ASPECT_RATIOS = ("16:9", "9:16", "1:1")


@dataclass
class ScienceExplainerInputs:
    topic: str
    guiding_question: str = ""
    science_domain: str = "daily_life"
    audience_level: str = "general"
    story_structure: str = "mystery_to_mechanism"
    source_mode: str = "ai_research"
    source_content: str = ""
    existing_script: str = ""
    reference_video_path: str = ""
    target_duration_sec: int = 180
    target_language: str = "vietnamese"
    output_quality: str = "1080p"
    aspect_ratio: str = "16:9"
    tts_voice: str = ""
    tts_rate: str = "+0%"
    caption_style: str = "science_yellow"
    background_music: bool = True
    music_volume: float = 0.10
    strict_facts: bool = True
    match_reference_voice: bool = True
    match_reference_narrative: bool = True
    plan_only: bool = False
