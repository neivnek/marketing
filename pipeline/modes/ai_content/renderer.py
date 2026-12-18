"""Render a reference-aware retention plan without visual or voice discontinuities."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

from core.broll_aggregator import fetch_broll_clips
from core.concat_helper import concatenate_clips
from core.ffmpeg_utils import burn_hardsub, get_video_duration
from core.subtitle_gen import generate_ass_file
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


def _resolution_for_output(quality: str, aspect_ratio: str = "9:16") -> tuple[int, int]:
    portrait = RESOLUTION_MAP.get(quality, RESOLUTION_MAP["1080p"])
    if aspect_ratio == "16:9":
        return portrait[1], portrait[0]
    if aspect_ratio == "1:1":
        edge = portrait[0]
        return edge, edge
    return portrait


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


def _align_timeline_to_audio(
    plan: RetentionPlan,
    audio_duration: float,
    voice_segments: list[dict] | None = None,
) -> None:
    """Map semantic beat groups onto the real grouped-voice time curve."""
    if not voice_segments:
        _fit_timeline_to_audio(plan, audio_duration)
        return
    ordered = sorted(voice_segments, key=lambda item: float(item.get("start", 0)))
    voice_words = 0
    anchors: list[tuple[float, float]] = [(0.0, 0.0)]
    for item in ordered:
        text = str(item.get("text", item.get("translated", "")))
        voice_words += max(1, len(text.split()))
        anchors.append((float(voice_words), min(audio_duration, float(item.get("end", audio_duration)))))
    if voice_words <= 0:
        _fit_timeline_to_audio(plan, audio_duration)
        return

    beat_groups: list[list] = []
    for beat in plan.beats:
        if not beat_groups or beat_groups[-1][0].narration_span != beat.narration_span:
            beat_groups.append([beat])
        else:
            beat_groups[-1].append(beat)
    plan_words = sum(max(1, len(group[0].narration_span.split())) for group in beat_groups)

    def time_at(plan_word_position: float) -> float:
        target = plan_word_position / max(1, plan_words) * voice_words
        for (left_x, left_t), (right_x, right_t) in zip(anchors, anchors[1:]):
            if target <= right_x:
                ratio = (target - left_x) / max(.001, right_x - left_x)
                return left_t + (right_t - left_t) * ratio
        return audio_duration

    consumed_words = 0.0
    for group_index, group in enumerate(beat_groups):
        group_words = max(1, len(group[0].narration_span.split()))
        group_start = time_at(consumed_words)
        consumed_words += group_words
        group_end = audio_duration if group_index == len(beat_groups) - 1 else time_at(consumed_words)
        weights = [max(.05, float(beat.duration)) for beat in group]
        weight_total = sum(weights)
        cursor = group_start
        for beat_index, (beat, weight) in enumerate(zip(group, weights)):
            end = group_end if beat_index == len(group) - 1 else cursor + (group_end - group_start) * weight / weight_total
            beat.start_sec = round(cursor, 3)
            beat.duration = round(max(.05, end - cursor), 3)
            cursor = end
    # Remove accumulated rounding error at the final frame.
    if plan.beats:
        plan.beats[-1].duration = round(max(.05, audio_duration - plan.beats[-1].start_sec), 3)
    plan.metadata["timeline_basis"] = "audio_group_timestamps+semantic_beats"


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


def _science_voice_segments(script: str, duration: float) -> list[dict]:
    """Assign narration sentences stable target positions for natural TTS."""
    sentences = [
        item.strip() for item in re.split(r"(?<=[.!?…])\s+|\n+", script)
        if item.strip()
    ]
    if not sentences:
        return []
    weights = [max(1, len(sentence.split())) for sentence in sentences]
    total = sum(weights)
    cursor = 0.0
    segments = []
    for index, (sentence, weight) in enumerate(zip(sentences, weights)):
        end = duration if index == len(sentences) - 1 else cursor + duration * weight / total
        segments.append({
            "start": round(cursor, 4), "end": round(end, 4),
            "original": sentence, "translated": sentence,
        })
        cursor = end
    return segments


def _caption_config(
    profile: ReferenceEditingProfile | None,
    preset_override: str = "",
    frame_height: int = 1920,
    frame_width: int = 1080,
) -> dict:
    position = str(profile.caption_position).lower() if profile else "lower"
    scale = str(profile.caption_scale).lower() if profile else "medium"
    highlight = str(profile.highlight_behavior).lower() if profile else ""
    alignment = 8 if position == "upper" else 5 if position == "center" else 2
    margin_v = 150 if alignment in {2, 8} else 0
    font_size = {"small": 42, "medium": 52, "large": 64}.get(scale, 52)
    max_words = _caption_group_size(profile)
    preset = preset_override or (
        "karaoke_highlight" if any(key in highlight for key in ("karaoke", "word", "highlight"))
        else "classic_box"
    )
    if preset == "science_yellow":
        alignment = 2
        # Raise portrait captions above TikTok/Reels navigation and action UI.
        margin_v = max(34, round(frame_height * (0.13 if frame_height > frame_width else 0.05)))
        font_size = min(54, max(30, round(frame_height * 0.038)))
        max_words = 9
    return {
        "alignment": alignment,
        "margin_v": margin_v,
        "font_size": font_size,
        "preset_name": preset,
        "max_words_per_cue": max_words,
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
    visual_theme: str = "default",
) -> None:
    """Create a readable moving fallback, reusing the last shot when possible."""
    words = text.replace("\n", " ").split()[:12]
    wrapped = "\n".join(textwrap.wrap(" ".join(words), width=24))
    text_path = str(Path(output).with_suffix(".title.txt"))
    Path(text_path).write_text(wrapped, encoding="utf-8")
    science_theme = visual_theme == "science_documentary"
    draw = (
        f"drawtext=fontfile='{_ffmpeg_filter_path(font_file)}':"
        f"textfile='{_ffmpeg_filter_path(text_path)}':expansion=none:"
        f"fontsize={max(34, round(width * 0.045))}:"
        f"fontcolor={'black' if science_theme else 'white'}:line_spacing=12:"
        f"x=(w-tw)/2:y=(h-th)/2:box=1:boxcolor={'0xFFD700@0.94' if science_theme else '0x09111f@0.72'}:"
        f"boxborderw={max(18, round(width * 0.022))}:"
        f"borderw={0 if science_theme else 2}:bordercolor=black"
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


def _science_image_clip(
    image_path: str,
    output: str,
    duration: float,
    width: int,
    height: int,
    font_file: str,
    emphasis: str = "",
) -> None:
    """Animate a scientific still with a restrained documentary push-in."""
    frames = max(2, round(duration * 30))
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,"
        f"zoompan=z='min(zoom+0.00045,1.08)':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps=30"
    )
    text_path = ""
    if emphasis:
        text_path = str(Path(output).with_suffix(".emphasis.txt"))
        Path(text_path).write_text(emphasis[:42], encoding="utf-8")
        vf += (
            f",drawtext=fontfile='{_ffmpeg_filter_path(font_file)}':"
            f"textfile='{_ffmpeg_filter_path(text_path)}':expansion=none:"
            f"fontsize={max(38, round(width * 0.035))}:fontcolor=black:"
            f"x={round(width * 0.055)}:y={round(height * 0.08)}:"
            f"box=1:boxcolor=0xFFD700@0.95:boxborderw={max(12, round(width * 0.012))}"
        )
    try:
        subprocess.run([
            "ffmpeg", "-y", "-loop", "1", "-i", image_path,
            "-vf", vf, "-t", f"{duration:.3f}", "-an", "-r", "30",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-pix_fmt", "yuv420p", output,
        ], capture_output=True, check=True)
    finally:
        if text_path:
            Path(text_path).unlink(missing_ok=True)


def _progressive_graphic_clip(
    beat,
    output: str,
    duration: float,
    width: int,
    height: int,
    font_file: str,
    work: str,
    variant: int,
) -> None:
    """Render internal events as staged information reveals inside one scene."""
    from .graphic_engine import render_semantic_graphic
    stage_count = min(5, max(2, len(beat.internal_events) or round(duration / 1.3)))
    stage_duration = duration / stage_count
    clips = []
    for stage in range(stage_count):
        image_path = os.path.join(work, f"{beat.beat_id}_stage_{stage:02d}.png")
        clip_path = os.path.join(work, f"{beat.beat_id}_stage_{stage:02d}.mp4")
        render_semantic_graphic(
            beat, image_path, width, height, font_file, variant,
            progress=(stage + 1) / stage_count,
        )
        _science_image_clip(image_path, clip_path, stage_duration, width, height, font_file)
        clips.append(clip_path)
    concatenate_clips(clips, output)


def _prepare_progressive_visual_clip(
    source: str,
    output: str,
    duration: float,
    width: int,
    height: int,
    shot_scale: str = "medium",
) -> None:
    """Give longer real footage an intentional camera progression without flashy effects."""
    target_zoom = {
        "wide": 1.03, "medium": 1.08, "close": 1.14,
        "extreme_close": 1.20, "macro": 1.22, "internal": 1.15, "micro": 1.22,
    }.get(shot_scale, 1.08)
    frames = max(2, round(duration * 30))
    increment = max(0.00005, (target_zoom - 1.0) / frames)
    vf = (
        f"fps=30,scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,"
        f"zoompan=z='min(zoom+{increment:.7f},{target_zoom:.3f})':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps=30,"
        f"tpad=stop_mode=clone:stop_duration={duration:.3f},trim=duration={duration:.3f},"
        "setpts=PTS-STARTPTS,format=yuv420p"
    )
    subprocess.run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-i", source,
        "-vf", vf, "-t", f"{duration:.3f}", "-an", "-r", "30",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", output,
    ], capture_output=True, check=True)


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
    if plan.metadata.get("director_version"):
        return _assemble_directed_visuals(raw_clips, plan, output, work, width, height)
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


def _assemble_directed_visuals(clips, plan, output, work, width, height):
    """Honor individual transition intent without changing narration time."""
    if all(b.transition == "hard_cut" for b in plan.beats[1:]):
        concatenate_clips(clips, output)
        return
    overlaps = [0.] + [min(.2, b.duration*.12) if b.transition != "hard_cut" else 0. for b in plan.beats[1:]]
    command = ["ffmpeg", "-y", "-filter_complex_threads", "1"]
    prepared = []
    for i, (clip, beat) in enumerate(zip(clips, plan.beats)):
        extra = overlaps[i+1] if i+1 < len(clips) else 0
        path = str(Path(work) / f"directed_transition_{i:03d}.mp4")
        _prepare_visual_clip(clip, path, beat.duration + extra, width, height)
        prepared.append(path)
        command += ["-i", path]
    filters = [f"[{i}:v]settb=AVTB,setpts=PTS-STARTPTS[v{i}]" for i in range(len(clips))]
    previous, elapsed = "v0", 0.
    for i in range(1, len(clips)):
        elapsed += plan.beats[i-1].duration
        label = f"join{i}"
        if overlaps[i]:
            filters.append(f"[{previous}][v{i}]xfade=transition={plan.beats[i].transition}:duration={overlaps[i]:.3f}:offset={elapsed:.3f}[{label}]")
        else:
            filters.append(f"[{previous}][v{i}]concat=n=2:v=1:a=0[{label}]")
        previous = label
    command += ["-filter_complex", ";".join(filters), "-map", f"[{previous}]", "-an", "-r", "30", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", output]
    subprocess.run(command, capture_output=True, check=True)


def render_retention_plan(
    plan: RetentionPlan,
    output_dir: str,
    temp_dir: str,
    quality: str,
    voice: str,
    rate: str,
    target_language: str = "vietnamese",
    match_reference_voice: bool = True,
    aspect_ratio: str = "9:16",
    caption_style: str = "",
    output_prefix: str = "ai_content",
    visual_theme: str = "default",
    allow_social_scrape: bool = True,
    local_broll_dir: str = "assets/local_broll",
    enable_background_music: bool = False,
    background_music_volume: float = 0.10,
) -> str:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("AI Content rendering requires ffmpeg and ffprobe on PATH.")
    os.makedirs(temp_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix=f"{_safe(output_prefix)}_", dir=temp_dir)
    os.makedirs(output_dir, exist_ok=True)
    width, height = _resolution_for_output(quality, aspect_ratio)
    font_name, font_file = _font_for_language(target_language)

    resolved_voice, resolved_rate = _resolve_voice_and_rate(
        voice, rate, target_language, plan.reference_profile, match_reference_voice,
    )
    plan.metadata["resolved_tts_voice"] = resolved_voice
    plan.metadata["resolved_tts_rate"] = resolved_rate
    plan.metadata["voice_match_mode"] = "reference_profile" if match_reference_voice and plan.reference_profile else "explicit_or_language_default"

    narration = " ".join(plan.script.split())
    planned_duration = max(0.5, sum(beat.duration for beat in plan.beats))
    voice_boundary_events: list[dict] = []
    if plan.metadata.get("director_version"):
        from modes.science_explainer.voice import directed_voice
        master_audio, voice_boundary_events = directed_voice(plan, resolved_voice, resolved_rate, work, temp_dir)
    elif len(narration) < 8:
        master_audio = os.path.join(work, "voice_master.mp3")
        from core.tts_engine import _create_silent_mp3
        _create_silent_mp3(master_audio, duration=planned_duration)
    else:
        # Reuse the natural, time-aligned voice workflow proven by Translate &
        # Dub: grouped TTS, trimmed synthetic tail silence, one stable tempo,
        # 48 kHz stereo output and -14.5 LUFS mastering.
        from modes.translate_dub.translate_dub_pipeline import (
            _build_voice_timeline, _group_gemini_tts_segments,
        )
        sentence_segments = _science_voice_segments(narration, planned_duration)
        tts_groups = _group_gemini_tts_segments(
            sentence_segments, max_chars=360, max_span=16.0,
        )
        master_audio, scheduled_groups = _build_voice_timeline(
            tts_groups, planned_duration, resolved_voice, Path(work),
            tts_cache=Path(temp_dir) / "natural_tts_cache",
            resume_prefix=f"{_safe(output_prefix)}_", timing_style="natural",
            tts_provider="edge", voice_style="natural", tts_rate=resolved_rate,
        )
        voice_boundary_events = [{
            "type": "SentenceBoundary",
            "text": segment["translated"],
            "start": float(segment["start"]),
            "end": float(segment["end"]),
            "duration": float(segment["end"]) - float(segment["start"]),
        } for segment in scheduled_groups]
        plan.metadata["voice_timeline"] = {
            "mode": "translate_dub_natural",
            "groups": len(tts_groups),
            "sample_rate_hz": 48000,
            "channels": 2,
            "loudness_target_lufs": -14.5,
            "target_duration_sec": round(planned_duration, 3),
        }
    audio_duration = get_video_duration(master_audio)
    if not plan.metadata.get("director_version"):
        _align_timeline_to_audio(plan, audio_duration, voice_boundary_events)

    raw_clips = []
    previous_visual = ""
    commons_used: set[str] = set()
    commons_credits: list[dict] = []
    selected_asset_ids: list[str] = []
    selected_visual_types: list[str] = []
    pexels_key = os.getenv("PEXELS_API_KEY", "")
    pixabay_key = os.getenv("PIXABAY_API_KEY", "")
    for index, beat in enumerate(plan.beats):
        out_clip = os.path.join(work, f"visual_{index:04d}.mp4")
        if plan.metadata.get("director_version"):
            from modes.science_explainer.visuals import render_directed_shot
            logger.info("[Science shot %d/%d] %s: %s (%.1fs)", index + 1, len(plan.beats), beat.visual_type, beat.semantic_subject, beat.duration)
            credit = render_directed_shot(beat, out_clip, width, height, font_file, temp_dir, local_broll_dir, commons_used)
            commons_credits.append({"beat_id": beat.beat_id, **credit})
            raw_clips.append(out_clip)
            continue
        fetched = []
        commons_asset = None
        generated_graphic = False
        commons_visual = beat.representation not in {
            "local_composite", "comparison_composite", "data_animation",
        } and beat.visual_type in {
            "archival", "photo", "map", "document", "diagram", "screenshot",
            "infographic", "chart", "timeline", "comparison",
        }
        if commons_visual:
            try:
                from core.wikimedia_client import fetch_wikimedia_media
                commons_asset = fetch_wikimedia_media(
                    beat.queries, temp_dir, commons_used,
                    required_anchor=str(plan.metadata.get("visual_search_anchor", "")),
                )
            except Exception as exc:
                logger.warning("[AIContent] Wikimedia search failed for %s: %s", beat.beat_id, exc)
        if not commons_asset and beat.visual_type in {
            "diagram", "map", "text", "infographic", "chart", "timeline", "comparison",
        }:
            try:
                _progressive_graphic_clip(
                    beat, out_clip, beat.duration, width, height, font_file, work, index,
                )
                beat.asset_id = f"generated_semantic_graphic:{beat.beat_id}"
                beat.asset_score = .76
                beat.asset_score_components = {
                    "semantic_match": 1.0, "visual_quality": .82, "movement": .62,
                    "diversity": .78, "duplicate_penalty": 0.0,
                    "watermark_penalty": 0.0, "irrelevant_object_penalty": 0.0,
                }
                previous_visual = out_clip
                generated_graphic = True
            except Exception as exc:
                logger.warning("[AIContent] Local graphic render failed for %s: %s", beat.beat_id, exc)
        if commons_asset:
            media_path, credit = commons_asset
            try:
                if credit.get("media_kind") == "video":
                    _prepare_progressive_visual_clip(
                        media_path, out_clip, beat.duration, width, height, beat.shot_scale,
                    )
                else:
                    _science_image_clip(
                        media_path, out_clip, beat.duration, width, height, font_file,
                        beat.text_emphasis,
                    )
                beat.asset_id = f"wikimedia:{credit['id']}"
                beat.generic_match = False
                beat.semantic_relevance = max(beat.semantic_relevance, .86)
                from .asset_ranker import score_asset_candidate
                beat.asset_score, beat.asset_score_components = score_asset_candidate(
                    beat, credit, selected_asset_ids, selected_visual_types,
                )
                commons_credits.append({"beat_id": beat.beat_id, **credit})
                previous_visual = out_clip
            except Exception as exc:
                logger.warning("[AIContent] Wikimedia still render failed for %s: %s", beat.beat_id, exc)
                commons_asset = None
        stock_eligible = beat.visual_type in {"stock", "footage", "archival", "photo"}
        if not commons_asset and not generated_graphic and stock_eligible:
            try:
                strict_reference = visual_theme == "documentary_explainer_reference"
                stock_queries = beat.queries
                subject_terms = None
                if strict_reference:
                    from .storyboard import stock_subject_query, strict_subject_terms
                    anchor = str(plan.metadata.get("visual_search_anchor", beat.subject_world))
                    stock_queries = [stock_subject_query(anchor, beat.visual_role, beat.shot_scale)]
                    subject_terms = strict_subject_terms(anchor)
                fetched = fetch_broll_clips(
                    query_keywords=stock_queries, product_category=plan.content_format,
                    duration_sec=beat.duration, pexels_api_key=pexels_key,
                    pixabay_api_key=pixabay_key, local_broll_dir=local_broll_dir,
                    temp_dir=work, n_clips=1,
                    out_w=width, out_h=height,
                    allow_social_scrape=allow_social_scrape,
                    strict_subject_terms=subject_terms,
                    allow_subject_reuse=strict_reference,
                    allow_generic_fallback=not strict_reference,
                )
            except Exception as exc:
                logger.warning("[AIContent] Asset search failed for %s: %s", beat.beat_id, exc)
        if commons_asset or generated_graphic:
            pass
        elif fetched:
            _prepare_progressive_visual_clip(
                fetched[0], out_clip, beat.duration, width, height, beat.shot_scale,
            )
            beat.asset_id = str(Path(fetched[0]).resolve())
            from .asset_ranker import score_asset_candidate
            beat.asset_score, beat.asset_score_components = score_asset_candidate(
                beat,
                {"id": beat.asset_id, "query": beat.queries[0] if beat.queries else "",
                 "source": "stock_api", "media_kind": "video"},
                ([] if strict_reference else selected_asset_ids), selected_visual_types,
            )
            if strict_reference and subject_terms:
                # The API result already passed a strict entity check against
                # its source metadata; do not punish cross-language narration.
                beat.semantic_relevance = max(beat.semantic_relevance, .90)
                beat.generic_match = False
                beat.asset_score = max(beat.asset_score, .78)
                beat.asset_score_components["semantic_match"] = 1.0
                beat.asset_score_components["irrelevant_object_penalty"] = 0.0
            previous_visual = out_clip
            if beat.visual_type not in {"stock", "footage"}:
                beat.generic_match = True
                beat.semantic_relevance = min(beat.semantic_relevance, .48)
        elif visual_theme == "documentary_explainer_reference" and beat.start_sec < 10:
            # A scale/evidence composite is a better hook fallback than a title
            # card when exact real footage is unavailable.
            beat.visual_type = "comparison"
            beat.preferred_asset = "comparison"
            beat.representation = "comparison_composite"
            beat.comparison = beat.comparison or "human beside the subject for immediate scale"
            _progressive_graphic_clip(
                beat, out_clip, beat.duration, width, height, font_file, work, index,
            )
            beat.asset_id = f"generated_hook_comparison:{beat.beat_id}"
            beat.asset_score = .72
            beat.asset_score_components = {
                "semantic_match": 1.0, "visual_quality": .78, "movement": .65,
                "diversity": .75, "duplicate_penalty": 0.0,
                "watermark_penalty": 0.0, "irrelevant_object_penalty": 0.0,
            }
            previous_visual = out_clip
        else:
            _title_clip(
                beat.text_emphasis or beat.semantic_subject,
                out_clip, beat.duration, width, height, font_file, previous_visual,
                visual_theme,
            )
            beat.asset_id = f"generated_context_card:{beat.beat_id}"
            beat.asset_score = .58 if beat.visual_type in {"text", "chart", "timeline", "comparison", "infographic"} else .34
            beat.asset_score_components = {
                "semantic_match": 1.0, "visual_quality": .75, "movement": .35,
                "diversity": .55, "duplicate_penalty": 0.0,
                "watermark_penalty": 0.0, "irrelevant_object_penalty": 0.0,
            }
            previous_visual = out_clip
        selected_asset_ids.append(beat.asset_id)
        selected_visual_types.append(beat.visual_type)
        raw_clips.append(out_clip)

    if commons_credits:
        plan.metadata["wikimedia_credits"] = commons_credits

    if plan.metadata.get("director_version"):
        from modes.science_explainer.director import audit_timeline
        findings = audit_timeline(plan, rendered=True)
        plan.metadata["asset_credits"] = commons_credits
        Path(work, "science_qa.json").write_text(json.dumps(findings, ensure_ascii=False, indent=2), encoding="utf-8")
        if any(f["issue"] in {"duplicate_asset", "schematic_dominates", "consecutive_schematics"} for f in findings):
            raise RuntimeError("Science QA: asset lặp hoặc sơ đồ chiếm phần lớn video. Cần thêm hình đúng nội dung trước khi xuất final; đã lưu báo cáo.")

    visual_track = os.path.join(work, "visual_track.mp4")
    _assemble_visuals(raw_clips, plan, visual_track, work, width, height)
    merged = os.path.join(work, "merged.mp4")
    subprocess.run([
        "ffmpeg", "-y", "-i", visual_track, "-i", master_audio,
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "fast",
        "-crf", "20", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", merged,
    ], capture_output=True, check=True)

    ass_path = os.path.join(work, "captions.ass")
    word_timestamps = voice_boundary_events or _load_word_timestamps(master_audio)
    caption_cfg = _caption_config(plan.reference_profile, caption_style, height, width)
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
    output = os.path.join(output_dir, f"{_safe(output_prefix)}_{_safe(plan.topic)}.mp4")
    captioned = os.path.join(work, "captioned.mp4")
    burn_hardsub(merged, ass_path, str(FONT_ROOT), captioned)
    if enable_background_music and plan.metadata.get("director_version"):
        from modes.science_explainer.audio import mix_directed_music
        mix_directed_music(captioned, output, plan, audio_duration, background_music_volume)
    elif enable_background_music:
        from core.music_library import mix_background_music
        energy = {
            "fast": "upbeat", "cinematic": "urgent", "documentary": "calm",
            "educational": "calm", "story": "calm",
        }.get(str(plan.metadata.get("editing_style", "balanced")), "upbeat")
        mix_background_music(
            captioned, output, energy=energy, duration_sec=audio_duration,
            temp_dir=work, music_volume=min(0.30, max(0.0, background_music_volume)),
            enable_ducking=True,
        )
    else:
        shutil.copy2(captioned, output)
    if commons_credits:
        Path(output).with_suffix(".credits.json").write_text(
            json.dumps(commons_credits, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    return str(Path(output).resolve())
