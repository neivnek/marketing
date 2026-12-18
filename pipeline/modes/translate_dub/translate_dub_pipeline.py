"""Multilingual, time-aligned video translation and source-overlay cleanup."""

from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import shutil
import subprocess
import textwrap
import tempfile
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from core.config import (
    TRANSLATE_DUB_SUBTITLE_DUBBING_ONLY,
    TranslateDubInputs,
    resolve_translate_dub_subtitle_mode,
    resolve_translate_dub_timing_style,
)
from core.ffmpeg_utils import get_video_duration
from core.language_resolver import resolve_font, resolve_voice, resolve_gemini_translate_prompt
from core.tts_engine import generate_tts, get_audio_duration

logger = logging.getLogger(__name__)

_TRANSLATION_CHUNK_SECONDS = 75.0
_TRANSLATION_CHUNK_OVERLAP = 2.0
_TRANSLATION_CHUNK_THRESHOLD = 90.0

_LANGUAGE_ALIASES = {
    "vietnamese": {"vietnamese", "tiếng việt", "tieng viet", "vi", "vi-vn"},
    "english": {"english", "tiếng anh", "tieng anh", "en", "en-us", "en-gb"},
    "chinese": {"chinese", "mandarin", "中文", "tiếng trung", "tieng trung", "zh", "zh-cn"},
    "thai": {"thai", "ภาษาไทย", "tiếng thái", "tieng thai", "th", "th-th"},
    "khmer": {"khmer", "cambodian", "ភាសាខ្មែរ", "tiếng khmer", "km", "km-kh"},
    "indonesian": {"indonesian", "bahasa indonesia", "id", "id-id"},
    "japanese": {"japanese", "日本語", "tiếng nhật", "ja", "ja-jp"},
    "korean": {"korean", "한국어", "tiếng hàn", "ko", "ko-kr"},
}


def _same_language(detected: str, target: str) -> bool:
    detected_key = str(detected).casefold().strip()
    target_key = str(target).casefold().strip()
    target_aliases = _LANGUAGE_ALIASES.get(target_key, {target_key})
    return detected_key in target_aliases


def _enforce_same_language_translation(
    analysis: dict[str, Any], target_language: str,
) -> bool:
    """Never let the model switch languages when source already equals target."""
    if not _same_language(analysis.get("detected_language", ""), target_language):
        return False
    changed = False
    for segment in analysis.get("segments", []):
        original = str(segment.get("original", "")).strip()
        if original and str(segment.get("translated", "")).strip() != original:
            segment["translated"] = original
            changed = True
    return changed


def _run(cmd: list[str], label: str) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"{label} failed:\n{result.stderr[-1200:]}")


def _file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source_file:
        for block in iter(lambda: source_file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_json(raw: str) -> dict[str, Any]:
    """Parse Gemini JSON and salvage complete array items from a damaged tail."""
    cleaned = raw.strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I | re.S)

    candidates = [cleaned]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        candidates.append(cleaned[start : end + 1])

    # Gemini occasionally omits a comma between adjacent objects or leaves a
    # trailing comma even while response_mime_type=application/json is active.
    repaired = re.sub(r",\s*([}\]])", r"\1", candidates[-1])
    repaired = re.sub(r"}\s*{", "},{", repaired)
    repaired = re.sub(r"]\s*(\"(?:regions|detected_language)\"\s*:)", r"],\1", repaired)
    candidates.append(repaired)

    last_error: json.JSONDecodeError | None = None
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            last_error = exc

    # Last-resort recovery: raw_decode can still read each complete object even
    # when a later item is truncated. This prevents losing a long transcription.
    def extract_objects(key: str, stop_key: str | None = None) -> list[dict[str, Any]]:
        match = re.search(rf'"{re.escape(key)}"\s*:\s*\[', cleaned)
        if not match:
            return []
        limit = len(cleaned)
        if stop_key:
            stop = re.search(rf'"{re.escape(stop_key)}"\s*:', cleaned[match.end():])
            if stop:
                limit = match.end() + stop.start()
        decoder = json.JSONDecoder()
        items: list[dict[str, Any]] = []
        cursor = match.end()
        while cursor < limit:
            obj_start = cleaned.find("{", cursor, limit)
            if obj_start < 0:
                break
            try:
                value, obj_end = decoder.raw_decode(cleaned, obj_start)
                if isinstance(value, dict):
                    items.append(value)
                cursor = max(obj_end, obj_start + 1)
            except json.JSONDecodeError:
                cursor = obj_start + 1
        return items

    segments = extract_objects("segments", "regions")
    regions = extract_objects("regions")
    language_match = re.search(
        r'"detected_language"\s*:\s*"((?:\\.|[^"\\])*)"', cleaned
    )
    detected_language = "unknown"
    if language_match:
        try:
            detected_language = json.loads(f'"{language_match.group(1)}"')
        except json.JSONDecodeError:
            detected_language = language_match.group(1)
    if segments:
        logger.warning(
            "JSON từ AI bị lỗi ở phần cuối; đã cứu được %d câu và %d vùng che hợp lệ.",
            len(segments), len(regions),
        )
        return {
            "detected_language": detected_language,
            "segments": segments,
            "regions": regions,
        }

    if last_error:
        raise last_error
    raise json.JSONDecodeError("Không tìm thấy JSON hợp lệ", cleaned, 0)


def _analyse_video(
    media_path: str,
    target_language: str,
    source_language: str,
    raw_response_path: str = "",
    multi_speaker: bool = False,
    allow_empty: bool = False,
    clip_duration: float | None = None,
) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "Mode Dịch & Lồng tiếng AI cần GEMINI_API_KEY để nghe, dịch và phát hiện logo/phụ đề."
        )

    from google.genai import types as gtypes
    from modes.auto.ai_analyzer import _generate_content_with_fallback, _make_part
    from core.gemini_pool import get_pooled_client

    source_hint = "auto-detect" if source_language == "auto" else source_language

    # Build segment schema — add speaker fields when multi-speaker is requested
    timestamp_schema: dict[str, Any] = {"type": "number", "minimum": 0}
    if clip_duration and clip_duration > 0:
        timestamp_schema["maximum"] = round(float(clip_duration), 3)
    segment_properties: dict[str, Any] = {
        "start": dict(timestamp_schema),
        "end": dict(timestamp_schema),
        "original": {"type": "string"},
        "translated": {"type": "string"},
    }
    segment_required = ["start", "end", "original", "translated"]
    if multi_speaker:
        segment_properties["speaker_id"] = {"type": "integer"}
        segment_properties["speaker_gender"] = {"type": "string", "enum": ["male", "female"]}
        segment_required += ["speaker_id", "speaker_gender"]

    response_schema = {
        "type": "object",
        "properties": {
            "detected_language": {"type": "string"},
            "segments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": segment_properties,
                    "required": segment_required,
                },
            },
        },
        "required": ["detected_language", "segments"],
    }
    target_instruction = resolve_gemini_translate_prompt(target_language)
    duration_instruction = (
        f"The attached clip is exactly {clip_duration:.3f} seconds long. "
        f"Every start/end timestamp MUST be between 0 and {clip_duration:.3f}."
        if clip_duration and clip_duration > 0 else ""
    )

    speaker_instruction = ""
    speaker_json_hint = ""
    if multi_speaker:
        speaker_instruction = """

SPEAKER DIARIZATION RULES:
- Identify each distinct speaker by their voice characteristics.
- Assign a consistent integer speaker_id to each speaker (starting from 1).
- Determine each speaker's gender ("male" or "female") based on pitch and timbre.
- If a speaker's gender is ambiguous, make your best guess — do NOT skip the field.
- Two segments from the same person must share the same speaker_id.
"""
        speaker_json_hint = ', "speaker_id": 1, "speaker_gender": "male"'

    prompt = f"""
You are a professional audiovisual translator.
Listen to the complete audio. The source language is {source_hint}.
{duration_instruction}
Translate ALL spoken content into {target_language}. Preserve meaning, names, numbers,
selling claims and sentence order. Make each translated sentence naturally speakable inside
its original time window; shorten wording when needed instead of dropping meaning.
Target-language instruction: {target_instruction}

CRITICAL LANGUAGE RULES:
- Every `translated` value must be written ONLY in {target_language}; never default to English.
- If the detected source is already {target_language}, keep or naturally rewrite it in
  {target_language}. Do not translate it to another language.
- Prefer concise conversational narration, punctuation and phrasing that a native speaker
  can say comfortably in the original time window.
{speaker_instruction}
Return JSON only with this shape:
{{
  "detected_language": "language name",
  "segments": [
    {{"start": 0.0, "end": 2.4, "original": "...", "translated": "..."{speaker_json_hint}}}
  ]
}}

Rules:
- start/end are seconds and must cover speech accurately; end > start.
- Do not include markdown or commentary.
""".strip()
    response = _generate_content_with_fallback(
        client=get_pooled_client(api_key),
        contents=[_make_part(media_path), prompt],
        config=gtypes.GenerateContentConfig(
            temperature=0.1,
            max_output_tokens=16384,
            response_mime_type="application/json",
            response_json_schema=response_schema,
            automatic_function_calling=gtypes.AutomaticFunctionCallingConfig(disable=True),
        ),
    )
    if raw_response_path:
        Path(raw_response_path).write_text(response.text, encoding="utf-8")
    data = _parse_json(response.text)
    if not isinstance(data.get("segments"), list):
        raise RuntimeError("AI không trả về danh sách timeline hợp lệ.")
    if not data["segments"] and not allow_empty:
        raise RuntimeError("AI không tìm thấy lời nói hoặc không trả về timeline hợp lệ.")
    data.setdefault("regions", [])
    return data


def _translation_chunk_windows(
    duration: float,
    chunk_seconds: float = _TRANSLATION_CHUNK_SECONDS,
    overlap: float = _TRANSLATION_CHUNK_OVERLAP,
) -> list[tuple[float, float]]:
    """Return overlapping windows that cover the media end-to-end."""
    duration = max(0.0, float(duration))
    chunk_seconds = max(10.0, float(chunk_seconds))
    overlap = max(0.0, min(float(overlap), chunk_seconds / 3.0))
    if duration <= chunk_seconds:
        return [(0.0, duration)] if duration > 0 else []

    step = chunk_seconds - overlap
    windows: list[tuple[float, float]] = []
    start = 0.0
    while start < duration - 0.01:
        end = min(duration, start + chunk_seconds)
        windows.append((start, end))
        if end >= duration - 0.01:
            break
        start += step
    return windows


def _normalised_dialogue_text(value: Any) -> str:
    return re.sub(r"[^\w]+", "", str(value or "").casefold(), flags=re.UNICODE)


def _stitch_translation_chunks(
    chunks: list[dict[str, Any]], duration: float,
) -> list[dict[str, Any]]:
    """Join overlapping chunk timelines without duplicating boundary dialogue."""
    candidates: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        chunk_start = float(chunk["start"])
        chunk_end = float(chunk["end"])
        lower_owner = 0.0
        upper_owner = duration
        if index:
            lower_owner = (float(chunks[index - 1]["end"]) + chunk_start) / 2.0
        if index + 1 < len(chunks):
            upper_owner = (chunk_end + float(chunks[index + 1]["start"])) / 2.0

        for item in chunk.get("segments", []):
            try:
                local_start = max(0.0, float(item["start"]))
                local_end = max(local_start + 0.01, float(item["end"]))
            except (KeyError, TypeError, ValueError):
                continue
            shifted = {
                **item,
                "start": max(0.0, min(duration, chunk_start + local_start)),
                "end": max(0.0, min(duration, chunk_start + local_end)),
            }
            midpoint = (shifted["start"] + shifted["end"]) / 2.0
            is_last_chunk = index + 1 == len(chunks)
            if midpoint < lower_owner or (midpoint >= upper_owner and not is_last_chunk):
                continue
            if shifted["end"] > shifted["start"]:
                candidates.append(shifted)

    candidates.sort(key=lambda item: (float(item["start"]), float(item["end"])))
    stitched: list[dict[str, Any]] = []
    for item in candidates:
        if stitched:
            previous = stitched[-1]
            time_near = float(item["start"]) <= float(previous["end"]) + 0.75
            current_text = _normalised_dialogue_text(
                item.get("original") or item.get("translated")
            )
            previous_text = _normalised_dialogue_text(
                previous.get("original") or previous.get("translated")
            )
            similarity = (
                SequenceMatcher(None, previous_text, current_text).ratio()
                if previous_text and current_text else 0.0
            )
            containment = bool(
                previous_text and current_text
                and (previous_text in current_text or current_text in previous_text)
            )
            if time_near and (similarity >= 0.82 or containment):
                richer = item if len(current_text) > len(previous_text) else previous
                stitched[-1] = {
                    **richer,
                    "start": min(float(previous["start"]), float(item["start"])),
                    "end": max(float(previous["end"]), float(item["end"])),
                }
                logger.info(
                    "[DEDUP] Gộp câu trùng ở biên chunk (similarity=%.2f).",
                    similarity,
                )
                continue
        stitched.append(item)
    return stitched


def _analyse_audio_chunked(
    media_path: str,
    duration: float,
    target_language: str,
    source_language: str,
    raw_response_path: str = "",
    multi_speaker: bool = False,
) -> dict[str, Any]:
    """Analyse long audio in bounded requests so Gemini cannot silently truncate it."""
    backend = os.getenv("TRANSLATE_DUB_ASR_BACKEND", "local").strip().lower()
    if backend == "local":
        from modes.translate_dub.local_asr import analyse_local
        cache_root = (Path(raw_response_path).parent if raw_response_path else Path(media_path).parent) / "local_asr"
        return analyse_local(media_path, target_language, source_language, cache_root, multi_speaker)
    if backend != "gemini":
        raise ValueError("TRANSLATE_DUB_ASR_BACKEND phải là local hoặc gemini.")
    if duration <= _TRANSLATION_CHUNK_THRESHOLD:
        result = _analyse_video(
            media_path, target_language, source_language, raw_response_path,
            multi_speaker=multi_speaker, clip_duration=duration,
        )
        result["analysis_version"] = "single-v2"
        return result

    windows = _translation_chunk_windows(duration)
    chunk_dir = Path(media_path).parent / "translation_chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    raw_base = Path(raw_response_path) if raw_response_path else None
    results: list[dict[str, Any]] = []
    languages: list[str] = []
    logger.info(
        "[ASR] Audio %.1fs: chia thành %d đoạn %.0fs, chồng biên %.1fs.",
        duration, len(windows), _TRANSLATION_CHUNK_SECONDS,
        _TRANSLATION_CHUNK_OVERLAP,
    )
    for index, (start, end) in enumerate(windows):
        chunk_path = chunk_dir / f"chunk_{index:03d}_{start:.3f}_{end:.3f}.mp3"
        if not chunk_path.is_file() or chunk_path.stat().st_size == 0:
            _run([
                "ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", media_path,
                "-t", f"{end - start:.3f}", "-vn", "-ac", "1", "-ar", "16000",
                "-c:a", "libmp3lame", "-b:a", "40k", str(chunk_path),
            ], f"create translation chunk {index + 1}")
        chunk_raw = ""
        if raw_base:
            chunk_raw = str(
                raw_base.with_name(f"{raw_base.stem}.chunk-{index:03d}{raw_base.suffix}")
            )
        logger.info(
            "[ASR] Phân tích đoạn %d/%d (%.1f–%.1fs)...",
            index + 1, len(windows), start, end,
        )
        result: dict[str, Any] | None = None
        if chunk_raw and Path(chunk_raw).is_file():
            try:
                cached_result = _parse_json(Path(chunk_raw).read_text(encoding="utf-8"))
                if isinstance(cached_result.get("segments"), list):
                    result = cached_result
                    logger.info("[ASR] Dùng lại kết quả đoạn %d từ cache.", index + 1)
            except (OSError, ValueError, json.JSONDecodeError):
                result = None
        if result is None:
            result = _analyse_video(
                str(chunk_path), target_language, source_language, chunk_raw,
                multi_speaker=multi_speaker, allow_empty=True,
                clip_duration=end - start,
            )
        segments = result.get("segments", [])
        if segments:
            # Gemini occasionally invents a 110–115 s time base for a 75 s
            # MP3. Normalize each clip before adding its global offset.
            segments = _normalise_segments(segments, end - start)
        logger.info(
            "[ASR] Đoạn %d/%d trả về %d câu.",
            index + 1, len(windows), len(segments),
        )
        results.append({"start": start, "end": end, "segments": segments})
        language = str(result.get("detected_language", "")).strip()
        if language and language != "unknown":
            languages.append(language)

    stitched = _stitch_translation_chunks(results, duration)
    if not stitched:
        raise RuntimeError("AI không tìm thấy lời nói trong bất kỳ đoạn audio nào.")
    detected_language = max(set(languages), key=languages.count) if languages else "unknown"
    logger.info(
        "[ASR] Ghép hoàn tất %d đoạn thành %d câu trên toàn video.",
        len(windows), len(stitched),
    )
    return {
        "analysis_version": "chunked-v2",
        "detected_language": detected_language,
        "segments": stitched,
        "regions": [],
    }


def _audit_overlays(
    video_path: str,
    duration: float,
    detect_logos: bool,
    detect_subtitles: bool,
) -> list[dict[str, Any]]:
    """Dedicated visual audit so translation work cannot distract overlay detection."""
    api_key = os.getenv("GEMINI_API_KEY", "")
    if not api_key or not (detect_logos or detect_subtitles):
        return []

    from google.genai import types as gtypes
    from modes.auto.ai_analyzer import _generate_content_with_fallback, _make_part
    from core.gemini_pool import get_pooled_client

    wanted = []
    if detect_logos:
        wanted.append(
            "every channel name, platform logo, watermark, username, account ID, QR code, "
            "and persistent corner branding"
        )
    if detect_subtitles:
        wanted.append("every burned-in original subtitle/caption region, including two-line captions")
    contact_sheet = ""
    try:
        stat = Path(video_path).stat()
        sheet_key = hashlib.sha256(
            f"{Path(video_path).resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")
        ).hexdigest()[:16]
        contact_sheet = str(Path(tempfile.gettempdir()) / f"overlay_grid_{sheet_key}.jpg")
        if not Path(contact_sheet).is_file():
            sample_rate = max(0.02, 12.0 / max(duration, 1.0))
            _run([
                "ffmpeg", "-y", "-i", video_path,
                "-vf", (
                    f"fps={sample_rate:.8f},scale=480:-2,"
                    "tile=4x3:padding=4:margin=4"
                ),
                "-frames:v", "1", contact_sheet,
            ], "create overlay audit contact sheet")
    except Exception as exc:
        logger.warning("    Không tạo được lưới kiểm tra watermark: %s", exc)
        contact_sheet = ""
    prompt = f"""
Perform a forensic visual-overlay audit of the COMPLETE video from 0 to {duration:.3f} seconds.
Find {"; and ".join(wanted)}.

Important rules:
- Inspect the beginning, middle, end, scene changes, and all four corners. A 4x3 contact
  sheet of 12 evenly sampled frames is included when available; use every tile to identify
  overlays that remain fixed while the underlying scene changes.
- Platform watermarks are the highest priority. For TikTok/Douyin, capture the musical-note
  mark, the TikTok/Douyin word, AND the @username/account line as one tight rectangle.
- Persistent fixed corner marks are much more likely to be watermarks than changing prices,
  auction bids, score cards, labels, or text that belongs to the program content. Do not
  classify changing price/score graphics as a channel logo.
- A channel name next to a platform mark (for example Chinese text next to a bilibili logo)
  may be one combined tight rectangle or two rectangles, but neither may be omitted.
- Track overlays that move or appear/disappear using separate time ranges.
- Subtitle rectangles must cover the full glyph extents and all possible lines as the text changes.
- Detect screen overlays only. Ignore text physically present in the filmed world, product packaging,
  road signs, clothing, and UI controls belonging to an external video player.
- Coordinates x/y/w/h are normalized 0..1000 relative to the source frame.
- Return an empty list only when the requested overlay type genuinely does not exist.
""".strip()
    schema = {
        "type": "object",
        "properties": {
            "regions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["logo", "subtitle"]},
                        "x": {"type": "number"}, "y": {"type": "number"},
                        "w": {"type": "number"}, "h": {"type": "number"},
                        "start": {"type": "number"}, "end": {"type": "number"},
                        "confidence": {"type": "number"},
                    },
                    "required": ["kind", "x", "y", "w", "h", "start", "end", "confidence"],
                },
            },
        },
        "required": ["regions"],
    }
    # This is a visual-only audit. Re-sending the full multi-minute video made
    # Gemini decode/upload it for a second time (often another 8-10 minutes)
    # after translation had already completed. The evenly sampled contact sheet
    # is sufficient to confirm fixed logos and subtitle bands; retain the video
    # only as a fallback when FFmpeg could not create the sheet.
    if contact_sheet and Path(contact_sheet).is_file():
        contents = [_make_part(contact_sheet)]
        prompt += (
            "\n\nThe attached image is a 4x3 contact sheet with 12 frames in chronological "
            "order, left-to-right then top-to-bottom, sampled evenly across the full video. "
            "If an overlay appears in several tiles, treat it as persistent and use start=0 "
            f"and end={duration:.3f}. For a transient overlay, estimate its time range from "
            "the first and last tile where it appears."
        )
        logger.info("    Overlay audit dùng lưới 12 khung hình; không tải lại toàn bộ video.")
    else:
        contents = [_make_part(video_path)]
        logger.warning("    Không có lưới khung hình; overlay audit phải dùng video proxy.")
    contents.append(prompt)
    response = _generate_content_with_fallback(
        client=get_pooled_client(api_key),
        contents=contents,
        config=gtypes.GenerateContentConfig(
            temperature=0.0,
            max_output_tokens=4096,
            response_mime_type="application/json",
            response_json_schema=schema,
            automatic_function_calling=gtypes.AutomaticFunctionCallingConfig(disable=True),
        ),
    )
    data = _parse_json(response.text)
    return data.get("regions", []) if isinstance(data.get("regions"), list) else []


def _merge_overlay_regions(regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge duplicate detections while preserving different places/time tracks."""
    cleaned: list[dict[str, Any]] = []
    for item in regions:
        try:
            region = {
                "kind": str(item.get("kind", "logo")).lower(),
                "x": max(0.0, min(1000.0, float(item["x"]))),
                "y": max(0.0, min(1000.0, float(item["y"]))),
                "w": max(1.0, float(item["w"])),
                "h": max(1.0, float(item["h"])),
                "start": max(0.0, float(item.get("start", 0))),
                "end": max(0.0, float(item.get("end", 0))),
                "confidence": max(0.0, min(1.0, float(item.get("confidence", 0.5)))),
            }
        except (KeyError, TypeError, ValueError):
            continue
        region["w"] = min(region["w"], 1000.0 - region["x"])
        region["h"] = min(region["h"], 1000.0 - region["y"])
        if region["kind"] not in {"logo", "subtitle"} or region["end"] <= region["start"]:
            continue

        merged = False
        for existing in cleaned:
            if existing["kind"] != region["kind"]:
                continue
            ax1, ay1 = existing["x"], existing["y"]
            ax2, ay2 = ax1 + existing["w"], ay1 + existing["h"]
            bx1, by1 = region["x"], region["y"]
            bx2, by2 = bx1 + region["w"], by1 + region["h"]
            iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
            ih = max(0.0, min(ay2, by2) - max(ay1, by1))
            intersection = iw * ih
            union = existing["w"] * existing["h"] + region["w"] * region["h"] - intersection
            temporal_touch = (
                region["start"] <= existing["end"] + 1.0
                and existing["start"] <= region["end"] + 1.0
            )
            if union > 0 and intersection / union >= 0.40 and temporal_touch:
                # Do not union spatial bounds: repeated subtitle detections can
                # overlap like a chain and gradually inflate into half a frame.
                wa = max(0.01, existing["confidence"])
                wb = max(0.01, region["confidence"])
                cx = ((ax1 + ax2) * 0.5 * wa + (bx1 + bx2) * 0.5 * wb) / (wa + wb)
                cy = ((ay1 + ay2) * 0.5 * wa + (by1 + by2) * 0.5 * wb) / (wa + wb)
                nw, nh = max(existing["w"], region["w"]), max(existing["h"], region["h"])
                nx1 = max(0.0, min(1000.0 - nw, cx - nw * 0.5))
                ny1 = max(0.0, min(1000.0 - nh, cy - nh * 0.5))
                existing.update({
                    "x": nx1, "y": ny1, "w": nw, "h": nh,
                    "start": min(existing["start"], region["start"]),
                    "end": max(existing["end"], region["end"]),
                    "confidence": max(existing["confidence"], region["confidence"]),
                })
                merged = True
                break
        if not merged:
            cleaned.append(region)
    return cleaned


def _normalise_segments(raw: list[dict[str, Any]], duration: float) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for item in raw:
        try:
            start = max(0.0, float(item["start"]))
            end = max(start + 0.15, float(item["end"]))
            text = str(item.get("translated", "")).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if text and end > start:
            parsed.append({**item, "start": start, "end": end, "translated": text})
    if not parsed:
        raise RuntimeError("Không có câu dịch hợp lệ để tạo giọng đọc.")

    # Gemini occasionally returns a coherent timeline in the wrong total time
    # base (for example 233.5 s for a 193.9 s video). Clamping every late cue to
    # the final frame collapses many sentences on top of each other. Scale the
    # complete cue track instead so its relative pacing remains intact.
    max_end = max(float(item["end"]) for item in parsed)
    timeline_scale = duration / max_end if max_end > duration * 1.03 else 1.0
    if timeline_scale < 1.0:
        logger.warning(
            "    Timeline AI dài %.2fs so với video %.2fs; co đồng đều còn %.1f%%.",
            max_end, duration, timeline_scale * 100,
        )

    segments: list[dict[str, Any]] = []
    for item in parsed:
        start = max(0.0, min(float(item["start"]) * timeline_scale, duration))
        end = max(start + 0.15, float(item["end"]) * timeline_scale)
        end = min(end, duration)
        if start < duration - 0.01 and end > start:
            segments.append({**item, "start": start, "end": end})
    segments.sort(key=lambda x: x["start"])
    for i in range(1, len(segments)):
        if segments[i]["start"] < segments[i - 1]["end"]:
            midpoint = (segments[i]["start"] + segments[i - 1]["end"]) / 2
            segments[i - 1]["end"] = max(segments[i - 1]["start"] + 0.15, midpoint)
            segments[i]["start"] = min(segments[i]["end"] - 0.01, midpoint)
    if not segments:
        raise RuntimeError("Không có câu dịch hợp lệ để tạo giọng đọc.")
    return segments


def _group_gemini_tts_segments(
    segments: list[dict[str, Any]], max_chars: int = 560, max_span: float = 18.0,
    multi_speaker: bool = False,
) -> list[dict[str, Any]]:
    """Bundle short cues so Gemini speaks naturally without dozens of API calls.

    When *multi_speaker* is True, segments from different speakers are never
    merged into the same group — each group uses a single voice.
    """
    groups: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if not pending:
            return
        groups.append({
            **pending[0],
            "start": pending[0]["start"],
            "end": pending[-1]["end"],
            "original": " ".join(str(item.get("original", "")).strip() for item in pending).strip(),
            "translated": " ".join(str(item["translated"]).strip() for item in pending).strip(),
        })
        pending.clear()

    for segment in segments:
        candidate_chars = sum(len(str(item["translated"])) + 1 for item in pending)
        candidate_chars += len(str(segment["translated"]))
        candidate_span = float(segment["end"]) - (
            float(pending[0]["start"]) if pending else float(segment["start"])
        )
        # Never group segments from different speakers together
        speaker_changed = (
            multi_speaker and pending
            and segment.get("speaker_gender") != pending[0].get("speaker_gender")
        )
        if pending and (candidate_chars > max_chars or candidate_span > max_span or speaker_changed):
            flush()
        pending.append(segment)
    flush()
    return groups


def _should_group_tts_segments(
    tts_provider: str, timing_style: str, force_dialogue_sync: bool = False,
) -> bool:
    """Exact dialogue sync requires one independently fitted TTS cue per source cue."""
    return not force_dialogue_sync and (
        tts_provider == "gemini" or timing_style == "natural"
    )


def _atempo_chain(ratio: float) -> str:
    filters: list[str] = []
    while ratio > 2.0:
        filters.append("atempo=2.0")
        ratio /= 2.0
    while ratio < 0.5:
        filters.append("atempo=0.5")
        ratio /= 0.5
    filters.append(f"atempo={ratio:.6f}")
    return ",".join(filters)


def _natural_tempo_filter(ratio: float) -> str:
    """Prefer formant-preserving Rubber Band; fall back to FFmpeg atempo."""
    probe = subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True
    )
    if probe.returncode == 0 and re.search(r"\brubberband\b", probe.stdout):
        logger.info("    Dùng Rubber Band giữ formant để giọng tăng tốc không bị kim loại.")
        return f"rubberband=tempo={ratio:.6f}:formant=preserved:pitchq=quality"
    logger.info("    FFmpeg không có Rubber Band; dùng atempo tiêu chuẩn.")
    return _atempo_chain(ratio)


def _make_silence(path: str, duration: float) -> None:
    _run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-t", f"{max(duration, 0.02):.4f}", "-c:a", "pcm_s16le", path,
    ], "create silence")


def _safe_spoken_end(audio_path: str | Path, raw_duration: float) -> float:
    """Keep quiet final phonemes by trimming Edge audio from word timestamps."""
    words_path = Path(audio_path).with_suffix(".words.json")
    if not words_path.is_file():
        return raw_duration
    try:
        events = json.loads(words_path.read_text(encoding="utf-8"))
        ends = [
            float(event.get("end", 0))
            for event in events
            if event.get("type") in {"WordBoundary", "SentenceBoundary"}
        ]
        if not ends:
            return raw_duration
        # Edge boundaries end near the lexical token, before the room tail and
        # sometimes before a quiet final consonant. Preserve 280 ms after it.
        return min(raw_duration, max(ends) + 0.28)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return raw_duration


def _plan_natural_timeline(
    segments: list[dict[str, Any]], piece_durations: list[float], duration: float,
) -> tuple[float, list[tuple[float, float]]]:
    """Keep original cue gaps and find one stable tempo only when required."""
    def schedule(ratio: float) -> list[tuple[float, float]]:
        cursor = 0.0
        planned: list[tuple[float, float]] = []
        for segment, raw_duration in zip(segments, piece_durations):
            start = max(float(segment["start"]), cursor)
            end = start + max(0.02, raw_duration / ratio)
            planned.append((start, end))
            cursor = end
        return planned

    ratio = 1.0
    planned = schedule(ratio)
    if not planned or planned[-1][1] <= duration + 0.01:
        return ratio, planned

    low, high = 1.0, 2.0
    while schedule(high)[-1][1] > duration and high < 64.0:
        high *= 1.25
    for _ in range(28):
        middle = (low + high) / 2
        if schedule(middle)[-1][1] > duration:
            low = middle
        else:
            high = middle
    ratio = high
    return ratio, schedule(ratio)


def _build_voice_timeline(
    segments: list[dict[str, Any]], duration: float, voice: str, temp: Path,
    tts_cache: Path | None = None, resume_prefix: str = "translate_dub_",
    timing_style: str = "natural",
    tts_provider: str = "edge",
    gemini_tts_model: str = "gemini-3.1-flash-tts-preview",
    voice_style: str = "natural",
    tts_rate: str = "+0%",
    voice_map: dict[str, str] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    tts_cache = tts_cache or (temp / "tts_cache")
    tts_cache.mkdir(parents=True, exist_ok=True)

    def normalise_words(value: str) -> str:
        return re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)

    def prior_tts_matches(candidate: Path, expected: str) -> bool:
        words_file = candidate.with_suffix(".words.json")
        if not words_file.is_file():
            return False
        try:
            events = json.loads(words_file.read_text(encoding="utf-8"))
            word_events = [event for event in events if event.get("type") == "WordBoundary"]
            usable_events = word_events or [
                event for event in events if event.get("type") == "SentenceBoundary"
            ]
            spoken = "".join(
                str(event.get("text", ""))
                for event in usable_events
            )
            return bool(spoken) and normalise_words(spoken) == normalise_words(expected)
        except (OSError, ValueError, json.JSONDecodeError):
            return False

    previous_runs = sorted(
        (p for p in temp.parent.glob(f"{resume_prefix}*") if p.is_dir() and p != temp),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    pieces: list[str] = []
    natural_raws: list[str] = []
    natural_durations: list[float] = []
    cursor = 0.0
    for index, segment in enumerate(segments):
        start, end = segment["start"], segment["end"]
        if timing_style != "natural" and start > cursor + 0.01:
            silence = str(temp / f"gap_{index:04d}.wav")
            _make_silence(silence, start - cursor)
            pieces.append(silence)

        # Multi-speaker: pick the voice for this segment from the voice_map
        segment_voice = voice
        if voice_map:
            gender = str(segment.get("speaker_gender", "female")).lower()
            segment_voice = voice_map.get(gender, voice)

        window = max(0.15, end - start)
        item_key = hashlib.sha256(
            (
                f"{tts_provider}|{gemini_tts_model}|{voice_style}|"
                f"{segment_voice}|{tts_rate}|{segment['translated']}"
            ).encode("utf-8")
        ).hexdigest()[:24]
        raw_suffix = ".wav" if tts_provider == "gemini" else ".mp3"
        raw_tts_path = tts_cache / f"{item_key}{raw_suffix}"
        fitted_path = tts_cache / f"{item_key}_{window:.3f}.wav"

        # Migrate a matching TTS/fit pair left by an interrupted older run.
        if not raw_tts_path.is_file() or (timing_style != "natural" and not fitted_path.is_file()):
            for old_run in previous_runs:
                old_raw = old_run / f"tts_{index:04d}.mp3"
                if old_raw.is_file() and prior_tts_matches(old_raw, segment["translated"]):
                    if not raw_tts_path.is_file():
                        shutil.copy2(old_raw, raw_tts_path)
                        old_words = old_raw.with_suffix(".words.json")
                        if old_words.is_file():
                            shutil.copy2(old_words, raw_tts_path.with_suffix(".words.json"))
                    old_fit = old_run / f"fit_{index:04d}.wav"
                    if old_fit.is_file():
                        shutil.copy2(old_fit, fitted_path)
                    break

        if timing_style != "natural" and fitted_path.is_file() and fitted_path.stat().st_size > 0:
            pieces.append(str(fitted_path))
            cursor = end
            continue

        if not raw_tts_path.is_file() or raw_tts_path.stat().st_size == 0:
            generate_tts(
                segment["translated"], str(raw_tts_path), voice=segment_voice,
                rate=tts_rate,
                provider=tts_provider, model=gemini_tts_model, style=voice_style,
            )
        raw_duration = get_audio_duration(str(raw_tts_path))
        if timing_style == "natural":
            # Edge TTS adds roughly 0.5-0.8 s of trailing silence to every
            # separate request. Concatenating dozens of those pauses and then
            # speeding up the whole track creates a distinctly robotic voice.
            # Trim only the outer silence, then add one short intentional pause.
            natural_piece = str(temp / f"natural_{index:04d}.wav")
            if tts_provider == "edge":
                spoken_end = _safe_spoken_end(raw_tts_path, raw_duration)
                natural_filter = (
                    "silenceremove=start_periods=1:start_duration=0.015:"
                    "start_threshold=-52dB,"
                    f"atrim=0:{spoken_end:.4f},apad=pad_dur=0.20,aresample=48000"
                )
            else:
                # Gemini already returns a clean utterance. Tail silence removal
                # can mistake soft final phonemes for silence, producing clicks
                # and visibly truncated sentence endings.
                natural_filter = "apad=pad_dur=0.20,aresample=48000"
            _run([
                "ffmpeg", "-y", "-i", str(raw_tts_path),
                "-af", natural_filter,
                "-ac", "2", "-c:a", "pcm_s16le", natural_piece,
            ], f"trim natural TTS segment {index + 1}")
            natural_duration = get_video_duration(natural_piece)
            natural_raws.append(natural_piece)
            natural_durations.append(natural_duration)
            cursor = end
            continue
        # Never unnaturally stretch a short sentence; keep its pace and pad the rest.
        # Only accelerate sentences that would overflow their original speech window.
        ratio = max(1.0, raw_duration / window) if raw_duration > 0 else 1.0
        _run([
            "ffmpeg", "-y", "-i", str(raw_tts_path),
            "-af", f"{_atempo_chain(ratio)},apad,atrim=0:{window:.4f},aresample=48000",
            "-ac", "2", "-c:a", "pcm_s16le", str(fitted_path),
        ], f"fit TTS segment {index + 1}")
        pieces.append(str(fitted_path))
        cursor = end

    if timing_style == "natural":
        # Preserve the source cue gaps instead of concatenating all speech at
        # t=0. The old approach finished this 194 s sample at 162 s, sounded
        # breathless, and left 32 s of silence at the end. When the translated
        # speech is genuinely too long, use one stable formant-preserving tempo
        # for every sentence rather than changing speed from sentence to sentence.
        stable_ratio, planned = _plan_natural_timeline(
            segments, natural_durations, duration
        )
        scheduled_pieces: list[str] = []
        schedule_cursor = 0.0
        for index, (raw_piece, (start, end)) in enumerate(zip(natural_raws, planned)):
            if start > schedule_cursor + 0.01:
                gap = str(temp / f"natural_gap_{index:04d}.wav")
                _make_silence(gap, start - schedule_cursor)
                scheduled_pieces.append(gap)
            piece = raw_piece
            if stable_ratio > 1.001:
                fitted = str(temp / f"natural_fit_{index:04d}.wav")
                _run([
                    "ffmpeg", "-y", "-i", raw_piece,
                    "-af", f"{_natural_tempo_filter(stable_ratio)},aresample=48000",
                    "-ac", "2", "-c:a", "pcm_s16le", fitted,
                ], f"apply stable natural tempo to segment {index + 1}")
                piece = fitted
            scheduled_pieces.append(piece)
            schedule_cursor = end
        if schedule_cursor < duration - 0.01:
            tail = str(temp / "natural_gap_tail.wav")
            _make_silence(tail, duration - schedule_cursor)
            scheduled_pieces.append(tail)

        natural_list = temp / "voice_natural_concat.txt"
        natural_list.write_text(
            "".join(
                f"file '{Path(p).resolve().as_posix()}'\n" for p in scheduled_pieces
            ),
            encoding="utf-8",
        )
        raw_concat = str(temp / "voice_natural_raw.wav")
        _run([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(natural_list),
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", raw_concat,
        ], "concatenate natural voice")
        timeline = str(temp / "voice_timeline.m4a")
        _run([
            "ffmpeg", "-y", "-i", raw_concat,
            "-af", (
                f"apad,atrim=0:{duration:.4f},aresample=48000,"
                "loudnorm=I=-14.5:TP=-1.3:LRA=11"
            ),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", timeline,
        ], "fit natural voice to video")

        natural_segments: list[dict[str, Any]] = []
        for segment, (start, end) in zip(segments, planned):
            natural_segments.append({
                **segment,
                "start": start,
                "end": min(duration, end),
            })
        logger.info(
            "    Chế độ tự nhiên: giữ khoảng nghỉ nguồn, tốc độ ổn định %.2fx.",
            stable_ratio,
        )
        return timeline, natural_segments

    if cursor < duration:
        tail = str(temp / "gap_tail.wav")
        _make_silence(tail, duration - cursor)
        pieces.append(tail)

    concat_file = temp / "voice_concat.txt"
    concat_file.write_text(
        "".join(f"file '{Path(p).resolve().as_posix()}'\n" for p in pieces), encoding="utf-8"
    )
    timeline = str(temp / "voice_timeline.m4a")
    _run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-t", f"{duration:.4f}", "-af", "loudnorm=I=-14.5:TP=-1.3:LRA=11",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", timeline,
    ], "assemble voice timeline")
    return timeline, segments


def _video_dimensions(path: str) -> tuple[int, int]:
    result = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", path,
    ], capture_output=True, text=True)
    try:
        width, height = result.stdout.strip().split("x")
        return int(width), int(height)
    except (ValueError, TypeError):
        return 1080, 1920


def _make_translation_audio_proxy(source: str, temp: Path) -> str:
    """Extract a tiny speech-preserving audio file for Gemini translation.

    Gemini previously received a 20+ MB, 12 fps video just to transcribe its
    audio. A mono 16 kHz MP3 keeps the same timeline and speech while removing
    video decoding/upload cost entirely.
    """
    proxy = str(temp / "translation_audio.mp3")
    if Path(proxy).is_file() and Path(proxy).stat().st_size > 0:
        logger.info("    Dùng lại audio phân tích nhẹ đã tạo trong lượt chạy này.")
        return proxy
    logger.info("    Tách audio nhẹ để nhận diện lời thoại, không tải toàn bộ hình ảnh...")
    _run([
        "ffmpeg", "-y", "-i", source, "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "libmp3lame", "-b:a", "40k", proxy,
    ], "create translation audio proxy")
    return proxy


def _make_analysis_proxy(source: str, temp: Path, duration: float) -> str:
    """Keep Gemini's inline video payload small while preserving timing/aspect ratio."""
    if os.path.getsize(source) <= 18 * 1024 * 1024 and duration <= 180:
        return source
    proxy = str(temp / "analysis_proxy.mp4")
    if Path(proxy).is_file() and Path(proxy).stat().st_size > 0:
        logger.info("    Dùng lại bản phân tích nhẹ đã tạo trong lượt chạy này.")
        return proxy
    logger.info("    Video lớn: tạo bản phân tích nhẹ cho AI (hình gốc vẫn dùng để xuất)...")
    _run([
        "ffmpeg", "-y", "-i", source,
        "-vf", "scale='min(640,iw)':-2,fps=12",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "32",
        "-c:a", "aac", "-b:a", "48k", "-ac", "1", "-ar", "16000",
        "-movflags", "+faststart", proxy,
    ], "create AI analysis proxy")
    return proxy


def _select_regions(
    regions: list[dict[str, Any]], duration: float, width: int, height: int,
    detect_logos: bool, hide_subtitles: bool,
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for region in regions or []:
        kind = str(region.get("kind", "logo")).lower()
        if (kind == "logo" and not detect_logos) or (kind == "subtitle" and not hide_subtitles):
            continue
        try:
            x = round(float(region["x"]) * width / 1000)
            y = round(float(region["y"]) * height / 1000)
            w = round(float(region["w"]) * width / 1000)
            h = round(float(region["h"]) * height / 1000)
            start = max(0.0, float(region.get("start", 0)))
            end = min(duration, float(region.get("end", duration)))
        except (KeyError, TypeError, ValueError):
            continue
        x, y = max(0, min(x, width - 2)), max(0, min(y, height - 2))
        w, h = max(2, min(w, width - x)), max(2, min(h, height - y))
        if end > start:
            if kind == "subtitle":
                # Keep the mask around the caption instead of turning it into
                # an obvious full-width grey bar. Horizontal padding still
                # accommodates changing sentence lengths.
                pad_x = max(8, round(width * 0.06))
                pad_top = max(
                    round(height * 0.01),
                    min(round(height * 0.02), max(4, round(h * 0.10))),
                )
                pad_bottom = max(
                    round(height * 0.03),
                    min(round(height * 0.035), max(5, round(h * 0.15))),
                )
            else:
                pad_x = min(round(width * 0.035), max(4, round(w * 0.10)))
                pad_top = pad_bottom = min(round(height * 0.035), max(4, round(h * 0.10)))
            right = min(width, x + w + pad_x)
            bottom = min(height, y + h + pad_bottom)
            x = max(0, x - pad_x)
            y = max(0, y - pad_top)
            w, h = right - x, bottom - y
            if kind == "subtitle":
                max_h = max(24, round(height * 0.11))
                # Vision models often return only the baseline/lower glyphs of
                # burned captions.  A few pixels of percentage-based padding
                # therefore leaves the upper line readable (especially for
                # outlined CJK captions).  Once a subtitle is genuinely
                # detected, reserve a predictable but still thin band and grow
                # it upwards; caption boxes are normally anchored by their
                # lower edge and the missed glyphs are almost always above it.
                min_h = min(max_h, max(24, round(height * 0.075)))
                if h > max_h:
                    core_center = (
                        round(float(region["y"]) * height / 1000)
                        + round(float(region["h"]) * height / 1000) / 2
                    )
                    y = max(0, min(height - max_h, round(core_center - max_h / 2)))
                    h = min(max_h, height - y)
                elif h < min_h:
                    lower_edge = min(height, y + h)
                    y = max(0, lower_edge - min_h)
                    h = lower_edge - y
            else:
                max_w, max_h = round(width * 0.42), round(height * 0.20)
                if w > max_w:
                    center = x + w / 2
                    w = max_w
                    x = max(0, min(width - w, round(center - w / 2)))
                if h > max_h:
                    center = y + h / 2
                    h = max_h
                    y = max(0, min(height - h, round(center - h / 2)))
            selected.append({"kind": kind, "x": x, "y": y, "w": w, "h": h,
                             "start": start, "end": end})

    # Models can report the same persistent subtitle twice: once around the
    # actual lower caption and once as a taller band above it. Rendering both
    # creates the large floating blur shown in the UI. Prefer the lowest
    # persistent band and discard only clearly higher duplicates; transient
    # subtitles at genuinely different positions remain untouched.
    persistent_subtitles = [
        r for r in selected
        if r["kind"] == "subtitle" and r["end"] - r["start"] >= duration * 0.5
    ]
    lowest_persistent = max(
        persistent_subtitles, key=lambda r: r["y"] + r["h"], default=None
    )
    cleaned: list[dict[str, Any]] = []
    for region in selected:
        if duration - region["end"] <= max(1.0, duration * 0.01):
            region["end"] = duration
        if (
            lowest_persistent is not None
            and region is not lowest_persistent
            and region["kind"] == "subtitle"
            and region["end"] - region["start"] >= duration * 0.5
            and (region["y"] + region["h"] / 2)
                < (lowest_persistent["y"] + lowest_persistent["h"] / 2) - height * 0.05
        ):
            continue
        cleaned.append(region)

    # No blind subtitle fallback: covering the bottom of every video when no
    # caption exists destroys valid picture detail. The dedicated multi-frame
    # audit above is responsible for returning a band only when text is seen.
    return cleaned[:32]


def _mask_video(
    source: str, output: str, regions: list[dict[str, Any]], style: str,
    preserve_audio: bool = False,
) -> None:
    if not regions:
        shutil.copy2(source, output)
        return
    if style == "smart_fill":
        frame_w, frame_h = _video_dimensions(source)
        delogo_regions: list[dict[str, Any]] = []
        blur_regions: list[dict[str, Any]] = []
        for r in regions:
            # delogo needs pixels on every side of its rectangle so it cannot
            # process an edge-to-edge subtitle band (or a logo touching an
            # outer edge). Use a strong local blur for those regions instead.
            touches_edge = (
                r["x"] <= 0 or r["y"] <= 0
                or r["x"] + r["w"] >= frame_w
                or r["y"] + r["h"] >= frame_h
            )
            if r.get("kind") == "subtitle" or touches_edge:
                blur_regions.append(r)
            else:
                delogo_regions.append(r)

        filters = []
        for r in delogo_regions:
            enable = f"between(t,{r['start']:.3f},{r['end']:.3f})"
            filters.append(
                f"delogo=x={r['x']}:y={r['y']}:w={r['w']}:h={r['h']}:"
                f"show=0:enable='{enable}'"
            )
        audio_args = ["-map", "0:a?", "-c:a", "copy"] if preserve_audio else ["-an"]
        if blur_regions:
            graph: list[str] = []
            cleaned = "[0:v]"
            if filters:
                graph.append(f"[0:v]{','.join(filters)}[clean]")
                cleaned = "[clean]"
            split_out = "".join(f"[p{i}]" for i in range(len(blur_regions)))
            graph.append(f"{cleaned}split={len(blur_regions) + 1}[base]{split_out}")
            current = "base"
            for i, r in enumerate(blur_regions):
                radius, chroma_radius = _boxblur_radii(r["w"], r["h"])
                graph.append(
                    f"[p{i}]crop={r['w']}:{r['h']}:{r['x']}:{r['y']},"
                    f"boxblur=luma_radius={radius}:luma_power=3:"
                    f"chroma_radius={chroma_radius}:chroma_power=2[b{i}]"
                )
                out = f"v{i}"
                enable = f"between(t,{r['start']:.3f},{r['end']:.3f})"
                graph.append(
                    f"[{current}][b{i}]overlay={r['x']}:{r['y']}:"
                    f"enable='{enable}'[{out}]"
                )
                current = out
            _run([
                "ffmpeg", "-y", "-i", source, "-filter_complex", ";".join(graph),
                "-map", f"[{current}]", *audio_args,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-pix_fmt", "yuv420p", output,
            ], "smart-fill source overlays")
            return
        _run([
            "ffmpeg", "-y", "-i", source, "-vf", ",".join(filters),
            "-map", "0:v:0", *audio_args,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", output,
        ], "smart-fill source overlays")
        return
    if style == "solid":
        filters = []
        for r in regions:
            enable = f"between(t,{r['start']:.3f},{r['end']:.3f})"
            filters.append(
                f"drawbox=x={r['x']}:y={r['y']}:w={r['w']}:h={r['h']}:"
                f"color=black@0.96:t=fill:enable='{enable}'"
            )
        audio_args = ["-map", "0:a?", "-c:a", "copy"] if preserve_audio else ["-an"]
        _run(["ffmpeg", "-y", "-i", source, "-vf", ",".join(filters),
              "-map", "0:v:0", *audio_args,
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
              "-pix_fmt", "yuv420p", output], "mask source overlays")
        return

    count = len(regions)
    split_out = "".join(f"[p{i}]" for i in range(count))
    graph = [f"[0:v]split={count + 1}[base]{split_out}"]
    current = "base"
    for i, r in enumerate(regions):
        radius, chroma_radius = _boxblur_radii(r["w"], r["h"])
        graph.append(
            f"[p{i}]crop={r['w']}:{r['h']}:{r['x']}:{r['y']},"
            f"boxblur=luma_radius={radius}:luma_power=3:"
            f"chroma_radius={chroma_radius}:chroma_power=2[b{i}]"
        )
        out = f"v{i}"
        enable = f"between(t,{r['start']:.3f},{r['end']:.3f})"
        graph.append(f"[{current}][b{i}]overlay={r['x']}:{r['y']}:enable='{enable}'[{out}]")
        current = out
    audio_args = ["-map", "0:a?", "-c:a", "copy"] if preserve_audio else ["-an"]
    _run([
        "ffmpeg", "-y", "-i", source, "-filter_complex", ";".join(graph),
        "-map", f"[{current}]", *audio_args, "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "22", "-pix_fmt", "yuv420p", output,
    ], "strong blur source overlays")


def _boxblur_radii(width: int, height: int) -> tuple[int, int]:
    """Return radii valid after FFmpeg rounds YUV420 crops to even sizes."""
    effective_w = max(2, int(width) // 2 * 2)
    effective_h = max(2, int(height) // 2 * 2)
    luma_half = min(effective_w, effective_h) // 2
    chroma_w, chroma_h = effective_w // 2, effective_h // 2
    chroma_half = min(chroma_w, chroma_h) // 2
    return (
        max(0, min(24, luma_half - 1)),
        max(0, min(6, chroma_half - 1)),
    )


def _escape_ass(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def _write_segment_subtitles(
    segments: list[dict[str, Any]], path: str, font: str, width: int, height: int
) -> None:
    def stamp(seconds: float) -> str:
        cs = int(round(max(seconds, 0) * 100))
        return f"{cs // 360000}:{(cs // 6000) % 60:02d}:{(cs // 100) % 60:02d}.{cs % 100:02d}"

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Dub,{font},{max(28, round(height * .034))},&H00FFFFFF,&H0000D7FF,&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,4,1,2,35,35,{round(height * .075)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for segment in segments:
        wrapped = r"\N".join(textwrap.wrap(_escape_ass(segment["translated"]), width=42))
        lines.append(
            f"Dialogue: 0,{stamp(segment['start'])},{stamp(segment['end'])},Dub,,0,0,0,,{wrapped}"
        )
    Path(path).write_text(header + "\n".join(lines) + "\n", encoding="utf-8-sig")


def _mux(
    masked_video: str, voice_audio: str, source_video: str, output: str,
    audio_mode: str, original_volume: float,
) -> None:
    audio_probe = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=index", "-of", "csv=p=0", source_video,
    ], capture_output=True, text=True)
    has_original_audio = audio_probe.returncode == 0 and bool(audio_probe.stdout.strip())
    if audio_mode == "mix" and has_original_audio:
        graph = (
            f"[2:a]volume={max(0.0, min(original_volume, 1.0)):.3f}[orig];"
            "[1:a]volume=1.0[voice];[orig][voice]amix=inputs=2:duration=longest:normalize=0[a]"
        )
        _run([
            "ffmpeg", "-y", "-i", masked_video, "-i", voice_audio, "-i", source_video,
            "-filter_complex", graph, "-map", "0:v:0", "-map", "[a]", "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", output,
        ], "mix dubbed audio")
    else:
        _run([
            "ffmpeg", "-y", "-i", masked_video, "-i", voice_audio,
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
            "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", output,
        ], "mux dubbed audio")


def _burn_subtitles(video: str, ass: str, output: str) -> None:
    def filter_path(value: str | Path) -> str:
        # In an FFmpeg filter expression, the Windows drive colon is parsed as
        # an option separator unless escaped (D:/... -> D\:/...).
        return (
            str(Path(value).resolve())
            .replace("\\", "/")
            .replace(":", "\\:")
            .replace("'", "\\'")
        )

    ass_ff = filter_path(ass)
    fonts_ff = filter_path(Path(__file__).parents[2] / "assets" / "fonts")
    _run([
        "ffmpeg", "-y", "-i", video, "-vf", f"subtitles='{ass_ff}':fontsdir='{fonts_ff}'",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-c:a", "copy",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", output,
    ], "burn translated subtitles")


def run_translate_dub_pipeline(inputs: TranslateDubInputs, output_dir: str, temp_dir: str) -> str:
    source = Path(inputs.source_video_path)
    if not source.is_file():
        raise FileNotFoundError(f"Video không tồn tại: {source}")
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise RuntimeError("Không tìm thấy FFmpeg/ffprobe trong PATH.")

    Path(temp_dir).mkdir(parents=True, exist_ok=True)
    run_temp = Path(tempfile.mkdtemp(prefix=f"translate_dub_{source.stem}_", dir=temp_dir))
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    duration = get_video_duration(str(source))

    subtitle_mode = (inputs.subtitle_mode or "").strip().casefold()
    hide_original_subtitles = inputs.hide_original_subtitles
    add_translated_subtitles = inputs.add_translated_subtitles
    if subtitle_mode:
        hide_original_subtitles, add_translated_subtitles = (
            resolve_translate_dub_subtitle_mode(subtitle_mode)
        )
    force_dialogue_sync = subtitle_mode == TRANSLATE_DUB_SUBTITLE_DUBBING_ONLY
    timing_style = resolve_translate_dub_timing_style(
        subtitle_mode, inputs.timing_style
    )
    if force_dialogue_sync:
        logger.info(
            "    Chế độ chỉ lồng tiếng: tự động căn chính xác từng câu theo lời thoại gốc."
        )

    is_multi_speaker = inputs.dub_mode == "multi_speaker"

    logger.info("[1/5] Đang nghe, nhận diện ngôn ngữ và dịch lời thoại%s...",
                " (nhiều người nói)" if is_multi_speaker else "")
    source_sha256 = _file_sha256(source)
    cache_identity = (
        f"{source_sha256}|{inputs.source_language}|{inputs.target_language}"
        f"|{inputs.dub_mode}|schema-v6-chunked-{_TRANSLATION_CHUNK_SECONDS:.0f}s"
        f"|{os.getenv('TRANSLATE_DUB_ASR_BACKEND', 'local')}|{os.getenv('TRANSLATE_DUB_WHISPER_MODEL', 'small')}"
    )
    cache_key = hashlib.sha256(cache_identity.encode("utf-8")).hexdigest()[:24]
    cache_dir = Path(temp_dir) / "translate_dub_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"{cache_key}.json"
    if cache_file.is_file():
        try:
            analysis = json.loads(cache_file.read_text(encoding="utf-8"))
            if not analysis.get("segments"):
                raise ValueError("cache has no segments")
            if analysis.get("analysis_version") not in {"single-v2", "chunked-v2", "local-v1"}:
                raise ValueError("cache predates complete chunk normalization")
            logger.info("    Dùng lại kết quả phân tích AI đã lưu trong cache.")
        except (OSError, ValueError, json.JSONDecodeError):
            cache_file.unlink(missing_ok=True)
            analysis_audio = _make_translation_audio_proxy(str(source), run_temp)
            analysis = _analyse_audio_chunked(
                analysis_audio, duration, inputs.target_language, inputs.source_language,
                str(cache_dir / f"{cache_key}.raw.txt"),
                multi_speaker=is_multi_speaker,
            )
            cache_file.write_text(json.dumps(analysis, ensure_ascii=False), encoding="utf-8")
    else:
        analysis_audio = _make_translation_audio_proxy(str(source), run_temp)
        analysis = _analyse_audio_chunked(
            analysis_audio, duration, inputs.target_language, inputs.source_language,
            str(cache_dir / f"{cache_key}.raw.txt"),
            multi_speaker=is_multi_speaker,
        )
        cache_file.write_text(json.dumps(analysis, ensure_ascii=False), encoding="utf-8")
    if _enforce_same_language_translation(analysis, inputs.target_language):
        logger.warning(
            "    AI trả sai ngôn ngữ đích; nguồn và đích đều là %s nên đã dùng lại lời nguồn.",
            inputs.target_language,
        )
        cache_file.write_text(json.dumps(analysis, ensure_ascii=False), encoding="utf-8")
    from .local_asr import repair_cached_translations
    def save_translation_repair():
        repaired_cache = cache_file.with_suffix(".repair.tmp")
        repaired_cache.write_text(json.dumps(analysis, ensure_ascii=False), encoding="utf-8")
        repaired_cache.replace(cache_file)
    repair_cached_translations(analysis, inputs.target_language, save_translation_repair)
    segments = _normalise_segments(analysis["segments"], duration)
    logger.info("    Ngôn ngữ nguồn: %s | %d câu", analysis.get("detected_language", "auto"), len(segments))

    # Translation and visual-overlay detection are intentionally separate:
    # a model concentrating on 100+ translated sentences can miss a small logo.
    audit_file = cache_dir / f"{cache_key}.overlay-v3.json"
    try:
        if audit_file.is_file():
            audited_regions = json.loads(audit_file.read_text(encoding="utf-8")).get("regions", [])
            logger.info("    Dùng lại kết quả kiểm định logo/phụ đề thông minh.")
        else:
            logger.info("    Kiểm định riêng logo, watermark và phụ đề trên toàn video...")
            audited_regions = _audit_overlays(
                str(source), duration,
                inputs.detect_logos, hide_original_subtitles,
            )
            audit_file.write_text(
                json.dumps({"regions": audited_regions}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        analysis["regions"] = _merge_overlay_regions(
            list(analysis.get("regions", [])) + list(audited_regions)
        )
        logger.info(
            "    Overlay thông minh: %d logo/watermark, %d vùng phụ đề.",
            sum(r.get("kind") == "logo" for r in analysis["regions"]),
            sum(r.get("kind") == "subtitle" for r in analysis["regions"]),
        )
    except Exception as exc:
        logger.warning(
            "    Kiểm định overlay riêng thất bại (%s); dùng kết quả lần phân tích chính.", exc
        )

    requested_provider = inputs.tts_provider
    actual_provider = requested_provider

    # ── Build voice configuration ────────────────────────────────────
    voice_map: dict[str, str] | None = None
    if is_multi_speaker:
        # Multi-speaker: resolve male + female voices
        if requested_provider == "gemini":
            male_voice = inputs.gemini_voice_male or "Charon"
            female_voice = inputs.gemini_voice_female or "Aoede"
        else:
            male_voice = inputs.voice_male or resolve_voice(inputs.target_language, "male")
            female_voice = inputs.voice_female or resolve_voice(inputs.target_language, "female")
        voice_map = {"male": male_voice, "female": female_voice}
        # Use female as default/fallback voice for single-voice functions
        voice = female_voice
        # Log speaker stats
        n_speakers = len({s.get("speaker_id", 0) for s in segments})
        n_male = sum(1 for s in segments if s.get("speaker_gender") == "male")
        n_female = sum(1 for s in segments if s.get("speaker_gender") == "female")
        logger.info(
            "    Nhận diện %d người nói: %d câu nam, %d câu nữ.",
            n_speakers, n_male, n_female,
        )
        logger.info(
            "    Giọng nam: %s | Giọng nữ: %s", male_voice, female_voice,
        )
    else:
        voice = inputs.voice or (
            "Sulafat" if requested_provider == "gemini"
            else resolve_voice(inputs.target_language, inputs.voice_gender)
        )

    should_group_tts = _should_group_tts_segments(
        requested_provider, timing_style, force_dialogue_sync
    )
    tts_segments = (
        _group_gemini_tts_segments(
            segments,
            max_chars=560 if requested_provider == "gemini" else 380,
            max_span=18.0 if requested_provider == "gemini" else 12.0,
            multi_speaker=is_multi_speaker,
        )
        if should_group_tts else segments
    )
    active_tts_segments = tts_segments
    if len(tts_segments) < len(segments):
        logger.info(
            "    Đã gom %d câu thành %d đoạn TTS để tăng tốc và giữ giọng liền mạch.",
            len(segments), len(tts_segments),
        )
    if is_multi_speaker:
        logger.info(
            "[2/5] Tạo giọng đa người nói (%s) — phong cách %s, nhịp %s...",
            requested_provider, inputs.voice_style, timing_style,
        )
    else:
        logger.info(
            "[2/5] Tạo giọng %s (%s) — phong cách %s, nhịp %s...",
            voice, requested_provider, inputs.voice_style, timing_style,
        )
    cache_suffix = f"_{requested_provider}_{voice}_grouped-v1"
    if is_multi_speaker:
        cache_suffix = f"_{requested_provider}_multi_{voice_map['male']}_{voice_map['female']}_grouped-v1"
    try:
        voice_audio, voice_segments = _build_voice_timeline(
            tts_segments, duration, voice, run_temp,
            tts_cache=cache_dir / f"{cache_key}{cache_suffix}",
            resume_prefix=f"translate_dub_{source.stem}_",
            timing_style=timing_style,
            tts_provider=requested_provider,
            gemini_tts_model=inputs.gemini_tts_model,
            voice_style=inputs.voice_style,
            voice_map=voice_map,
        )
    except RuntimeError as exc:
        if requested_provider != "gemini":
            raise
        actual_provider = "edge-fallback"
        voice = resolve_voice(inputs.target_language, inputs.voice_gender)
        if is_multi_speaker:
            voice_map = {
                "male": inputs.voice_male or resolve_voice(inputs.target_language, "male"),
                "female": inputs.voice_female or resolve_voice(inputs.target_language, "female"),
            }
            voice = voice_map["female"]
        else:
            voice_map = None
        logger.warning(
            "    Google AI Studio TTS tạm không khả dụng (%s). "
            "Tự chuyển toàn bộ video sang Edge TTS %s để không mất tiến trình.",
            exc, voice,
        )
        active_tts_segments = (
            _group_gemini_tts_segments(
                segments, max_chars=380, max_span=12.0,
                multi_speaker=is_multi_speaker,
            )
            if timing_style == "natural" else segments
        )
        logger.info(
            "    Edge fallback dùng %d đoạn TTS thay cho %d câu riêng lẻ.",
            len(active_tts_segments), len(segments),
        )
        voice_audio, voice_segments = _build_voice_timeline(
            active_tts_segments, duration, voice, run_temp,
            tts_cache=cache_dir / f"{cache_key}_edge-fallback_{voice}",
            resume_prefix=f"translate_dub_{source.stem}_",
            timing_style=timing_style,
            tts_provider="edge",
            voice_style=inputs.voice_style,
            voice_map=voice_map,
        )
    # Grouping is only an API optimization. Keep the original fine-grained
    # translated cues on screen instead of displaying a whole paragraph.
    subtitle_segments = segments if len(active_tts_segments) < len(segments) else voice_segments

    width, height = _video_dimensions(str(source))
    regions = _select_regions(
        analysis.get("regions", []), duration, width, height,
        inputs.detect_logos, hide_original_subtitles,
    )
    logger.info("[3/5] Che %d vùng logo/phụ đề gốc (%s)...", len(regions), inputs.mask_style)
    masked = str(run_temp / "masked.mp4")
    _mask_video(str(source), masked, regions, inputs.mask_style)

    logger.info("[4/5] Ghép giọng mới vào video...")
    dubbed = str(run_temp / "dubbed.mp4")
    _mux(masked, voice_audio, str(source), dubbed, inputs.audio_mode, inputs.original_volume)

    final = str((Path(output_dir) / f"translated_{inputs.target_language}_{source.stem}.mp4").resolve())
    if add_translated_subtitles:
        logger.info("[5/5] Gắn phụ đề dịch mới...")
        ass = str(run_temp / "translated.ass")
        _write_segment_subtitles(subtitle_segments, ass, resolve_font(inputs.target_language), width, height)
        _burn_subtitles(dubbed, ass, final)
    else:
        if hide_original_subtitles:
            logger.info("[5/5] Chỉ che phụ đề gốc; không tạo phụ đề mới.")
        else:
            logger.info("[5/5] Không xử lý phụ đề; chỉ lồng tiếng.")
        shutil.copy2(dubbed, final)

    report = {
        "source": str(source.resolve()),
        "source_sha256": source_sha256,
        "output": final,
        "detected_language": analysis.get("detected_language", "unknown"),
        "target_language": inputs.target_language,
        "dub_mode": inputs.dub_mode,
        "tts_provider_requested": requested_provider,
        "tts_provider": actual_provider,
        "voice": voice,
        "voice_map": voice_map,
        "gemini_tts_model": inputs.gemini_tts_model if actual_provider == "gemini" else "",
        "voice_style": inputs.voice_style,
        "duration": duration,
        "segments": segments,
        "subtitle_segments": subtitle_segments,
        "subtitle_mode": subtitle_mode or (
            "auto_generate" if (
                hide_original_subtitles and add_translated_subtitles
            )
            else "generate_only" if add_translated_subtitles
            else "hide_only" if hide_original_subtitles
            else "disabled"
        ),
        "timing_style_requested": inputs.timing_style,
        "timing_style": timing_style,
        "masked_regions": regions,
    }
    Path(final).with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[OK] Hoàn tất Dịch & Lồng tiếng AI: %s", final)
    return final
