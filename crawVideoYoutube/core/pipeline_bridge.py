"""Isolated subprocess bridge between TubeCrawlerPro and `d:\\ADS\\pipeline`."""

import json
import logging
import os
import pkgutil
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .youtube_engine import YouTubeEngine, get_ffmpeg_path, get_ffprobe_path

logger = logging.getLogger(__name__)

_PIPELINE_PYTHON_CACHE: Dict[Tuple[str, str], str] = {}


def _subprocess_kwargs() -> Dict[str, Any]:
    """Return Windows-safe subprocess kwargs without spawning console windows."""
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _has_pipeline_entrypoint(candidate_dir: str) -> bool:
    if not candidate_dir or not os.path.isdir(candidate_dir):
        return False
    entrypoint = os.path.join(
        candidate_dir, "modes", "translate_dub", "translate_dub_pipeline.py"
    )
    return os.path.isfile(entrypoint)


def _resolve_pipeline_dir(pipeline_dir: Optional[str] = None) -> str:
    """Resolve and validate the `d:\\ADS\\pipeline` directory."""
    if pipeline_dir is not None:
        resolved = os.path.abspath(pipeline_dir)
        if not _has_pipeline_entrypoint(resolved):
            raise FileNotFoundError(
                f"Invalid pipeline directory (missing translate_dub_pipeline.py): {resolved}"
            )
        return resolved

    candidates: List[Optional[str]] = [
        os.environ.get("TUBE_CRAWLER_PIPELINE_DIR"),
        os.environ.get("TUBECRAWLER_PIPELINE_DIR"),
        os.environ.get("PIPELINE_DIR"),
    ]

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        cur = exe_dir
        for _ in range(4):
            candidates.append(os.path.join(cur, "pipeline"))
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "pipeline"))
        candidates.append(os.path.join(os.getcwd(), "pipeline"))
    else:
        core_dir = os.path.dirname(os.path.abspath(__file__))
        candidates.append(os.path.abspath(os.path.join(core_dir, "..", "..", "pipeline")))
        candidates.append(os.path.join(os.getcwd(), "pipeline"))

    candidates.append(r"d:\ADS\pipeline")

    for cand in candidates:
        if cand:
            abs_cand = os.path.abspath(cand)
            if _has_pipeline_entrypoint(abs_cand):
                return abs_cand

    raise FileNotFoundError(
        "Could not locate the `pipeline` directory containing "
        "`modes/translate_dub/translate_dub_pipeline.py`. "
        "Set TUBE_CRAWLER_PIPELINE_DIR if located elsewhere."
    )


def _probe_py_launcher(version_flag: str) -> Optional[str]:
    """Use Windows `py` launcher to locate a specific Python version."""
    py_launcher = shutil.which("py")
    if not py_launcher:
        return None
    try:
        proc = subprocess.run(
            [py_launcher, f"-{version_flag}", "-c", "import sys; print(sys.executable)"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            **_subprocess_kwargs(),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            cand = proc.stdout.strip().splitlines()[-1].strip()
            if os.path.isfile(cand):
                return cand
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _validate_pipeline_python(python_exe: str, pipeline_dir: str) -> bool:
    """Fast-check `python_exe` is Python 3.11+ and has required `pipeline` specs."""
    if not python_exe or not os.path.isfile(python_exe):
        return False

    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONIOENCODING"] = "utf-8"

    probe_code = (
        "import importlib.util, os, sys; "
        "cwd = os.path.normcase(os.path.abspath(os.getcwd())); "
        "sys.path[:] = [p for p in sys.path if p and os.path.normcase(os.path.abspath(p)) != cwd]; "
        "reqs = ('faster_whisper', 'dotenv', 'google.genai', 'edge_tts', 'numpy'); "
        "ok = sys.version_info >= (3, 11) and all(importlib.util.find_spec(m) is not None for m in reqs); "
        "sys.exit(0 if ok else 1)"
    )
    try:
        proc = subprocess.run(
            [python_exe, "-c", probe_code],
            cwd=pipeline_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **_subprocess_kwargs(),
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _resolve_pipeline_python(
    pipeline_dir: str, preferred_python: Optional[str] = None
) -> str:
    """
    Resolve a `pipeline`-capable Python interpreter (preferring Python 3.11+
    with working `edge_tts` + `faster_whisper` + `dotenv` + `google.genai` + `numpy`).
    Never selects `crawVideoYoutube\\venv` or frozen `TubeCrawlerPro.exe`.
    """
    resolved_pipeline = os.path.abspath(pipeline_dir)
    cache_key = (
        os.path.normcase(resolved_pipeline),
        preferred_python or os.environ.get("TUBE_CRAWLER_PIPELINE_PYTHON", ""),
    )
    cached = _PIPELINE_PYTHON_CACHE.get(cache_key)
    if cached and os.path.isfile(cached):
        return cached

    raw_candidates: List[Optional[str]] = [
        preferred_python,
        os.environ.get("TUBE_CRAWLER_PIPELINE_PYTHON"),
        os.environ.get("TUBECRAWLER_PIPELINE_PYTHON"),
        os.environ.get("PIPELINE_PYTHON"),
    ]

    if not getattr(sys, "frozen", False) and sys.version_info >= (3, 11):
        raw_candidates.append(sys.executable)

    local_appdata = os.environ.get("LOCALAPPDATA", "")
    raw_candidates.extend(
        [
            _probe_py_launcher("3.12"),
            _probe_py_launcher("3.11"),
            shutil.which("python"),
            shutil.which("python3"),
            os.path.join(local_appdata, "Programs", "Python", "Python312", "python.exe")
            if local_appdata
            else None,
            os.path.join(local_appdata, "Programs", "Python", "Python311", "python.exe")
            if local_appdata
            else None,
            r"C:\Users\ACER\AppData\Local\Programs\Python\Python312\python.exe",
            os.path.join(resolved_pipeline, "venv", "Scripts", "python.exe"),
            os.path.join(resolved_pipeline, ".venv", "Scripts", "python.exe"),
            os.path.join(resolved_pipeline, "venv", "bin", "python"),
            os.path.join(resolved_pipeline, ".venv", "bin", "python"),
        ]
    )

    seen = set()
    candidates: List[str] = []
    for cand in raw_candidates:
        if not cand or not os.path.isfile(cand):
            continue
        norm = os.path.normcase(os.path.abspath(cand))
        if norm not in seen:
            seen.add(norm)
            candidates.append(os.path.abspath(cand))

    for cand in candidates:
        if _validate_pipeline_python(cand, resolved_pipeline):
            _PIPELINE_PYTHON_CACHE[cache_key] = cand
            return cand

    raise RuntimeError(
        "Could not locate a Python interpreter with `faster_whisper`, `dotenv`, "
        "`google.genai`, `edge_tts`, and `numpy`. Set TUBE_CRAWLER_PIPELINE_PYTHON."
    )


def _dir_has_both_ffmpeg_and_ffprobe(directory: str) -> bool:
    if not directory or not os.path.isdir(directory):
        return False
    if sys.platform == "win32":
        ffmpeg_names = ("ffmpeg.exe", "ffmpeg")
        ffprobe_names = ("ffprobe.exe", "ffprobe")
    else:
        ffmpeg_names = ("ffmpeg",)
        ffprobe_names = ("ffprobe",)
    has_ffmpeg = any(os.path.isfile(os.path.join(directory, n)) for n in ffmpeg_names)
    has_ffprobe = any(os.path.isfile(os.path.join(directory, n)) for n in ffprobe_names)
    return has_ffmpeg and has_ffprobe


def _resolve_ffmpeg_bin_dir() -> Optional[str]:
    """
    Locate a directory containing BOTH `ffmpeg` and `ffprobe` executables.
    """
    candidate_dirs: List[Optional[str]] = []

    ffprobe_path = get_ffprobe_path()
    if ffprobe_path and os.path.isfile(ffprobe_path):
        candidate_dirs.append(os.path.dirname(os.path.abspath(ffprobe_path)))

    which_ffprobe = shutil.which("ffprobe")
    if which_ffprobe and os.path.isfile(which_ffprobe):
        candidate_dirs.append(os.path.dirname(os.path.abspath(which_ffprobe)))

    core_dir = os.path.dirname(os.path.abspath(__file__))
    candidate_dirs.extend(
        [
            os.path.abspath(
                os.path.join(
                    core_dir, "..", "..", ".tools", "ffmpeg", "ffmpeg-9.0.1-essentials_build", "bin"
                )
            ),
            r"d:\ADS\.tools\ffmpeg\ffmpeg-9.0.1-essentials_build\bin",
        ]
    )

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidate_dirs.extend(
            [
                getattr(sys, "_MEIPASS", None),
                exe_dir,
                os.path.join(exe_dir, "_internal"),
            ]
        )

    ffmpeg_path = get_ffmpeg_path()
    if ffmpeg_path and os.path.isfile(ffmpeg_path):
        candidate_dirs.append(os.path.dirname(os.path.abspath(ffmpeg_path)))

    seen = set()
    unique_dirs: List[str] = []
    for d in candidate_dirs:
        if not d or not os.path.isdir(d):
            continue
        abs_d = os.path.abspath(d)
        norm_d = os.path.normcase(abs_d)
        if norm_d not in seen:
            seen.add(norm_d)
            unique_dirs.append(abs_d)

    for d in unique_dirs:
        if _dir_has_both_ffmpeg_and_ffprobe(d):
            return d

    return unique_dirs[0] if unique_dirs else None


def _resolve_worker_script() -> Tuple[str, Optional[tempfile.TemporaryDirectory]]:
    """Locate `pipeline_worker.py` on disk or materialize from frozen bundle."""
    candidates: List[Optional[str]] = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "pipeline_worker.py"),
    ]
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        meipass = getattr(sys, "_MEIPASS", "")
        candidates.extend(
            [
                os.path.join(meipass, "core", "pipeline_worker.py") if meipass else None,
                os.path.join(exe_dir, "core", "pipeline_worker.py"),
                os.path.join(exe_dir, "_internal", "core", "pipeline_worker.py"),
            ]
        )

    for cand in candidates:
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand), None

    data = pkgutil.get_data("core", "pipeline_worker.py")
    if data:
        tmp_dir = tempfile.TemporaryDirectory(prefix="pipeline_worker_script_")
        script_path = os.path.join(tmp_dir.name, "pipeline_worker.py")
        with open(script_path, "wb") as f:
            f.write(data)
        return script_path, tmp_dir

    raise FileNotFoundError("Could not locate `core/pipeline_worker.py`.")


def _build_worker_env(pipeline_dir: str, ffmpeg_dir: Optional[str]) -> Dict[str, str]:
    """Build clean isolated environment for the `pipeline_worker.py` subprocess."""
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.setdefault("OMP_NUM_THREADS", "2")
    env.setdefault("OPENBLAS_NUM_THREADS", "2")
    env.setdefault("MKL_NUM_THREADS", "2")
    env.setdefault("NUMEXPR_NUM_THREADS", "2")
    env.setdefault("VECLIB_MAXIMUM_THREADS", "2")
    env.setdefault("ORT_INTRA_OP_NUM_THREADS", "2")
    env.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
    env.setdefault("TOKENIZERS_PARALLELISM", "false")
    env.setdefault("CONTENT_OS_TTS_TIMEOUT", "20")
    env.setdefault("OMP_NUM_THREADS", "2")
    env.setdefault("OPENBLAS_NUM_THREADS", "2")
    env.setdefault("MKL_NUM_THREADS", "2")
    env.setdefault("NUMEXPR_NUM_THREADS", "2")
    env.setdefault("VECLIB_MAXIMUM_THREADS", "2")
    env.setdefault("ORT_INTRA_OP_NUM_THREADS", "2")
    env.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
    env.setdefault("TOKENIZERS_PARALLELISM", "false")

    prepend_dirs: List[str] = []
    if ffmpeg_dir and os.path.isdir(ffmpeg_dir):
        prepend_dirs.append(os.path.abspath(ffmpeg_dir))
    ffprobe_path = get_ffprobe_path()
    if ffprobe_path and os.path.isfile(ffprobe_path):
        prepend_dirs.append(os.path.dirname(os.path.abspath(ffprobe_path)))
    ffmpeg_path = get_ffmpeg_path()
    if ffmpeg_path and os.path.isfile(ffmpeg_path):
        prepend_dirs.append(os.path.dirname(os.path.abspath(ffmpeg_path)))

    existing_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    seen_norms = set()
    final_parts: List[str] = []
    for part in prepend_dirs + existing_parts:
        norm = os.path.normcase(part)
        if norm not in seen_norms:
            seen_norms.add(norm)
            final_parts.append(part)
    env["PATH"] = os.pathsep.join(final_parts)
    return env


def _tail_lines(raw: Any, max_lines: int = 20) -> str:
    if not raw:
        return ""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    return "\n".join(lines[-max_lines:])


def _run_worker(
    mode: str,
    pipeline_dir: str,
    video_path: str,
    preferred_python: Optional[str] = None,
    extra_args: Optional[List[str]] = None,
    timeout_s: int = 300,
    progress_callback: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> Dict[str, Any]:
    """Execute `pipeline_worker.py` in isolated subprocess and parse `--result-file`."""
    python_exe = _resolve_pipeline_python(
        pipeline_dir, preferred_python=preferred_python
    )
    ffmpeg_dir = _resolve_ffmpeg_bin_dir()
    env = _build_worker_env(pipeline_dir, ffmpeg_dir)

    worker_script, script_tmp_dir = _resolve_worker_script()
    try:
        with tempfile.TemporaryDirectory(prefix="tubecrawler_worker_res_") as res_dir:
            result_file = os.path.join(res_dir, "result.json")
            cmd = [
                python_exe,
                worker_script,
                "--mode",
                mode,
                "--pipeline-dir",
                pipeline_dir,
                "--video-path",
                os.path.abspath(video_path),
                "--result-file",
                result_file,
            ]
            if ffmpeg_dir:
                cmd.extend(["--ffmpeg-dir", ffmpeg_dir])
            if extra_args:
                cmd.extend(extra_args)

            if progress_callback is None:
                try:
                    proc = subprocess.run(
                        cmd,
                        cwd=pipeline_dir,
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout_s,
                        **_subprocess_kwargs(),
                    )
                    proc_returncode = proc.returncode
                    proc_stderr = proc.stderr
                    proc_stdout = proc.stdout
                except subprocess.TimeoutExpired as exc:
                    stderr_tail = _tail_lines(exc.stderr, max_lines=20)
                    stdout_tail = _tail_lines(exc.stdout, max_lines=20)
                    diag_parts: List[str] = []
                    if stderr_tail:
                        diag_parts.append(f"stderr tail:\n{stderr_tail}")
                    if stdout_tail:
                        diag_parts.append(f"stdout tail:\n{stdout_tail}")
                    diag_suffix = ("\n" + "\n".join(diag_parts)) if diag_parts else ""
                    raise RuntimeError(
                        f"pipeline_worker ({mode}) timed out after {timeout_s}s{diag_suffix}"
                    ) from exc
            else:
                stdout_lines: List[str] = []
                stderr_chunks: List[str] = []
                popen_proc = subprocess.Popen(
                    cmd,
                    cwd=pipeline_dir,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    **_subprocess_kwargs(),
                )

                def _drain_stderr() -> None:
                    if popen_proc.stderr is None:
                        return
                    for line in popen_proc.stderr:
                        stderr_chunks.append(line)

                stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
                stderr_thread.start()

                def _kill_timed_out() -> None:
                    try:
                        popen_proc.kill()
                    except Exception:
                        pass

                timer = threading.Timer(float(timeout_s), _kill_timed_out)
                timed_out = False
                timer.start()
                start_ts = time.monotonic()
                try:
                    if popen_proc.stdout is not None:
                        for raw_line in popen_proc.stdout:
                            stdout_lines.append(raw_line)
                            stripped = raw_line.strip()
                            if stripped.startswith("{") and stripped.endswith("}"):
                                try:
                                    ev = json.loads(stripped)
                                    if isinstance(ev, dict):
                                        _emit_progress(progress_callback, ev)
                                except json.JSONDecodeError:
                                    pass
                    proc_returncode = popen_proc.wait()
                    if time.monotonic() - start_ts >= float(timeout_s) and proc_returncode != 0:
                        timed_out = True
                finally:
                    timer.cancel()
                    stderr_thread.join(timeout=2.0)

                proc_stdout = "".join(stdout_lines)
                proc_stderr = "".join(stderr_chunks)
                if timed_out:
                    stderr_tail = _tail_lines(proc_stderr, max_lines=20)
                    stdout_tail = _tail_lines(proc_stdout, max_lines=20)
                    diag_parts = []
                    if stderr_tail:
                        diag_parts.append(f"stderr tail:\n{stderr_tail}")
                    if stdout_tail:
                        diag_parts.append(f"stdout tail:\n{stdout_tail}")
                    diag_suffix = ("\n" + "\n".join(diag_parts)) if diag_parts else ""
                    raise RuntimeError(
                        f"pipeline_worker ({mode}) timed out after {timeout_s}s{diag_suffix}"
                    )

            payload: Optional[Dict[str, Any]] = None
            if os.path.isfile(result_file):
                try:
                    with open(result_file, "r", encoding="utf-8") as f:
                        payload = json.load(f)
                except (OSError, json.JSONDecodeError):
                    payload = None

            if proc_returncode != 0:
                err_msg = (
                    (payload or {}).get("error")
                    or proc_stderr.strip()
                    or proc_stdout.strip()
                    or f"pipeline_worker exited with code {proc_returncode}"
                )
                raise RuntimeError(f"pipeline_worker ({mode}) failed: {err_msg}")

            if not isinstance(payload, dict) or not payload.get("success", False):
                err_msg = (payload or {}).get("error") or "Worker returned invalid result"
                raise RuntimeError(f"pipeline_worker ({mode}) invalid output: {err_msg}")

            return payload
    finally:
        if script_tmp_dir is not None:
            script_tmp_dir.cleanup()


def detect_video_language(
    video_path: str,
    pipeline_dir: Optional[str] = None,
    preferred_python: Optional[str] = None,
    timeout_s: int = 180,
) -> Dict[str, Any]:
    """
    Detect spoken language of a local video file offline.

    Probes audio presence via `YouTubeEngine.probe_video_file` first; if no audio
    stream exists, returns immediately without spawning a subprocess.
    """
    if not video_path or not isinstance(video_path, str):
        raise ValueError("Invalid video_path")
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video file not found: {video_path}")

    engine = YouTubeEngine()
    probe = engine.probe_video_file(video_path)
    if (
        not probe.get("video_codec")
        or int(probe.get("width") or 0) <= 0
        or int(probe.get("height") or 0) <= 0
    ):
        raise ValueError(f"File does not contain a valid video stream: {video_path}")
    if not probe.get("has_audio"):
        return {
            "language": None,
            "is_vietnamese": False,
            "has_speech": False,
            "has_audio": False,
            "confidence": 0.0,
            "reason": "no_audio",
        }

    resolved_pipeline = _resolve_pipeline_dir(pipeline_dir)
    worker_res = _run_worker(
        mode="detect_language",
        pipeline_dir=resolved_pipeline,
        video_path=video_path,
        preferred_python=preferred_python,
        timeout_s=timeout_s,
    )

    return {
        "language": worker_res.get("language"),
        "is_vietnamese": bool(worker_res.get("is_vietnamese", False)),
        "has_speech": bool(worker_res.get("has_speech", False)),
        "has_audio": bool(worker_res.get("has_audio", True)),
        "confidence": float(worker_res.get("confidence", 0.0) or 0.0),
        "reason": str(worker_res.get("reason") or "unknown"),
    }


def _emit_progress(
    progress_callback: Optional[Callable[[Dict[str, Any]], Any]],
    event: Dict[str, Any],
) -> None:
    if callable(progress_callback):
        try:
            progress_callback(event)
        except Exception as exc:
            logger.warning(
                "progress_callback raised %s for stage %s: %s",
                type(exc).__name__,
                event.get("stage"),
                exc,
            )


def _allocate_unique_output_paths(
    output_dir: str,
    desired_filename: str,
    reserved_outputs: Optional[Set[str]] = None,
) -> Tuple[str, str]:
    """Return non-colliding `(mp4_path, json_path)` inside `output_dir`."""
    stem, ext = os.path.splitext(desired_filename)
    ext = ext or ".mp4"
    idx = 0
    while True:
        suffix = "" if idx == 0 else f"_{idx}"
        candidate_mp4 = os.path.abspath(
            os.path.join(output_dir, f"{stem}{suffix}{ext}")
        )
        candidate_json = os.path.abspath(
            os.path.join(output_dir, f"{stem}{suffix}.json")
        )
        norm_mp4 = os.path.normcase(candidate_mp4)
        in_reserved = reserved_outputs is not None and norm_mp4 in reserved_outputs
        if (
            not in_reserved
            and not os.path.exists(candidate_mp4)
            and not os.path.exists(candidate_json)
        ):
            if reserved_outputs is not None:
                reserved_outputs.add(norm_mp4)
            return candidate_mp4, candidate_json
        idx += 1


def _move_staged_dub_outputs(
    staged_mp4: str,
    staged_meta: Optional[str],
    resolved_output_dir: str,
    reserved_outputs: Optional[Set[str]] = None,
) -> Tuple[str, Optional[str]]:
    """
    Move staged dub `.mp4` and sidecar `.json` into `resolved_output_dir`
    with collision-safe naming (`_1`, `_2`, ...), updating `.json["output"]`.
    """
    desired_filename = os.path.basename(staged_mp4)
    final_mp4, final_json = _allocate_unique_output_paths(
        resolved_output_dir, desired_filename, reserved_outputs=reserved_outputs
    )
    shutil.move(staged_mp4, final_mp4)

    final_meta_path: Optional[str] = None
    if staged_meta and os.path.isfile(staged_meta):
        moved_via_json = False
        try:
            meta_obj = json.loads(Path(staged_meta).read_text(encoding="utf-8"))
            if isinstance(meta_obj, dict):
                if "output" in meta_obj:
                    meta_obj["output"] = final_mp4
                Path(final_json).write_text(
                    json.dumps(meta_obj, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                try:
                    os.remove(staged_meta)
                except OSError:
                    pass
                moved_via_json = True
        except (OSError, json.JSONDecodeError):
            moved_via_json = False

        if not moved_via_json:
            shutil.move(staged_meta, final_json)
        final_meta_path = final_json

    return final_mp4, final_meta_path


def _attach_error_context(
    exc: BaseException,
    lang_info: Optional[Dict[str, Any]],
    pipeline_attempted: bool,
) -> None:
    try:
        if lang_info is not None and not hasattr(exc, "_tubecrawler_lang_info"):
            setattr(exc, "_tubecrawler_lang_info", dict(lang_info))
        if not hasattr(exc, "_tubecrawler_pipeline_attempted"):
            setattr(exc, "_tubecrawler_pipeline_attempted", bool(pipeline_attempted))
    except Exception:
        pass


def process_crawled_video(
    video_path: str,
    enable_pipeline: bool = False,
    output_dir: Optional[str] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], Any]] = None,
    pipeline_dir: Optional[str] = None,
    preferred_python: Optional[str] = None,
    source_language: Optional[str] = None,
    target_language: str = "vietnamese",
    tts_provider: str = "edge",
    timeout_s: int = 600,
) -> Dict[str, Any]:
    """
    Detect language of a crawled video and conditionally invoke `pipeline` dubbing.

    - Vietnamese (`is_vietnamese=True`): kept untouched (`action="kept_vietnamese"`).
    - Silent / no-audio / no-speech: kept untouched (`action="kept_no_speech"`).
    - Foreign & `enable_pipeline=False`: kept untouched (`action="kept_foreign_toggle_off"`).
    - Foreign & `enable_pipeline=True`: runs `run_translate_dub_pipeline` in an
      isolated subprocess and verifies the dubbed output via `YouTubeEngine.probe_video_file`.
    """
    _emit_progress(
        progress_callback,
        {
            "stage": "detecting_language",
            "video_path": video_path,
            "message": "Detecting spoken language...",
        },
    )

    lang_info = detect_video_language(
        video_path,
        pipeline_dir=pipeline_dir,
        preferred_python=preferred_python,
    )

    if lang_info.get("is_vietnamese"):
        result = {
            "action": "kept_vietnamese",
            "detected_language": lang_info.get("language"),
            "is_vietnamese": True,
            "has_speech": True,
            "has_audio": True,
            "confidence": lang_info.get("confidence", 0.0),
            "reason": lang_info.get("reason", "speech_detected"),
            "pipeline_triggered": False,
            "final_video_path": video_path,
            "original_video_path": video_path,
        }
        _emit_progress(
            progress_callback,
            {
                "stage": "kept_vietnamese",
                "video_path": video_path,
                "result": result,
                "message": "Vietnamese speech detected; keeping original audio.",
            },
        )
        return result

    if not lang_info.get("has_audio") or not lang_info.get("has_speech"):
        result = {
            "action": "kept_no_speech",
            "detected_language": None,
            "is_vietnamese": False,
            "has_speech": False,
            "has_audio": bool(lang_info.get("has_audio")),
            "confidence": 0.0,
            "reason": lang_info.get("reason", "no_speech"),
            "pipeline_triggered": False,
            "final_video_path": video_path,
            "original_video_path": video_path,
        }
        _emit_progress(
            progress_callback,
            {
                "stage": "kept_no_speech",
                "video_path": video_path,
                "result": result,
                "message": "No speech detected; keeping original video.",
            },
        )
        return result

    if not enable_pipeline:
        result = {
            "action": "kept_foreign_toggle_off",
            "detected_language": lang_info.get("language"),
            "is_vietnamese": False,
            "has_speech": True,
            "has_audio": True,
            "confidence": lang_info.get("confidence", 0.0),
            "reason": lang_info.get("reason", "speech_detected"),
            "pipeline_triggered": False,
            "final_video_path": video_path,
            "original_video_path": video_path,
        }
        _emit_progress(
            progress_callback,
            {
                "stage": "kept_foreign_toggle_off",
                "video_path": video_path,
                "result": result,
                "message": "Foreign language detected, pipeline toggle is OFF.",
            },
        )
        return result

    _emit_progress(
        progress_callback,
        {
            "stage": "running_pipeline",
            "video_path": video_path,
            "detected_language": lang_info.get("language"),
            "message": "Running pipeline translation and dubbing...",
        },
    )

    pipeline_attempted = False
    try:
        resolved_pipeline = _resolve_pipeline_dir(pipeline_dir)
        resolved_output_dir = (
            os.path.abspath(output_dir)
            if output_dir
            else os.path.dirname(os.path.abspath(video_path))
        )
        os.makedirs(resolved_output_dir, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="tubecrawler_pipeline_") as temp_dir:
            staging_out = os.path.join(temp_dir, "staging_out")
            work_temp = os.path.join(temp_dir, "work_temp")
            os.makedirs(staging_out, exist_ok=True)
            os.makedirs(work_temp, exist_ok=True)

            extra_args = [
                "--output-dir",
                staging_out,
                "--temp-dir",
                work_temp,
                "--source-language",
                source_language or "auto",
                "--target-language",
                target_language or "vietnamese",
                "--tts-provider",
                tts_provider or "edge",
            ]
            pipeline_attempted = True
            worker_res = _run_worker(
                mode="translate_dub",
                pipeline_dir=resolved_pipeline,
                video_path=video_path,
                preferred_python=preferred_python,
                extra_args=extra_args,
                timeout_s=timeout_s,
            )

            staged_dubbed_path = os.path.abspath(
                str(worker_res.get("final_video_path") or "")
            )
            if not staged_dubbed_path or not os.path.isfile(staged_dubbed_path):
                raise RuntimeError(
                    f"Dubbed video output was not created: {staged_dubbed_path}"
                )
            if os.path.getsize(staged_dubbed_path) <= 0:
                raise RuntimeError(
                    f"Dubbed video output is empty: {staged_dubbed_path}"
                )

            dubbed_probe = YouTubeEngine().probe_video_file(staged_dubbed_path)
            if not dubbed_probe.get("has_audio"):
                raise RuntimeError(
                    f"Dubbed video has no audio stream: {staged_dubbed_path}"
                )
            if dubbed_probe.get("video_codec") != "h264":
                raise RuntimeError(
                    f"Dubbed video codec expected 'h264', got {dubbed_probe.get('video_codec')!r}"
                )
            if dubbed_probe.get("audio_codec") != "aac":
                raise RuntimeError(
                    f"Dubbed audio codec expected 'aac', got {dubbed_probe.get('audio_codec')!r}"
                )
            if float(dubbed_probe.get("duration") or 0.0) <= 0.0:
                raise RuntimeError(
                    f"Dubbed video has invalid duration: {dubbed_probe.get('duration')}"
                )

            staged_meta_raw = worker_res.get("metadata_path")
            staged_meta_path = (
                os.path.abspath(str(staged_meta_raw)) if staged_meta_raw else None
            )
            dubbed_path, final_metadata_path = _move_staged_dub_outputs(
                staged_mp4=staged_dubbed_path,
                staged_meta=staged_meta_path,
                resolved_output_dir=resolved_output_dir,
            )
    except Exception as exc:
        _attach_error_context(
            exc, lang_info=lang_info, pipeline_attempted=pipeline_attempted
        )
        raise

    result = {
        "action": "dubbed_by_pipeline",
        "detected_language": lang_info.get("language"),
        "is_vietnamese": False,
        "has_speech": True,
        "has_audio": True,
        "confidence": lang_info.get("confidence", 0.0),
        "reason": lang_info.get("reason", "speech_detected"),
        "pipeline_triggered": True,
        "final_video_path": dubbed_path,
        "original_video_path": video_path,
        "metadata_path": final_metadata_path,
        "tts_provider": worker_res.get("tts_provider"),
        "probe": dubbed_probe,
    }
    _emit_progress(
        progress_callback,
        {
            "stage": "pipeline_complete",
            "video_path": video_path,
            "result": result,
            "message": "Pipeline dubbing complete.",
        },
    )
    return result


def process_crawled_videos(
    video_paths: List[str],
    enable_pipeline: bool = False,
    output_dir: Optional[str] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], Any]] = None,
    pipeline_dir: Optional[str] = None,
    preferred_python: Optional[str] = None,
    source_language: Optional[str] = None,
    target_language: str = "vietnamese",
    tts_provider: str = "edge",
    timeout_s: int = 600,
) -> List[Dict[str, Any]]:
    """
    Process a batch of crawled videos sequentially, applying `enable_pipeline`
    per video and isolating errors so one failure does not abort remaining items.
    """
    results: List[Dict[str, Any]] = []
    total = len(video_paths)

    for index, video_path in enumerate(video_paths):
        def _item_cb(ev: Dict[str, Any], idx: int = index) -> None:
            if callable(progress_callback):
                enriched = dict(ev)
                enriched["index"] = idx
                enriched["total"] = total
                try:
                    progress_callback(enriched)
                except Exception as cb_exc:
                    logger.warning(
                        "progress_callback raised %s for batch item %d: %s",
                        type(cb_exc).__name__,
                        idx,
                        cb_exc,
                    )

        try:
            item_result = process_crawled_video(
                video_path=video_path,
                enable_pipeline=enable_pipeline,
                output_dir=output_dir,
                progress_callback=_item_cb if callable(progress_callback) else None,
                pipeline_dir=pipeline_dir,
                preferred_python=preferred_python,
                source_language=source_language,
                target_language=target_language,
                tts_provider=tts_provider,
                timeout_s=timeout_s,
            )
            results.append(item_result)
        except Exception as exc:
            post_lang = getattr(exc, "_tubecrawler_lang_info", None) or {}
            pipeline_attempted = bool(
                getattr(exc, "_tubecrawler_pipeline_attempted", False)
            )
            err_result = {
                "action": "error",
                "error": str(exc),
                "detected_language": post_lang.get("language"),
                "is_vietnamese": bool(post_lang.get("is_vietnamese", False)),
                "has_speech": bool(post_lang.get("has_speech", False)),
                "has_audio": bool(post_lang.get("has_audio", False)),
                "confidence": float(post_lang.get("confidence", 0.0) or 0.0),
                "reason": "error",
                "pipeline_triggered": pipeline_attempted,
                "final_video_path": video_path,
                "original_video_path": video_path,
            }
            _emit_progress(
                progress_callback,
                {
                    "stage": "pipeline_error",
                    "index": index,
                    "total": total,
                    "video_path": video_path,
                    "error": str(exc),
                    "result": err_result,
                    "message": f"Error processing video: {exc}",
                },
            )
            results.append(err_result)

    return results


def run_auto_dub_mask(
    video_path: str,
    video_id: Optional[str] = None,
    voice: str = "vi-VN-HoaiMyNeural",
    mask_style: str = "blur",
    output_dir: Optional[str] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], Any]] = None,
    pipeline_dir: Optional[str] = None,
    preferred_python: Optional[str] = None,
    timeout_s: int = 600,
) -> Dict[str, Any]:
    """
    Run Auto Dub & Mask in an isolated `pipeline_worker.py` subprocess:
      - Transcript via `youtube-transcript-api` (fallback `faster-whisper`)
      - Vietnamese translation via `deep-translator` (fallback LLM pool)
      - Edge TTS (`vi-VN-HoaiMyNeural` / `vi-VN-NamMinhNeural`) + duration sync
      - Complete audio replacement + hardsub mask (`blur` | `black` | `none`)
    Probes the output MP4 (`h264`, `aac`, `has_audio`, `duration > 0`) and moves
    outputs cleanly into `output_dir`.
    """
    if not video_path or not isinstance(video_path, str):
        raise ValueError("Invalid video_path")
    abs_video = os.path.abspath(video_path)
    if not os.path.isfile(abs_video):
        raise FileNotFoundError(f"Video file not found: {abs_video}")

    engine = YouTubeEngine()
    src_probe = engine.probe_video_file(abs_video)
    if (
        not src_probe.get("video_codec")
        or int(src_probe.get("width") or 0) <= 0
        or int(src_probe.get("height") or 0) <= 0
    ):
        raise ValueError(f"File does not contain a valid video stream: {abs_video}")

    resolved_pipeline = _resolve_pipeline_dir(pipeline_dir)
    resolved_output_dir = (
        os.path.abspath(output_dir)
        if output_dir
        else os.path.dirname(abs_video)
    )
    os.makedirs(resolved_output_dir, exist_ok=True)

    _emit_progress(
        progress_callback,
        {
            "stage": "starting_auto_dub",
            "video_path": abs_video,
            "percent": 5,
            "message": "Đang khởi chạy pipeline Auto Dub & Mask...",
        },
    )

    with tempfile.TemporaryDirectory(prefix="tubecrawler_autodub_") as temp_dir:
        staging_out = os.path.join(temp_dir, "staging_out")
        work_temp = os.path.join(temp_dir, "work_temp")
        os.makedirs(staging_out, exist_ok=True)
        os.makedirs(work_temp, exist_ok=True)

        extra_args = [
            "--output-dir",
            staging_out,
            "--temp-dir",
            work_temp,
            "--voice",
            voice or "vi-VN-HoaiMyNeural",
            "--mask-style",
            mask_style or "blur",
        ]
        if video_id:
            extra_args.extend(["--video-id", str(video_id)])

        worker_res = _run_worker(
            mode="auto_dub_mask",
            pipeline_dir=resolved_pipeline,
            video_path=abs_video,
            preferred_python=preferred_python,
            extra_args=extra_args,
            timeout_s=timeout_s,
            progress_callback=progress_callback,
        )

        staged_dubbed_path = os.path.abspath(
            str(worker_res.get("final_video_path") or "")
        )
        if not staged_dubbed_path or not os.path.isfile(staged_dubbed_path):
            raise RuntimeError(
                f"Auto Dub & Mask output video was not created: {staged_dubbed_path}"
            )
        if os.path.getsize(staged_dubbed_path) <= 0:
            raise RuntimeError(
                f"Auto Dub & Mask output video is empty: {staged_dubbed_path}"
            )

        dubbed_probe = engine.probe_video_file(staged_dubbed_path)
        if not dubbed_probe.get("has_audio"):
            raise RuntimeError(
                f"Dubbed video has no audio stream: {staged_dubbed_path}"
            )
        if dubbed_probe.get("video_codec") != "h264":
            raise RuntimeError(
                f"Dubbed video codec expected 'h264', got {dubbed_probe.get('video_codec')!r}"
            )
        if dubbed_probe.get("audio_codec") != "aac":
            raise RuntimeError(
                f"Dubbed audio codec expected 'aac', got {dubbed_probe.get('audio_codec')!r}"
            )
        if float(dubbed_probe.get("duration") or 0.0) <= 0.0:
            raise RuntimeError(
                f"Dubbed video has invalid duration: {dubbed_probe.get('duration')}"
            )

        staged_meta_raw = worker_res.get("metadata_path")
        staged_meta_path = (
            os.path.abspath(str(staged_meta_raw)) if staged_meta_raw else None
        )
        dubbed_path, final_metadata_path = _move_staged_dub_outputs(
            staged_mp4=staged_dubbed_path,
            staged_meta=staged_meta_path,
            resolved_output_dir=resolved_output_dir,
        )

    result = {
        "success": True,
        "action": "auto_dubbed_and_masked",
        "final_video_path": dubbed_path,
        "original_video_path": abs_video,
        "metadata_path": final_metadata_path,
        "detected_language": worker_res.get("detected_language"),
        "transcript_source": worker_res.get("transcript_source"),
        "translation_source": worker_res.get("translation_source"),
        "voice": worker_res.get("voice") or voice,
        "mask_style": worker_res.get("mask_style") or mask_style,
        "segment_count": worker_res.get("segment_count", 0),
        "probe": dubbed_probe,
    }
    _emit_progress(
        progress_callback,
        {
            "stage": "complete",
            "video_path": abs_video,
            "percent": 100,
            "result": result,
            "message": "Hoàn tất Auto Dub & Mask!",
        },
    )
    return result
