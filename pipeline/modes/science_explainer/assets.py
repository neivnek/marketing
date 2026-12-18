"""Retrieve per-shot assets, reject semantic drift, preserve actual provenance."""
import hashlib
import json
import logging
import os
import re
import subprocess
from pathlib import Path

from .director import request_json

logger = logging.getLogger(__name__)


class VisualReviewUnavailable(RuntimeError):
    """Provider outage is resumable; it is not evidence that an asset is bad."""


def review_asset_frames(path, beat, root, record):
    """Check actual opening/middle/end frames of the selected shot, not tags."""
    from core.gemini_pool import get_all_api_keys, generate_content_with_pool
    key = hashlib.sha256(json.dumps([record["id"], beat.direction, round(beat.duration, 2), "frame-qa-v1"], sort_keys=True).encode()).hexdigest()[:24]
    cache = root / f"vision_{key}.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    if not get_all_api_keys():
        raise VisualReviewUnavailable("Chưa cấu hình bộ kiểm tra hình ảnh; cần kiểm duyệt các khung hình trước khi xuất.")
    from PIL import Image, ImageDraw
    images = []
    for index, seconds in enumerate((.1, beat.duration*.5, max(.1,beat.duration-.1)) if record.get("media_kind") == "video" else (.0,)):
        image_path = root / f"{key}_{index}.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(seconds), "-i", path,
                        "-vf", "scale=480:-1", "-frames:v", "1", str(image_path)], capture_output=True, check=True)
        with Image.open(image_path) as source:
            image = source.convert("RGB")
        images.append((seconds, image))
    tile_height = max(i.height for _,i in images) + 24
    mosaic = Image.new("RGB", (480*len(images), tile_height), "#101010")
    draw = ImageDraw.Draw(mosaic)
    for index, (seconds, image) in enumerate(images):
        mosaic.paste(image, (480*index, 24))
        draw.text((480*index+8, 4), f"{seconds:.1f}s", fill="white")
    mosaic_path = root / f"{key}_contact.jpg"
    mosaic.save(mosaic_path)
    from google.genai import types
    try:
        response = generate_content_with_pool([
        types.Part.from_bytes(data=mosaic_path.read_bytes(), mime_type="image/jpeg"),
        "Review these sampled frames from the selected documentary shot. Compare the actually visible subject, action, "
        "framing and context to the brief. Reject an unrelated scene, barely visible subject, wrong mechanism, obvious "
        "watermark, AI visual defect, unreadable scientific labels, or a clip that does not communicate the intended idea. "
        "Do not require perfect cinematography. Do not claim to have watched unsampled frames or infer hidden facts. "
        "Return JSON {\"usable\":true,\"reason\":\"concrete visible evidence\"}.\n"
        + json.dumps({"brief": beat.direction, "narration": beat.narration_span}, ensure_ascii=False),
    ], config={"response_mime_type": "application/json", "max_output_tokens": 8192, "temperature": .1,
               "automatic_function_calling": {"disable": True}})
    except Exception as exc:
        raise VisualReviewUnavailable(
            f"Bộ kiểm tra hình ảnh đang không khả dụng cho cảnh {beat.beat_id}. "
            f"Đã lưu asset và ảnh kiểm tra tại {mosaic_path}; chạy lại sẽ dùng cache."
        ) from exc
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", response.text.strip())
    result = json.loads(raw)
    if type(result.get("usable")) is not bool:
        raise ValueError("Invalid visual review result")
    result.update(method="sampled_shot_frames", contact_sheet=str(mosaic_path))
    cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def tokens(value):
    return set(re.findall(r"[a-z0-9]{3,}", str(value).casefold())) - {"the", "and", "video", "footage", "photo", "shot"}


def candidate_matches(beat, item):
    text = tokens(" ".join(str(item.get(k, "")) for k in ("title", "description", "categories")))
    required = beat.direction.get("required_terms", []) or [beat.semantic_subject]
    # Coarse shortlist only. Stock titles rarely name every contextual detail;
    # the semantic reviewer below must decide whether the whole shot fits.
    return bool(text) and any(bool(tokens(term) & text) for term in required if tokens(term))


def _digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _local_candidates(directory):
    # Explicit metadata: random local clips are never silently accepted.
    manifest = Path(directory) / "manifest.json"
    if not manifest.is_file():
        return []
    root = Path(directory).resolve()
    result = []
    for item in json.loads(manifest.read_text(encoding="utf-8")):
        path = (root / item.get("path", "")).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            continue
        if not item.get("license"):
            continue
        result.append({**item, "id": "local:" + _digest(path), "local_path": str(path), "source": "local_library"})
    return result


def resolve_asset(beat, cache_dir, local_dir, used, width, height):
    root = Path(cache_dir) / "science_assets"
    root.mkdir(parents=True, exist_ok=True)
    candidates = _local_candidates(local_dir)
    query_key = hashlib.sha256(json.dumps(beat.queries).encode()).hexdigest()[:20]
    search_cache = root / f"search_{query_key}.json"
    if search_cache.is_file():
        candidates += json.loads(search_cache.read_text(encoding="utf-8"))
    else:
        remote = []
        from core.pexels_client import search_cc_videos
        from core.wikimedia_client import _search_candidates
        for query in beat.queries[:2]:
            if beat.visual_type in {"footage", "archival", "photo"} and os.getenv("PEXELS_API_KEY"):
                for item in search_cc_videos(query, os.getenv("PEXELS_API_KEY"), per_page=8,
                                             orientation="landscape" if width >= height else "portrait",
                                             min_duration=1, max_duration=180):
                    remote.append({**item, "id": f"pexels:{item['id']}", "source": "pexels",
                                   "media_kind": "video", "download_url": item["url"],
                                   "license": "Pexels License", "license_url": "https://www.pexels.com/license/"})
            try:
                for item in _search_candidates(query, limit=8):
                    remote.append({**item, "id": f"commons:{item['id']}", "source": "commons"})
            except Exception as exc:
                logger.warning("[Science assets] Archive query unavailable: %s", type(exc).__name__)
        candidates += remote
        if remote:
            search_cache.write_text(json.dumps(remote, ensure_ascii=False), encoding="utf-8")
    unique = {}
    for item in candidates:
        if item["id"] in used or not candidate_matches(beat, item):
            continue
        if item.get("width") and item.get("height") and min(item["width"], item["height"]) < 360:
            continue
        if item.get("media_kind") == "video" and item.get("duration", 9999) < beat.duration:
            continue
        unique[item["id"]] = item
    candidates = list(unique.values())[:18]
    if not candidates:
        return None
    rank_key = hashlib.sha256(json.dumps([beat.direction, [c["id"] for c in candidates]], sort_keys=True).encode()).hexdigest()[:24]
    ranking_file = root / f"rank_{rank_key}.json"
    if ranking_file.is_file():
        ranking = json.loads(ranking_file.read_text(encoding="utf-8"))
    else:
        ranking = request_json(
            "Select assets for this documentary shot using actual candidate metadata, not keyword coincidence. "
            "Reject wrong subject, place, species, action, scientific mechanism or context. Reconstructions "
            "cannot stand in for genuine historical evidence. A topical image is not a mechanism explanation. "
            "Prefer moving footage when it shows the required action. Return {\"choices\":[{\"id\":\"exact candidate id\","
            "\"score\":0.0,\"reason\":\"visible/metadata support and limits\"}]}. Score .0–1; .7+ means a usable "
            "semantic match. Empty choices if nothing fits. Do not assert you viewed the video.\n"
            + json.dumps({"shot": beat.direction, "narration": beat.narration_span,
                          "candidates": [{k: c.get(k) for k in ("id", "title", "description", "media_kind", "width", "height", "duration")} for c in candidates]}, ensure_ascii=False),
            max_tokens=8192,
        )
        ranking_file.write_text(json.dumps(ranking, ensure_ascii=False), encoding="utf-8")
    choices = sorted(ranking.get("choices", []), key=lambda c: float(c.get("score", 0)), reverse=True)
    for choice in choices[:3]:
        item = unique.get(choice.get("id"))
        if item is None or float(choice.get("score", 0)) < .7:
            continue
        try:
            path = item.get("local_path")
            if not path:
                from core.wikimedia_client import _download_with_backoff
                ext = ".mp4" if item["media_kind"] == "video" else ".jpg"
                path = str(root / (hashlib.sha256(item["download_url"].encode()).hexdigest()[:24] + ext))
                if not Path(path).is_file():
                    temporary = Path(path + ".partial")
                    _download_with_backoff(item["download_url"], temporary)
                    temporary.replace(path)
            digest = _digest(path)
            if digest in used:
                continue
            visual_review = review_asset_frames(path, beat, root, item)
            if not visual_review.get("usable"):
                logger.info("[Science frame QA] Rejected %s: %s", item["id"], visual_review.get("reason", ""))
                continue
            used.update({item["id"], digest})
            return path, {**item, "sha256": digest, "selection": choice, "visual_review": visual_review,
                          "review_method": visual_review["method"]}
        except VisualReviewUnavailable:
            raise
        except Exception as exc:
            logger.warning("[Science assets] Candidate failed: %s", type(exc).__name__)
    return None
