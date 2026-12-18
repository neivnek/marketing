"""Auto Dub & Mask pipeline mode (YouTube transcript/Whisper + free translation + Edge TTS + FFmpeg mask)."""

from .auto_dub_mask_pipeline import (
    resolve_mask_style,
    resolve_vietnamese_voice,
    run_auto_dub_mask_pipeline,
)

__all__ = [
    "resolve_mask_style",
    "resolve_vietnamese_voice",
    "run_auto_dub_mask_pipeline",
]
