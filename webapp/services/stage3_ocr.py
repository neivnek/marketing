"""Stage 3 OCR frame scanning and temporal bounding-box clustering (`F20`, `F21`)."""

from __future__ import annotations

import math
import os
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

import cv2
import numpy as np

from webapp import media_utils
from webapp.config import get_ai_semaphore, release_ai_memory
from webapp.job_store import JobStore, default_job_store

MIN_SAMPLE_FPS = 0.2
MAX_SAMPLE_FPS = 5.0
MAX_SAMPLED_FRAMES = 60
MIN_OCR_CONFIDENCE = 0.45

_PREVIEW_FRAME_LOCKS_GUARD = threading.Lock()
_PREVIEW_FRAME_LOCKS: Dict[str, threading.Lock] = {}


def _get_preview_frame_lock(job_id: str) -> threading.Lock:
    with _PREVIEW_FRAME_LOCKS_GUARD:
        lock = _PREVIEW_FRAME_LOCKS.get(job_id)
        if lock is None:
            lock = threading.Lock()
            _PREVIEW_FRAME_LOCKS[job_id] = lock
        return lock


def _write_preview_frame_atomic(preview_path: Path, frame: np.ndarray) -> None:
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_preview = preview_path.with_name(f".preview_frame.tmp.{uuid4().hex}.jpg")
    try:
        ok = cv2.imwrite(str(tmp_preview), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok or not tmp_preview.is_file():
            raise RuntimeError(f"Failed to write preview frame to {preview_path}")
        os.replace(tmp_preview, preview_path)
    finally:
        if tmp_preview.exists():
            try:
                tmp_preview.unlink()
            except OSError:
                pass


def _clamp_sample_fps(sample_fps: float) -> float:
    try:
        fps = float(sample_fps)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"sample_fps must be a positive number, got {sample_fps!r}") from exc
    if math.isnan(fps) or math.isinf(fps) or fps <= 0.0:
        raise ValueError(f"sample_fps must be > 0, got {sample_fps!r}")
    return round(min(max(fps, MIN_SAMPLE_FPS), MAX_SAMPLE_FPS), 4)


def _compute_sample_timestamps(duration: float, sample_fps: float) -> List[float]:
    if duration <= 0.0:
        return [0.0]
    step = 1.0 / sample_fps
    count = int(math.floor(max(0.0, duration - 0.02) / step)) + 1
    if count > MAX_SAMPLED_FRAMES:
        return [round((i * duration) / MAX_SAMPLED_FRAMES, 3) for i in range(MAX_SAMPLED_FRAMES)]
    timestamps = [round(i * step, 3) for i in range(count) if i * step < max(0.05, duration - 0.02)]
    if not timestamps:
        timestamps = [0.0]
    return timestamps


def _read_frame_at(
    cap: cv2.VideoCapture,
    timestamp_s: float,
    video_fps: float,
    target_w: int,
    target_h: int,
) -> Optional[np.ndarray]:
    frame = None
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(timestamp_s)) * 1000.0)
    ok, raw = cap.read()
    if ok and raw is not None and raw.size > 0:
        frame = raw
    else:
        fps = video_fps if video_fps > 0 else 25.0
        frame_idx = max(0, int(round(timestamp_s * fps)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ok2, raw2 = cap.read()
        if ok2 and raw2 is not None and raw2.size > 0:
            frame = raw2

    if frame is None:
        return None
    if frame.shape[1] != target_w or frame.shape[0] != target_h:
        frame = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_AREA)
    return frame


def get_preview_frame_path(
    job_id: str,
    store: Optional[JobStore] = None,
    force: bool = False,
) -> Path:
    """Return path to `preview_frame.jpg` in the job directory, extracting if missing."""
    js = store or default_job_store
    js.get_job_payload(job_id)  # validates job exists
    source_path = js.artifact_path(job_id, "source")
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise FileNotFoundError(f"source.mp4 not found for job {job_id}")

    preview_path = js.job_dir(job_id) / "preview_frame.jpg"
    if not force and preview_path.is_file() and preview_path.stat().st_size > 0:
        return preview_path

    with _get_preview_frame_lock(job_id):
        if not force and preview_path.is_file() and preview_path.stat().st_size > 0:
            return preview_path

        probe = media_utils.probe_video(source_path)
        width = max(2, int(probe.get("width") or 720))
        height = max(2, int(probe.get("height") or 1280))
        duration = float(probe.get("duration") or 0.0)
        video_fps = float(probe.get("fps") or 25.0)
        target_t = min(1.0, duration * 0.5) if duration > 0.2 else 0.0

        cap = cv2.VideoCapture(str(source_path))
        try:
            frame = _read_frame_at(cap, target_t, video_fps, width, height)
            if frame is None and target_t > 0.0:
                frame = _read_frame_at(cap, 0.0, video_fps, width, height)
        finally:
            cap.release()

        if frame is None:
            raise RuntimeError(f"Unable to extract preview frame from {source_path}")

        _write_preview_frame_atomic(preview_path, frame)
        return preview_path


def _polygon_to_bbox(poly: Any, width: int, height: int) -> Optional[Tuple[int, int, int, int]]:
    if not poly or len(poly) < 4:
        return None
    xs = [float(pt[0]) for pt in poly]
    ys = [float(pt[1]) for pt in poly]
    x1 = max(0, min(width - 1, int(math.floor(min(xs)))))
    y1 = max(0, min(height - 1, int(math.floor(min(ys)))))
    x2 = max(x1 + 1, min(width, int(math.ceil(max(xs)))))
    y2 = max(y1 + 1, min(height, int(math.ceil(max(ys)))))
    return (x1, y1, x2, y2)


def _box_iou(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = float((ix2 - ix1) * (iy2 - iy1))
    area_a = float(max(1, (ax2 - ax1) * (ay2 - ay1)))
    area_b = float(max(1, (bx2 - bx1) * (by2 - by1)))
    return inter / max(1e-6, area_a + area_b - inter)


def _should_merge_same_frame(
    a: Dict[str, Any],
    b: Dict[str, Any],
    width: int,
    height: int,
) -> bool:
    ax1, ay1, ax2, ay2 = a["bbox"]
    bx1, by1, bx2, by2 = b["bbox"]
    ah = max(1, ay2 - ay1)
    bh = max(1, by2 - by1)
    min_h = min(ah, bh)

    inter_y = max(0, min(ay2, by2) - max(ay1, by1))
    iou_y = inter_y / float(min_h)
    cy_a = 0.5 * (ay1 + ay2)
    cy_b = 0.5 * (by1 + by2)
    gap_x = max(0, max(ax1, bx1) - min(ax2, bx2))
    gap_y = max(0, max(ay1, by1) - min(ay2, by2))

    # Same horizontal line (e.g. words of a single caption line)
    if (iou_y >= 0.4 or abs(cy_a - cy_b) <= 0.55 * min_h) and gap_x <= max(36.0, 0.08 * width):
        return True

    # Stacked multi-line subtitle block in the lower portion of the frame
    if cy_a >= 0.55 * height and cy_b >= 0.55 * height:
        if gap_y <= max(16.0, 0.85 * min_h) and gap_x <= 0.12 * width:
            return True

    return False


def _merge_same_frame_detections(
    detections: List[Dict[str, Any]],
    width: int,
    height: int,
) -> List[Dict[str, Any]]:
    if not detections:
        return []
    groups = [
        {"bbox": d["bbox"], "items": [(d["bbox"][1], d["bbox"][0], d["text"])]}
        for d in sorted(detections, key=lambda item: (item["bbox"][1], item["bbox"][0]))
    ]
    changed = True
    while changed:
        changed = False
        next_groups: List[Dict[str, Any]] = []
        used = [False] * len(groups)
        for i in range(len(groups)):
            if used[i]:
                continue
            cur = {"bbox": groups[i]["bbox"], "items": list(groups[i]["items"])}
            used[i] = True
            for j in range(i + 1, len(groups)):
                if used[j]:
                    continue
                if _should_merge_same_frame(cur, groups[j], width, height):
                    ax1, ay1, ax2, ay2 = cur["bbox"]
                    bx1, by1, bx2, by2 = groups[j]["bbox"]
                    cur["bbox"] = (min(ax1, bx1), min(ay1, by1), max(ax2, bx2), max(ay2, by2))
                    cur["items"].extend(groups[j]["items"])
                    used[j] = True
                    changed = True
            next_groups.append(cur)
        groups = next_groups

    merged: List[Dict[str, Any]] = []
    for grp in groups:
        ordered_texts = [t for _y, _x, t in sorted(grp["items"], key=lambda it: (round(it[0] / 12.0), it[1]))]
        merged.append({"bbox": grp["bbox"], "text": " ".join(ordered_texts).strip()})
    return merged


def _pad_and_clamp_bbox(
    bbox: Tuple[int, int, int, int],
    width: int,
    height: int,
) -> Tuple[int, int, int, int]:
    x1, y1, x2, y2 = bbox
    bw = max(1, x2 - x1)
    bh = max(1, y2 - y1)
    pad_x = max(10, int(round(bw * 0.06)))
    pad_y = max(8, int(round(bh * 0.18)))

    nx1 = x1 - pad_x
    ny1 = y1 - pad_y
    nx2 = x2 + pad_x
    ny2 = y2 + pad_y

    if nx2 - nx1 < 16:
        need = 16 - (nx2 - nx1)
        nx1 -= need // 2
        nx2 += need - (need // 2)
    if ny2 - ny1 < 16:
        need = 16 - (ny2 - ny1)
        ny1 -= need // 2
        ny2 += need - (need // 2)

    nx1 = max(0, min(nx1, max(0, width - 2)))
    ny1 = max(0, min(ny1, max(0, height - 2)))
    nx2 = max(nx1 + 2, min(width, nx2))
    ny2 = max(ny1 + 2, min(height, ny2))
    return (nx1, ny1, nx2, ny2)


def _boxes_temporally_match(
    a: Tuple[int, int, int, int],
    b: Tuple[int, int, int, int],
    width: int,
    height: int,
) -> bool:
    if _box_iou(a, b) >= 0.25:
        return True
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    cy_a = 0.5 * (ay1 + ay2)
    cy_b = 0.5 * (by1 + by2)
    if abs(cy_a - cy_b) > 0.06 * height:
        return False
    inter_x = max(0, min(ax2, bx2) - max(ax1, bx1))
    inter_y = max(0, min(ay2, by2) - max(ay1, by1))
    min_w = max(1, min(ax2 - ax1, bx2 - bx1))
    min_h = max(1, min(ay2 - ay1, by2 - by1))
    return (inter_x / float(min_w)) >= 0.4 and (inter_y / float(min_h)) >= 0.3


def _classify_region_type(
    x: int,
    y: int,
    w: int,
    h: int,
    text_sample: str,
    width: int,
    height: int,
) -> str:
    center_y = y + 0.5 * h
    words = [tok for tok in text_sample.strip().split() if tok]
    if (center_y >= 0.62 * height and w >= 0.22 * width) or (
        len(words) >= 3 and center_y >= 0.55 * height
    ):
        return "hardsub"
    if (
        center_y < 0.38 * height
        or (x < 0.22 * width and w < 0.45 * width)
        or (x + w > 0.78 * width and w < 0.45 * width)
        or text_sample.strip().startswith(("@", "#"))
    ):
        return "channel_logo"
    return "watermark"


def _merge_temporal_tracks(
    frame_observations: List[Tuple[float, List[Dict[str, Any]]]],
    width: int,
    height: int,
    duration: float,
    step: float,
) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []
    max_gap = max(1.5 * step + 0.05, 0.8)

    for ts, boxes in frame_observations:
        for item in boxes:
            bbox = item["bbox"]
            text = item["text"]
            best_idx = -1
            best_score = -1.0
            for idx, tr in enumerate(tracks):
                if ts - tr["last_t"] > max_gap:
                    continue
                if _boxes_temporally_match(tr["bbox"], bbox, width, height):
                    score = _box_iou(tr["bbox"], bbox)
                    if score > best_score:
                        best_score = score
                        best_idx = idx
            if best_idx >= 0:
                tr = tracks[best_idx]
                tx1, ty1, tx2, ty2 = tr["bbox"]
                bx1, by1, bx2, by2 = bbox
                tr["bbox"] = (min(tx1, bx1), min(ty1, by1), max(tx2, bx2), max(ty2, by2))
                tr["end_t"] = ts
                tr["last_t"] = ts
                if text:
                    tr["texts"].append(text)
            else:
                tracks.append(
                    {
                        "bbox": bbox,
                        "start_t": ts,
                        "end_t": ts,
                        "last_t": ts,
                        "texts": [text] if text else [],
                    }
                )

    # Consolidation pass for slightly gapped identical regions
    consolidated: List[Dict[str, Any]] = []
    for tr in tracks:
        merged_into = False
        for existing in consolidated:
            time_gap = max(0.0, max(tr["start_t"], existing["start_t"]) - min(tr["end_t"], existing["end_t"]))
            if (
                time_gap <= max(2.0 * step + 0.1, 1.5)
                and _box_iou(existing["bbox"], tr["bbox"]) >= 0.35
            ):
                ex1, ey1, ex2, ey2 = existing["bbox"]
                tx1, ty1, tx2, ty2 = tr["bbox"]
                existing["bbox"] = (min(ex1, tx1), min(ey1, ty1), max(ex2, tx2), max(ey2, ty2))
                existing["start_t"] = min(existing["start_t"], tr["start_t"])
                existing["end_t"] = max(existing["end_t"], tr["end_t"])
                existing["texts"].extend(tr["texts"])
                merged_into = True
                break
        if not merged_into:
            consolidated.append(tr)

    regions: List[Dict[str, Any]] = []
    safe_dur = max(0.2, float(duration))
    for idx, tr in enumerate(consolidated):
        x1, y1, x2, y2 = tr["bbox"]
        x = max(0, min(x1, max(0, width - 2)))
        y = max(0, min(y1, max(0, height - 2)))
        w = max(2, min(x2 - x, width - x))
        h = max(2, min(y2 - y, height - y))

        raw_start = float(tr["start_t"])
        raw_end = float(tr["end_t"])
        start = 0.0 if raw_start <= step + 0.05 else round(max(0.0, raw_start - 0.5 * step), 3)
        end = (
            round(safe_dur, 3)
            if raw_end >= safe_dur - step - 0.05
            else round(min(safe_dur, raw_end + 0.5 * step), 3)
        )
        if end <= start:
            end = round(min(safe_dur, start + min(safe_dur, max(0.2, step))), 3)
            if end <= start:
                start = max(0.0, round(end - 0.2, 3))

        text_counts = Counter(t for t in tr["texts"] if t)
        text_sample = text_counts.most_common(1)[0][0][:120] if text_counts else ""
        rtype = _classify_region_type(x, y, w, h, text_sample, width, height)

        regions.append(
            {
                "region_id": f"reg_{idx + 1}",
                "type": rtype,
                "x": int(x),
                "y": int(y),
                "w": int(w),
                "h": int(h),
                "start": float(start),
                "end": float(end),
                "text_sample": text_sample,
                "method": "boxblur",
                "enabled": True,
            }
        )

    return regions


def scan_job_ocr(
    job_id: str,
    sample_fps: float = 1.0,
    force: bool = False,
    store: Optional[JobStore] = None,
) -> Dict[str, Any]:
    """
    Sample frames from `source.mp4`, run `RapidOCR` sequentially under the process AI
    semaphore, cluster detections spatially & temporally, and persist `mask_regions.json`.
    """
    clamped_fps = _clamp_sample_fps(sample_fps)
    js = store or default_job_store
    job = js.get_job_payload(job_id)

    source_path = js.artifact_path(job_id, "source")
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise FileNotFoundError(f"source.mp4 not found for job {job_id}")

    if not force:
        cached = js.read_artifact_json(job_id, "mask_regions")
        if isinstance(cached, dict) and isinstance(cached.get("regions"), list):
            get_preview_frame_path(job_id, store=js, force=False)
            result = dict(cached)
            result["cached"] = True
            result.setdefault("clamped_sample_fps", clamped_fps)
            result["preview_frame_url"] = f"/api/stage3/preview-frame/{job_id}"
            return result

    probe = media_utils.probe_video(source_path)
    if not probe.get("has_video"):
        raise ValueError(f"source.mp4 has no video stream for job {job_id}")

    width = max(2, int(probe.get("width") or 720))
    height = max(2, int(probe.get("height") or 1280))
    duration = float(probe.get("duration") or 0.0)
    video_fps = float(probe.get("fps") or 25.0)

    timestamps = _compute_sample_timestamps(duration, clamped_fps)
    step = 1.0 / clamped_fps

    # Extract sampled frames first (short-lived OpenCV capture), keeping preview frame
    sampled_frames: List[Tuple[float, np.ndarray]] = []
    preview_candidate: Optional[Tuple[float, np.ndarray]] = None
    target_preview_t = min(1.0, duration * 0.5) if duration > 0.2 else 0.0

    cap = cv2.VideoCapture(str(source_path))
    try:
        for ts in timestamps:
            frame = _read_frame_at(cap, ts, video_fps, width, height)
            if frame is None:
                continue
            sampled_frames.append((ts, frame))
            if preview_candidate is None or abs(ts - target_preview_t) < abs(
                preview_candidate[0] - target_preview_t
            ):
                preview_candidate = (ts, frame)
    finally:
        cap.release()

    if preview_candidate is not None:
        preview_path = js.job_dir(job_id) / "preview_frame.jpg"
        with _get_preview_frame_lock(job_id):
            _write_preview_frame_atomic(preview_path, preview_candidate[1])
    else:
        get_preview_frame_path(job_id, store=js, force=True)

    frame_observations: List[Tuple[float, List[Dict[str, Any]]]] = []
    semaphore = get_ai_semaphore()
    semaphore.acquire()
    ocr_engine = None
    try:
        from rapidocr_onnxruntime import RapidOCR

        ocr_engine = RapidOCR()
        for ts, frame in sampled_frames:
            raw_res, _elapse = ocr_engine(frame)
            detections: List[Dict[str, Any]] = []
            for entry in raw_res or []:
                if not entry or len(entry) < 3:
                    continue
                poly, text, conf = entry[0], str(entry[1] or "").strip(), float(entry[2] or 0.0)
                if conf < MIN_OCR_CONFIDENCE or not text:
                    continue
                bbox = _polygon_to_bbox(poly, width, height)
                if bbox is None:
                    continue
                detections.append({"bbox": bbox, "text": text})

            merged_frame = _merge_same_frame_detections(detections, width, height)
            padded_frame = [
                {"bbox": _pad_and_clamp_bbox(item["bbox"], width, height), "text": item["text"]}
                for item in merged_frame
            ]
            frame_observations.append((ts, padded_frame))
    finally:
        if ocr_engine is not None:
            del ocr_engine
        release_ai_memory()
        semaphore.release()

    regions = _merge_temporal_tracks(frame_observations, width, height, duration, step)
    payload: Dict[str, Any] = {
        "job_id": job_id,
        "video_width": int(width),
        "video_height": int(height),
        "clamped_sample_fps": clamped_fps,
        "regions": regions,
    }
    js.write_artifact_json(job_id, "mask_regions", payload)
    js.update_job(
        job_id,
        current_stage=max(int(job.get("current_stage", 1)), 3),
        status="stage3_scanned",
    )

    response = dict(payload)
    response["cached"] = False
    response["preview_frame_url"] = f"/api/stage3/preview-frame/{job_id}"
    return response
