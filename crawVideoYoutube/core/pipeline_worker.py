"""Isolated subprocess worker for language detection and pipeline dubbing.

This module intentionally imports ONLY Python standard library modules at
top-level so `crawVideoYoutube` (and PyInstaller spec analysis) can safely
import or inspect it without requiring ML/pipeline dependencies.
"""

import argparse
import gc
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any, Dict, Optional

VIETNAMESE_ALIASES = frozenset(
    {"vietnamese", "tiếng việt", "tieng viet", "vi", "vi-vn"}
)


def _subprocess_kwargs() -> Dict[str, Any]:
    """Return Windows-safe subprocess kwargs without spawning console windows."""
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _apply_thread_caps() -> None:
    """Bound MKL/OMP/BLAS/ONNX thread pools before ML/numpy imports to prevent OOM."""
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
    os.environ.setdefault("MKL_NUM_THREADS", "2")
    os.environ.setdefault("NUMEXPR_NUM_THREADS", "2")
    os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "2")
    os.environ.setdefault("ORT_INTRA_OP_NUM_THREADS", "2")
    os.environ.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def _configure_stderr_logging() -> None:
    """Route root logging to UTF-8 stderr so stdout remains uncorrupted."""
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )


def _prepare_pipeline_env(
    pipeline_dir: str, ffmpeg_dir: Optional[str] = None
) -> str:
    """
    Isolate sys.path / sys.modules / cwd / PATH / .env for `d:\\ADS\\pipeline`.

    Removes `crawVideoYoutube` paths and relative entries (`""`, `"."`) from
    `sys.path`, prepends `pipeline_dir`, purges cached `core` modules to avoid
    top-level `core` package collisions, prepends `ffmpeg_dir` to `PATH`, routes
    logging to UTF-8 stderr, and loads `<pipeline_dir>/.env`.
    """
    _apply_thread_caps()
    resolved_pipeline = os.path.abspath(pipeline_dir)
    if not os.path.isdir(resolved_pipeline):
        raise FileNotFoundError(f"Pipeline directory not found: {resolved_pipeline}")

    worker_dir = os.path.normcase(os.path.abspath(os.path.dirname(__file__)))
    craw_root = (
        os.path.normcase(os.path.abspath(os.path.join(worker_dir, "..")))
        if os.path.basename(worker_dir) == "core"
        else None
    )
    cwd_norm = os.path.normcase(os.path.abspath(os.getcwd()))

    def _is_craw_path(entry: str) -> bool:
        if not entry or entry == ".":
            return True
        try:
            norm = os.path.normcase(os.path.abspath(entry))
        except OSError:
            return False
        if norm == worker_dir:
            return True
        if craw_root is not None and (
            norm == craw_root or norm.startswith(craw_root + os.sep)
        ):
            return True
        # Also drop cwd if cwd is crawVideoYoutube (before chdir)
        if craw_root is not None and cwd_norm == craw_root and norm == cwd_norm:
            return True
        return False

    cleaned_path = [p for p in sys.path if not _is_craw_path(p)]
    resolved_norm = os.path.normcase(resolved_pipeline)
    cleaned_path = [
        p
        for p in cleaned_path
        if os.path.normcase(os.path.abspath(p)) != resolved_norm
    ]
    sys.path[:] = [resolved_pipeline] + cleaned_path

    for mod_name in list(sys.modules):
        if mod_name == "core" or mod_name.startswith("core."):
            del sys.modules[mod_name]

    os.chdir(resolved_pipeline)

    if ffmpeg_dir:
        extra_dirs = [
            os.path.abspath(d)
            for d in str(ffmpeg_dir).split(os.pathsep)
            if d and os.path.isdir(d)
        ]
        if extra_dirs:
            existing_parts = [
                p for p in os.environ.get("PATH", "").split(os.pathsep) if p
            ]
            existing_norms = {os.path.normcase(p) for p in existing_parts}
            new_prefix = [
                d for d in extra_dirs if os.path.normcase(d) not in existing_norms
            ]
            if new_prefix:
                os.environ["PATH"] = os.pathsep.join(new_prefix + existing_parts)

    _configure_stderr_logging()

    env_file = os.path.join(resolved_pipeline, ".env")
    if os.path.isfile(env_file):
        from dotenv import load_dotenv

        load_dotenv(env_file, override=False)

    os.environ.setdefault("CONTENT_OS_TTS_TIMEOUT", "20")

    return resolved_pipeline


def _ffmpeg_decode_audio(
    input_file: Any, sampling_rate: int = 16000, split_stereo: bool = False
) -> Any:
    """
    Decode audio to 16kHz float32 PCM via ffmpeg pipe (avoids PyAV 19.0.1
    `metadata_errors` incompatibility in `faster_whisper.audio.decode_audio`).
    """
    import numpy as np

    ffmpeg_exe = shutil.which("ffmpeg") or "ffmpeg"
    channels = 2 if split_stereo else 1
    cmd = [ffmpeg_exe, "-nostdin", "-threads", "0"]

    input_bytes: Optional[bytes] = None
    if hasattr(input_file, "read"):
        input_bytes = input_file.read()
        cmd.extend(["-i", "pipe:0"])
    else:
        cmd.extend(["-i", str(input_file)])

    cmd.extend(
        [
            "-f",
            "f32le",
            "-acodec",
            "pcm_f32le",
            "-ac",
            str(channels),
            "-ar",
            str(int(sampling_rate)),
            "pipe:1",
        ]
    )

    proc = subprocess.run(
        cmd,
        input=input_bytes,
        capture_output=True,
        timeout=180,
        **_subprocess_kwargs(),
    )
    if proc.returncode != 0:
        stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"ffmpeg audio decode failed (exit {proc.returncode}): {stderr_text}"
        )

    audio = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if split_stereo:
        return audio[0::2].copy(), audio[1::2].copy()
    return audio


def _patch_faster_whisper_decode_audio() -> None:
    """Monkey-patch faster-whisper decode_audio to use _ffmpeg_decode_audio."""
    import faster_whisper
    import faster_whisper.audio
    import faster_whisper.transcribe

    faster_whisper.audio.decode_audio = _ffmpeg_decode_audio
    faster_whisper.transcribe.decode_audio = _ffmpeg_decode_audio
    faster_whisper.decode_audio = _ffmpeg_decode_audio


def _normalize_language_code(lang: Optional[str]) -> Optional[str]:
    if not lang:
        return None
    cleaned = str(lang).strip().lower()
    return cleaned or None


def _is_vietnamese_language(lang: Optional[str]) -> bool:
    norm = _normalize_language_code(lang)
    if not norm:
        return False
    return norm in VIETNAMESE_ALIASES


def detect_language_worker(
    video_path: str, model_name: Optional[str] = None
) -> Dict[str, Any]:
    """
    Detect spoken language offline using ffmpeg decode -> Silero VAD -> WhisperModel.
    """
    _apply_thread_caps()
    import numpy as np
    from faster_whisper import WhisperModel
    from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps

    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video file not found: {video_path}")

    _patch_faster_whisper_decode_audio()

    sampling_rate = 16000
    audio = _ffmpeg_decode_audio(video_path, sampling_rate=sampling_rate)
    if audio.size == 0 or float(np.max(np.abs(audio))) < 1e-6:
        return {
            "success": True,
            "language": None,
            "is_vietnamese": False,
            "has_speech": False,
            "has_audio": True,
            "confidence": 0.0,
            "reason": "silent_audio",
        }

    speech_ts = get_speech_timestamps(audio, VadOptions())
    speech_dur = sum(
        (seg["end"] - seg["start"]) / float(sampling_rate) for seg in speech_ts
    )
    if not speech_ts or speech_dur < 0.2:
        return {
            "success": True,
            "language": None,
            "is_vietnamese": False,
            "has_speech": False,
            "has_audio": True,
            "confidence": 0.0,
            "reason": "no_speech",
        }

    audio_chunks, _ = collect_chunks(audio, speech_ts, sampling_rate=sampling_rate)
    non_empty_chunks = [c for c in audio_chunks if c is not None and c.size > 0]
    if not non_empty_chunks:
        return {
            "success": True,
            "language": None,
            "is_vietnamese": False,
            "has_speech": False,
            "has_audio": True,
            "confidence": 0.0,
            "reason": "no_speech",
        }

    speech_audio = np.concatenate(non_empty_chunks, axis=0).astype(
        np.float32, copy=False
    )
    del audio, audio_chunks, non_empty_chunks
    gc.collect()
    if speech_audio.size == 0:
        return {
            "success": True,
            "language": None,
            "is_vietnamese": False,
            "has_speech": False,
            "has_audio": True,
            "confidence": 0.0,
            "reason": "no_speech",
        }

    resolved_model = (
        model_name or os.getenv("TRANSLATE_DUB_WHISPER_MODEL", "small") or "small"
    )
    candidates = []
    for cand in (resolved_model, "base", "tiny"):
        if cand and cand not in candidates:
            candidates.append(cand)

    lang = None
    prob = 0.0
    for idx, cand_name in enumerate(candidates):
        model = None
        try:
            model = WhisperModel(
                cand_name,
                device="cpu",
                compute_type="int8",
                cpu_threads=2 if cand_name == resolved_model else 1,
                num_workers=1,
                local_files_only=True,
            )
            lang, prob, _ = model.detect_language(speech_audio, vad_filter=False)
            break
        except (MemoryError, RuntimeError, FileNotFoundError, OSError) as exc:
            err_lower = str(exc).lower()
            is_oom = isinstance(exc, MemoryError) or any(
                tok in err_lower
                for tok in (
                    "mkl_malloc",
                    "failed to allocate",
                    "out of memory",
                    "bad_alloc",
                )
            )
            is_missing_cache = isinstance(exc, (FileNotFoundError, OSError)) or any(
                tok in err_lower
                for tok in (
                    "local_files_only",
                    "localentrynotfound",
                    "not found",
                    "no such file",
                    "cannot find",
                )
            )
            if (is_oom or is_missing_cache) and idx + 1 < len(candidates):
                logging.getLogger(__name__).warning(
                    "WhisperModel(%r) failed (%s); falling back to %r.",
                    cand_name,
                    exc,
                    candidates[idx + 1],
                )
                continue
            raise
        finally:
            if model is not None:
                del model
            gc.collect()

    lang_norm = _normalize_language_code(lang)
    is_vi = _is_vietnamese_language(lang_norm)

    return {
        "success": True,
        "language": lang_norm,
        "is_vietnamese": is_vi,
        "has_speech": True,
        "has_audio": True,
        "confidence": float(prob or 0.0),
        "reason": "speech_detected",
    }


def translate_dub_worker(
    video_path: str,
    output_dir: str,
    temp_dir: Optional[str] = None,
    source_language: str = "auto",
    target_language: str = "vietnamese",
    tts_provider: str = "edge",
) -> Dict[str, Any]:
    """
    Execute existing `pipeline` translate_dub_pipeline directly in isolated env.
    """
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video file not found: {video_path}")

    _patch_faster_whisper_decode_audio()

    from core.config import TranslateDubInputs
    import modes.translate_dub.translate_dub_pipeline as td_pipeline

    os.makedirs(output_dir, exist_ok=True)
    managed_tmp: Optional[tempfile.TemporaryDirectory] = None
    try:
        if temp_dir:
            os.makedirs(temp_dir, exist_ok=True)
            resolved_temp = temp_dir
        else:
            managed_tmp = tempfile.TemporaryDirectory(prefix="pipeline_worker_")
            resolved_temp = managed_tmp.name

        inputs = TranslateDubInputs(
            source_video_path=os.path.abspath(video_path),
            source_language=source_language or "auto",
            target_language=target_language or "vietnamese",
            tts_provider=tts_provider or "edge",
        )
        try:
            final_path = td_pipeline.run_translate_dub_pipeline(
                inputs,
                output_dir=os.path.abspath(output_dir),
                temp_dir=os.path.abspath(resolved_temp),
            )
        except RuntimeError as exc:
            if (
                (tts_provider or "edge") == "edge"
                and "Edge TTS" in str(exc)
                and os.getenv("GEMINI_API_KEY", "").strip()
                and os.getenv("TUBECRAWLER_DISABLE_GEMINI_TTS_FALLBACK") != "1"
            ):
                logging.getLogger(__name__).warning(
                    "Edge TTS failed (%s); falling back once to gemini TTS with cached analysis.",
                    exc,
                )
                fallback_inputs = TranslateDubInputs(
                    source_video_path=os.path.abspath(video_path),
                    source_language=source_language or "auto",
                    target_language=target_language or "vietnamese",
                    tts_provider="gemini",
                )
                orig_build_voice_timeline = td_pipeline._build_voice_timeline
                gemini_failure: Optional[BaseException] = None

                def _guarded_build_voice_timeline(*args: Any, **kwargs: Any) -> Any:
                    nonlocal gemini_failure
                    provider = kwargs.get("tts_provider")
                    if provider is None and len(args) >= 8:
                        provider = args[7]
                    if str(provider or "").strip().lower() == "edge":
                        if gemini_failure is not None:
                            raise RuntimeError(
                                f"Gemini TTS fallback failed: {gemini_failure} "
                                "(nested Edge TTS fallback blocked)"
                            ) from gemini_failure
                        raise RuntimeError(
                            "Nested Edge TTS fallback blocked during Gemini TTS fallback."
                        )
                    try:
                        return orig_build_voice_timeline(*args, **kwargs)
                    except Exception as inner_exc:
                        gemini_failure = inner_exc
                        raise

                td_pipeline._build_voice_timeline = _guarded_build_voice_timeline
                try:
                    final_path = td_pipeline.run_translate_dub_pipeline(
                        fallback_inputs,
                        output_dir=os.path.abspath(output_dir),
                        temp_dir=os.path.abspath(resolved_temp),
                    )
                except Exception as fallback_exc:
                    if gemini_failure is not None and str(gemini_failure) not in str(
                        fallback_exc
                    ):
                        raise RuntimeError(
                            f"Gemini TTS fallback failed: {gemini_failure}"
                        ) from gemini_failure
                    raise
                finally:
                    td_pipeline._build_voice_timeline = orig_build_voice_timeline
            else:
                raise
        final_abs = os.path.abspath(final_path)

        metadata_path = str(Path(final_abs).with_suffix(".json"))
        detected_language = None
        actual_tts_provider = tts_provider or "edge"
        if os.path.isfile(metadata_path):
            try:
                meta = json.loads(Path(metadata_path).read_text(encoding="utf-8"))
                detected_language = meta.get("detected_language")
                actual_tts_provider = meta.get("tts_provider", actual_tts_provider)
            except (OSError, json.JSONDecodeError):
                pass
        else:
            metadata_path = None

        return {
            "success": True,
            "final_video_path": final_abs,
            "metadata_path": metadata_path,
            "detected_language": detected_language,
            "tts_provider": actual_tts_provider,
        }
    finally:
        if managed_tmp is not None:
            managed_tmp.cleanup()


def auto_dub_mask_worker(
    video_path: str,
    output_dir: str,
    temp_dir: Optional[str] = None,
    video_id: Optional[str] = None,
    voice: str = "vi-VN-HoaiMyNeural",
    mask_style: str = "blur",
    model_name: Optional[str] = None,
    emit_stdout_progress: bool = False,
) -> Dict[str, Any]:
    """Execute `pipeline` auto_dub_mask_pipeline directly in isolated env."""
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video file not found: {video_path}")

    _patch_faster_whisper_decode_audio()

    from modes.auto_dub_mask.auto_dub_mask_pipeline import run_auto_dub_mask_pipeline

    os.makedirs(output_dir, exist_ok=True)
    managed_tmp: Optional[tempfile.TemporaryDirectory] = None
    try:
        if temp_dir:
            os.makedirs(temp_dir, exist_ok=True)
            resolved_temp = temp_dir
        else:
            managed_tmp = tempfile.TemporaryDirectory(prefix="auto_dub_mask_worker_")
            resolved_temp = managed_tmp.name

        def _on_progress(ev: Dict[str, Any]) -> None:
            if emit_stdout_progress:
                try:
                    sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
                except Exception:
                    pass

        res = run_auto_dub_mask_pipeline(
            source_video_path=os.path.abspath(video_path),
            output_dir=os.path.abspath(output_dir),
            temp_dir=os.path.abspath(resolved_temp),
            video_id=video_id,
            voice=voice or "vi-VN-HoaiMyNeural",
            mask_style=mask_style or "blur",
            whisper_model=model_name,
            progress_callback=_on_progress if emit_stdout_progress else None,
        )

        return {
            "success": True,
            "final_video_path": res["final_video_path"],
            "metadata_path": res.get("metadata_path"),
            "detected_language": res.get("detected_language"),
            "transcript_source": res.get("transcript_source"),
            "translation_source": res.get("translation_source"),
            "voice": res.get("voice"),
            "mask_style": res.get("mask_style"),
            "segment_count": res.get("segment_count", 0),
        }
    finally:
        if managed_tmp is not None:
            managed_tmp.cleanup()


def _write_result(result_file: Optional[str], payload: Dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False)
    if result_file:
        Path(result_file).parent.mkdir(parents=True, exist_ok=True)
        Path(result_file).write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded + "\n")
        sys.stdout.flush()


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Isolated worker for TubeCrawlerPro -> pipeline bridge."
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=["detect_language", "translate_dub", "auto_dub_mask"],
    )
    parser.add_argument("--pipeline-dir", required=True)
    parser.add_argument("--video-path", required=True)
    parser.add_argument("--ffmpeg-dir", default=None)
    parser.add_argument("--result-file", default=None)
    parser.add_argument("--model-name", default=None)
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--temp-dir", default=None)
    parser.add_argument("--source-language", default="auto")
    parser.add_argument("--target-language", default="vietnamese")
    parser.add_argument("--tts-provider", default="edge")
    parser.add_argument("--video-id", default=None)
    parser.add_argument("--voice", default="vi-VN-HoaiMyNeural")
    parser.add_argument("--mask-style", default="blur")

    args = parser.parse_args(argv)

    try:
        _apply_thread_caps()
        _prepare_pipeline_env(args.pipeline_dir, ffmpeg_dir=args.ffmpeg_dir)
        if args.mode == "detect_language":
            result = detect_language_worker(
                args.video_path, model_name=args.model_name
            )
        elif args.mode == "translate_dub":
            out_dir = args.output_dir or os.path.dirname(
                os.path.abspath(args.video_path)
            )
            result = translate_dub_worker(
                video_path=args.video_path,
                output_dir=out_dir,
                temp_dir=args.temp_dir,
                source_language=args.source_language,
                target_language=args.target_language,
                tts_provider=args.tts_provider,
            )
        elif args.mode == "auto_dub_mask":
            out_dir = args.output_dir or os.path.dirname(
                os.path.abspath(args.video_path)
            )
            result = auto_dub_mask_worker(
                video_path=args.video_path,
                output_dir=out_dir,
                temp_dir=args.temp_dir,
                video_id=args.video_id,
                voice=args.voice,
                mask_style=args.mask_style,
                model_name=args.model_name,
                emit_stdout_progress=bool(args.result_file),
            )
        else:
            raise ValueError(f"Unsupported mode: {args.mode}")

        _write_result(args.result_file, result)
        return 0
    except Exception as exc:
        err_payload = {
            "success": False,
            "error": str(exc),
            "error_type": type(exc).__name__,
            "traceback": traceback.format_exc(),
        }
        try:
            _write_result(args.result_file, err_payload)
        except Exception:
            pass
        sys.stderr.write(f"[pipeline_worker] {type(exc).__name__}: {exc}\n")
        sys.stderr.write(err_payload["traceback"] + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
