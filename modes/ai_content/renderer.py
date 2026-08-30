"""Render a reference-aware retention plan without visual or voice discontinuities."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

from core.broll_aggregator import fetch_broll_clips
from core.concat_helper import concatenate_clips
from core.ffmpeg_utils import burn_hardsub, get_video_duration
from core.subtitle_gen import generate_ass_file
from core.tts_engine import synthesize_khmer
from .models import ReferenceEditingProfile, RetentionPlan

logger = logging.getLogger(__name__)
RESOLUTION_MAP = {"720p": (720, 1280), "1080p": (1080, 1920), "4k": (2160, 3840)}
FONT_ROOT = Path(__file__).resolve().parents[2] / "assets" / "fonts"

VOICE_BY_LANGUAGE_AND_GENDER = {
    "vietnamese": {
        "female": "vi-VN-HoaiMyNeural",
        "male": "vi-VN-NamMinhNeural",
        "default": "vi-VN-HoaiMyNeural",
    },
    "khmer": {
        "female": "km-KH-SreymomNeural",
        "male": "km-KH-PisethNeural",
        "default": "km-KH-SreymomNeural",
    },
    "english": {
        "female": "en-US-JennyNeural",
        "male": "en-US-GuyNeural",
        "default": "en-US-JennyNeural",
    },
}


def _safe(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text).strip("_")[:40] or "ai_content"


def _font_for_language(language: str) -> tuple[str, str]:
    if language.strip().lower() == "khmer":
        return "Noto Sans Khmer", str(FONT_ROOT / "NotoSansKhmer-Bold.ttf")
    # Noto Sans contains Vietnamese/Latin glyphs. The old Khmer-only fallback
    # produced the square boxes visible in Vietnamese title cards.
    return "Noto Sans", str(FONT_ROOT / "NotoSans-Bold.ttf")


def _resolve_voice_and_rate(
    requested_voice: str,
    requested_rate: str,
    language: str,
    profile: ReferenceEditingProfile | None,
    match_reference: bool,
) -> tuple[str, str]:
    language_key = language.strip().lower()
    voices = VOICE_BY_LANGUAGE_AND_GENDER.get(language_key, VOICE_BY_LANGUAGE_AND_GENDER["english"])
    gender = str(profile.narrator_gender).strip().lower() if profile else "unknown"
    voice = requested_voice.strip() or voices.get(gender, voices["default"])

    rate = requested_rate.strip() or "+0%"
    if match_reference and profile and profile.speech_rate_wpm > 0 and rate == "+0%":
        baseline = {"khmer": 130.0, "vietnamese": 145.0, "english": 150.0}.get(language_key, 145.0)
        percent = round((profile.speech_rate_wpm / baseline - 1.0) * 100)
        percent = min(25, max(-25, percent))
        rate = f"{percent:+d}%"
    return voice, rate


def _fit_timeline_to_audio(plan: RetentionPlan, audio_duration: float) -> None:
    """Scale every visual beat once so the final frame ends with the narration."""
    if not plan.beats or audio_duration <= 0:
        raise ValueError("Cannot fit an empty visual plan or invalid narration duration.")
    weights = [max(0.05, float(beat.duration)) for beat in plan.beats]
    total_weight = sum(weights)
    durations = [audio_duration * weight / total_weight for weight in weights]
    rounded = [round(value, 3) for value in durations]
    rounded[-1] = round(max(0.05, rounded[-1] + audio_duration - sum(rounded)), 3)
    cursor = 0.0
    for beat, duration in zip(plan.beats, rounded):
        beat.start_sec = round(cursor, 3)
        beat.duration = duration
        cursor += duration


def _load_word_timestamps(audio_path: str) -> list[dict]:
    words_path = Path(audio_path).with_suffix(".words.json")
    if not words_path.is_file():
        return []
    try:
        payload = json.loads(words_path.read_text(encoding="utf-8"))
        return [item for item in payload if isinstance(item, dict)]
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("[AIContent] Could not read TTS word timings: %s", exc)
        return []


def _caption_group_size(profile: ReferenceEditingProfile | None) -> int:
    if not profile:
        return 5
    numbers = [int(value) for value in re.findall(r"\d+", str(profile.caption_group_size))]
    if numbers:
        return min(8, max(2, round(sum(numbers[:2]) / min(2, len(numbers)))))
    return 5


def _estimated_caption_timeline(script: str, duration: float, group_size: int) -> tuple[str, list[float]]:
    words = script.split()
    if not words:
        return "", [duration]
    chunks = [words[index:index + group_size] for index in range(0, len(words), group_size)]
    ends, consumed = [], 0
    for chunk in chunks:
        consumed += len(chunk)
        ends.append(round(duration * consumed / len(words), 3))
    return "|".join(" ".join(chunk) for chunk in chunks), ends


def _caption_config(profile: ReferenceEditingProfile | None) -> dict:
    position = str(profile.caption_position).lower() if profile else "lower"
    scale = str(profile.caption_scale).lower() if profile else "medium"
    highlight = str(profile.highlight_behavior).lower() if profile else ""
    alignment = 8 if position == "upper" else 5 if position == "center" else 2
    margin_v = 150 if alignment in {2, 8} else 0
    font_size = {"small": 42, "medium": 52, "large": 64}.get(scale, 52)
    preset = "karaoke_highlight" if any(key in highlight for key in ("karaoke", "word", "highlight")) else "classic_box"
    return {
        "alignment": alignment,
        "margin_v": margin_v,
        "font_size": font_size,
        "preset_name": preset,
        "max_words_per_cue": _caption_group_size(profile),
    }


def _ffmpeg_filter_path(path: str) -> str:
    return str(Path(path).resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _title_clip(
    text: str,
    output: str,
    duration: float,
    width: int,
    height: int,
    font_file: str,
    previous_visual: str = "",
) -> None:
    """Create a readable moving fallback, reusing the last shot when possible."""
    words = text.replace("\n", " ").split()[:12]
    wrapped = "\n".join(textwrap.wrap(" ".join(words), width=24))
    text_path = str(Path(output).with_suffix(".title.txt"))
    Path(text_path).write_text(wrapped, encoding="utf-8")
    draw = (
        f"drawtext=fontfile='{_ffmpeg_filter_path(font_file)}':"
        f"textfile='{_ffmpeg_filter_path(text_path)}':expansion=none:"
        f"fontsize={max(34, round(width * 0.045))}:fontcolor=white:line_spacing=12:"
        "x=(w-tw)/2:y=(h-th)/2:box=1:boxcolor=0x09111f@0.72:boxborderw=24:"
        "borderw=2:bordercolor=black"
    )
    if previous_visual and Path(previous_visual).is_file():
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", previous_visual,
            "-vf", (
                f"fps=30,scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},gblur=sigma=10,eq=brightness=-0.16:saturation=0.75,"
                f"tpad=stop_mode=clone:stop_duration={duration:.3f},trim=duration={duration:.3f},"
                f"setpts=PTS-STARTPTS,{draw}"
            ),
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-f", "lavfi", "-i",
            f"color=c=0x101827:s={width}x{height}:r=30:d={duration:.3f}",
            "-vf", f"noise=alls=5:allf=t+u,{draw}",
        ]
    cmd.extend(["-t", f"{duration:.3f}", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", output])
    try:
        subprocess.run(cmd, capture_output=True, check=True)
    finally:
        Path(text_path).unlink(missing_ok=True)


def _preferred_transition(plan: RetentionPlan) -> tuple[str, float]:
    profile = plan.reference_profile
    transition = plan.beats[0].transition if plan.beats else "hard_cut"
    if transition == "hard_cut":
        return transition, 0.0
    ffmpeg_name = "dissolve" if transition == "dissolve" else "fade"
    measured = profile.transition_duration_sec if profile else 0.0
    duration = measured if measured > 0 else 0.18
    shortest = min((beat.duration for beat in plan.beats), default=1.0)
    return ffmpeg_name, round(min(0.6, max(0.08, duration), shortest * 0.3), 3)


def _prepare_visual_clip(source: str, output: str, duration: float, width: int, height: int) -> None:
    vf = (
        f"fps=30,scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,"
        f"tpad=stop_mode=clone:stop_duration={duration:.3f},"
        f"trim=duration={duration:.3f},setpts=PTS-STARTPTS,format=yuv420p"
    )
    subprocess.run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-i", source,
        "-vf", vf, "-t", f"{duration:.3f}", "-an", "-r", "30",
        "-c:v", "libx264", "-preset", "fast", "-crf", "21", "-pix_fmt", "yuv420p", output,
    ], capture_output=True, check=True)


def _assemble_visuals(
    raw_clips: list[str],
    plan: RetentionPlan,
    output: str,
    work: str,
    width: int,
    height: int,
) -> None:
    transition, overlap = _preferred_transition(plan)
    prepared = []
    for index, (source, beat) in enumerate(zip(raw_clips, plan.beats)):
        extra = overlap if overlap and index < len(raw_clips) - 1 else 0.0
        prepared_path = os.path.join(work, f"prepared_{index:04d}.mp4")
        _prepare_visual_clip(source, prepared_path, beat.duration + extra, width, height)
        prepared.append(prepared_path)

    if len(prepared) < 2 or overlap <= 0:
        concatenate_clips(prepared, output)
        return

    cmd = ["ffmpeg", "-y"]
    for path in prepared:
        cmd.extend(["-i", path])
    filters = [f"[{index}:v]settb=AVTB,setpts=PTS-STARTPTS[v{index}]" for index in range(len(prepared))]
    previous = "[v0]"
    elapsed = 0.0
    for index in range(1, len(prepared)):
        elapsed += plan.beats[index - 1].duration
        label = f"[x{index}]"
        filters.append(
            f"{previous}[v{index}]xfade=transition={transition}:duration={overlap:.3f}:"
            f"offset={elapsed:.3f}{label}"
        )
        previous = label
    cmd.extend([
        "-filter_complex", ";".join(filters), "-map", previous,
        "-an", "-r", "30", "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-pix_fmt", "yuv420p", output,
    ])
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode == 0:
        return

    logger.warning("[AIContent] Smooth transition failed; using exact CFR cuts: %s", result.stderr[-300:])
    exact = []
    for index, (source, beat) in enumerate(zip(raw_clips, plan.beats)):
        exact_path = os.path.join(work, f"prepared_exact_{index:04d}.mp4")
        _prepare_visual_clip(source, exact_path, beat.duration, width, height)
        exact.append(exact_path)
    concatenate_clips(exact, output)


def render_retention_plan(
    plan: RetentionPlan,
    output_dir: str,
    temp_dir: str,
    quality: str,
    voice: str,
    rate: str,
    target_language: str = "vietnamese",
    match_reference_voice: bool = True,
) -> str:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("AI Content rendering requires ffmpeg and ffprobe on PATH.")
    work = os.path.join(temp_dir, "ai_content")
    os.makedirs(work, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)
    width, height = RESOLUTION_MAP.get(quality, RESOLUTION_MAP["1080p"])
    font_name, font_file = _font_for_language(target_language)

    resolved_voice, resolved_rate = _resolve_voice_and_rate(
        voice, rate, target_language, plan.reference_profile, match_reference_voice,
    )
    plan.metadata["resolved_tts_voice"] = resolved_voice
    plan.metadata["resolved_tts_rate"] = resolved_rate
    plan.metadata["voice_match_mode"] = "reference_profile" if match_reference_voice and plan.reference_profile else "explicit_or_language_default"

    # One synthesis request preserves prosody and removes sentence-sized MP3
    # seams that previously sounded like narration dropouts.
    master_audio = os.path.join(work, "voice_master.mp3")
    narration = " ".join(plan.script.split())
    if len(narration) < 8:
        from core.tts_engine import _create_silent_mp3
        _create_silent_mp3(master_audio, duration=max(0.5, sum(beat.duration for beat in plan.beats)))
    else:
        synthesize_khmer(narration, master_audio, voice=resolved_voice, rate=resolved_rate)
    audio_duration = get_video_duration(master_audio)
    _fit_timeline_to_audio(plan, audio_duration)

    raw_clips = []
    previous_visual = ""
    pexels_key = os.getenv("PEXELS_API_KEY", "")
    pixabay_key = os.getenv("PIXABAY_API_KEY", "")
    for index, beat in enumerate(plan.beats):
        out_clip = os.path.join(work, f"visual_{index:04d}.mp4")
        fetched = []
        try:
            fetched = fetch_broll_clips(
                query_keywords=beat.queries, product_category=plan.content_format,
                duration_sec=beat.duration, pexels_api_key=pexels_key,
                pixabay_api_key=pixabay_key, temp_dir=work, n_clips=1,
                out_w=width, out_h=height,
            )
        except Exception as exc:
            logger.warning("[AIContent] Asset search failed for %s: %s", beat.beat_id, exc)
        if fetched:
            shutil.copy2(fetched[0], out_clip)
            beat.asset_id = str(Path(fetched[0]).resolve())
            previous_visual = out_clip
            if beat.visual_type not in {"stock", "footage"}:
                beat.generic_match = True
                beat.semantic_relevance = min(beat.semantic_relevance, .48)
        else:
            _title_clip(
                beat.text_emphasis or beat.semantic_subject,
                out_clip, beat.duration, width, height, font_file, previous_visual,
            )
            beat.asset_id = f"generated_context_card:{beat.beat_id}"
            previous_visual = out_clip
        raw_clips.append(out_clip)

    visual_track = os.path.join(work, "visual_track.mp4")
    _assemble_visuals(raw_clips, plan, visual_track, work, width, height)
    merged = os.path.join(work, "merged.mp4")
    subprocess.run([
        "ffmpeg", "-y", "-i", visual_track, "-i", master_audio,
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "fast",
        "-crf", "20", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", merged,
    ], capture_output=True, check=True)

    ass_path = os.path.join(work, "captions.ass")
    word_timestamps = _load_word_timestamps(master_audio)
    caption_cfg = _caption_config(plan.reference_profile)
    if word_timestamps:
        caption_script, caption_ends = narration, [audio_duration]
    else:
        caption_script, caption_ends = _estimated_caption_timeline(
            narration, audio_duration, caption_cfg["max_words_per_cue"],
        )
    generate_ass_file(
        caption_script, caption_ends, ass_path,
        word_timestamps=word_timestamps or None,
        font_name=font_name, res_x=width, res_y=height,
        **caption_cfg,
    )
    output = os.path.join(output_dir, f"ai_content_{_safe(plan.topic)}.mp4")
    burn_hardsub(merged, ass_path, str(FONT_ROOT), output)
    return str(Path(output).resolve())
