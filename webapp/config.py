"""Runtime configuration, thread/RAM guards, .env loading, and namespace isolation."""

from __future__ import annotations

import gc
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Thread and RAM guards MUST be set before importing numpy/scipy/onnxruntime/ctranslate2.
os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "2")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "2")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "2")
os.environ.setdefault("ORT_INTRA_OP_NUM_THREADS", "2")
os.environ.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("CONTENT_OS_FFMPEG_THREADS", "2")
os.environ.setdefault("CONTENT_OS_TTS_TIMEOUT", "20")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

from dotenv import load_dotenv

WEBAPP_DIR = Path(__file__).resolve().parent
ADS_ROOT = WEBAPP_DIR.parent
PIPELINE_DIR = ADS_ROOT / "pipeline"
CRAW_DIR = ADS_ROOT / "crawVideoYoutube"
OPENCUT_DIR = ADS_ROOT / "OpenCut"
ROOT_ENV_PATH = ADS_ROOT / ".env"
PIPELINE_ENV_PATH = PIPELINE_DIR / ".env"
OUTPUT_ROOT = ADS_ROOT / "output"
JOBS_DIR = Path(os.getenv("WEB_STUDIO_JOBS_DIR", str(OUTPUT_ROOT / "jobs"))).resolve()
SCRATCH_TMP_DIR = Path(os.getenv("WEB_STUDIO_TMP_DIR", str(OUTPUT_ROOT / "_tmp"))).resolve()

APP_VERSION = "1.0.0"
WEB_STUDIO_HOST = os.getenv("WEB_STUDIO_HOST", "127.0.0.1")
WEB_STUDIO_PORT = int(os.getenv("WEB_STUDIO_PORT", "8000"))
OPENCUT_BASE_URL = os.getenv("OPENCUT_BASE_URL", "http://localhost:3000").rstrip("/")
OPENCUT_HEALTH_URL = os.getenv("OPENCUT_HEALTH_URL", "http://127.0.0.1:3000/api/health")

MAX_DURATION_SEC = 60.0
DURATION_TOLERANCE_SEC = 0.08
ASPECT_TOLERANCE = 0.12
WHISPER_MODEL = os.getenv("TRANSLATE_DUB_WHISPER_MODEL", "small")
AI_CONCURRENCY_LIMIT = 1

_AI_SEMAPHORE = threading.BoundedSemaphore(AI_CONCURRENCY_LIMIT)


def load_env_files() -> None:
    """Load non-empty root .env and pipeline/.env without overriding explicit env vars."""
    if ROOT_ENV_PATH.is_file():
        try:
            if ROOT_ENV_PATH.stat().st_size > 0:
                load_dotenv(ROOT_ENV_PATH, override=False)
        except OSError:
            pass
    if PIPELINE_ENV_PATH.is_file():
        load_dotenv(PIPELINE_ENV_PATH, override=False)


load_env_files()


@dataclass(frozen=True)
class Settings:
    app_version: str = APP_VERSION
    host: str = WEB_STUDIO_HOST
    port: int = WEB_STUDIO_PORT
    opencut_url: str = OPENCUT_BASE_URL
    opencut_health_url: str = OPENCUT_HEALTH_URL
    ads_root: Path = ADS_ROOT
    pipeline_dir: Path = PIPELINE_DIR
    craw_dir: Path = CRAW_DIR
    opencut_dir: Path = OPENCUT_DIR
    jobs_dir: Path = JOBS_DIR
    scratch_tmp_dir: Path = SCRATCH_TMP_DIR
    max_duration_sec: float = MAX_DURATION_SEC
    duration_tolerance_sec: float = DURATION_TOLERANCE_SEC
    aspect_tolerance: float = ASPECT_TOLERANCE
    whisper_model: str = WHISPER_MODEL
    ai_concurrency_limit: int = AI_CONCURRENCY_LIMIT


def get_settings() -> Settings:
    """Return current settings reflecting dynamic env overrides where relevant."""
    jobs_override = os.getenv("WEB_STUDIO_JOBS_DIR")
    tmp_override = os.getenv("WEB_STUDIO_TMP_DIR")
    return Settings(
        host=os.getenv("WEB_STUDIO_HOST", WEB_STUDIO_HOST),
        port=int(os.getenv("WEB_STUDIO_PORT", str(WEB_STUDIO_PORT))),
        opencut_url=os.getenv("OPENCUT_BASE_URL", OPENCUT_BASE_URL).rstrip("/"),
        opencut_health_url=os.getenv("OPENCUT_HEALTH_URL", OPENCUT_HEALTH_URL),
        jobs_dir=Path(jobs_override).resolve() if jobs_override else JOBS_DIR,
        scratch_tmp_dir=Path(tmp_override).resolve() if tmp_override else SCRATCH_TMP_DIR,
        whisper_model=os.getenv("TRANSLATE_DUB_WHISPER_MODEL", WHISPER_MODEL),
    )


def ensure_runtime_dirs() -> None:
    """Ensure runtime job and scratch directories exist."""
    settings = get_settings()
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    settings.scratch_tmp_dir.mkdir(parents=True, exist_ok=True)


def release_ai_memory() -> None:
    """Trigger explicit garbage collection between heavy sequential AI stages."""
    gc.collect()
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None:
        cuda = getattr(torch_mod, "cuda", None)
        if cuda is not None and callable(getattr(cuda, "is_available", None)):
            try:
                if cuda.is_available():
                    cuda.empty_cache()
            except Exception:
                pass


def get_ai_semaphore() -> threading.BoundedSemaphore:
    """Return process-wide concurrency guard for heavy local AI models."""
    return _AI_SEMAPHORE


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


def _is_craw_core_module(mod: object) -> bool:
    if mod is None:
        return False
    craw_core_norm = _norm_path(str(CRAW_DIR / "core"))
    mod_file = getattr(mod, "__file__", None)
    if mod_file and _norm_path(mod_file).startswith(craw_core_norm):
        return True
    mod_path = getattr(mod, "__path__", None)
    if mod_path:
        for entry in mod_path:
            if _norm_path(str(entry)).startswith(craw_core_norm):
                return True
    return False


def ensure_pipeline_sys_path() -> Path:
    """
    Ensure `d:\\ADS\\pipeline` owns top-level `core.*` imports while `d:\\ADS` is on sys.path
    and `d:\\ADS\\crawVideoYoutube` is excluded from sys.path to prevent `core` collisions.
    """
    craw_norm = _norm_path(str(CRAW_DIR))
    cleaned: list[str] = []
    for entry in sys.path:
        if not entry:
            cleaned.append(entry)
            continue
        try:
            if _norm_path(entry) == craw_norm:
                continue
        except Exception:
            pass
        cleaned.append(entry)
    sys.path[:] = cleaned

    ads_str = str(ADS_ROOT)
    pipeline_str = str(PIPELINE_DIR)
    if not any(_norm_path(p) == _norm_path(ads_str) for p in sys.path if p):
        sys.path.insert(0, ads_str)
    if not any(_norm_path(p) == _norm_path(pipeline_str) for p in sys.path if p):
        sys.path.insert(0, pipeline_str)

    existing_core = sys.modules.get("core")
    if existing_core is not None and _is_craw_core_module(existing_core):
        to_evict = [
            name
            for name, mod in list(sys.modules.items())
            if (name == "core" or name.startswith("core.")) and _is_craw_core_module(mod)
        ]
        for name in to_evict:
            sys.modules.pop(name, None)

    return PIPELINE_DIR


def ensure_craw_namespace() -> Path:
    """
    Ensure `d:\\ADS` is on `sys.path` (and `d:\\ADS\\crawVideoYoutube` is NOT) so
    `crawVideoYoutube.core.*` resolves cleanly via dotted package path without touching `core.*`.
    """
    ensure_pipeline_sys_path()
    return ADS_ROOT


def bootstrap_environment() -> None:
    """Initialize env, runtime directories, and safe module namespaces."""
    load_env_files()
    ensure_runtime_dirs()
    ensure_pipeline_sys_path()
    ensure_craw_namespace()


bootstrap_environment()
