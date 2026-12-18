"""Stage 3 FFmpeg masking (`boxblur`, `delogo`, `drawbox`) & standard MP4 master render (`F21`, `F22`)."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from webapp import media_utils
from webapp.config import ensure_pipeline_sys_path
from webapp.job_store import JobStore, default_job_store

ensure_pipeline_sys_path()
try:
    from modes.translate_dub.translate_dub_pipeline import _boxblur_radii  # type: ignore
except Exception:

    def _boxblur_radii(width: int, height: int) -> Tuple[int, int]:
        effective_w = max(2, int(width) // 2 * 2)
        effective_h = max(2, int(height) // 2 * 2)
        luma_half = min(effective_w, effective_h) // 2
        chroma_w, chroma_h = effective_w // 2, effective_h // 2
        chroma_half = min(chroma_w, chroma_h) // 2
        return (
            max(0, min(24, luma_half - 1)),
            max(0, min(6, chroma_half - 1)),
        )


VALID_METHODS = {"boxblur", "delogo", "drawbox"}
VALID_REGION_TYPES = {"hardsub", "channel_logo", "watermark"}


def _subprocess_kwargs() -> Dict[str, Any]:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def normalize_regions(
    regions: List[Dict[str, Any]],
    video_width: int,
    video_height: int,
    duration: float,
) -> List[Dict[str, Any]]:
    """Validate and clamp user-supplied or scanned mask regions inside `[0, W] x [0, H]`."""
    safe_w = max(2, int(video_width) // 2 * 2)
    safe_h = max(2, int(video_height) // 2 * 2)
    safe_dur = max(0.0, float(duration))

    normalized: List[Dict[str, Any]] = []
    for idx, raw in enumerate(regions):
        if not isinstance(raw, dict):
            raise ValueError(f"Region at index {idx} must be an object")

        method = str(raw.get("method") or "boxblur").strip().lower()
        if method not in VALID_METHODS:
            raise ValueError(f"Invalid mask method: {method!r}; expected one of {sorted(VALID_METHODS)}")

        rtype = str(raw.get("type") or "hardsub").strip().lower()
        if rtype not in VALID_REGION_TYPES:
            raise ValueError(f"Invalid region type: {rtype!r}; expected one of {sorted(VALID_REGION_TYPES)}")

        try:
            raw_x = int(round(float(raw.get("x", 0))))
            raw_y = int(round(float(raw.get("y", 0))))
            raw_w = int(round(float(raw.get("w", 0))))
            raw_h = int(round(float(raw.get("h", 0))))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Region coordinates must be numeric: {raw}") from exc

        if raw_w <= 0 or raw_h <= 0:
            raise ValueError(f"Region width and height must be > 0, got w={raw_w}, h={raw_h}")

        x = max(0, min(raw_x, safe_w - 2))
        y = max(0, min(raw_y, safe_h - 2))
        w = max(2, min(raw_w, safe_w - x))
        h = max(2, min(raw_h, safe_h - y))

        try:
            raw_start = raw.get("start", 0.0)
            start_val = float(raw_start) if raw_start is not None and raw_start != "" else 0.0
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Region start must be numeric: {raw}") from exc
        if not math.isfinite(start_val):
            raise ValueError(f"Region start must be finite, got {start_val!r}")
        start = max(0.0, start_val)

        end_default = safe_dur if safe_dur > 0 else start + 0.5
        raw_end = raw.get("end")
        if raw_end is None or raw_end == "":
            end = float(end_default)
        else:
            try:
                end = float(raw_end)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Region end must be numeric: {raw}") from exc
            if not math.isfinite(end):
                raise ValueError(f"Region end must be finite, got {end!r}")
        if safe_dur > 0:
            start = min(start, max(0.0, safe_dur - 0.05))
            end = min(end, safe_dur)
        if end <= start:
            end = min(safe_dur, start + 0.5) if safe_dur > 0 else start + 0.5
            if end <= start:
                end = start + 0.05

        region_id = str(raw.get("region_id") or f"reg_{idx + 1}").strip() or f"reg_{idx + 1}"
        text_sample = str(raw.get("text_sample") or "")
        enabled = bool(raw.get("enabled", True))

        normalized.append(
            {
                "region_id": region_id,
                "type": rtype,
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "start": round(start, 3),
                "end": round(end, 3),
                "text_sample": text_sample,
                "method": method,
                "enabled": enabled,
            }
        )
    return normalized


def _resolve_video_dims_for_job(
    job_id: str,
    store: JobStore,
) -> Tuple[int, int, float]:
    source_path = store.artifact_path(job_id, "source")
    if source_path.is_file() and source_path.stat().st_size > 0:
        probe = media_utils.probe_video(source_path)
        return (
            max(2, int(probe.get("width") or 720)),
            max(2, int(probe.get("height") or 1280)),
            float(probe.get("duration") or 60.0),
        )
    existing = store.read_artifact_json(job_id, "mask_regions")
    if isinstance(existing, dict):
        return (
            max(2, int(existing.get("video_width") or 720)),
            max(2, int(existing.get("video_height") or 1280)),
            60.0,
        )
    return (720, 1280, 60.0)


def save_regions(
    job_id: str,
    regions: List[Dict[str, Any]],
    store: Optional[JobStore] = None,
) -> Dict[str, Any]:
    """Validate, normalize, and persist `mask_regions.json` for `job_id`."""
    js = store or default_job_store
    js.get_job_payload(job_id)  # validates job exists
    width, height, duration = _resolve_video_dims_for_job(job_id, js)
    normalized = normalize_regions(regions, width, height, duration)

    existing = js.read_artifact_json(job_id, "mask_regions")
    payload: Dict[str, Any] = {
        "job_id": job_id,
        "video_width": int(width),
        "video_height": int(height),
        "regions": normalized,
    }
    if isinstance(existing, dict) and "clamped_sample_fps" in existing:
        payload["clamped_sample_fps"] = existing["clamped_sample_fps"]
    js.write_artifact_json(job_id, "mask_regions", payload)
    return payload


def _enable_suffix(start: float, end: float, duration: float) -> str:
    if duration <= 0.0 or (start <= 0.05 and end >= duration - 0.15):
        return ""
    return f":enable='between(t,{start:.3f},{end:.3f})'"


def _build_video_filtergraph(
    enabled_regions: List[Dict[str, Any]],
    even_w: int,
    even_h: int,
    duration: float,
) -> str:
    """
    Build an FFmpeg `-filter_complex` video pipeline producing `[vout]` with
    even dimensions and `yuv420p` pixel format.
    """
    base_prep = f"[0:v]scale={even_w}:{even_h},format=yuv420p[srcv]"
    if not enabled_regions:
        return f"[0:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]"

    seq_filters: List[str] = []
    blur_regions: List[Dict[str, Any]] = []

    for reg in enabled_regions:
        method = reg["method"]
        x, y, w, h = reg["x"], reg["y"], reg["w"], reg["h"]
        en = _enable_suffix(reg["start"], reg["end"], duration)

        if method == "delogo":
            dx = max(1, x)
            dy = max(1, y)
            dw = min(x + w, even_w - 1) - dx
            dh = min(y + h, even_h - 1) - dy
            if dw >= 2 and dh >= 2:
                seq_filters.append(f"delogo=x={dx}:y={dy}:w={dw}:h={dh}:show=0{en}")
            else:
                lr, _cr = _boxblur_radii(w, h)
                if lr < 1:
                    seq_filters.append(f"drawbox=x={x}:y={y}:w={w}:h={h}:color=black@0.98:t=fill{en}")
                else:
                    blur_regions.append(reg)
        elif method == "drawbox":
            seq_filters.append(f"drawbox=x={x}:y={y}:w={w}:h={h}:color=black@0.98:t=fill{en}")
        else:
            lr, _cr = _boxblur_radii(w, h)
            if lr < 1:
                seq_filters.append(f"drawbox=x={x}:y={y}:w={w}:h={h}:color=black@0.98:t=fill{en}")
            else:
                blur_regions.append(reg)

    parts: List[str] = [base_prep]
    current_label = "srcv"

    if seq_filters:
        parts.append(f"[{current_label}]{','.join(seq_filters)}[seqv]")
        current_label = "seqv"

    if blur_regions:
        count = len(blur_regions)
        split_labels = "".join(f"[p{i}]" for i in range(count))
        parts.append(f"[{current_label}]split={count + 1}[base]{split_labels}")
        base_label = "base"
        for i, reg in enumerate(blur_regions):
            x, y, w, h = reg["x"], reg["y"], reg["w"], reg["h"]
            lr, cr = _boxblur_radii(w, h)
            lr = max(1, lr)
            cr = max(0, cr)
            parts.append(
                f"[p{i}]crop={w}:{h}:{x}:{y},"
                f"boxblur=luma_radius={lr}:luma_power=3:"
                f"chroma_radius={cr}:chroma_power=2[b{i}]"
            )
            out_label = f"ov{i}"
            en = _enable_suffix(reg["start"], reg["end"], duration)
            parts.append(f"[{base_label}][b{i}]overlay={x}:{y}{en}[{out_label}]")
            base_label = out_label
        current_label = base_label

    parts.append(f"[{current_label}]scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]")
    return ";".join(parts)


def _has_valid_dubbed_audio(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size <= 44:
        return False
    try:
        probe = media_utils.probe_video(path)
        return bool(probe.get("has_audio")) and float(probe.get("duration") or 0.0) > 0.0
    except Exception:
        return False


def render_master(
    job_id: str,
    regions: Optional[List[Dict[str, Any]]] = None,
    store: Optional[JobStore] = None,
) -> Dict[str, Any]:
    """
    Apply enabled Stage 3 mask regions to `source.mp4`, mux Stage 2 `dubbed_audio.wav`
    (or fall back to `source.mp4` audio / silent), and emit standard `.mp4` `master.mp4`.
    """
    js = store or default_job_store
    js.get_job_payload(job_id)  # validates job exists

    source_path = js.artifact_path(job_id, "source")
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise FileNotFoundError(f"source.mp4 not found for job {job_id}")

    src_probe = media_utils.probe_video(source_path)
    if not src_probe.get("has_video"):
        raise ValueError(f"source.mp4 has no video stream for job {job_id}")

    raw_w = max(2, int(src_probe.get("width") or 720))
    raw_h = max(2, int(src_probe.get("height") or 1280))
    even_w = max(2, (raw_w // 2) * 2)
    even_h = max(2, (raw_h // 2) * 2)
    duration = float(src_probe.get("duration") or 0.0)

    if regions is not None:
        saved = save_regions(job_id, regions, store=js)
        effective_regions = saved["regions"]
    else:
        existing = js.read_artifact_json(job_id, "mask_regions")
        if isinstance(existing, dict) and isinstance(existing.get("regions"), list):
            effective_regions = normalize_regions(existing["regions"], even_w, even_h, duration)
        else:
            effective_regions = []

    enabled_regions = [r for r in effective_regions if r.get("enabled", True)]
    filtergraph = _build_video_filtergraph(enabled_regions, even_w, even_h, duration)

    dubbed_audio_path = js.artifact_path(job_id, "dubbed_audio")
    use_dubbed_audio = _has_valid_dubbed_audio(dubbed_audio_path)

    master_path = js.artifact_path(job_id, "master")
    master_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = master_path.with_name(f".master.tmp.{os.getpid()}.{threading.get_ident()}.mp4")
    ffmpeg_exe = media_utils.get_ffmpeg_bin()
    threads = os.getenv("CONTENT_OS_FFMPEG_THREADS", "2")

    cmd: List[str] = [
        ffmpeg_exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        str(threads),
        "-i",
        str(source_path),
    ]
    if use_dubbed_audio:
        cmd.extend(["-i", str(dubbed_audio_path)])
        filtergraph = f"{filtergraph};[1:a:0]apad[aout]"

    cmd.extend(["-filter_complex", filtergraph, "-map", "[vout]"])
    if use_dubbed_audio:
        cmd.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest"])
    elif src_probe.get("has_audio"):
        cmd.extend(["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
    else:
        cmd.append("-an")

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "tv",
            "-movflags",
            "+faststart",
            str(tmp_path),
        ]
    )

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            **_subprocess_kwargs(),
        )
        if proc.returncode != 0 or not tmp_path.is_file():
            raise RuntimeError(f"FFmpeg Stage 3 render failed ({proc.returncode}): {proc.stderr.strip()}")
        os.replace(tmp_path, master_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    out_probe = media_utils.probe_video(master_path)
    if not out_probe.get("is_standard_mp4"):
        raise RuntimeError(f"Rendered master.mp4 failed standard MP4 validation: {out_probe}")

    # Invalidate downstream Stage 5 scenes/variants while preserving mask_regions.json & master.mp4
    js.invalidate_from_stage(job_id, 4)
    js.update_job(job_id, current_stage=4, status="stage3_completed")

    return {
        "job_id": job_id,
        "master_path": str(master_path),
        "master_url": f"/api/jobs/{job_id}/media/master.mp4",
        "probe": out_probe,
        "regions_count": len(effective_regions),
        "enabled_count": len(enabled_regions),
        "audio_source": "dubbed_audio" if use_dubbed_audio else ("source" if src_probe.get("has_audio") else "silent"),
    }
