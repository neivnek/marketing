"""Stage 2 BGM & vocal separation with `audioread` shim, `audio-separator` ONNX, and DSP fallback."""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import threading
import types
import uuid
import wave
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import soundfile as sf
from scipy import signal

from webapp.config import get_ai_semaphore, get_settings, release_ai_memory
from webapp.media_utils import get_ffmpeg_bin, probe_video

logger = logging.getLogger(__name__)

DEFAULT_SEP_MODEL = os.getenv("AUDIO_SEPARATOR_MODEL", "Kim_Vocal_2.onnx")


def _subprocess_kwargs() -> Dict[str, Any]:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def get_audio_separator_model_dir() -> Path:
    model_dir = get_settings().ads_root / "output" / "models" / "audio-separator"
    model_dir.mkdir(parents=True, exist_ok=True)
    return model_dir


def ensure_audioread_shim() -> types.ModuleType:
    """
    Register a `soundfile`-backed `audioread` shim in `sys.modules["audioread"]`
    when `audioread` is not installed, BEFORE importing `audio_separator`.
    """
    existing = sys.modules.get("audioread")
    if existing is not None:
        return existing

    if importlib.util.find_spec("audioread") is not None:
        return importlib.import_module("audioread")

    mod = types.ModuleType("audioread")
    exc_mod = types.ModuleType("audioread.exceptions")

    class DecodeError(Exception):
        pass

    class NoBackendError(DecodeError):
        pass

    exc_mod.DecodeError = DecodeError  # type: ignore[attr-defined]
    exc_mod.NoBackendError = NoBackendError  # type: ignore[attr-defined]

    class _SoundFileAudioFile:
        def __init__(self, filename: str | Path, block_size: int = 4096) -> None:
            self._path = str(filename)
            self._block_size = block_size
            self._sf: Optional[sf.SoundFile] = None
            info = sf.info(self._path)
            self.channels = int(info.channels)
            self.samplerate = int(info.samplerate)
            self.duration = float(info.frames / info.samplerate) if info.samplerate > 0 else 0.0

        def __enter__(self) -> "_SoundFileAudioFile":
            self._sf = sf.SoundFile(self._path, mode="r")
            return self

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            self.close()

        def close(self) -> None:
            if self._sf is not None:
                try:
                    self._sf.close()
                finally:
                    self._sf = None

        def read_data(self, block_samples: int = 1024):
            if self._sf is None:
                self._sf = sf.SoundFile(self._path, mode="r")
            while True:
                data = self._sf.read(frames=block_samples, dtype="int16", always_2d=False)
                if data is None or len(data) == 0:
                    break
                yield np.asarray(data, dtype=np.int16).tobytes()

        def __iter__(self):
            return self.read_data(self._block_size)

    def audio_open(path: str | Path, backends: Any = None) -> _SoundFileAudioFile:
        return _SoundFileAudioFile(path)

    mod.DecodeError = DecodeError  # type: ignore[attr-defined]
    mod.NoBackendError = NoBackendError  # type: ignore[attr-defined]
    mod.AudioFile = _SoundFileAudioFile  # type: ignore[attr-defined]
    mod.audio_open = audio_open  # type: ignore[attr-defined]
    mod.exceptions = exc_mod  # type: ignore[attr-defined]

    sys.modules["audioread"] = mod
    sys.modules["audioread.exceptions"] = exc_mod
    return mod


def _is_valid_wav(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size <= 44:
        return False
    try:
        with wave.open(str(path), "rb") as wf:
            return wf.getnframes() > 0 and wf.getframerate() > 0
    except Exception:
        return False


def _atomic_write_wav_from_array(target: Path, samples: np.ndarray, sample_rate: int = 44100) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}.tmp.{os.getpid()}.{threading.get_ident()}.wav")
    try:
        clipped = np.clip(samples, -1.0, 1.0).astype(np.float32)
        sf.write(str(tmp), clipped, sample_rate, subtype="PCM_16", format="WAV")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _write_silent_bgm_wav(target: Path, duration_s: float, sample_rate: int = 44100) -> None:
    dur = max(0.1, float(duration_s or 1.0))
    ffmpeg = get_ffmpeg_bin()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}.silent.{os.getpid()}.{threading.get_ident()}.wav")
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"anullsrc=r={sample_rate}:cl=stereo",
        "-t",
        f"{dur:.4f}",
        "-c:a",
        "pcm_s16le",
        str(tmp),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            **_subprocess_kwargs(),
        )
        if proc.returncode != 0 or not tmp.is_file():
            raise RuntimeError(f"Failed creating silent WAV: {proc.stderr.strip()}")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _extract_44k_stereo_wav(source_video: Path, out_wav: Path) -> None:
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
        str(source_video),
        "-vn",
        "-ac",
        "2",
        "-ar",
        "44100",
        "-c:a",
        "pcm_s16le",
        str(out_wav),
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
    if proc.returncode != 0 or not out_wav.is_file():
        raise RuntimeError(f"FFmpeg 44.1kHz WAV extraction failed: {proc.stderr.strip()}")


def _dsp_fallback_separate(input_wav: Path, bgm_path: Path, vocals_path: Path) -> None:
    """
    Deterministic local SciPy vocal-attenuation fallback when ONNX model download
    or `audio-separator` inference is unavailable (e.g. offline environment).
    Separates center-channel speech band (250-3800 Hz) from stereo side & low/high BGM.
    """
    audio, sr = sf.read(str(input_wav), dtype="float32", always_2d=True)
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)

    left = audio[:, 0]
    right = audio[:, 1]
    mid = 0.5 * (left + right)
    side = 0.5 * (left - right)

    nyq = 0.5 * sr
    low_cut = min(250.0 / nyq, 0.9)
    high_cut = min(3800.0 / nyq, 0.95)
    sos_vocal = signal.butter(4, [low_cut, high_cut], btype="bandpass", output="sos")
    mid_vocal_band = signal.sosfiltfilt(sos_vocal, mid)
    mid_non_vocal = mid - mid_vocal_band

    # BGM retains stereo side, non-vocal frequency bands, and softly attenuated vocal band
    bgm_left = side + mid_non_vocal + 0.12 * mid_vocal_band
    bgm_right = -side + mid_non_vocal + 0.12 * mid_vocal_band
    bgm = np.stack([bgm_left, bgm_right], axis=1)

    vocals = np.stack([mid_vocal_band, mid_vocal_band], axis=1)

    _atomic_write_wav_from_array(bgm_path, bgm, sample_rate=sr)
    _atomic_write_wav_from_array(vocals_path, vocals, sample_rate=sr)


def _locate_stem_file(out_dir: Path, keywords: tuple[str, ...]) -> Optional[Path]:
    for p in sorted(out_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in {".wav", ".flac", ".mp3"}:
            continue
        low = p.stem.lower()
        if any(kw in low for kw in keywords):
            return p
    return None


def _run_audio_separator_inprocess(
    input_wav: Path,
    sep_out_dir: Path,
    model_dir: Path,
    model_filename: str,
) -> list[str]:
    ensure_audioread_shim()
    from audio_separator.separator import Separator

    sep = None
    try:
        sep = Separator(
            model_file_dir=str(model_dir),
            output_dir=str(sep_out_dir),
            output_format="WAV",
            sample_rate=44100,
            use_soundfile=True,
            mdx_params={
                "hop_length": 1024,
                "segment_size": 128,
                "overlap": 0.25,
                "batch_size": 1,
                "enable_denoise": False,
            },
        )
        sep.load_model(model_filename=model_filename)
        outputs = sep.separate(
            str(input_wav),
            custom_output_names={
                "Vocals": "vocals",
                "Instrumental": "bgm",
                "No Vocals": "bgm",
            },
        )
        return [str(p) for p in (outputs or [])]
    finally:
        sep = None
        release_ai_memory()


def _run_audio_separator(
    input_wav: Path,
    bgm_path: Path,
    vocals_path: Path,
    sep_out_dir: Path,
) -> None:
    model_dir = get_audio_separator_model_dir()
    sep_out_dir.mkdir(parents=True, exist_ok=True)
    ads_root = get_settings().ads_root

    # Run audio-separator (PyTorch + ONNXRuntime) in an isolated child process so
    # 100% of model/runtime memory is returned to the OS upon exit.
    child_code = (
        "import json, os, sys; from pathlib import Path; "
        "from webapp.services.stage2_audio_sep import _run_audio_separator_inprocess; "
        "res = _run_audio_separator_inprocess("
        "Path(os.environ['ADS_SEP_INPUT']), "
        "Path(os.environ['ADS_SEP_OUT']), "
        "Path(os.environ['ADS_SEP_MODEL_DIR']), "
        "os.environ['ADS_SEP_MODEL']); "
        "print('__SEP_OUT__' + json.dumps(res))"
    )
    env = dict(os.environ)
    env["ADS_SEP_INPUT"] = str(input_wav)
    env["ADS_SEP_OUT"] = str(sep_out_dir)
    env["ADS_SEP_MODEL_DIR"] = str(model_dir)
    env["ADS_SEP_MODEL"] = DEFAULT_SEP_MODEL
    env["PYTHONPATH"] = (
        f"{ads_root}{os.pathsep}{env['PYTHONPATH']}"
        if env.get("PYTHONPATH")
        else str(ads_root)
    )

    outputs: list[str] = []
    sem = get_ai_semaphore()
    with sem:
        release_ai_memory()
        proc = subprocess.run(
            [sys.executable, "-c", child_code],
            cwd=str(ads_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            **_subprocess_kwargs(),
        )
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(
                f"audio-separator subprocess failed ({proc.returncode}): {err_tail}"
            )
        for line in reversed((proc.stdout or "").splitlines()):
            if line.startswith("__SEP_OUT__"):
                import json

                outputs = json.loads(line[len("__SEP_OUT__"):])
                break

    produced_paths = [Path(p) if os.path.isabs(p) else (sep_out_dir / p) for p in (outputs or [])]
    bgm_candidate = next(
        (p for p in produced_paths if p.is_file() and any(k in p.stem.lower() for k in ("bgm", "instrumental", "no_vocals"))),
        None,
    ) or _locate_stem_file(sep_out_dir, ("bgm", "instrumental", "no_vocals"))

    vocals_candidate = next(
        (p for p in produced_paths if p.is_file() and "vocal" in p.stem.lower() and "no_vocal" not in p.stem.lower()),
        None,
    ) or _locate_stem_file(sep_out_dir, ("vocals",))

    if bgm_candidate is None or not _is_valid_wav(bgm_candidate):
        raise RuntimeError(f"audio-separator did not produce valid bgm.wav in {sep_out_dir}")

    bgm_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_bgm = bgm_path.with_name(f".bgm.tmp.{uuid.uuid4().hex}.wav")
    shutil.copy2(bgm_candidate, tmp_bgm)
    os.replace(tmp_bgm, bgm_path)

    if vocals_candidate is not None and _is_valid_wav(vocals_candidate):
        tmp_voc = vocals_path.with_name(f".vocals.tmp.{uuid.uuid4().hex}.wav")
        shutil.copy2(vocals_candidate, tmp_voc)
        os.replace(tmp_voc, vocals_path)


def separate_bgm_and_vocals(
    source_video: str | Path,
    job_dir: str | Path,
    force: bool = False,
) -> Dict[str, Any]:
    """
    Separate BGM (`bgm.wav`) and vocals (`vocals.wav`) into `job_dir`.
    Reuses valid cached `bgm.wav` when `not force`, handles silent/no-audio videos,
    and falls back to deterministic local SciPy DSP if `audio-separator` model
    download/inference fails (e.g. offline mode).
    """
    src = Path(source_video).resolve()
    jdir = Path(job_dir).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Source video not found: {src}")
    jdir.mkdir(parents=True, exist_ok=True)

    probe = probe_video(src)
    duration = float(probe.get("duration") or 0.0)
    has_audio = bool(probe.get("has_audio"))

    bgm_path = jdir / "bgm.wav"
    vocals_path = jdir / "vocals.wav"

    if not force and _is_valid_wav(bgm_path):
        return {
            "has_audio": has_audio,
            "bgm_path": str(bgm_path),
            "vocals_path": str(vocals_path) if _is_valid_wav(vocals_path) else None,
            "backend": "cached",
            "duration": duration,
        }

    if not has_audio:
        _write_silent_bgm_wav(bgm_path, duration)
        return {
            "has_audio": False,
            "bgm_path": str(bgm_path),
            "vocals_path": None,
            "backend": "silent",
            "duration": duration,
        }

    scratch_root = get_settings().scratch_tmp_dir / f"sep_{uuid.uuid4().hex[:10]}"
    scratch_root.mkdir(parents=True, exist_ok=True)
    input_wav = scratch_root / "input_44k.wav"
    sep_out_dir = scratch_root / "sep_out"

    try:
        _extract_44k_stereo_wav(src, input_wav)
        try:
            _run_audio_separator(input_wav, bgm_path, vocals_path, sep_out_dir)
            backend = "audio_separator"
        except Exception as exc:
            logger.warning(
                "[Stage2 AudioSep] audio-separator unavailable/failed (%s); using DSP fallback.",
                exc,
            )
            _dsp_fallback_separate(input_wav, bgm_path, vocals_path)
            backend = "dsp_fallback"
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)

    return {
        "has_audio": True,
        "bgm_path": str(bgm_path),
        "vocals_path": str(vocals_path) if _is_valid_wav(vocals_path) else None,
        "backend": backend,
        "duration": duration,
    }
