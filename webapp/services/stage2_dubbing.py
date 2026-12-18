"""Stage 2 orchestration: analysis, manual overrides, free translation, TTS dubbing & timeline sync."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import unicodedata
import uuid
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

from deep_translator import GoogleTranslator

from webapp import llm_service
from webapp.config import ensure_pipeline_sys_path, get_settings
from webapp.job_store import JobStore, default_job_store
from webapp.media_utils import get_ffmpeg_bin, probe_video
from webapp.services import omnivoice_tts, stage2_audio_sep, stage2_diarizer

ensure_pipeline_sys_path()
from core.language_resolver import (  # noqa: E402
    list_edge_voices,
    normalize_language_code,
    resolve_gemini_translate_prompt,
    resolve_voice,
    try_normalize_language_code,
)
from core.tts_engine import generate_tts, get_audio_duration  # noqa: E402
from modes.translate_dub.translate_dub_pipeline import (  # noqa: E402
    _atempo_chain,
    _plan_natural_timeline,
    _safe_spoken_end,
)

logger = logging.getLogger(__name__)

VALID_AUDIO_MODES = {"keep_bgm", "mute_original"}
VALID_GENDERS = {"male", "female"}
_EDGE_VOICE_PATTERN = re.compile(r"^[a-z]{2,3}-[A-Z]{2,4}-[A-Za-z0-9]+Neural$")


def _subprocess_kwargs() -> Dict[str, Any]:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _run_ffmpeg(args: List[str], desc: str, timeout_s: int = 180) -> None:
    ffmpeg = get_ffmpeg_bin()
    threads = os.getenv("CONTENT_OS_FFMPEG_THREADS", "2")
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-threads", str(threads), *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        **_subprocess_kwargs(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg {desc} failed ({proc.returncode}): {proc.stderr.strip()}")


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            return float(wf.getnframes() / rate) if rate > 0 else 0.0
    except Exception:
        return 0.0


def _make_silence_48k(path: Path, duration: float) -> None:
    dur = max(0.02, float(duration))
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            f"{dur:.4f}",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        "create 48k silence",
    )


def _synthesize_sapi_wav_fallback(text: str, out_wav: Path, gender: str = "female") -> bool:
    """Offline Windows SAPI fallback when Edge-TTS fails or is unreachable."""
    if sys.platform != "win32":
        return False
    safe_text = " ".join(str(text).replace("\r", " ").replace("\n", " ").split()).strip()[:600]
    if not safe_text or not any(ch.isalnum() for ch in safe_text):
        return False
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = out_wav.with_name(f".{out_wav.stem}.{os.getpid()}.{threading.get_ident()}.sapi.wav")
    gender_hint = "Female" if str(gender).lower() == "female" else "Male"
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"try {{ $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::{gender_hint}) }} catch {{}}; "
        "$s.Rate = 1; "
        f"$s.SetOutputToWaveFile('{str(tmp_wav).replace(chr(39), chr(39)*2)}'); "
        "$s.Speak($env:ADS_SAPI_TEXT); "
        "$s.Dispose()"
    )
    env = dict(os.environ)
    env["ADS_SAPI_TEXT"] = safe_text
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
            **_subprocess_kwargs(),
        )
        if proc.returncode == 0 and _wav_duration(tmp_wav) > 0:
            os.replace(tmp_wav, out_wav)
            return True
        return False
    except Exception:
        return False
    finally:
        if tmp_wav.exists():
            try:
                tmp_wav.unlink()
            except OSError:
                pass


def _is_valid_edge_voice_name(voice: str) -> bool:
    v = str(voice or "").strip()
    if not v:
        return False
    if omnivoice_tts.is_extended_voice_name(v):
        return True
    known = {item["short_name"] for item in list_edge_voices()}
    if v in known:
        return True
    return bool(_EDGE_VOICE_PATTERN.fullmatch(v))


def _untranslated_qa_failed(original: str, translated: str, source_code: Optional[str], target_code: str) -> bool:
    orig = str(original or "").strip()
    trans = str(translated or "").strip()
    if not orig:
        return False
    if not trans:
        return True
    if source_code and source_code == target_code:
        return False

    # Han-character leak check when translating into non-Chinese targets
    if not target_code.lower().startswith("zh"):
        letters = [c for c in trans if unicodedata.category(c).startswith("L")]
        han_count = sum(
            "\u3400" <= c <= "\u9fff" or "\U00020000" <= c <= "\U0003134f"
            for c in letters
        )
        if letters and (han_count / len(letters)) >= 0.5:
            return True

    # Identical multi-word copy across distinct known languages
    if source_code and source_code != target_code and len(orig.split()) >= 3 and trans.casefold() == orig.casefold():
        return True

    return False


def _translate_via_google(texts: List[str], target_code: str) -> List[str]:
    translator = GoogleTranslator(source="auto", target=target_code)
    if hasattr(translator, "translate_batch") and len(texts) > 1:
        res = translator.translate_batch(texts)
        if isinstance(res, list) and len(res) == len(texts):
            return [str(item or "").strip() for item in res]
    return [str(translator.translate(t) or "").strip() for t in texts]


def _translate_via_free_llm(segments: List[Dict[str, Any]], target_code: str) -> List[str]:
    instruction = resolve_gemini_translate_prompt(target_code)
    items = [{"id": i, "text": str(seg.get("original") or "")} for i, seg in enumerate(segments)]
    prompt = (
        f"{instruction}\n"
        f"Target language code: {target_code}.\n"
        "Translate every item naturally for short-video voiceover dubbing. "
        "Keep every id once. Return strict JSON only: "
        '{"translations": [{"id": 0, "text": "..."}]}.\n'
        + json.dumps(items, ensure_ascii=False)
    )
    parsed, _meta = llm_service.generate_json(
        prompt=prompt,
        system_prompt="You are a concise multilingual dubbing translator. Return valid JSON only.",
        temperature=0.1,
        max_tokens=4096,
    )
    rows = parsed.get("translations") if isinstance(parsed, dict) else parsed
    if not isinstance(rows, list):
        raise ValueError("LLM translation response missing 'translations' list")
    by_id: Dict[int, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        idx = row.get("id")
        txt = str(row.get("text") or "").strip()
        if isinstance(idx, int) and txt:
            by_id[idx] = txt
    return [by_id.get(i, "") for i in range(len(segments))]


def translate_segments(
    segments: List[Dict[str, Any]],
    source_lang: str,
    target_lang: str,
    force: bool = False,
) -> List[Dict[str, Any]]:
    """
    Translate `segments[].original` into `target_lang` using `deep-translator`
    (`GoogleTranslator`) primary + `webapp.llm_service.generate_json()` free LLM
    pool fallback, with same-language pass-through and untranslated QA guard.
    """
    target_code = normalize_language_code(target_lang)
    src_code = (
        try_normalize_language_code(source_lang)
        if source_lang and str(source_lang).lower() not in {"unknown", "auto"}
        else None
    )

    out_segments = [dict(s) for s in segments]
    if not out_segments:
        return out_segments

    if src_code and src_code == target_code:
        for seg in out_segments:
            if force or not str(seg.get("translated") or "").strip():
                seg["translated"] = str(seg.get("original") or "").strip()
        return out_segments

    need_indices: List[int] = []
    for idx, seg in enumerate(out_segments):
        orig = str(seg.get("original") or "").strip()
        existing_trans = str(seg.get("translated") or "").strip()
        if orig and (force or not existing_trans):
            need_indices.append(idx)

    if not need_indices:
        return out_segments

    texts_to_translate = [str(out_segments[i]["original"]).strip() for i in need_indices]
    candidate_translations: List[str] = [""] * len(need_indices)

    try:
        google_results = _translate_via_google(texts_to_translate, target_code)
        if len(google_results) == len(need_indices):
            candidate_translations = google_results
    except Exception as exc:
        logger.warning("[Stage2 Dub] GoogleTranslator failed (%s); falling back to free LLM pool.", exc)

    qa_bad_positions = [
        pos
        for pos, seg_idx in enumerate(need_indices)
        if _untranslated_qa_failed(
            texts_to_translate[pos],
            candidate_translations[pos],
            src_code,
            target_code,
        )
    ]

    if qa_bad_positions:
        bad_segs = [out_segments[need_indices[pos]] for pos in qa_bad_positions]
        try:
            llm_results = _translate_via_free_llm(bad_segs, target_code)
            for local_i, pos in enumerate(qa_bad_positions):
                cand = llm_results[local_i] if local_i < len(llm_results) else ""
                if cand and not _untranslated_qa_failed(texts_to_translate[pos], cand, src_code, target_code):
                    candidate_translations[pos] = cand
                elif cand and not candidate_translations[pos]:
                    candidate_translations[pos] = cand
        except Exception as exc:
            logger.warning("[Stage2 Dub] Free LLM fallback failed (%s).", exc)

    for pos, seg_idx in enumerate(need_indices):
        final_text = str(candidate_translations[pos] or "").strip()
        if not final_text:
            final_text = str(out_segments[seg_idx].get("original") or "").strip()
        out_segments[seg_idx]["translated"] = final_text

    return out_segments


def analyze_job(
    job_id: str,
    force: bool = False,
    target_language: str = "vi",
    job_store: JobStore = default_job_store,
) -> Dict[str, Any]:
    """
    Run Stage 2 analysis (16 kHz WAV extraction -> local Whisper ASR ->
    pause splitting -> tokenless diarization & F0 gender classification)
    and persist `asr.json`. Reuses cached `asr.json` when `not force`.
    """
    job = job_store.get_job_payload(job_id)
    source_path = job_store.artifact_path(job_id, "source")
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise FileNotFoundError(f"source.mp4 not found for job {job_id}")

    target_code = normalize_language_code(target_language)

    if not force:
        cached = job_store.read_artifact_json(job_id, "asr")
        if isinstance(cached, dict) and "segments" in cached and "speakers" in cached:
            return cached

    probe = probe_video(source_path)
    duration = float(probe.get("duration") or 0.0)
    existing_cfg = job.get("config") if isinstance(job.get("config"), dict) else {}
    audio_mode = str(existing_cfg.get("audio_mode") or "keep_bgm")
    if audio_mode not in VALID_AUDIO_MODES:
        audio_mode = "keep_bgm"

    scratch = get_settings().scratch_tmp_dir / f"analyze_{uuid.uuid4().hex[:10]}"
    scratch.mkdir(parents=True, exist_ok=True)
    audio_16k = scratch / "audio_16k.wav"

    try:
        has_audio = stage2_diarizer.extract_16k_wav(source_path, audio_16k)
        if not has_audio:
            det_lang, transcript_src, diarized_segments = "unknown", "no_audio", []
            speaker_count, speakers = 0, []
        else:
            det_lang, transcript_src, raw_segs = stage2_diarizer.transcribe_audio(
                audio_16k,
                source_meta=job.get("source_meta") or {},
                duration=duration,
            )
            vocals_path = job_store.artifact_path(job_id, "vocals")
            diar_audio = (
                vocals_path
                if vocals_path.is_file() and _wav_duration(vocals_path) > 0.1
                else audio_16k
            )
            speaker_count, speakers, diarized_segments = stage2_diarizer.diarize_and_classify_gender(
                diar_audio,
                raw_segs,
                target_language=target_code,
            )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    asr_payload: Dict[str, Any] = {
        "job_id": job_id,
        "detected_language": det_lang,
        "target_language": target_code,
        "transcript_source": transcript_src,
        "audio_mode": audio_mode,
        "speaker_count": speaker_count,
        "speakers": speakers,
        "segments": diarized_segments,
    }
    job_store.write_artifact_json(job_id, "asr", asr_payload)
    job_store.update_job(
        job_id,
        current_stage=max(int(job.get("current_stage") or 1), 2),
        status="stage2_analyzed",
        config={"target_language": target_code, "audio_mode": audio_mode},
    )
    return asr_payload


def apply_overrides(
    job_id: str,
    payload: Dict[str, Any],
    job_store: JobStore = default_job_store,
) -> Dict[str, Any]:
    """
    Apply Manual Overrides (`target_language`, `audio_mode`, `speakers[]`, `segments[]`)
    directly onto `asr.json` without re-running ASR or re-downloading `source.mp4`.
    """
    job = job_store.get_job_payload(job_id)
    asr = job_store.read_artifact_json(job_id, "asr")
    if not isinstance(asr, dict):
        if "speakers" in payload or "segments" in payload:
            asr = {
                "job_id": job_id,
                "detected_language": "unknown",
                "target_language": "vi",
                "transcript_source": "manual",
                "audio_mode": "keep_bgm",
                "speaker_count": 0,
                "speakers": [],
                "segments": [],
            }
        else:
            raise ValueError(f"asr.json not found for job {job_id}; run analyze first.")

    prev_target = str(asr.get("target_language") or "vi")
    prev_target_code = try_normalize_language_code(prev_target) or prev_target
    target_raw = payload.get("target_language", prev_target)
    target_code = normalize_language_code(str(target_raw))
    language_changed = target_code != prev_target_code

    audio_mode = str(payload.get("audio_mode", asr.get("audio_mode") or "keep_bgm")).strip()
    if audio_mode not in VALID_AUDIO_MODES:
        raise ValueError(f"Invalid audio_mode {audio_mode!r}; expected 'keep_bgm' or 'mute_original'.")

    # Validate & update speakers
    incoming_speakers = payload.get("speakers")
    if incoming_speakers is not None:
        if not isinstance(incoming_speakers, list):
            raise ValueError("'speakers' must be a list.")
        validated_speakers: List[Dict[str, Any]] = []
        existing_by_id = {
            int(sp["speaker_id"]): sp
            for sp in (asr.get("speakers") or [])
            if isinstance(sp, dict) and sp.get("speaker_id") is not None
        }
        seen_ids: set[int] = set()
        for sp in incoming_speakers:
            if not isinstance(sp, dict):
                raise ValueError("Each speaker entry must be an object.")
            try:
                sid = int(sp["speaker_id"])
            except Exception as exc:
                raise ValueError(f"Invalid speaker_id in {sp!r}") from exc
            if sid < 0 or sid in seen_ids:
                raise ValueError(f"Duplicate or invalid speaker_id: {sid}")
            seen_ids.add(sid)

            gender = str(sp.get("gender") or sp.get("detected_gender") or "female").strip().lower()
            if gender not in VALID_GENDERS:
                raise ValueError(f"Invalid gender {gender!r}; must be 'male' or 'female'.")

            det_gender = str(
                sp.get("detected_gender")
                or existing_by_id.get(sid, {}).get("detected_gender")
                or gender
            ).strip().lower()
            if det_gender not in VALID_GENDERS:
                det_gender = gender

            voice = str(sp.get("voice") or "").strip()
            if not voice:
                voice = resolve_voice(target_code, gender)
            elif not _is_valid_edge_voice_name(voice):
                raise ValueError(f"Invalid TTS voice {voice!r} for speaker {sid}.")

            validated_speakers.append({
                "speaker_id": sid,
                "detected_gender": det_gender,
                "gender": gender,
                "voice": voice,
            })
        speakers = validated_speakers
    else:
        speakers = [dict(sp) for sp in (asr.get("speakers") or [])]
        if language_changed:
            for sp in speakers:
                g = str(sp.get("gender") or "female").lower()
                sp["voice"] = resolve_voice(target_code, g)

    # Optional speaker_count override (allows adding/removing speaker roles manually)
    if payload.get("speaker_count") is not None:
        req_count = int(payload["speaker_count"])
        if req_count < 0 or req_count > 10:
            raise ValueError("speaker_count must be between 0 and 10.")
        while len(speakers) < req_count:
            next_id = max((int(s["speaker_id"]) for s in speakers), default=0) + 1
            default_g = "female" if next_id % 2 == 0 else "male"
            speakers.append({
                "speaker_id": next_id,
                "detected_gender": default_g,
                "gender": default_g,
                "voice": resolve_voice(target_code, default_g),
            })
        if len(speakers) > req_count:
            speakers = speakers[:req_count]

    speaker_map = {int(sp["speaker_id"]): sp for sp in speakers}

    # Validate & update segments
    prev_segments = asr.get("segments") or []
    prev_trans_by_id = {
        int(s["id"]): str(s.get("translated") or "").strip()
        for s in prev_segments
        if isinstance(s, dict) and s.get("id") is not None
    }
    prev_trans_by_idx = {
        i: str(s.get("translated") or "").strip()
        for i, s in enumerate(prev_segments)
        if isinstance(s, dict)
    }
    default_sid = int(speakers[0]["speaker_id"]) if speakers else 1

    incoming_segments = payload.get("segments")
    if incoming_segments is not None:
        if not isinstance(incoming_segments, list):
            raise ValueError("'segments' must be a list.")
        updated_segments: List[Dict[str, Any]] = []
        for idx, seg in enumerate(incoming_segments):
            if not isinstance(seg, dict):
                raise ValueError("Each segment must be an object.")
            raw_sid = seg.get("speaker_id")
            sid = int(raw_sid) if raw_sid is not None and str(raw_sid).strip() != "" else default_sid
            if speaker_map and sid not in speaker_map:
                raise ValueError(f"Segment references unknown speaker_id={sid}")
            sp_gender = (
                speaker_map[sid]["gender"]
                if sid in speaker_map
                else str(seg.get("speaker_gender") or "female").lower()
            )
            if sp_gender not in VALID_GENDERS:
                sp_gender = "female"
            seg_id = int(seg["id"]) if seg.get("id") is not None else idx
            try:
                raw_start = seg.get("start", 0.0)
                start_val = float(raw_start) if raw_start is not None and raw_start != "" else 0.0
                raw_end = seg.get("end")
                end_val = float(raw_end) if raw_end is not None and raw_end != "" else (start_val + 0.5)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Segment timestamps must be numeric: {seg}") from exc
            if not math.isfinite(start_val) or not math.isfinite(end_val):
                raise ValueError(
                    f"Segment timestamps must be finite, got start={start_val!r}, end={end_val!r}"
                )
            start = round(max(0.0, start_val), 3)
            end = round(max(start + 0.05, end_val), 3)
            translated_val = str(seg.get("translated") or "")
            if language_changed:
                prev_trans = prev_trans_by_id.get(seg_id, prev_trans_by_idx.get(idx, ""))
                if not translated_val.strip() or (prev_trans and translated_val.strip() == prev_trans):
                    translated_val = ""
            updated_segments.append({
                "id": seg_id,
                "start": start,
                "end": end,
                "speaker_id": sid,
                "speaker_gender": sp_gender,
                "original": str(seg.get("original") or ""),
                "translated": translated_val,
            })
        segments = updated_segments
    else:
        segments = [dict(s) for s in prev_segments]
        for seg in segments:
            raw_sid = seg.get("speaker_id")
            sid = int(raw_sid) if raw_sid is not None and str(raw_sid).strip() != "" else default_sid
            if speaker_map and sid not in speaker_map:
                sid = int(speakers[0]["speaker_id"])
                seg["speaker_id"] = sid
            if sid in speaker_map:
                seg["speaker_gender"] = speaker_map[sid]["gender"]
            if language_changed:
                seg["translated"] = ""

    updated_asr: Dict[str, Any] = {
        "job_id": job_id,
        "detected_language": str(asr.get("detected_language") or "unknown"),
        "target_language": target_code,
        "transcript_source": str(asr.get("transcript_source") or "faster_whisper"),
        "audio_mode": audio_mode,
        "speaker_count": len(speakers),
        "speakers": speakers,
        "segments": segments,
    }
    job_store.write_artifact_json(job_id, "asr", updated_asr)
    job_store.invalidate_dubbing_outputs(job_id)

    preview_mp4 = job_store.job_dir(job_id) / "dubbed_preview.mp4"
    if preview_mp4.is_file():
        try:
            preview_mp4.unlink()
        except OSError:
            pass

    job_store.update_job(
        job_id,
        config={"target_language": target_code, "audio_mode": audio_mode},
        status="stage2_overrides_saved",
    )
    return updated_asr


def _synthesize_voice_track(
    segments: List[Dict[str, Any]],
    speakers: List[Dict[str, Any]],
    target_code: str,
    duration: float,
    out_wav: Path,
    tts_cache_dir: Path,
) -> None:
    """
    Synthesize per-`speaker_id` Edge-TTS voices and align onto a `duration`-second
    48 kHz stereo PCM WAV using `_safe_spoken_end`, `_plan_natural_timeline`, and `_atempo_chain`.
    """
    valid_segs = [s for s in segments if str(s.get("translated") or s.get("original") or "").strip()]
    if not valid_segs or duration <= 0.0:
        _make_silence_48k(out_wav, max(0.1, duration))
        return

    speaker_voice_map: Dict[int, str] = {
        int(sp["speaker_id"]): str(sp["voice"])
        for sp in speakers
        if isinstance(sp, dict) and sp.get("speaker_id") is not None and sp.get("voice")
    }

    tts_cache_dir.mkdir(parents=True, exist_ok=True)
    scratch = get_settings().scratch_tmp_dir / f"dub_{uuid.uuid4().hex[:10]}"
    scratch.mkdir(parents=True, exist_ok=True)

    try:
        natural_pieces: List[str] = []
        natural_durations: List[float] = []

        for idx, seg in enumerate(valid_segs):
            raw_sid = seg.get("speaker_id")
            sid = int(raw_sid) if raw_sid is not None and str(raw_sid).strip() != "" else 1
            gender = str(seg.get("speaker_gender") or "female").lower()
            seg_voice = speaker_voice_map.get(sid) or resolve_voice(target_code, gender)
            text = str(seg.get("translated") or seg.get("original") or "").strip()

            cache_key = hashlib.sha256(f"tts|{seg_voice}|{target_code}|{text}".encode("utf-8")).hexdigest()[:24]
            raw_mp3 = tts_cache_dir / f"{cache_key}.mp3"
            raw_wav = tts_cache_dir / f"{cache_key}.wav"
            media_src: Optional[Path] = (
                raw_wav if raw_wav.is_file() and raw_wav.stat().st_size > 0
                else (raw_mp3 if raw_mp3.is_file() and raw_mp3.stat().st_size > 0 else None)
            )
            if media_src is None and omnivoice_tts.is_extended_voice_name(seg_voice):
                try:
                    fallback_edge = resolve_voice(target_code, gender)
                    ext_out = omnivoice_tts.synthesize_extended_voice(
                        voice_id=seg_voice,
                        text=text,
                        target_code=target_code,
                        out_path=tts_cache_dir / cache_key,
                        fallback_edge_voice=fallback_edge,
                    )
                    if ext_out is not None and ext_out.is_file() and ext_out.stat().st_size > 0:
                        media_src = ext_out
                except Exception as ext_exc:
                    logger.warning("[Stage2] Extended TTS (%s) failed: %s", seg_voice, ext_exc)
            if media_src is None:
                try:
                    effective_edge_voice = (
                        resolve_voice(target_code, gender)
                        if omnivoice_tts.is_extended_voice_name(seg_voice)
                        else seg_voice
                    )
                    tts_sig = inspect.signature(generate_tts)
                    tts_kwargs: Dict[str, Any] = {"voice": effective_edge_voice, "provider": "edge"}
                    if "gender" in tts_sig.parameters or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in tts_sig.parameters.values()
                    ):
                        tts_kwargs["gender"] = gender
                    generate_tts(text, str(raw_mp3), **tts_kwargs)
                    if raw_mp3.is_file() and raw_mp3.stat().st_size > 0:
                        media_src = raw_mp3
                except Exception as exc:
                    logger.warning("[Stage2] Edge-TTS unavailable (%s); trying offline SAPI fallback.", exc)
                    sapi_wav = scratch / f"sapi_{idx:04d}.wav"
                    if _synthesize_sapi_wav_fallback(text, sapi_wav, gender=gender):
                        media_src = sapi_wav

            natural_wav = scratch / f"natural_{idx:04d}.wav"
            if media_src is not None:
                raw_dur = (
                    get_audio_duration(str(media_src))
                    if media_src.suffix.casefold() == ".mp3"
                    else _wav_duration(media_src)
                )
                spoken_end = _safe_spoken_end(media_src, raw_dur) if raw_dur > 0 else 0.3

                trim_filter = (
                    "silenceremove=start_periods=1:start_duration=0.015:start_threshold=-52dB,"
                    f"atrim=0:{max(0.12, spoken_end):.4f},apad=pad_dur=0.12,aresample=48000"
                )
                _run_ffmpeg(
                    ["-i", str(media_src), "-af", trim_filter, "-ac", "2", "-c:a", "pcm_s16le", str(natural_wav)],
                    f"trim TTS piece {idx}",
                )
                nat_dur = _wav_duration(natural_wav)
            else:
                logger.warning("[Stage2] SAPI fallback also unavailable for segment %d; substituting short silence.", idx)
                _make_silence_48k(natural_wav, 0.4)
                nat_dur = _wav_duration(natural_wav)
            natural_pieces.append(str(natural_wav))
            natural_durations.append(max(0.05, nat_dur))

        stable_ratio, planned = _plan_natural_timeline(valid_segs, natural_durations, duration)

        scheduled_files: List[str] = []
        cursor = 0.0
        for idx, (piece_path, (start_t, end_t)) in enumerate(zip(natural_pieces, planned)):
            if start_t > cursor + 0.01:
                gap_wav = scratch / f"gap_{idx:04d}.wav"
                _make_silence_48k(gap_wav, start_t - cursor)
                scheduled_files.append(str(gap_wav))

            chosen_piece = piece_path
            if stable_ratio > 1.001:
                fitted_wav = scratch / f"fit_{idx:04d}.wav"
                tempo_filter = f"{_atempo_chain(stable_ratio)},aresample=48000"
                _run_ffmpeg(
                    ["-i", piece_path, "-af", tempo_filter, "-ac", "2", "-c:a", "pcm_s16le", str(fitted_wav)],
                    f"tempo adjust piece {idx}",
                )
                chosen_piece = str(fitted_wav)

            scheduled_files.append(chosen_piece)
            cursor = end_t

        if cursor < duration - 0.01:
            tail_wav = scratch / "gap_tail.wav"
            _make_silence_48k(tail_wav, duration - cursor)
            scheduled_files.append(str(tail_wav))

        concat_txt = scratch / "concat.txt"
        concat_txt.write_text(
            "".join(f"file '{Path(p).resolve().as_posix()}'\n" for p in scheduled_files),
            encoding="utf-8",
        )
        raw_concat = scratch / "voice_raw.wav"
        _run_ffmpeg(
            [
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_txt),
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(raw_concat),
            ],
            "concat voice pieces",
        )

        out_wav.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = out_wav.with_name(f".{out_wav.stem}.tmp.{os.getpid()}.{threading.get_ident()}.wav")
        try:
            _run_ffmpeg(
                [
                    "-i",
                    str(raw_concat),
                    "-af",
                    f"apad,atrim=0:{duration:.4f},aresample=48000",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(tmp_out),
                ],
                "finalize voice track",
            )
            os.replace(tmp_out, out_wav)
        finally:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _mix_voice_and_bgm(voice_wav: Path, bgm_wav: Path, out_wav: Path, duration: float) -> None:
    tmp_out = out_wav.with_name(f".{out_wav.stem}.mix.{os.getpid()}.{threading.get_ident()}.wav")
    try:
        _run_ffmpeg(
            [
                "-i",
                str(voice_wav),
                "-i",
                str(bgm_wav),
                "-filter_complex",
                f"[0:a]volume=1.0[v];[1:a]aresample=48000,volume=0.35[b];"
                f"[v][b]amix=inputs=2:duration=first:normalize=0,apad,atrim=0:{duration:.4f}[aout]",
                "-map",
                "[aout]",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(tmp_out),
            ],
            "mix voice + BGM",
        )
        os.replace(tmp_out, out_wav)
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass


def _render_dubbed_preview_mp4(source_mp4: Path, dubbed_wav: Path, out_mp4: Path, src_probe: Dict[str, Any]) -> None:
    tmp_mp4 = out_mp4.with_name(f".{out_mp4.stem}.tmp.{os.getpid()}.{threading.get_ident()}.mp4")
    can_copy_video = (
        src_probe.get("video_codec") == "h264"
        and src_probe.get("pix_fmt") == "yuv420p"
        and int(src_probe.get("width") or 0) % 2 == 0
        and int(src_probe.get("height") or 0) % 2 == 0
    )
    video_args = (
        ["-c:v", "copy"]
        if can_copy_video
        else [
            "-vf",
            "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
        ]
    )
    try:
        _run_ffmpeg(
            [
                "-i",
                str(source_mp4),
                "-i",
                str(dubbed_wav),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                *video_args,
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-shortest",
                "-movflags",
                "+faststart",
                str(tmp_mp4),
            ],
            "render dubbed preview MP4",
        )
        os.replace(tmp_mp4, out_mp4)
    finally:
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass


def synthesize_dubbed_audio(
    job_id: str,
    payload: Optional[Dict[str, Any]] = None,
    job_store: JobStore = default_job_store,
) -> Dict[str, Any]:
    """
    Execute Stage 2 Dubbing pipeline:
    1. Auto-analyze only if `asr.json` is missing.
    2. Apply any provided Manual Overrides without re-running ASR.
    3. Translate segments into `target_language` & persist `asr.json`.
    4. In `keep_bgm`, create/reuse `bgm.wav` and mix with per-speaker TTS;
       in `mute_original`, output pure TTS voice (`zero` original audio).
    5. Produce `dubbed_audio.wav` (aligned within `<= 1.0s`) and `dubbed_preview.mp4`.
    """
    job = job_store.get_job_payload(job_id)
    source_path = job_store.artifact_path(job_id, "source")
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise FileNotFoundError(f"source.mp4 not found for job {job_id}")

    req = dict(payload or {})
    existing_asr = job_store.read_artifact_json(job_id, "asr")
    if not isinstance(existing_asr, dict):
        initial_lang = str(req.get("target_language") or "vi")
        analyze_job(job_id, force=False, target_language=initial_lang, job_store=job_store)

    if any(k in req and req[k] is not None for k in ("target_language", "audio_mode", "speakers", "segments", "speaker_count")):
        asr = apply_overrides(job_id, req, job_store=job_store)
    else:
        asr = job_store.read_artifact_json(job_id, "asr") or {}

    target_code = normalize_language_code(str(asr.get("target_language") or "vi"))
    audio_mode = str(asr.get("audio_mode") or "keep_bgm")
    if audio_mode not in VALID_AUDIO_MODES:
        raise ValueError(f"Invalid audio_mode {audio_mode!r}")

    src_probe = probe_video(source_path)
    video_duration = max(0.1, float(src_probe.get("duration") or 1.0))

    translated_segments = translate_segments(
        asr.get("segments") or [],
        source_lang=str(asr.get("detected_language") or "unknown"),
        target_lang=target_code,
        force=False,
    )
    asr["segments"] = translated_segments
    asr["target_language"] = target_code
    job_store.write_artifact_json(job_id, "asr", asr)

    job_dir = job_store.job_dir(job_id)
    dubbed_audio_path = job_store.artifact_path(job_id, "dubbed_audio")
    dubbed_preview_path = job_dir / "dubbed_preview.mp4"
    tts_cache_dir = job_dir / "_tts_cache"
    voice_only_wav = job_dir / "_voice_only.wav"

    try:
        _synthesize_voice_track(
            segments=translated_segments,
            speakers=asr.get("speakers") or [],
            target_code=target_code,
            duration=video_duration,
            out_wav=voice_only_wav,
            tts_cache_dir=tts_cache_dir,
        )

        bgm_info: Optional[Dict[str, Any]] = None
        if audio_mode == "keep_bgm":
            bgm_info = stage2_audio_sep.separate_bgm_and_vocals(source_path, job_dir, force=False)
            bgm_path = Path(bgm_info["bgm_path"])
            _mix_voice_and_bgm(voice_only_wav, bgm_path, dubbed_audio_path, duration=video_duration)
        else:
            os.replace(voice_only_wav, dubbed_audio_path)
    finally:
        if voice_only_wav.is_file():
            try:
                voice_only_wav.unlink()
            except OSError:
                pass

    _render_dubbed_preview_mp4(source_path, dubbed_audio_path, dubbed_preview_path, src_probe)

    dubbed_duration = round(_wav_duration(dubbed_audio_path), 4)
    duration_drift = round(abs(dubbed_duration - video_duration), 4)

    job_store.update_job(
        job_id,
        current_stage=max(int(job.get("current_stage") or 1), 3),
        status="stage2_completed",
        config={"target_language": target_code, "audio_mode": audio_mode},
    )

    return {
        "job_id": job_id,
        "target_language": target_code,
        "audio_mode": audio_mode,
        "dubbed_audio_path": str(dubbed_audio_path),
        "dubbed_preview_path": str(dubbed_preview_path),
        "dubbed_audio_url": f"/api/jobs/{job_id}/media/dubbed_audio.wav",
        "dubbed_preview_url": f"/api/jobs/{job_id}/media/dubbed_preview.mp4",
        "bgm_path": bgm_info["bgm_path"] if bgm_info else None,
        "bgm_backend": bgm_info["backend"] if bgm_info else None,
        "source_duration": round(video_duration, 4),
        "dubbed_duration": dubbed_duration,
        "duration_drift": duration_drift,
        "asr": asr,
    }
