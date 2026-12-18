"""
====================================================================
  Hybrid Zero-Cost Video Pipeline
  File: core/unsplash_client.py — Unsplash Photo Fetcher
====================================================================

Fetches high-quality CC0 photos from Unsplash API (free tier: 50 req/hr)
to use as static B-roll frames (then animated with Ken Burns effect via FFmpeg).

Integration point: broll_aggregator.py — Step 2.5 fallback (between Pixabay
and TikTok scraper). Only activated when UNSPLASH_ACCESS_KEY is set.

Free API: https://unsplash.com/developers
  - 50 requests/hour on the Demo plan
  - Photos can be used in productions (attribution required in metadata only)

24h cache: temp/unsplash_api_cache.db (same SQLite pattern as Pexels/Pixabay)
"""

import hashlib
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import requests

logger = logging.getLogger(__name__)

UNSPLASH_SEARCH_URL = "https://api.unsplash.com/search/photos"
UNSPLASH_RANDOM_URL = "https://api.unsplash.com/photos/random"
_HEADERS = {"User-Agent": "KhmerAdsGenerator/3.0"}
API_CACHE_HOURS = 24


# ── 24h API Response Cache ────────────────────────────────────────

def _get_cache_db(temp_dir: str) -> sqlite3.Connection:
    """Open (or create) the Unsplash 24h response cache."""
    os.makedirs(temp_dir, exist_ok=True)
    db_path = os.path.join(temp_dir, "unsplash_cache.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS photo_cache (
            cache_key  TEXT PRIMARY KEY,
            query      TEXT NOT NULL,
            response   TEXT NOT NULL,
            cached_at  TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn


def _cache_key(query: str, count: int) -> str:
    raw = f"unsplash::{query.strip().lower()}::{count}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _read_cache(conn: sqlite3.Connection, key: str) -> Optional[list]:
    cutoff = (datetime.utcnow() - timedelta(hours=API_CACHE_HOURS)).isoformat()
    row = conn.execute(
        "SELECT response FROM photo_cache WHERE cache_key=? AND cached_at > ?",
        (key, cutoff),
    ).fetchone()
    if row:
        try:
            return json.loads(row[0])
        except Exception:
            return None
    return None


def _write_cache(conn: sqlite3.Connection, key: str, query: str, results: list) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO photo_cache (cache_key, query, response, cached_at)
           VALUES (?, ?, ?, ?)""",
        (key, query, json.dumps(results, ensure_ascii=False), datetime.utcnow().isoformat()),
    )
    conn.commit()


# ── Core Fetch Function ───────────────────────────────────────────

def fetch_unsplash_photos(
    query: str,
    access_key: str,
    n_photos: int = 3,
    orientation: str = "portrait",
    temp_dir: str = "temp",
) -> list[str]:
    """
    Search and download photos from Unsplash API.

    Parameters
    ----------
    query       : Search keyword (e.g. "beauty product skincare")
    access_key  : Unsplash API Access Key (from .env UNSPLASH_ACCESS_KEY)
    n_photos    : Number of photos to download
    orientation : "portrait" | "landscape" | "squarish"
    temp_dir    : Temporary directory to save downloaded photos

    Returns
    -------
    list[str] — Local JPEG file paths of downloaded photos.
                [] if no key or all requests fail.
    """
    if not access_key:
        logger.debug("[Unsplash] No UNSPLASH_ACCESS_KEY — skipping Unsplash.")
        return []

    conn = _get_cache_db(temp_dir)
    key = _cache_key(query, n_photos)

    # Check 24h cache first
    cached = _read_cache(conn, key)
    if cached is not None:
        logger.debug(f"[Unsplash] Cache HIT for '{query}'")
        photos = cached
    else:
        headers = {
            "Authorization": f"Client-ID {access_key}",
            **_HEADERS,
        }
        params = {
            "query":       query,
            "per_page":    min(n_photos * 2, 10),  # over-fetch, then filter
            "orientation": orientation,
            "content_filter": "high",               # safe content only
        }
        try:
            resp = requests.get(
                UNSPLASH_SEARCH_URL, headers=headers, params=params, timeout=15
            )
            resp.raise_for_status()
            data = resp.json()
            photos = data.get("results", [])
            _write_cache(conn, key, query, photos)
            logger.info(f"[Unsplash] API returned {len(photos)} photos for '{query}'")
        except Exception as exc:
            logger.warning(f"[Unsplash] Search failed: {exc}")
            conn.close()
            return []

    conn.close()

    # Download photos
    photo_dir = os.path.join(temp_dir, "unsplash_photos")
    os.makedirs(photo_dir, exist_ok=True)
    paths = []

    for photo in photos:
        if len(paths) >= n_photos:
            break

        photo_id = photo.get("id", "unknown")
        # Use "regular" size (~1080px wide) for portrait; fallback to "small"
        urls = photo.get("urls", {})
        url = urls.get("regular") or urls.get("small")
        if not url:
            continue

        dest = os.path.join(photo_dir, f"unsplash_{photo_id}.jpg")
        if Path(dest).exists():
            paths.append(dest)
            continue

        try:
            with requests.get(url, stream=True, timeout=30, headers=_HEADERS) as r:
                r.raise_for_status()
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(chunk_size=256 * 1024):
                        f.write(chunk)
            time.sleep(0.2)  # Be gentle with the API
            paths.append(dest)
        except Exception as exc:
            logger.warning(f"[Unsplash] Download failed ({photo_id}): {exc}")
            continue

    logger.info(f"[Unsplash] Downloaded {len(paths)}/{n_photos} photos for '{query}'")
    return paths


def photo_to_video_ken_burns(
    photo_path: str,
    output_path: str,
    duration: float = 4.0,
    width: int = 1080,
    height: int = 1920,
    effect: str = "zoom_in",   # "zoom_in" | "zoom_out" | "pan_right" | "pan_left"
) -> str:
    """
    Convert a still photo to a video clip using Ken Burns effect (zoom/pan).

    Uses FFmpeg zoompan filter. Output is a portrait MP4 clip with no audio.

    Parameters
    ----------
    photo_path  : Input JPEG/PNG file
    output_path : Output MP4 path
    duration    : Clip length in seconds (default: 4s)
    width, height : Output resolution (default: 1080x1920 portrait)
    effect      : Animation style

    Returns
    -------
    str — Path to the generated MP4 clip.
    """
    import subprocess

    fps = 30
    total_frames = int(duration * fps)

    # Ken Burns zoompan expressions
    EFFECTS = {
        "zoom_in":  (
            f"zoompan=z='min(zoom+0.0015,1.5)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={total_frames}:s={width}x{height}:fps={fps}"
        ),
        "zoom_out": (
            f"zoompan=z='if(lte(zoom,1.0),1.5,max(1.001,zoom-0.0015))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={total_frames}:s={width}x{height}:fps={fps}"
        ),
        "pan_right": (
            f"zoompan=z='1.3':x='if(lte(on,1),0,x+1.5)':y='ih/2-(ih/zoom/2)'"
            f":d={total_frames}:s={width}x{height}:fps={fps}"
        ),
        "pan_left": (
            f"zoompan=z='1.3':x='if(lte(on,1),(iw/zoom)-1,x-1.5)':y='ih/2-(ih/zoom/2)'"
            f":d={total_frames}:s={width}x{height}:fps={fps}"
        ),
    }

    vf = EFFECTS.get(effect, EFFECTS["zoom_in"])
    # Chain: scale first to fit portrait, then zoompan
    scale_vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},"
        f"format=yuv420p,"
        f"{vf}"
    )

    os.makedirs(str(Path(output_path).parent), exist_ok=True)

    cmd = [
        "ffmpeg", "-y",
        "-loop", "1",
        "-i", photo_path,
        "-vf", scale_vf,
        "-t", str(duration),
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "22",
        "-pix_fmt", "yuv420p",
        "-an",
        output_path,
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"[Unsplash] Ken Burns failed: {result.stderr[-400:]}")

    logger.info(f"[Unsplash] Ken Burns clip ready: {Path(output_path).name} ({effect})")
    return output_path


def fetch_unsplash_as_clips(
    query: str,
    access_key: str,
    duration_sec: float,
    n_clips: int = 2,
    temp_dir: str = "temp",
    out_w: int = 1080,
    out_h: int = 1920,
) -> list[str]:
    """
    High-level helper: fetch Unsplash photos + convert to Ken Burns video clips.

    This is the function called by broll_aggregator.py.

    Returns list of portrait MP4 paths ready to be assembled.
    """
    import random

    photos = fetch_unsplash_photos(
        query=query,
        access_key=access_key,
        n_photos=n_clips,
        orientation="portrait",
        temp_dir=temp_dir,
    )

    if not photos:
        return []

    effects = ["zoom_in", "zoom_out", "pan_right", "pan_left"]
    clips = []
    clip_dir = os.path.join(temp_dir, "unsplash_clips")
    os.makedirs(clip_dir, exist_ok=True)

    for i, photo_path in enumerate(photos[:n_clips]):
        effect = effects[i % len(effects)]
        slug = Path(photo_path).stem
        out_path = os.path.join(clip_dir, f"{slug}_{effect}.mp4")

        try:
            photo_to_video_ken_burns(
                photo_path=photo_path,
                output_path=out_path,
                duration=duration_sec,
                width=out_w,
                height=out_h,
                effect=effect,
            )
            clips.append(out_path)
        except Exception as exc:
            logger.warning(f"[Unsplash] Clip conversion failed ({photo_path}): {exc}")

    logger.info(f"[Unsplash] Ready: {len(clips)} Ken Burns clips for '{query}'")
    return clips
