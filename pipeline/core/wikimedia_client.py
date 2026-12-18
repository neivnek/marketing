"""Free-license scientific still-image retrieval from Wikimedia Commons."""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import time
from pathlib import Path
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
_HEADERS = {"User-Agent": "HybridScienceVideo/1.0 (local educational video tool)"}
_SEARCH_CACHE: dict[str, list[dict]] = {}
_COMMONS_COOLDOWN_UNTIL = 0.0
_ALLOWED_MIME = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "video/webm": ".webm", "video/mp4": ".mp4", "video/ogg": ".ogv",
}


def _plain_metadata(value) -> str:
    raw = value.get("value", "") if isinstance(value, dict) else str(value or "")
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def _license_is_reusable(license_name: str, usage_terms: str = "") -> bool:
    combined = f"{license_name} {usage_terms}".casefold()
    if any(term in combined for term in ("noncommercial", "non-commercial", "no derivatives", "fair use")):
        return False
    return any(term in combined for term in (
        "public domain", "cc0", "cc by", "cc-by", "creative commons attribution",
    ))


def _query_tokens(text: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]{3,}", text.casefold())
        if token not in {
            "the", "and", "with", "from", "real", "close", "footage", "documentary",
            "video", "image", "photo", "macro", "scientific", "illustration", "animation", "diagram",
        }
    }


def _candidate_score(candidate: dict, query: str) -> float:
    wanted = _query_tokens(query)
    haystack = _query_tokens(
        f"{candidate.get('title', '')} {candidate.get('description', '')} {candidate.get('categories', '')}"
    )
    overlap = len(wanted & haystack) / max(1, len(wanted))
    title_overlap = len(wanted & _query_tokens(candidate.get("title", ""))) / max(1, len(wanted))
    return overlap + title_overlap * 0.75


def _download_with_backoff(url: str, destination: Path) -> None:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with requests.get(url, stream=True, timeout=60, headers=_HEADERS) as response:
                if response.status_code == 429:
                    delay = min(6.0, float(response.headers.get("Retry-After", 1.5 * (attempt + 1))))
                    time.sleep(delay)
                    continue
                response.raise_for_status()
                with destination.open("wb") as output:
                    for chunk in response.iter_content(256 * 1024):
                        output.write(chunk)
                time.sleep(0.25)
                return
        except Exception as exc:
            last_error = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"download unavailable after retries: {last_error or 'HTTP 429'}")


def _search_candidates(query: str, limit: int = 12) -> list[dict]:
    global _COMMONS_COOLDOWN_UNTIL
    cache_key = f"{query.casefold()}::{limit}"
    if cache_key in _SEARCH_CACHE:
        return _SEARCH_CACHE[cache_key]
    if time.monotonic() < _COMMONS_COOLDOWN_UNTIL:
        return []
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": 6,
        "gsrlimit": limit,
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": 1920,
        "iiextmetadatalanguage": "en",
        "iiextmetadatafilter": "LicenseShortName|LicenseUrl|Artist|Credit|ImageDescription|Categories|UsageTerms",
        "format": "json",
        "formatversion": 2,
    }
    response = requests.get(COMMONS_API, params=params, timeout=20, headers=_HEADERS)
    if response.status_code == 429:
        retry_after = float(response.headers.get("Retry-After", 30) or 30)
        _COMMONS_COOLDOWN_UNTIL = time.monotonic() + max(30.0, retry_after)
        logger.warning("[Wikimedia] Rate limited; using local graphics for the next %.0fs.", max(30.0, retry_after))
        return []
    response.raise_for_status()
    candidates: list[dict] = []
    for page in response.json().get("query", {}).get("pages", []):
        info_list = page.get("imageinfo", []) or []
        if not info_list:
            continue
        info = info_list[0]
        mime = str(info.get("mime", ""))
        if mime not in _ALLOWED_MIME:
            continue
        media_size = int(info.get("size", 0) or 0)
        if mime.startswith("video/") and media_size > 40 * 1024 * 1024:
            continue
        metadata = info.get("extmetadata", {}) or {}
        license_name = _plain_metadata(metadata.get("LicenseShortName"))
        usage_terms = _plain_metadata(metadata.get("UsageTerms"))
        if not _license_is_reusable(license_name, usage_terms):
            continue
        title = str(page.get("title", "")).removeprefix("File:")
        candidates.append({
            "id": str(page.get("pageid", title)),
            "title": title,
            "mime": mime,
            "download_url": (
                info.get("url") if mime.startswith("video/")
                else info.get("thumburl") or info.get("url")
            ) or "",
            "page_url": f"https://commons.wikimedia.org/wiki/{quote(str(page.get('title', '')).replace(' ', '_'))}",
            "description": _plain_metadata(metadata.get("ImageDescription")),
            "categories": _plain_metadata(metadata.get("Categories")),
            "artist": _plain_metadata(metadata.get("Artist")),
            "credit": _plain_metadata(metadata.get("Credit")),
            "license": license_name,
            "license_url": _plain_metadata(metadata.get("LicenseUrl")),
            "media_kind": "video" if mime.startswith("video/") else "image",
            "bytes": media_size,
            "width": int(info.get("thumbwidth") or info.get("width") or 0),
            "height": int(info.get("thumbheight") or info.get("height") or 0),
        })
    candidates.sort(key=lambda item: _candidate_score(item, query), reverse=True)
    _SEARCH_CACHE[cache_key] = candidates
    return candidates


def fetch_wikimedia_media(
    queries: list[str],
    cache_dir: str,
    used_ids: set[str] | None = None,
    required_anchor: str = "",
) -> tuple[str, dict] | None:
    """Download the best unused, reusable Commons visual for the first useful query."""
    used_ids = used_ids if used_ids is not None else set()
    anchor_tokens = _query_tokens(required_anchor)
    media_dir = Path(cache_dir) / "wikimedia_media"
    media_dir.mkdir(parents=True, exist_ok=True)
    for raw_query in queries:
        query = " ".join(str(raw_query).split()[:10])[:100].strip()
        if not query:
            continue
        try:
            candidates = _search_candidates(query)
        except Exception as exc:
            logger.warning("[Wikimedia] Search failed for '%s': %s", query, exc)
            continue
        for candidate in candidates:
            if candidate["id"] in used_ids or not candidate["download_url"]:
                continue
            candidate_tokens = _query_tokens(
                f"{candidate.get('title', '')} {candidate.get('description', '')} {candidate.get('categories', '')}"
            )
            if anchor_tokens and not (anchor_tokens & candidate_tokens):
                continue
            if candidate.get("media_kind") == "video":
                # A long educational video may mention the entity somewhere
                # but show an unrelated title/presenter in its opening seconds.
                # Require the requested action/mechanism in its metadata too.
                intent_tokens = _query_tokens(query) - anchor_tokens
                if intent_tokens and not (intent_tokens & candidate_tokens):
                    continue
            digest = hashlib.sha256(candidate["download_url"].encode()).hexdigest()[:20]
            destination = media_dir / f"commons_{digest}{_ALLOWED_MIME[candidate['mime']]}"
            try:
                if not destination.is_file() or destination.stat().st_size == 0:
                    _download_with_backoff(candidate["download_url"], destination)
                record = {**candidate, "query": query, "local_path": str(destination.resolve())}
                destination.with_suffix(destination.suffix + ".license.json").write_text(
                    json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8",
                )
                used_ids.add(candidate["id"])
                logger.info("[Wikimedia] %s <- '%s' (%s)", candidate["title"], query, candidate["license"])
                return str(destination), record
            except Exception as exc:
                logger.warning("[Wikimedia] Download failed for %s: %s", candidate["title"], exc)
    return None


def fetch_wikimedia_image(
    queries: list[str],
    cache_dir: str,
    used_ids: set[str] | None = None,
    required_anchor: str = "",
) -> tuple[str, dict] | None:
    """Backward-compatible alias for callers that accept any visual media."""
    return fetch_wikimedia_media(queries, cache_dir, used_ids, required_anchor)
