"""Typed contracts for the AI Content Video pipeline.

The planner and validator deliberately use plain dataclasses so a plan can be
created, audited and unit-tested without an LLM, network access or FFmpeg.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ContentFormat(str, Enum):
    EXPLAINER = "explainer"
    MYSTERY = "mystery"
    HISTORY = "history"
    BIOGRAPHY = "biography"
    LIST = "list"
    NEWS_EXPLAINER = "news_explainer"
    STORY = "story"


class SourceMode(str, Enum):
    AI_RESEARCH = "ai_research"
    URL = "url"
    MULTIPLE_URLS = "multiple_urls"
    PASTED_MATERIAL = "pasted_material"
    EXISTING_SCRIPT = "existing_script"


class VisualType(str, Enum):
    ARCHIVAL = "archival"
    PHOTO = "photo"
    STOCK = "stock"
    MAP = "map"
    DOCUMENT = "document"
    DIAGRAM = "diagram"
    TEXT = "text"
    FOOTAGE = "footage"
    SCREENSHOT = "screenshot"


class RetentionEventType(str, Enum):
    BIG_TEXT = "big_text"
    QUESTION = "question"
    MAP = "map"
    TIMELINE = "timeline"
    DOCUMENT = "document"
    PHOTO = "photo"
    ARCHIVAL = "archival"
    DIAGRAM = "diagram"
    NUMBER_REVEAL = "number_reveal"
    QUOTE = "quote"
    VISUAL_PAUSE = "visual_pause"
    MUSIC_SHIFT = "music_shift"
    ZOOM = "zoom"
    LOCATION_CARD = "location_card"
    DATE_CARD = "date_card"
    BEFORE_AFTER = "before_after"


@dataclass
class AIContentInputs:
    topic: str
    angle: str = ""
    content_format: str = ContentFormat.EXPLAINER.value
    source_mode: str = SourceMode.AI_RESEARCH.value
    source_content: str = ""
    existing_script: str = ""
    reference_video_path: str = ""
    target_duration_sec: int = 90
    target_language: str = "vietnamese"
    output_quality: str = "1080p"
    # Empty means: infer the closest built-in voice from the reference profile
    # and target language. An explicit voice always wins.
    tts_voice: str = ""
    tts_rate: str = "+0%"
    match_reference_voice: bool = True
    match_reference_narrative: bool = True
    plan_only: bool = False


@dataclass
class ReferenceEditingProfile:
    source: str = ""
    total_duration_sec: float = 0.0
    shot_boundaries: list[float] = field(default_factory=list)
    shot_durations: list[float] = field(default_factory=list)
    average_shot_duration: float = 0.0
    median_shot_duration: float = 0.0
    hook_average_shot_duration: float = 0.0
    body_average_shot_duration: float = 0.0
    hook_cut_frequency: float = 0.0
    body_cut_frequency: float = 0.0
    shot_duration_distribution: dict[str, float] = field(default_factory=dict)
    caption_position: str = "unknown"
    caption_group_size: str = "unknown"
    caption_scale: str = "unknown"
    highlight_behavior: str = "unknown"
    caption_activity_ratio: float = 0.0
    static_vs_video_ratio: dict[str, float] = field(default_factory=dict)
    visual_category_distribution: dict[str, float] = field(default_factory=dict)
    pattern_interrupts: list[dict[str, Any]] = field(default_factory=list)
    visual_density: float = 0.0
    pacing_curve: list[dict[str, float]] = field(default_factory=list)
    # Unknown until the optional vision pass names the transition types. Scene
    # boundary detection alone cannot honestly distinguish a cut from a dissolve.
    transition_distribution: dict[str, float] = field(default_factory=lambda: {"unknown": 1.0})
    transition_duration_sec: float = 0.0
    spoken_language: str = "unknown"
    narrator_gender: str = "unknown"
    narrator_age_style: str = "unknown"
    narration_tone: str = "unknown"
    voice_energy: str = "unknown"
    speech_rate_wpm: float = 0.0
    narrative_person: str = "unknown"
    automatically_measured: list[str] = field(default_factory=list)
    requires_ai_interpretation: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class RetentionEvent:
    event_type: str
    at_sec: float
    reason: str
    intensity: float = 0.5


@dataclass
class VisualBeat:
    beat_id: str
    narration_span: str
    semantic_subject: str
    visual_type: str
    queries: list[str]
    start_sec: float
    duration: float
    importance: float = 0.5
    semantic_relevance: float = 0.7
    motion: str = "none"
    transition: str = "hard_cut"
    text_emphasis: str = ""
    asset_id: str = ""
    generic_match: bool = False
    retention_event: RetentionEvent | None = None

    @property
    def end_sec(self) -> float:
        return self.start_sec + self.duration


@dataclass
class RiskDiagnostic:
    segment: list[float]
    risk: str
    severity: float
    reason: str
    recommended_action: str
    beat_ids: list[str] = field(default_factory=list)


@dataclass
class RetentionPlan:
    topic: str
    angle: str
    content_format: str
    source_mode: str
    script: str
    beats: list[VisualBeat]
    reference_profile: ReferenceEditingProfile | None = None
    diagnostics: list[RiskDiagnostic] = field(default_factory=list)
    revision_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
