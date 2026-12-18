"""
====================================================================
  Hybrid Zero-Cost Video Pipeline
  File: modes/auto_dub_mask/auto_dub_mask_pipeline.py
  Auto Dub & Mask Mode:
    1. Transcript Extraction: youtube-transcript-api primary -> faster-whisper fallback
    2. Free Translation to Vietnamese: deep-translator primary -> LLM pool fallback
    3. Vietnamese Edge TTS (Hoai My / Nam Minh) + Duration Sync
    4. FFmpeg Export: Complete original audio removal (-map 0:v / [vout] + -map 1:a:0)
       + Hardsub bottom mask (blur | black | none)
====================================================================
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional

from core.ffmpeg_utils import get_video_duration
from core.tts_engine import generate_tts
from modes.translate_dub.translate_dub_pipeline import (
    _boxblur_radii,
    _build_voice_timeline,
    _normalise_segments,
)

logger = logging.getLogger(__name__)

DEFAULT_VOICE = "vi-VN-HoaiMyNeural"
VOICE_HOAI_MY = "vi-VN-HoaiMyNeural"
VOICE_NAM_MINH = "vi-VN-NamMinhNeural"

_VOICE_ALIASES = {
    "vi-vn-hoaimyneural": VOICE_HOAI_MY,
    "hoai_my": VOICE_HOAI_MY,
    "hoaimy": VOICE_HOAI_MY,
    "hoài my": VOICE_HOAI_MY,
    "female": VOICE_HOAI_MY,
    "nu": VOICE_HOAI_MY,
    "nữ": VOICE_HOAI_MY,
    "vi-vn-namminhneural": VOICE_NAM_MINH,
    "nam_minh": VOICE_NAM_MINH,
    "namminh": VOICE_NAM_MINH,
    "nam minh": VOICE_NAM_MINH,
    "male": VOICE_NAM_MINH,
    "nam": VOICE_NAM_MINH,
}

_MASK_ALIASES = {
    "blur": "blur",
    "blur_bottom": "blur",
    "strong_blur": "blur",
    "black": "black",
    "blackbox": "black",
    "solid": "black",
    "dark": "black",
    "none": "none",
    "keep": "none",
    "original": "none",
}

_VIETNAMESE_LANG_CODES = frozenset(
    {"vi", "vi-vn", "vietnamese", "tiếng việt", "tieng viet"}
)

_BATCH_SEP = "\n<<<SEG_SEP_9F2A>>>\n"


def resolve_vietnamese_voice(voice: Optional[str]) -> str:
    if not voice or not isinstance(voice, str):
        return DEFAULT_VOICE
    cleaned = voice.strip()
    if not cleaned:
        return DEFAULT_VOICE
    alias = _VOICE_ALIASES.get(cleaned.lower())
    if alias:
        return alias
    if cleaned in (VOICE_HOAI_MY, VOICE_NAM_MINH):
        return cleaned
    return DEFAULT_VOICE


def resolve_mask_style(mask_style: Optional[str]) -> str:
    if not mask_style or not isinstance(mask_style, str):
        return "blur"
    cleaned = mask_style.strip().lower()
    return _MASK_ALIASES.get(cleaned, "blur")


def _extract_video_id_from_path(video_path: str) -> Optional[str]:
    stem = Path(video_path).stem
    match = re.search(r"\[([A-Za-z0-9_-]{11})\]", stem)
    if match:
        return match.group(1)
    return None


def _is_vietnamese_code(lang: Optional[str]) -> bool:
    if not lang:
        return False
    norm = str(lang).strip().lower().replace("_", "-")
    return norm in _VIETNAMESE_LANG_CODES or norm.startswith("vi-")


def _clean_caption_text(raw: str) -> str:
    text = html.unescape(str(raw or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    text = " ".join(text.replace("\n", " ").split()).strip()
    return text


def _probe_video_stream(path: str) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,pix_fmt",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {proc.stderr[-500:]}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream:
        raise RuntimeError(f"Video stream not found in {path}")
    duration = float((data.get("format") or {}).get("duration") or 0.0)
    if duration <= 0:
        duration = get_video_duration(path)
    return {
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "video_codec": str(v_stream.get("codec_name") or "").lower(),
        "pix_fmt": str(v_stream.get("pix_fmt") or "").lower(),
        "has_audio": a_stream is not None,
        "duration": duration,
    }


def _extract_youtube_transcript(
    video_id: Optional[str],
) -> tuple[list[dict[str, Any]], Optional[str]]:
    """
    Fetch transcript via `youtube-transcript-api`, supporting both v1.x instance API
    (`YouTubeTranscriptApi().list` / `.fetch`) and v0.6 class API
    (`list_transcripts` / `get_transcript`). Prefers manual captions over auto-generated.
    """
    if not video_id:
        return [], None

    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError as exc:
        logger.info("[AutoDubMask] youtube-transcript-api not installed (%s); will fallback.", exc)
        return [], None

    raw_items: Any = None
    detected_lang: Optional[str] = None

    try:
        api = YouTubeTranscriptApi()
        transcript_list = None
        if hasattr(api, "list"):
            transcript_list = api.list(video_id)
        elif hasattr(YouTubeTranscriptApi, "list_transcripts"):
            transcript_list = YouTubeTranscriptApi.list_transcripts(video_id)

        if transcript_list is not None:
            all_tracks = list(transcript_list)
            manual_tracks = [t for t in all_tracks if not getattr(t, "is_generated", False)]
            auto_tracks = [t for t in all_tracks if getattr(t, "is_generated", False)]
            chosen = manual_tracks[0] if manual_tracks else (auto_tracks[0] if auto_tracks else None)
            if chosen is not None:
                detected_lang = (
                    getattr(chosen, "language_code", None)
                    or getattr(chosen, "language", None)
                )
                raw_items = chosen.fetch()

        if raw_items is None:
            if hasattr(api, "fetch"):
                raw_items = api.fetch(video_id)
                detected_lang = getattr(raw_items, "language_code", detected_lang)
            elif hasattr(YouTubeTranscriptApi, "get_transcript"):
                raw_items = YouTubeTranscriptApi.get_transcript(video_id)
    except Exception as exc:
        logger.warning(
            "[AutoDubMask] youtube-transcript-api failed for %s: %s; falling back to faster-whisper.",
            video_id,
            exc,
        )
        return [], None

    segments: list[dict[str, Any]] = []
    if raw_items is None:
        return [], detected_lang

    for entry in raw_items:
        if isinstance(entry, dict):
            start = entry.get("start", 0.0)
            dur = entry.get("duration", 0.0)
            text = entry.get("text", "")
        else:
            start = getattr(entry, "start", 0.0)
            dur = getattr(entry, "duration", 0.0)
            text = getattr(entry, "text", "")
        cleaned = _clean_caption_text(text)
        if not cleaned:
            continue
        try:
            start_f = max(0.0, float(start))
            dur_f = max(0.25, float(dur or 0.0))
        except (TypeError, ValueError):
            continue
        segments.append(
            {
                "start": start_f,
                "end": start_f + dur_f,
                "original": cleaned,
            }
        )

    return segments, detected_lang


def _extract_whisper_transcript(
    source_video: str,
    temp_dir: Path,
    model_name: Optional[str] = None,
) -> tuple[list[dict[str, Any]], str]:
    """
    Extract 16kHz mono WAV proxy and run local faster-whisper fallback.
    If Silero VAD (`vad_filter=True`) filters out all speech (e.g. music-backed Shorts
    or soft voiceover), retries with `vad_filter=False` before declaring no speech.
    """
    from faster_whisper import WhisperModel
    from modes.translate_dub.local_asr import _ASR_LOCK, _memory_error, _transcribe_with_memory_fallback

    audio_proxy = str(temp_dir / "asr_proxy_16k.wav")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        source_video,
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        audio_proxy,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not os.path.isfile(audio_proxy) or os.path.getsize(audio_proxy) == 0:
        raise RuntimeError(f"Tách âm thanh cho faster-whisper thất bại: {proc.stderr[-500:]}")

    resolved_model = (
        model_name or os.getenv("TRANSLATE_DUB_WHISPER_MODEL", "small") or "small"
    )
    try:
        asr_res = _transcribe_with_memory_fallback(
            WhisperModel, resolved_model, audio_proxy, None
        )
        detected_lang = str(asr_res.get("detected_language") or "unknown")
        segments = [
            {
                "start": float(seg["start"]),
                "end": float(seg["end"]),
                "original": _clean_caption_text(seg["original"]),
            }
            for seg in (asr_res.get("segments") or [])
            if _clean_caption_text(seg.get("original", ""))
        ]
        if segments:
            return segments, detected_lang
    except RuntimeError as exc:
        if "không tìm thấy lời nói" not in str(exc).lower():
            raise
        logger.info("[AutoDubMask] vad_filter=True found no speech; retrying with vad_filter=False.")

    # Retry without Silero VAD for music-backed Shorts / soft speech
    detected_lang = "unknown"
    with _ASR_LOCK:
        for candidate_model in (resolved_model, "base", "tiny"):
            try:
                model = WhisperModel(
                    candidate_model,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=2,
                    num_workers=1,
                )
                raw_segs, info = model.transcribe(
                    audio_proxy,
                    language=None,
                    vad_filter=False,
                    condition_on_previous_text=False,
                )
                detected_lang = str(getattr(info, "language", None) or "unknown")
                segments = [
                    {
                        "start": float(s.start),
                        "end": float(max(s.end, s.start + 0.3)),
                        "original": _clean_caption_text(s.text),
                    }
                    for s in raw_segs
                    if _clean_caption_text(getattr(s, "text", ""))
                ]
                return segments, detected_lang
            except Exception as retry_exc:
                if _memory_error(retry_exc):
                    continue
                logger.warning("[AutoDubMask] vad_filter=False retry warning: %s", retry_exc)
                break

    return [], detected_lang


def _build_metadata_narration_fallback(
    video_title: Optional[str],
    video_path: str,
    duration: float,
) -> tuple[list[dict[str, Any]], str]:
    """
    When a YouTube Short is BGM/music-only (no YouTube transcript and no spoken words
    in audio), synthesize natural narration from the video's title so Auto Dub & Mask
    always succeeds instead of failing.
    """
    raw_title = (video_title or "").strip()
    if not raw_title:
        stem = Path(video_path).stem
        raw_title = re.sub(r"\s*\[[A-Za-z0-9_-]{11}\]\s*$", "", stem).strip()

    # Strip hashtags and noisy URLs while keeping meaningful title words
    cleaned = re.sub(r"#\S+", " ", raw_title)
    cleaned = re.sub(r"https?://\S+", " ", cleaned)
    cleaned = _clean_caption_text(cleaned)
    if not cleaned or len(cleaned) < 3:
        cleaned = _clean_caption_text(re.sub(r"#", " ", raw_title)) or "Khám phá video thú vị này ngay bây giờ."

    clip_end = min(max(2.0, float(duration) * 0.85), max(2.0, float(duration) - 0.2))
    return (
        [
            {
                "start": 0.2,
                "end": round(clip_end, 2),
                "original": cleaned,
            }
        ],
        "auto",
    )


def _translate_batch_deep_translator(batch_texts: list[str]) -> list[str]:
    from deep_translator import GoogleTranslator

    translator = GoogleTranslator(source="auto", target="vi")
    if len(batch_texts) == 1:
        translated_one = (translator.translate(batch_texts[0]) or "").strip()
        return [translated_one or batch_texts[0]]

    joined = _BATCH_SEP.join(batch_texts)
    if len(joined) <= 3800:
        try:
            translated_joined = translator.translate(joined) or ""
            parts = [p.strip() for p in re.split(r"\s*<<<SEG_SEP_9F2A>>>\s*", translated_joined)]
            if len(parts) == len(batch_texts) and all(parts):
                return parts
        except Exception as exc:
            logger.debug("[AutoDubMask] Batch GoogleTranslator split fallback: %s", exc)

    # Safe per-segment translation if batch separator count did not align
    out: list[str] = []
    for text in batch_texts:
        res = (translator.translate(text) or "").strip()
        out.append(res or text)
    return out


def _translate_segments_to_vietnamese(
    segments: list[dict[str, Any]],
    detected_language: Optional[str],
) -> tuple[list[dict[str, Any]], str]:
    if _is_vietnamese_code(detected_language):
        return (
            [{**seg, "translated": seg["original"]} for seg in segments],
            "original_vietnamese",
        )

    translated_segments: list[dict[str, Any]] = []
    used_source = "deep_translator"

    # Build character-bounded batches
    batches: list[list[dict[str, Any]]] = []
    cur_batch: list[dict[str, Any]] = []
    cur_chars = 0
    for seg in segments:
        seg_len = len(seg["original"])
        if cur_batch and (len(cur_batch) >= 20 or cur_chars + seg_len + len(_BATCH_SEP) > 3500):
            batches.append(cur_batch)
            cur_batch = []
            cur_chars = 0
        cur_batch.append(seg)
        cur_chars += seg_len + len(_BATCH_SEP)
    if cur_batch:
        batches.append(cur_batch)

    for batch in batches:
        texts = [s["original"] for s in batch]
        translated_texts: Optional[list[str]] = None
        try:
            translated_texts = _translate_batch_deep_translator(texts)
        except Exception as dt_exc:
            logger.warning(
                "[AutoDubMask] deep-translator failed (%s); falling back to LLM pool.",
                dt_exc,
            )
            try:
                from modes.translate_dub.local_asr import _translate as _llm_translate

                translated_texts = _llm_translate(batch, "vietnamese")
                used_source = "llm_fallback"
            except Exception as llm_exc:
                raise RuntimeError(
                    f"Không thể dịch phụ đề sang tiếng Việt (deep-translator: {dt_exc}; LLM fallback: {llm_exc})."
                ) from llm_exc

        for seg, tr in zip(batch, translated_texts):
            translated_segments.append({**seg, "translated": str(tr).strip() or seg["original"]})

    return translated_segments, used_source


def _export_masked_dubbed_video(
    source_video: str,
    voice_timeline_path: str,
    output_path: str,
    mask_style: str,
    probe: dict[str, Any],
) -> None:
    """
    Mux the dubbed Vietnamese audio onto the video while COMPLETELY removing
    original audio (-map 0:v:0 / [vout] + -map 1:a:0; NEVER map 0:a, NO amix, NO ducking)
    and applying the selected bottom hardsub mask ('blur', 'black', or 'none').
    """
    width = int(probe["width"])
    height = int(probe["height"])
    if width <= 0 or height <= 0:
        raise RuntimeError(f"Kích thước video không hợp lệ: {width}x{height}")

    crop_w = max(2, (width // 2) * 2)
    y_strip = max(0, min((round(height * 0.72) // 2) * 2, max(0, height - 24)))
    h_strip = max(24, (round(height * 0.20) // 2) * 2)
    max_h = max(2, ((height - y_strip) // 2) * 2)
    h_strip = min(h_strip, max_h)
    needs_even_scale = (width % 2 != 0) or (height % 2 != 0)
    even_scale_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"

    if mask_style == "blur":
        luma_r, chroma_r = _boxblur_radii(crop_w, h_strip)
        scale_suffix = f",{even_scale_filter}" if needs_even_scale else ""
        filter_complex = (
            f"[0:v]split=2[base][sub];"
            f"[sub]crop={crop_w}:{h_strip}:0:{y_strip},"
            f"boxblur=luma_radius={luma_r}:luma_power=3:chroma_radius={chroma_r}:chroma_power=2[b];"
            f"[base][b]overlay=0:{y_strip}{scale_suffix}[vout]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            source_video,
            "-i",
            voice_timeline_path,
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            output_path,
        ]
    elif mask_style == "black":
        scale_suffix = f",{even_scale_filter}" if needs_even_scale else ""
        vf = f"drawbox=x=0:y={y_strip}:w={width}:h={h_strip}:color=black@0.78:t=fill{scale_suffix}"
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            source_video,
            "-i",
            voice_timeline_path,
            "-vf",
            vf,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            output_path,
        ]
    else:
        # "none": preserve frames, still completely replace original audio
        can_copy_video = (
            probe.get("video_codec") == "h264"
            and probe.get("pix_fmt", "").lower() in ("yuv420p", "yuvj420p")
            and not needs_even_scale
        )
        if can_copy_video:
            v_args = ["-c:v", "copy"]
        else:
            v_args = [
                *(["-vf", even_scale_filter] if needs_even_scale else []),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "22",
                "-pix_fmt",
                "yuv420p",
            ]
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            source_video,
            "-i",
            voice_timeline_path,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            *v_args,
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            output_path,
        ]

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        raise RuntimeError(f"FFmpeg xuất video Auto Dub & Mask thất bại:\n{proc.stderr[-1200:]}")


def run_auto_dub_mask_pipeline(
    source_video_path: str,
    output_dir: str,
    temp_dir: str,
    video_id: Optional[str] = None,
    voice: str = DEFAULT_VOICE,
    mask_style: str = "blur",
    whisper_model: Optional[str] = None,
    progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Execute Auto Dub & Mask end-to-end and return output paths & metadata."""
    def _emit(stage: str, message: str, percent: int, **extra: Any) -> None:
        if callable(progress_callback):
            progress_callback(
                {
                    "stage": stage,
                    "message": message,
                    "percent": percent,
                    **extra,
                }
            )

    src_abs = os.path.abspath(source_video_path)
    if not os.path.isfile(src_abs):
        raise FileNotFoundError(f"Không tìm thấy file video nguồn: {src_abs}")

    out_dir = os.path.abspath(output_dir)
    tmp_path = Path(os.path.abspath(temp_dir))
    os.makedirs(out_dir, exist_ok=True)
    tmp_path.mkdir(parents=True, exist_ok=True)

    resolved_voice = resolve_vietnamese_voice(voice)
    resolved_mask = resolve_mask_style(mask_style)
    resolved_video_id = (video_id or "").strip() or _extract_video_id_from_path(src_abs)

    _emit("probing", "Đang kiểm tra thông số video...", 10)
    probe = _probe_video_stream(src_abs)
    duration = float(probe["duration"])
    if duration <= 0:
        raise RuntimeError(f"Thời lượng video không hợp lệ: {duration}")

    # 1. Transcript Extraction: youtube-transcript-api primary -> faster-whisper fallback
    _emit("extracting_transcript", "Đang trích xuất phụ đề/lời thoại...", 25)
    raw_segments, detected_lang = _extract_youtube_transcript(resolved_video_id)
    transcript_source = "youtube_transcript_api"

    if not raw_segments:
        if probe.get("has_audio"):
            _emit(
                "extracting_transcript",
                "Không có phụ đề YouTube; đang nhận diện giọng nói bằng faster-whisper...",
                35,
            )
            raw_segments, detected_lang = _extract_whisper_transcript(
                src_abs, tmp_path, model_name=whisper_model
            )
            transcript_source = "faster_whisper"

    if not raw_segments:
        _emit(
            "extracting_transcript",
            "Video chỉ có nhạc nền/không có giọng nói — tự động tạo lời thuyết minh từ tiêu đề video...",
            42,
        )
        raw_segments, detected_lang = _build_metadata_narration_fallback(
            video_title=None,
            video_path=src_abs,
            duration=duration,
        )
        transcript_source = "title_narration_fallback"

    # 2. Free Vietnamese Translation: deep-translator primary -> LLM pool fallback
    _emit("translating", "Đang dịch nội dung sang tiếng Việt...", 50, detected_language=detected_lang)
    translated_segments, translation_source = _translate_segments_to_vietnamese(
        raw_segments, detected_lang
    )
    norm_segments = _normalise_segments(translated_segments, duration)

    # 3. Vietnamese TTS (Edge TTS) + Duration Sync
    voice_label = "Hoài My" if resolved_voice == VOICE_HOAI_MY else "Nam Minh"
    _emit(
        "synthesizing_tts",
        f"Đang tổng hợp giọng đọc {voice_label} & đồng bộ thời lượng...",
        70,
        detected_language=detected_lang,
    )
    voice_timeline_path, final_segments = _build_voice_timeline(
        segments=norm_segments,
        duration=duration,
        voice=resolved_voice,
        temp=tmp_path,
        tts_cache=tmp_path / "tts_cache",
        resume_prefix="auto_dub_mask_",
        timing_style="natural",
        tts_provider="edge",
    )

    # 4. FFmpeg Export: Complete original audio removal + hardsub mask
    _emit(
        "rendering_video",
        f"Đang xuất video (thay audio + che phụ đề: {resolved_mask})...",
        88,
        detected_language=detected_lang,
    )
    output_filename = f"{Path(src_abs).stem}_auto_dubbed.mp4"
    output_path = os.path.join(out_dir, output_filename)
    _export_masked_dubbed_video(
        source_video=src_abs,
        voice_timeline_path=voice_timeline_path,
        output_path=output_path,
        mask_style=resolved_mask,
        probe=probe,
    )

    meta_path = str(Path(output_path).with_suffix(".json"))
    metadata = {
        "output": output_path,
        "source": src_abs,
        "video_id": resolved_video_id,
        "detected_language": detected_lang,
        "transcript_source": transcript_source,
        "translation_source": translation_source,
        "voice": resolved_voice,
        "mask_style": resolved_mask,
        "duration": duration,
        "segment_count": len(final_segments),
        "segments": final_segments,
    }
    Path(meta_path).write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    _emit(
        "complete",
        "Hoàn tất Auto Dub & Mask!",
        100,
        detected_language=detected_lang,
        transcript_source=transcript_source,
    )
    return {
        "final_video_path": os.path.abspath(output_path),
        "metadata_path": os.path.abspath(meta_path),
        "detected_language": detected_lang,
        "transcript_source": transcript_source,
        "translation_source": translation_source,
        "voice": resolved_voice,
        "mask_style": resolved_mask,
        "segment_count": len(final_segments),
    }
