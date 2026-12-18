"""Measure editing rhythm from the real reference video file.

This module only claims measurements that can be reproduced locally. Meaning,
story function and whether an interrupt is semantically justified remain AI
interpretation and are explicitly labelled as such in the output profile.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import statistics
import subprocess
from pathlib import Path

from .models import ReferenceEditingProfile

logger = logging.getLogger(__name__)


def _probe_duration(video_path: str) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", video_path],
        capture_output=True, text=True, check=True,
    )
    return float(json.loads(result.stdout)["format"]["duration"])


def _detect_shot_boundaries(video_path: str, threshold: float = 0.31) -> list[float]:
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", video_path, "-filter_complex",
         f"select='gt(scene,{threshold})',showinfo", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    times = [float(v) for v in re.findall(r"pts_time:([0-9.]+)", result.stderr)]
    return sorted(set(round(v, 3) for v in times if v > 0.05))


def _mean(values: list[float]) -> float:
    return round(statistics.fmean(values), 3) if values else 0.0


def _window_curve(boundaries: list[float], duration: float, window: float = 10.0) -> list[dict[str, float]]:
    curve = []
    start = 0.0
    while start < duration:
        end = min(duration, start + window)
        cuts = sum(start < cut <= end for cut in boundaries)
        curve.append({"start_sec": round(start, 2), "end_sec": round(end, 2),
                      "cuts_per_sec": round(cuts / max(end - start, 0.001), 3)})
        start = end
    return curve


def _interpret_with_gemini(video_path: str, api_key: str) -> dict:
    """Interpret signals classical CV cannot name; always receives the real file."""
    from google.genai import types
    from modes.auto.ai_analyzer import _generate_content_with_fallback, _get_client, _make_part

    prompt = """Analyze this reference video as an EDITING SYSTEM, not as a factual source.
Return only JSON with this schema:
{
  "caption_position": "lower|center|upper|mixed|none|unknown",
  "caption_group_size": "short description, e.g. 2-5 words",
  "caption_scale": "small|medium|large|mixed|unknown",
  "highlight_behavior": "brief description",
  "static_vs_video_ratio": {"static": 0.0, "video": 1.0},
  "visual_category_distribution": {"footage": 0.0, "photo": 0.0, "document": 0.0, "map": 0.0, "diagram": 0.0, "text": 0.0},
  "pattern_interrupts": [{"at_sec": 0.0, "type": "text|map|document|pause|zoom|other", "reason": "visible editing change"}],
  "transition_distribution": {"hard_cut": 0.0, "dissolve": 0.0, "other": 0.0},
  "transition_duration_sec": 0.0,
  "spoken_language": "language or unknown",
  "narrator_gender": "female|male|androgynous|mixed|unknown",
  "narrator_age_style": "young|adult|mature|mixed|unknown",
  "narration_tone": "brief delivery description",
  "voice_energy": "low|medium|high|mixed|unknown",
  "speech_rate_wpm": 0.0,
  "narrative_person": "first|second|third|mixed|unknown",
  "notes": ["uncertainty or limitation"]
}
Estimate ratios from the full video and keep them between 0 and 1. Analyze the
audio delivery and grammatical point of view, but do not identify the speaker,
quote the narration, summarize it, or reuse any of the video's claims. Set
speech_rate_wpm to 0 when it cannot be estimated reliably."""
    response = _generate_content_with_fallback(
        _get_client(api_key), [_make_part(video_path), prompt],
        types.GenerateContentConfig(temperature=0.1, max_output_tokens=1800,
                                    response_mime_type="application/json"),
    )
    raw = re.sub(r"```(?:json)?|```", "", response.text or "").strip()
    return json.loads(raw)


def analyze_reference_video(video_path: str, api_key: str = "") -> ReferenceEditingProfile:
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(f"Reference video not found: {video_path}")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("Reference analysis requires ffmpeg and ffprobe on PATH.")

    duration = _probe_duration(str(path))
    boundaries = _detect_shot_boundaries(str(path))
    points = [0.0, *boundaries, duration]
    shot_durations = [round(b - a, 3) for a, b in zip(points, points[1:]) if b > a]
    hook_end = min(30.0, duration)
    hook_shots = [d for a, d in zip(points, shot_durations) if a < hook_end]
    body_shots = [d for a, d in zip(points, shot_durations) if a >= hook_end]

    short = sum(d < 2.0 for d in shot_durations)
    medium = sum(2.0 <= d <= 4.0 for d in shot_durations)
    long = sum(d > 4.0 for d in shot_durations)
    n = max(len(shot_durations), 1)
    profile = ReferenceEditingProfile(
        source=str(path.resolve()), total_duration_sec=round(duration, 3),
        shot_boundaries=boundaries, shot_durations=shot_durations,
        average_shot_duration=_mean(shot_durations),
        median_shot_duration=round(statistics.median(shot_durations), 3) if shot_durations else 0.0,
        hook_average_shot_duration=_mean(hook_shots), body_average_shot_duration=_mean(body_shots),
        hook_cut_frequency=round(sum(c <= hook_end for c in boundaries) / max(hook_end, 0.001), 3),
        body_cut_frequency=round(sum(c > hook_end for c in boundaries) / max(duration - hook_end, 0.001), 3) if duration > hook_end else 0.0,
        shot_duration_distribution={"under_2s": round(short/n, 3), "2_to_4s": round(medium/n, 3), "over_4s": round(long/n, 3)},
        visual_density=round(len(shot_durations) / max(duration, 0.001), 3),
        pacing_curve=_window_curve(boundaries, duration),
        automatically_measured=[
            "duration", "shot_change_distribution", "hook_vs_body_cut_frequency",
            "shot_duration_distribution", "visual_density", "pacing_curve",
        ],
        requires_ai_interpretation=[
            "semantic purpose of each shot", "visual category and exact subject",
            "caption wording/highlight behavior", "pattern-interrupt meaning",
            "narrative arc", "music-shift intent", "narrator delivery and grammatical person",
        ],
        notes=[
            "Scene cuts are classical FFmpeg histogram detections and may miss slow dissolves.",
            "Caption and still/video classification require a vision pass; unknown values are not fabricated.",
        ],
    )
    logger.info("[AIContent] Reference measured: %.1fs, %d shots, avg %.2fs",
                duration, len(shot_durations), profile.average_shot_duration)
    if api_key:
        try:
            interpreted = _interpret_with_gemini(str(path), api_key)
            for field_name in (
                "caption_position", "caption_group_size", "caption_scale", "highlight_behavior",
                "static_vs_video_ratio", "visual_category_distribution", "pattern_interrupts",
                "transition_distribution", "transition_duration_sec", "spoken_language",
                "narrator_gender", "narrator_age_style", "narration_tone", "voice_energy",
                "speech_rate_wpm", "narrative_person",
            ):
                if field_name in interpreted:
                    setattr(profile, field_name, interpreted[field_name])
            try:
                profile.speech_rate_wpm = round(max(0.0, float(profile.speech_rate_wpm)), 1)
            except (TypeError, ValueError):
                profile.speech_rate_wpm = 0.0
            try:
                profile.transition_duration_sec = round(
                    min(1.5, max(0.0, float(profile.transition_duration_sec))), 3
                )
            except (TypeError, ValueError):
                profile.transition_duration_sec = 0.0
            profile.notes.extend(str(n) for n in interpreted.get("notes", []))
            profile.requires_ai_interpretation = [
                item for item in profile.requires_ai_interpretation
                if item not in {"caption wording/highlight behavior", "pattern-interrupt meaning"}
            ]
            profile.notes.append("AI interpretation was produced from the supplied local video file.")
        except Exception as exc:
            logger.warning("[AIContent] Optional Gemini reference interpretation failed: %s", exc)
            profile.notes.append(f"Optional AI interpretation unavailable: {type(exc).__name__}")
    return profile
