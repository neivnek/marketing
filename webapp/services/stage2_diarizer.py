"""Stage 2 audio extraction, local ASR (`faster-whisper`), pause splitting, and tokenless diarization."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import librosa
import numpy as np
import soundfile as sf
from scipy import signal
from sklearn.cluster import AgglomerativeClustering
from sklearn.metrics import silhouette_score

from webapp.config import ensure_pipeline_sys_path, get_ai_semaphore, get_settings, release_ai_memory
from webapp.media_utils import get_ffmpeg_bin, probe_video

ensure_pipeline_sys_path()
from core.language_resolver import resolve_voice, try_normalize_language_code  # noqa: E402

logger = logging.getLogger(__name__)

F0_GENDER_THRESHOLD_HZ = 165.0
SILENT_RMS_THRESHOLD = 1e-4


def _subprocess_kwargs() -> Dict[str, Any]:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def extract_16k_wav(source_video: str | Path, out_wav: str | Path) -> bool:
    """
    Extract a 16 kHz mono PCM WAV from `source_video` via FFmpeg.
    Returns `False` if the video has no audio stream.
    """
    src = Path(source_video).resolve()
    dst = Path(out_wav).resolve()
    probe = probe_video(src)
    if not probe.get("has_audio"):
        return False

    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = get_ffmpeg_bin()
    threads = os.getenv("CONTENT_OS_FFMPEG_THREADS", "2")
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        str(threads),
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(dst),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        **_subprocess_kwargs(),
    )
    if proc.returncode != 0 or not dst.is_file():
        raise RuntimeError(f"FFmpeg 16kHz extraction failed: {proc.stderr.strip()}")
    return True


def _extract_youtube_id(source_meta: Dict[str, Any]) -> Optional[str]:
    if not isinstance(source_meta, dict):
        return None
    raw_id = str(source_meta.get("id") or "").strip()
    url = str(source_meta.get("url") or source_meta.get("webpage_url") or "").strip()
    for candidate in (url, raw_id):
        m = re.search(r"(?:v=|shorts/|youtu\.be/)([A-Za-z0-9_-]{11})", candidate)
        if m:
            return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", raw_id) and source_meta.get("source") == "youtube":
        return raw_id
    return None


def _try_youtube_transcript(source_meta: Dict[str, Any]) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
    video_id = _extract_youtube_id(source_meta)
    if not video_id:
        return None
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        ytt = YouTubeTranscriptApi()
        transcript_list = ytt.list(video_id)
        chosen = None
        for t in transcript_list:
            chosen = t
            break
        if chosen is None:
            return None
        fetched = chosen.fetch()
        segments: List[Dict[str, Any]] = []
        for idx, item in enumerate(fetched):
            text = str(getattr(item, "text", None) or (item.get("text") if isinstance(item, dict) else "") or "").strip()
            if not text:
                continue
            start = float(getattr(item, "start", None) or (item.get("start") if isinstance(item, dict) else 0.0) or 0.0)
            dur = float(getattr(item, "duration", None) or (item.get("duration") if isinstance(item, dict) else 1.5) or 1.5)
            segments.append({
                "id": len(segments),
                "start": round(start, 3),
                "end": round(start + max(0.2, dur), 3),
                "original": text,
            })
        if segments:
            lang = getattr(chosen, "language_code", "unknown") or "unknown"
            norm = try_normalize_language_code(lang) or lang
            return norm, segments
    except Exception as exc:
        logger.debug("[Stage2 Diarizer] youtube-transcript-api unavailable: %s", exc)
    return None


def _split_text_proportionally(text: str, left_dur: float, right_dur: float) -> Tuple[str, str]:
    words = text.split()
    if len(words) <= 1:
        return text, ""
    total = max(0.01, left_dur + right_dur)
    split_idx = max(1, min(len(words) - 1, round(len(words) * (left_dur / total))))
    return " ".join(words[:split_idx]).strip(), " ".join(words[split_idx:]).strip()


def _split_segment_by_energy(
    seg: Dict[str, Any],
    y: np.ndarray,
    sr: int,
    min_gap_s: float = 0.35,
) -> List[Dict[str, Any]]:
    start = float(seg["start"])
    end = float(seg["end"])
    text = str(seg.get("original") or "").strip()
    if not text or (end - start) < 1.8:
        return [seg]

    i0 = max(0, int(start * sr))
    i1 = min(len(y), int(end * sr))
    chunk = y[i0:i1]
    if len(chunk) < int(1.5 * sr):
        return [seg]

    # Bandpass to human speech frequencies (250-3800 Hz) so low/mid BGM sines don't hide speech gaps
    nyq = 0.5 * sr
    sos = signal.butter(3, [250.0 / nyq, min(3800.0 / nyq, 0.95)], btype="bandpass", output="sos")
    speech_band = signal.sosfiltfilt(sos, chunk)

    hop = int(0.02 * sr)  # 20ms
    win = int(0.04 * sr)  # 40ms
    n_frames = max(1, (len(speech_band) - win) // hop + 1)
    if n_frames < 20:
        return [seg]

    rms = np.array([
        float(np.sqrt(np.mean(speech_band[k * hop : k * hop + win] ** 2)))
        for k in range(n_frames)
    ])
    p90 = float(np.percentile(rms, 90))
    if p90 <= 1e-4:
        return [seg]

    valley_thresh = 0.20 * p90
    low_mask = rms < valley_thresh

    min_gap_frames = max(1, int(np.ceil(min_gap_s / 0.02)))
    min_side_frames = int(0.35 / 0.02)

    best_span: Optional[Tuple[int, int]] = None
    best_len = 0
    run_start: Optional[int] = None
    for idx, is_low in enumerate(low_mask):
        if is_low and run_start is None:
            run_start = idx
        elif not is_low and run_start is not None:
            run_len = idx - run_start
            if (
                run_len >= min_gap_frames
                and run_start >= min_side_frames
                and (n_frames - idx) >= min_side_frames
                and run_len > best_len
            ):
                best_len = run_len
                best_span = (run_start, idx)
            run_start = None

    if best_span is None:
        return [seg]

    mid_frame = (best_span[0] + best_span[1]) / 2.0
    split_t = round(start + mid_frame * 0.02, 3)
    if split_t <= start + 0.3 or split_t >= end - 0.3:
        return [seg]

    left_text, right_text = _split_text_proportionally(text, split_t - start, end - split_t)
    if not left_text or not right_text:
        return [seg]

    left_seg = {"start": round(start, 3), "end": split_t, "original": left_text}
    right_seg = {"start": split_t, "end": round(end, 3), "original": right_text}
    return [left_seg, right_seg]


def split_segments_on_pauses(
    raw_segments: List[Dict[str, Any]],
    y: np.ndarray,
    sr: int = 16000,
    min_gap_s: float = 0.35,
) -> List[Dict[str, Any]]:
    """
    Split multi-turn ASR segments whenever internal word-timestamp gaps >= `min_gap_s`
    or speech-band energy valleys >= `min_gap_s` separate distinct turns.
    """
    out: List[Dict[str, Any]] = []
    for seg in raw_segments:
        words = seg.get("words") or []
        if len(words) >= 2:
            groups: List[List[Dict[str, Any]]] = [[words[0]]]
            for w in words[1:]:
                prev_end = float(groups[-1][-1]["end"])
                cur_start = float(w["start"])
                if cur_start - prev_end >= min_gap_s:
                    groups.append([w])
                else:
                    groups[-1].append(w)
            if len(groups) > 1:
                for grp in groups:
                    grp_text = "".join(str(w.get("word", "")) for w in grp).strip()
                    if not grp_text:
                        continue
                    out.append({
                        "start": round(float(grp[0]["start"]), 3),
                        "end": round(float(grp[-1]["end"]), 3),
                        "original": grp_text,
                    })
                continue

        # Fallback: inspect speech-band energy valley inside segment
        clean_seg = {
            "start": round(float(seg["start"]), 3),
            "end": round(float(seg["end"]), 3),
            "original": str(seg.get("original") or "").strip(),
        }
        out.extend(_split_segment_by_energy(clean_seg, y, sr, min_gap_s=min_gap_s))

    final: List[Dict[str, Any]] = []
    for idx, seg in enumerate(out):
        text = str(seg.get("original") or "").strip()
        if not text:
            continue
        start = round(float(seg["start"]), 3)
        end = round(max(start + 0.1, float(seg["end"])), 3)
        final.append({
            "id": len(final),
            "start": start,
            "end": end,
            "original": text,
        })
    return final


def _run_faster_whisper(
    audio_16k: Path,
    audio_array: Optional[np.ndarray] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    from faster_whisper import WhisperModel

    requested_model = get_settings().whisper_model or "small"
    candidate_models = [requested_model]
    for fallback_name in ("base", "tiny"):
        if fallback_name not in candidate_models:
            candidate_models.append(fallback_name)

    if audio_array is not None:
        whisper_input: Any = np.ascontiguousarray(audio_array, dtype=np.float32)
    else:
        y_loaded, sr_loaded = sf.read(str(audio_16k), dtype="float32")
        if y_loaded.ndim > 1:
            y_loaded = np.mean(y_loaded, axis=1)
        if int(sr_loaded) != 16000 and len(y_loaded) > 0:
            y_loaded = librosa.resample(y_loaded, orig_sr=int(sr_loaded), target_sr=16000)
        whisper_input = np.ascontiguousarray(y_loaded, dtype=np.float32)

    sem = get_ai_semaphore()
    with sem:
        for model_name in candidate_models:
            model = None
            try:
                model = WhisperModel(
                    model_name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=2,
                    num_workers=1,
                )
                for vad_flag in (True, False):
                    segments_iter, info = model.transcribe(
                        whisper_input,
                        word_timestamps=True,
                        vad_filter=vad_flag,
                    )
                    collected: List[Dict[str, Any]] = []
                    for s in segments_iter:
                        txt = str(getattr(s, "text", "") or "").strip()
                        if not txt:
                            continue
                        words_list = []
                        for w in (getattr(s, "words", None) or []):
                            w_txt = str(getattr(w, "word", "") or "")
                            if w_txt:
                                words_list.append({
                                    "start": float(w.start),
                                    "end": float(w.end),
                                    "word": w_txt,
                                })
                        collected.append({
                            "start": float(s.start),
                            "end": float(s.end),
                            "original": txt,
                            "words": words_list,
                        })
                    if collected:
                        det_lang = getattr(info, "language", None) or "unknown"
                        norm_lang = try_normalize_language_code(det_lang) or det_lang
                        return norm_lang, collected
                return "unknown", []
            except MemoryError:
                logger.warning("[Stage2 Diarizer] MemoryError with Whisper '%s'; trying smaller model.", model_name)
            except OSError as exc:
                logger.warning("[Stage2 Diarizer] OSError with Whisper '%s' (%s); trying smaller model.", model_name, exc)
            except RuntimeError as exc:
                msg = str(exc).lower()
                if any(k in msg for k in ("mkl_malloc", "out of memory", "failed to allocate", "bad_alloc")):
                    logger.warning("[Stage2 Diarizer] OOM with Whisper '%s'; trying smaller model.", model_name)
                else:
                    raise
            finally:
                model = None
                release_ai_memory()
    return "unknown", []


def transcribe_audio(
    audio_16k: str | Path,
    source_meta: Optional[Dict[str, Any]] = None,
    duration: float = 0.0,
) -> Tuple[str, str, List[Dict[str, Any]]]:
    """
    Run local ASR on 16 kHz mono WAV:
    - Detects silent audio -> `("unknown", "silent", [])`
    - Runs `faster-whisper` (`vad_filter=True` -> retry `vad_filter=False`)
    - Splits multi-turn segments at internal pauses (`>= 0.35s`)
    - Falls back to `youtube-transcript-api` or metadata title if Whisper returns empty.
    """
    wav_path = Path(audio_16k).resolve()
    y, sr = sf.read(str(wav_path), dtype="float32")
    if y.ndim > 1:
        y = np.mean(y, axis=1)

    rms = float(np.sqrt(np.mean(y ** 2))) if len(y) > 0 else 0.0
    if len(y) == 0 or rms < SILENT_RMS_THRESHOLD:
        return "unknown", "silent", []

    if int(sr) != 16000 and len(y) > 0:
        y = librosa.resample(y, orig_sr=int(sr), target_sr=16000)
        sr = 16000

    det_lang, raw_segments = _run_faster_whisper(wav_path, audio_array=y)
    if raw_segments:
        split_segs = split_segments_on_pauses(raw_segments, y, sr=int(sr), min_gap_s=0.35)
        if split_segs:
            return det_lang, "faster_whisper", split_segs

    meta = source_meta or {}
    yt_res = _try_youtube_transcript(meta)
    if yt_res is not None:
        yt_lang, yt_segs = yt_res
        return yt_lang, "youtube_transcript", yt_segs

    title = str(meta.get("title") or "").strip()
    if title:
        seg_dur = max(1.0, float(duration or (len(y) / max(1, sr))))
        return "unknown", "metadata_fallback", [
            {"id": 0, "start": 0.0, "end": round(seg_dur, 3), "original": title}
        ]

    return "unknown", "empty", []


def _estimate_segment_features(y_seg: np.ndarray, sr: int) -> Tuple[float, np.ndarray]:
    """
    Compute voiced median F0 (Hz) and L2-normalized speaker embedding
    (`MFCC(13) mean + std + delta_mfcc mean + scaled log_f0`).
    """
    min_samples = max(1024, int(0.08 * sr))
    if len(y_seg) < min_samples:
        pad = np.zeros(min_samples - len(y_seg), dtype=np.float32)
        y_seg = np.concatenate([y_seg, pad])

    frame_length = 1024
    hop_length = 160

    rms = librosa.feature.rms(y=y_seg, frame_length=frame_length, hop_length=hop_length)[0]
    flatness = librosa.feature.spectral_flatness(y=y_seg, n_fft=frame_length, hop_length=hop_length)[0]
    f0 = librosa.yin(
        y_seg,
        fmin=65.0,
        fmax=360.0,
        sr=sr,
        frame_length=frame_length,
        hop_length=hop_length,
    )

    n = min(len(rms), len(flatness), len(f0))
    rms = rms[:n]
    flatness = flatness[:n]
    f0 = f0[:n]

    p90_rms = float(np.percentile(rms, 90)) if n > 0 else 0.0
    voiced_mask = (
        (rms > max(0.012, 0.30 * p90_rms))
        & (f0 > 68.0)
        & (f0 < 350.0)
        & (flatness < 0.45)
    )
    if int(np.sum(voiced_mask)) < 3:
        voiced_mask = (rms > max(0.005, 0.18 * float(np.max(rms) if n else 0.0))) & (f0 > 68.0) & (f0 < 350.0)

    voiced_f0 = f0[voiced_mask]
    f0_median = float(np.median(voiced_f0)) if len(voiced_f0) > 0 else 150.0

    mfcc = librosa.feature.mfcc(y=y_seg, sr=sr, n_mfcc=13, n_fft=frame_length, hop_length=hop_length)
    m_len = min(mfcc.shape[1], n)
    mfcc = mfcc[:, :m_len]
    active_cols = voiced_mask[:m_len]
    if int(np.sum(active_cols)) >= 3:
        mfcc_use = mfcc[:, active_cols]
    else:
        mfcc_use = mfcc

    mfcc_mean = np.mean(mfcc_use, axis=1)
    mfcc_std = np.std(mfcc_use, axis=1)
    if mfcc_use.shape[1] >= 3:
        delta = librosa.feature.delta(mfcc_use, width=min(5, mfcc_use.shape[1] | 1))
        delta_mean = np.mean(delta, axis=1)
    else:
        delta_mean = np.zeros(13, dtype=np.float32)

    log_f0_feat = np.array([(np.log2(max(50.0, f0_median) / 165.0)) * 12.0], dtype=np.float32)
    vec = np.concatenate([mfcc_mean, mfcc_std, delta_mean, log_f0_feat]).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec = vec / norm
    return f0_median, vec


def _cosine_dist(a: np.ndarray, b: np.ndarray) -> float:
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom <= 1e-8:
        return 0.0
    return float(1.0 - np.dot(a, b) / denom)


def diarize_and_classify_gender(
    audio_path: str | Path,
    segments: List[Dict[str, Any]],
    target_language: str = "vi",
) -> Tuple[int, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Tokenless local multi-speaker diarization + F0 gender classification (`165 Hz` threshold).
    Returns `(speaker_count, speakers, updated_segments)`.
    """
    if not segments:
        return 0, [], []

    y, sr = sf.read(str(Path(audio_path).resolve()), dtype="float32")
    if y.ndim > 1:
        y = np.mean(y, axis=1)

    if len(y) > 32 and sr > 200:
        sos_hp = signal.butter(4, 70.0 / (0.5 * sr), btype="highpass", output="sos")
        y = signal.sosfiltfilt(sos_hp, y)

    f0_values: List[float] = []
    embeddings: List[np.ndarray] = []

    for seg in segments:
        i0 = max(0, int(float(seg["start"]) * sr))
        i1 = min(len(y), int(float(seg["end"]) * sr))
        y_seg = y[i0:i1]
        f0_med, emb = _estimate_segment_features(y_seg, int(sr))
        f0_values.append(f0_med)
        embeddings.append(emb)

    n_segs = len(segments)
    emb_mat = np.vstack(embeddings)
    seg_genders = ["male" if f < F0_GENDER_THRESHOLD_HZ else "female" for f in f0_values]

    labels = np.zeros(n_segs, dtype=int)
    if n_segs == 2:
        dist = _cosine_dist(emb_mat[0], emb_mat[1])
        f0_diff = abs(f0_values[0] - f0_values[1])
        if (seg_genders[0] != seg_genders[1] and f0_diff >= 35.0) or (f0_diff >= 55.0) or (dist >= 0.16):
            labels = np.array([0, 1], dtype=int)
    elif n_segs >= 3:
        best_labels: Optional[np.ndarray] = None
        best_score = -1.0
        max_k = min(4, n_segs)
        for k in range(2, max_k + 1):
            try:
                clustering = AgglomerativeClustering(n_clusters=k, metric="cosine", linkage="average")
                cand = clustering.fit_predict(emb_mat)
            except Exception:
                continue

            unique_c = np.unique(cand)
            if len(unique_c) < 2:
                continue

            centroids = [np.mean(emb_mat[cand == c], axis=0) for c in unique_c]
            cluster_f0s = [float(np.median([f0_values[idx] for idx in range(n_segs) if cand[idx] == c])) for c in unique_c]
            cluster_genders = ["male" if cf < F0_GENDER_THRESHOLD_HZ else "female" for cf in cluster_f0s]

            max_c_dist = max(
                _cosine_dist(centroids[i], centroids[j])
                for i in range(len(centroids))
                for j in range(i + 1, len(centroids))
            )
            max_f0_gap = max(
                abs(cluster_f0s[i] - cluster_f0s[j])
                for i in range(len(cluster_f0s))
                for j in range(i + 1, len(cluster_f0s))
            )
            distinct_gender = len(set(cluster_genders)) >= 2

            sil = -1.0
            if k < n_segs:
                try:
                    sil = float(silhouette_score(emb_mat, cand, metric="cosine"))
                except Exception:
                    sil = -1.0

            accepted = (
                (sil >= 0.22 and max_c_dist >= 0.12)
                or (distinct_gender and max_f0_gap >= 40.0 and (max_c_dist >= 0.04 or sil >= 0.22))
                or (k == n_segs and max_c_dist >= 0.25)
            )
            score = sil if sil >= 0 else (max_c_dist + (0.2 if distinct_gender else 0.0))
            if accepted and score > best_score:
                best_score = score
                best_labels = cand

        if best_labels is not None:
            labels = best_labels

    # Renumber speaker_id 1..K in order of first appearance
    remap: Dict[int, int] = {}
    ordered_ids: List[int] = []
    for raw_lbl in labels.tolist():
        if raw_lbl not in remap:
            remap[raw_lbl] = len(remap) + 1
        ordered_ids.append(remap[raw_lbl])

    speaker_ids_unique = sorted(set(ordered_ids))
    speaker_gender_map: Dict[int, str] = {}
    speakers: List[Dict[str, Any]] = []
    for sid in speaker_ids_unique:
        sid_f0s = [f0_values[i] for i, assigned in enumerate(ordered_ids) if assigned == sid]
        med_f0 = float(np.median(sid_f0s)) if sid_f0s else 150.0
        det_gender = "male" if med_f0 < F0_GENDER_THRESHOLD_HZ else "female"
        speaker_gender_map[sid] = det_gender
        speakers.append({
            "speaker_id": sid,
            "detected_gender": det_gender,
            "gender": det_gender,
            "voice": resolve_voice(target_language, det_gender),
        })

    updated_segments: List[Dict[str, Any]] = []
    for idx, seg in enumerate(segments):
        sid = ordered_ids[idx]
        gender = speaker_gender_map[sid]
        updated_segments.append({
            "id": int(seg.get("id", idx)),
            "start": round(float(seg["start"]), 3),
            "end": round(float(seg["end"]), 3),
            "speaker_id": sid,
            "speaker_gender": gender,
            "original": str(seg.get("original") or "").strip(),
            "translated": str(seg.get("translated") or ""),
        })

    return len(speakers), speakers, updated_segments
