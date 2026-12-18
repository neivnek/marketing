"""Stage 1 orchestration: product image->keywords, 3-source 9:16 search, Range proxy, and source.mp4 ingest."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import os
import shutil
import socket
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
from urllib.parse import ParseResult, unquote, urljoin, urlparse
from uuid import uuid4

import httpx
import yt_dlp
from fastapi.responses import JSONResponse, StreamingResponse
from PIL import Image

from webapp import llm_service, media_utils
from webapp.config import (
    ensure_craw_namespace,
    ensure_pipeline_sys_path,
    get_settings,
)
from webapp.job_store import JobStore, default_job_store
from webapp.services import bilibili_crawler, fb_ads_crawler
from webapp.services.bilibili_crawler import is_valid_vertical_9_16

SUPPORTED_SOURCES = ("youtube", "bilibili", "facebook_ads")

# Short in-memory cache (5 minutes) for successful per-source searches so repeat
# queries return instantly without re-crawling upstream sites.
_SEARCH_CACHE: Dict[tuple, tuple[float, Dict[str, Any]]] = {}
_SEARCH_CACHE_TTL_S = 300.0
_PER_SOURCE_TIMEOUT_S = float(os.getenv("STAGE1_SOURCE_TIMEOUT_S", "40"))
_STREAM_URL_CACHE: Dict[str, tuple[float, str]] = {}
_STREAM_URL_CACHE_TTL_S = 600.0

_PLACEHOLDER_IDENTITY_VALUES = frozenset(
    {
        "unknown",
        "none",
        "n/a",
        "na",
        "n.a.",
        "null",
        "generic",
        "unbranded",
        "tbd",
        "unknown brand",
        "no brand",
    }
)
_LEADING_PLACEHOLDER_TOKENS = frozenset(
    {"unknown", "none", "n/a", "na", "null", "generic", "unbranded", "tbd"}
)


class UpstreamDownloadError(RuntimeError):
    """Raised when downloading or probing a remote Stage 1 video fails."""

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _validate_image_file(image_path: Path) -> None:
    if not image_path.is_file():
        raise FileNotFoundError(f"Image file not found: {image_path}")
    if image_path.stat().st_size <= 0:
        raise ValueError("Uploaded image file is empty.")
    try:
        with Image.open(image_path) as img:
            img.verify()
    except Exception as exc:
        raise ValueError(f"Invalid or corrupted image file: {exc}") from exc


def _extract_ocr_hint_safe(image_path: Path) -> str:
    """Optional free local RapidOCR fallback when cloud VLM fails."""
    try:
        from rapidocr_onnxruntime import RapidOCR

        ocr = RapidOCR()
        result, _ = ocr(str(image_path))
        if not result:
            return ""
        texts = [str(row[1]).strip() for row in result if len(row) >= 2 and str(row[1]).strip()]
        return " ".join(texts)[:240]
    except Exception:
        return ""


def _clean_identity_value(value: Any) -> str:
    cleaned = " ".join(str(value or "").split()).strip()
    if not cleaned:
        return ""
    if cleaned.lower() in _PLACEHOLDER_IDENTITY_VALUES:
        return ""
    return cleaned


def _is_placeholder_keyword(kw: str) -> bool:
    norm = " ".join(str(kw or "").split()).strip()
    if not norm:
        return True
    low = norm.lower()
    if low in _PLACEHOLDER_IDENTITY_VALUES:
        return True
    first_tok = low.split()[0]
    return first_tok in _LEADING_PLACEHOLDER_TOKENS


def _build_keywords_from_identity(
    name_guess: str,
    brand_guess: str,
    category: str,
    ocr_text: str,
    product_name: str,
) -> List[str]:
    candidates: List[str] = []
    name = _clean_identity_value(name_guess)
    brand = _clean_identity_value(brand_guess)
    cat = _clean_identity_value(category)
    hint = _clean_identity_value(product_name)

    if brand and name and brand.lower() not in name.lower():
        candidates.append(f"{brand} {name}".strip())
    if name and name.lower() != "product":
        candidates.append(name)
    if hint:
        candidates.append(hint)
    if cat and cat.lower() not in ("general", "product"):
        candidates.append(cat)
    if name and cat and cat.lower() not in ("general", "product") and cat.lower() not in name.lower():
        candidates.append(f"{name} {cat}".strip())

    ocr_clean = " ".join((ocr_text or "").split())
    if ocr_clean and len(ocr_clean) >= 3:
        short_ocr = " ".join(ocr_clean.split()[:5]).strip(" ,.;:-")
        if (
            short_ocr
            and short_ocr.lower() != "product"
            and not _is_placeholder_keyword(short_ocr)
        ):
            candidates.append(short_ocr)

    deduped: List[str] = []
    seen = set()
    for kw in candidates:
        norm = " ".join(kw.split())
        if not norm:
            continue
        low = norm.lower()
        if low in seen:
            continue
        seen.add(low)
        deduped.append(norm)
        if len(deduped) >= 6:
            break

    if not deduped:
        deduped.append(hint or "product review")
    return deduped


def extract_keywords_from_image(image_path: str | Path, product_name: str = "") -> Dict[str, Any]:
    """
    Validate an uploaded product image, invoke `pipeline/core/product_intelligence.py`,
    and fall back to free local OCR + free LLM pool if Gemini returns generic fallback.
    """
    path = Path(image_path).resolve()
    _validate_image_file(path)

    ensure_pipeline_sys_path()
    from core import gemini_pool, product_intelligence

    api_keys = gemini_pool.get_all_api_keys()
    primary_key = api_keys[0] if api_keys else ""

    identity = None
    try:
        identity = product_intelligence.identify_product_from_image(
            image_path=str(path),
            api_key=primary_key,
            product_name=product_name,
        )
    except Exception:
        identity = product_intelligence.ProductIdentity(
            name_guess=(product_name or "").strip() or "product",
            category="general",
            confidence=0.3 if not product_name.strip() else 0.7,
        )

    is_generic_fallback = (
        identity.name_guess.strip().lower() in ("", "product")
        and float(identity.confidence or 0.0) <= 0.35
    )

    if is_generic_fallback:
        ocr_hint = _extract_ocr_hint_safe(path)
        if ocr_hint and not identity.ocr_text:
            identity.ocr_text = ocr_hint

        llm_status = llm_service.get_llm_status(probe_network=False)
        has_free_llm = bool(
            llm_status.get("gemini_keys")
            or llm_status.get("groq_keys")
            or llm_status.get("free_providers")
        )
        if has_free_llm and (ocr_hint or product_name.strip()):
            try:
                prompt = (
                    "Given this product OCR text and optional product hint, extract short video search keywords.\n"
                    f"Product hint: {product_name.strip() or 'none'}\n"
                    f"Image OCR text: {ocr_hint or 'none'}\n"
                    'Rules: If brand_guess or category is unknown, return "" (never output Unknown, N/A, None, Null, Generic, Unbranded, or TBD).\n'
                    'Return strictly JSON: {"name_guess": "...", "brand_guess": "", "category": "...", "keywords": ["..."]}'
                )
                parsed, _meta = llm_service.generate_json(prompt=prompt, prefer_fast=True)
                if isinstance(parsed, dict):
                    cleaned_name = _clean_identity_value(parsed.get("name_guess"))
                    cleaned_brand = _clean_identity_value(parsed.get("brand_guess"))
                    cleaned_cat = _clean_identity_value(parsed.get("category"))
                    if cleaned_name:
                        identity.name_guess = cleaned_name[:120]
                    if parsed.get("brand_guess") is not None:
                        identity.brand_guess = cleaned_brand[:80]
                    if cleaned_cat:
                        identity.category = cleaned_cat[:80]
                    identity.confidence = max(float(identity.confidence or 0.0), 0.6)
                    extra_kws = parsed.get("keywords")
                    if isinstance(extra_kws, list) and extra_kws:
                        keywords = _build_keywords_from_identity(
                            identity.name_guess,
                            identity.brand_guess,
                            identity.category,
                            identity.ocr_text,
                            product_name,
                        )
                        for k in extra_kws:
                            ks = " ".join(str(k or "").split())
                            if (
                                ks
                                and not _is_placeholder_keyword(ks)
                                and ks.lower() not in {x.lower() for x in keywords}
                            ):
                                keywords.append(ks)
                            if len(keywords) >= 6:
                                break
                        return {
                            "identity": asdict(identity),
                            "keywords": keywords,
                            "primary_keyword": keywords[0],
                        }
            except Exception:
                pass

    keywords = _build_keywords_from_identity(
        identity.name_guess,
        identity.brand_guess,
        identity.category,
        identity.ocr_text,
        product_name,
    )
    return {
        "identity": asdict(identity),
        "keywords": keywords,
        "primary_keyword": keywords[0],
    }


def normalize_video_item(
    raw: Dict[str, Any],
    source: str,
    allow_any_duration: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Normalize a raw source crawler item to unified `VideoItem` schema and enforce
    height > width, abs(w/h - 9/16) <= 0.12, and duration > 0 (<= 60.0s unless allow_any_duration=True).
    """
    if not isinstance(raw, dict):
        return None

    w = raw.get("width")
    h = raw.get("height")
    dur = raw.get("duration")
    if not is_valid_vertical_9_16(w, h, dur, allow_any_duration=allow_any_duration):
        return None

    width = int(w)
    height = int(h)
    duration = round(float(dur), 3)
    url = str(raw.get("url") or "").strip()
    if not url:
        return None

    preview_url = str(raw.get("preview_url") or url).strip()
    thumb = str(raw.get("thumbnail_url") or raw.get("thumbnail") or "").strip()
    views = raw.get("views")
    if views is None:
        views = raw.get("view_count")
    try:
        views_int = max(0, int(views or 0))
    except (TypeError, ValueError):
        views_int = 0

    requires_proxy = raw.get("requires_proxy")
    if requires_proxy is None:
        requires_proxy = True

    return {
        "id": str(raw.get("id") or f"{source}_{uuid4().hex[:8]}"),
        "source": source,
        "title": str(raw.get("title") or "Untitled Video").strip(),
        "url": url,
        "preview_url": preview_url,
        "thumbnail_url": thumb,
        "channel": str(raw.get("channel") or source).strip(),
        "duration": duration,
        "width": width,
        "height": height,
        "aspect_ratio": round(width / height, 4),
        "views": views_int,
        "requires_proxy": bool(requires_proxy),
    }


def _search_youtube_shorts_sync(
    query: str,
    limit: int,
    allow_any_duration: bool = False,
) -> Dict[str, Any]:
    ensure_craw_namespace()
    import crawVideoYoutube.core.youtube_engine as youtube_engine

    engine = youtube_engine.YouTubeEngine()
    raw_items = engine.search(
        query=query,
        limit=limit,
        video_type="all" if allow_any_duration else "shorts",
    )
    items: List[Dict[str, Any]] = []
    for raw in raw_items or []:
        norm = normalize_video_item(raw, "youtube", allow_any_duration=allow_any_duration)
        if norm is not None:
            items.append(norm)
        elif allow_any_duration and isinstance(raw, dict):
            # When allow_any_duration=True, also accept non-9:16 YouTube videos of any duration
            dur = float(raw.get("duration") or 0)
            url = str(raw.get("url") or "").strip()
            if dur > 0 and url:
                w = int(raw.get("width") or 1280)
                h = int(raw.get("height") or 720)
                views = raw.get("views") if raw.get("views") is not None else raw.get("view_count")
                try:
                    views_int = max(0, int(views or 0))
                except (TypeError, ValueError):
                    views_int = 0
                items.append({
                    "id": str(raw.get("id") or f"youtube_{uuid4().hex[:8]}"),
                    "source": "youtube",
                    "title": str(raw.get("title") or "Untitled Video").strip(),
                    "url": url,
                    "preview_url": str(raw.get("preview_url") or url).strip(),
                    "thumbnail_url": str(raw.get("thumbnail_url") or raw.get("thumbnail") or "").strip(),
                    "channel": str(raw.get("channel") or "youtube").strip(),
                    "duration": round(dur, 3),
                    "width": w,
                    "height": h,
                    "aspect_ratio": round(w / max(1, h), 4),
                    "views": views_int,
                    "requires_proxy": True,
                })

    if items:
        return {
            "items": items[:limit],
            "status": {
                "status": "ok",
                "count": len(items[:limit]),
                "message": (
                    f"Tìm thấy {len(items[:limit])} video YouTube (mọi thời lượng)."
                    if allow_any_duration
                    else f"Tìm thấy {len(items[:limit])} YouTube Shorts 9:16."
                ),
            },
        }
    return {
        "items": [],
        "status": {
            "status": "empty",
            "count": 0,
            "message": "Không tìm thấy video YouTube phù hợp.",
        },
    }


_QUERY_TRANS_CACHE: Dict[Tuple[str, str], str] = {}


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _translate_query_sync(query: str, target_lang: str) -> str:
    key = (query.strip().lower(), target_lang)
    if key in _QUERY_TRANS_CACHE:
        return _QUERY_TRANS_CACHE[key]
    try:
        from deep_translator import GoogleTranslator

        translated = GoogleTranslator(source="auto", target=target_lang).translate(query.strip())
        clean = str(translated or "").strip()
        if clean:
            if len(_QUERY_TRANS_CACHE) > 256:
                _QUERY_TRANS_CACHE.clear()
            _QUERY_TRANS_CACHE[key] = clean
            return clean
    except Exception:
        pass
    return query


async def _run_source_search(
    source: str,
    query: str,
    limit: int,
    country: str,
    cookies: Dict[str, Any],
    allow_any_duration: bool = False,
    multilingual_search: bool = False,
) -> Dict[str, Any]:
    effective_query = query
    if multilingual_search and source == "bilibili" and not _has_cjk(query):
        try:
            effective_query = await asyncio.wait_for(
                asyncio.to_thread(_translate_query_sync, query, "zh-CN"),
                timeout=4.0,
            )
        except Exception:
            effective_query = query

    raw_cookie = cookies.get(source)
    cookie_sig = (
        hashlib.sha256(str(raw_cookie).encode("utf-8", errors="ignore")).hexdigest()[:12]
        if raw_cookie
        else ""
    )
    cache_key = (
        source,
        effective_query.lower(),
        int(limit),
        str(country or "ALL").upper(),
        cookie_sig,
        bool(allow_any_duration),
    )
    now = time.monotonic()
    cached = _SEARCH_CACHE.get(cache_key)
    if cached is not None:
        ts, payload = cached
        if (now - ts) < _SEARCH_CACHE_TTL_S:
            return payload
        _SEARCH_CACHE.pop(cache_key, None)

    try:
        if source == "youtube":
            coro = asyncio.to_thread(_search_youtube_shorts_sync, effective_query, limit, allow_any_duration)
        elif source == "bilibili":
            coro = bilibili_crawler.search_bilibili_916(
                query=effective_query,
                limit=limit,
                cookies=cookies.get("bilibili"),
                allow_any_duration=allow_any_duration,
            )
        elif source == "facebook_ads":
            coro = fb_ads_crawler.search_fb_ads_916(
                query=effective_query,
                limit=limit,
                country=country,
                cookies=cookies.get("facebook_ads"),
            )
        else:
            return {
                "items": [],
                "status": {
                    "status": "error",
                    "count": 0,
                    "message": f"Nguồn không hỗ trợ: {source}",
                },
            }

        res = await asyncio.wait_for(coro, timeout=_PER_SOURCE_TIMEOUT_S)
        # If multilingual_search is enabled and original non-English query returned 0 items on youtube/facebook_ads, retry in English
        if (
            multilingual_search
            and source in ("youtube", "facebook_ads")
            and isinstance(res, dict)
            and not res.get("items")
        ):
            try:
                en_query = await asyncio.wait_for(
                    asyncio.to_thread(_translate_query_sync, query, "en"),
                    timeout=4.0,
                )
            except Exception:
                en_query = ""
            if en_query and en_query.lower() != effective_query.lower():
                if source == "youtube":
                    retry_coro = asyncio.to_thread(_search_youtube_shorts_sync, en_query, limit, allow_any_duration)
                else:
                    retry_coro = fb_ads_crawler.search_fb_ads_916(
                        query=en_query,
                        limit=limit,
                        country=country,
                        cookies=cookies.get("facebook_ads"),
                    )
                res = await asyncio.wait_for(retry_coro, timeout=_PER_SOURCE_TIMEOUT_S)

        if isinstance(res, dict) and (res.get("status") or {}).get("status") == "ok" and res.get("items"):
            if len(_SEARCH_CACHE) > 128:
                _SEARCH_CACHE.clear()
            _SEARCH_CACHE[cache_key] = (time.monotonic(), res)
        return res
    except asyncio.TimeoutError:
        return {
            "items": [],
            "status": {
                "status": "error",
                "count": 0,
                "message": f"Nguồn {source} phản hồi quá {int(_PER_SOURCE_TIMEOUT_S)}s (tự bỏ qua để không làm chậm).",
            },
        }
    except Exception as exc:
        return {
            "items": [],
            "status": {
                "status": "error",
                "count": 0,
                "message": f"Lỗi tìm kiếm nguồn {source}: {str(exc)[:180]}",
            },
        }


async def search_all_sources(
    query: str,
    sources: Optional[List[str]] = None,
    limit_per_source: int = 10,
    country: str = "ALL",
    cookies: Optional[Dict[str, Any]] = None,
    allow_any_duration: bool = False,
    multilingual_search: bool = False,
) -> Dict[str, Any]:
    """
    Search requested sources concurrently with per-source error isolation.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        raise ValueError("Search query must not be empty.")

    clamped_limit = max(1, min(int(limit_per_source or 10), 50))
    req_sources: List[str] = []
    for s in sources or list(SUPPORTED_SOURCES):
        key = str(s).strip().lower()
        if key and key not in req_sources:
            req_sources.append(key)
    if not req_sources:
        req_sources = list(SUPPORTED_SOURCES)

    cookie_map = cookies if isinstance(cookies, dict) else {}
    tasks = [
        _run_source_search(
            src,
            cleaned_query,
            clamped_limit,
            country,
            cookie_map,
            allow_any_duration=allow_any_duration,
            multilingual_search=multilingual_search,
        )
        for src in req_sources
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    unified_items: List[Dict[str, Any]] = []
    source_statuses: Dict[str, Dict[str, Any]] = {}

    for src, res in zip(req_sources, results):
        if isinstance(res, Exception):
            source_statuses[src] = {
                "status": "error",
                "count": 0,
                "message": f"Lỗi tìm kiếm nguồn {src}: {str(res)[:180]}",
            }
            continue

        raw_items = res.get("items") or []
        valid_for_src: List[Dict[str, Any]] = []
        for raw in raw_items:
            norm = normalize_video_item(raw, src, allow_any_duration=allow_any_duration)
            if norm is not None:
                valid_for_src.append(norm)
            elif allow_any_duration and isinstance(raw, dict) and raw.get("url"):
                valid_for_src.append(raw)

        st = dict(res.get("status") or {})
        st_name = str(st.get("status") or ("ok" if valid_for_src else "empty"))
        if st_name == "ok" and not valid_for_src:
            st_name = "empty"
        st["status"] = st_name
        st["count"] = len(valid_for_src)
        st.setdefault("message", "")
        source_statuses[src] = st
        unified_items.extend(valid_for_src)

    return {
        "items": unified_items,
        "source_statuses": source_statuses,
    }


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


_LOOPBACK_MEDIA_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm")
_BLOCKED_LOOPBACK_PORTS = {
    3000,
    3306,
    5000,
    5432,
    6379,
    8000,
    8080,
    8888,
    9000,
    9200,
    11434,
}


def _is_ephemeral_loopback_media_url(parsed: ParseResult, ip_literal: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Allow unauthenticated 127.0.0.1:<ephemeral_port>/*.mp4|mov|m4v|webm media servers only."""
    if ip_literal != ipaddress.IPv4Address("127.0.0.1"):
        return False
    if (parsed.hostname or "").strip() != "127.0.0.1":
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is None or port < 1024 or port > 65535:
        return False

    settings = get_settings()
    opencut_port = urlparse(settings.opencut_url).port or 3000
    blocked_ports = _BLOCKED_LOOPBACK_PORTS | {settings.port, opencut_port}
    if port in blocked_ports:
        return False

    if parsed.params or parsed.query or parsed.fragment:
        return False

    path = parsed.path or ""
    decoded_segments = [seg for seg in unquote(path).split("/") if seg]
    if ".." in decoded_segments:
        return False
    return path.lower().endswith(_LOOPBACK_MEDIA_EXTENSIONS)


def _is_obfuscated_ip_host(host: str) -> bool:
    """Detect non-canonical IPv4 numeric/octal/hex/shortened host literals before DNS."""
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return True
    try:
        ipaddress.ip_address(h)
        return False
    except ValueError:
        pass

    if h.startswith("0x"):
        try:
            int(h, 16)
            return True
        except ValueError:
            pass
    if h.isdigit():
        return True

    parts = h.split(".")
    if 1 <= len(parts) <= 4:
        all_numeric_like = True
        has_obfuscated_part = False
        for p in parts:
            if not p:
                all_numeric_like = False
                break
            if p.startswith("0x"):
                try:
                    int(p, 16)
                    has_obfuscated_part = True
                    continue
                except ValueError:
                    all_numeric_like = False
                    break
            if p.isdigit():
                if len(p) > 1 and p.startswith("0"):
                    has_obfuscated_part = True
                continue
            all_numeric_like = False
            break
        if all_numeric_like and (len(parts) < 4 or has_obfuscated_part):
            return True
    return False


def validate_proxy_url(url: str, *, allow_ephemeral_loopback_media: bool = True) -> str:
    """Validate remote http/https proxy URL and block SSRF targets."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Missing url parameter")
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme for proxy: {parsed.scheme!r}")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("Invalid URL host")

    host = parsed.hostname.strip().lower().rstrip(".")
    if not host:
        raise ValueError("Invalid URL host")
    if host in {"localhost", "0.0.0.0", "metadata.google.internal"} or host.endswith(
        (".localhost", ".local", ".internal")
    ):
        raise ValueError(f"Forbidden local/internal host: {host}")

    if _is_obfuscated_ip_host(host):
        raise ValueError(f"Forbidden obfuscated/non-canonical IP host: {host}")

    try:
        ip_literal = ipaddress.ip_address(host)
        if _is_forbidden_ip(ip_literal):
            if allow_ephemeral_loopback_media and _is_ephemeral_loopback_media_url(parsed, ip_literal):
                return raw
            raise ValueError(f"Forbidden private/loopback IP target: {host}")
        return raw
    except ValueError as exc:
        if "Forbidden" in str(exc):
            raise

    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            addr_str = info[4][0].split("%")[0]
            try:
                resolved_ip = ipaddress.ip_address(addr_str)
                if _is_forbidden_ip(resolved_ip):
                    raise ValueError(f"Forbidden resolved IP target: {addr_str}")
            except ValueError as ip_exc:
                if "Forbidden" in str(ip_exc):
                    raise
    except socket.gaierror:
        # Allow mock/unresolvable hostnames when HTTP client transport intercepts them
        pass

    return raw


def _resolve_stream_url_cached(page_url: str, source: str = "youtube", cookie: Optional[str] = None) -> str:
    cache_key = f"{source}|{page_url}"
    now = time.monotonic()
    cached = _STREAM_URL_CACHE.get(cache_key)
    if cached is not None:
        ts, resolved = cached
        if (now - ts) < _STREAM_URL_CACHE_TTL_S:
            return resolved
        _STREAM_URL_CACHE.pop(cache_key, None)

    opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "ignore_no_formats_error": True,
    }
    if source == "bilibili":
        opts["http_headers"] = {"Referer": "https://www.bilibili.com/", "User-Agent": _DEFAULT_USER_AGENT}
        if cookie:
            _, _, header_val = bilibili_crawler.parse_bilibili_cookies(cookie)
            if header_val:
                opts["http_headers"]["Cookie"] = header_val
    node_path = shutil.which("node")
    if node_path:
        opts["js_runtimes"] = {"node": {"path": node_path}}

    def _is_direct_http_video(fmt: Dict[str, Any]) -> bool:
        u = fmt.get("url")
        if not isinstance(u, str) or not u.startswith(("http://", "https://")):
            return False
        proto = str(fmt.get("protocol") or "").lower()
        if proto and proto not in ("http", "https"):
            return False
        ext = str(fmt.get("ext") or "").lower()
        if ext in ("mhtml", "m3u8"):
            return False
        if ".m3u8" in u.lower():
            return False
        vcodec = str(fmt.get("vcodec") or "").lower()
        if not vcodec or vcodec == "none":
            return False
        return True

    def _select_best_format_url(formats: List[Dict[str, Any]]) -> Optional[str]:
        candidates = [f for f in formats if isinstance(f, dict) and _is_direct_http_video(f)]
        if not candidates:
            return None

        def _score(fmt: Dict[str, Any]) -> Tuple[int, int, float]:
            ext = str(fmt.get("ext") or "").lower()
            vcodec = str(fmt.get("vcodec") or "").lower()
            acodec = str(fmt.get("acodec") or "").lower()
            has_audio = bool(acodec and acodec != "none")
            is_mp4 = ext == "mp4"
            is_avc1 = vcodec.startswith("avc1")
            if is_mp4 and is_avc1 and has_audio:
                tier = 5
            elif is_mp4 and has_audio:
                tier = 4
            elif is_mp4 and is_avc1:
                tier = 3
            elif is_mp4:
                tier = 2
            else:
                tier = 1
            height = int(fmt.get("height") or 0)
            tbr = float(fmt.get("tbr") or 0.0)
            return (tier, height, tbr)

        best_fmt = max(candidates, key=_score)
        return str(best_fmt["url"])

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(page_url, download=False)
        if not isinstance(info, dict):
            raise ValueError(f"Unable to resolve {source} stream URL")
        selected = _select_best_format_url(info.get("formats") or [])
        if selected:
            _STREAM_URL_CACHE[cache_key] = (time.monotonic(), selected)
            return selected
        direct = info.get("url")
        if (
            isinstance(direct, str)
            and direct.startswith(("http://", "https://"))
            and ".m3u8" not in direct.lower()
        ):
            _STREAM_URL_CACHE[cache_key] = (time.monotonic(), direct)
            return direct
    raise ValueError(f"No playable {source} stream URL found")


def _resolve_youtube_stream_sync(page_url: str) -> str:
    return _resolve_stream_url_cached(page_url, source="youtube")


def build_proxy_headers(
    source: str = "",
    range_header: Optional[str] = None,
    cookie: Optional[str] = None,
) -> Dict[str, str]:
    src = (source or "").strip().lower()
    headers: Dict[str, str] = {
        "User-Agent": _DEFAULT_USER_AGENT,
        "Accept": "*/*",
    }
    if src == "bilibili":
        headers["Referer"] = "https://www.bilibili.com/"
        headers["Origin"] = "https://www.bilibili.com"
        if cookie:
            _, _, header_val = bilibili_crawler.parse_bilibili_cookies(cookie)
            if header_val:
                headers["Cookie"] = header_val
    elif src in ("facebook", "facebook_ads"):
        headers["Referer"] = "https://www.facebook.com/"
        if cookie:
            _, _, header_val = fb_ads_crawler.parse_facebook_cookies(cookie)
            if header_val:
                headers["Cookie"] = header_val
    elif src == "youtube":
        headers["Referer"] = "https://www.youtube.com/"
        if cookie:
            headers["Cookie"] = str(cookie).strip()
    elif cookie:
        headers["Cookie"] = str(cookie).strip()

    if range_header:
        headers["Range"] = range_header
    return headers


def create_async_proxy_client(**kwargs: Any) -> httpx.AsyncClient:
    """Factory for upstream media proxy httpx.AsyncClient (patchable in tests)."""
    defaults: Dict[str, Any] = {
        "follow_redirects": True,
        "timeout": httpx.Timeout(30.0, connect=10.0),
    }
    defaults.update(kwargs)
    return httpx.AsyncClient(**defaults)


async def proxy_media_stream(
    url: str,
    source: str = "",
    range_header: Optional[str] = None,
    cookie: Optional[str] = None,
) -> StreamingResponse | JSONResponse:
    """Stream remote preview video with SSRF check, source Referer/Cookie headers, and Range 206 support."""
    validated_url = validate_proxy_url(url, allow_ephemeral_loopback_media=True)
    src = (source or "").strip().lower()
    target_url = validated_url

    parsed = urlparse(validated_url)
    host = (parsed.hostname or "").lower()
    if src == "youtube" and ("youtube.com" in host or "youtu.be" in host):
        target_url = await asyncio.to_thread(_resolve_youtube_stream_sync, validated_url)
        target_url = validate_proxy_url(target_url, allow_ephemeral_loopback_media=False)
    elif src == "bilibili" and "bilibili.com" in host and "/video/" in (parsed.path or ""):
        target_url = await asyncio.to_thread(_resolve_stream_url_cached, validated_url, "bilibili", cookie)
        target_url = validate_proxy_url(target_url, allow_ephemeral_loopback_media=False)

    current_url = target_url
    max_redirects = 5
    client = create_async_proxy_client(follow_redirects=False)
    stream_cm = None
    upstream_resp = None
    is_loopback_media = (urlparse(current_url).hostname or "").strip() == "127.0.0.1"
    try:
        for hop in range(max_redirects + 1):
            is_loopback_media = (urlparse(current_url).hostname or "").strip() == "127.0.0.1"
            upstream_headers = build_proxy_headers(source=src, range_header=range_header, cookie=cookie)
            if "googlevideo.com" in (urlparse(current_url).hostname or "").lower():
                upstream_headers.pop("Referer", None)
            if hop > 0 and (urlparse(current_url).netloc or "").lower() != (urlparse(target_url).netloc or "").lower():
                upstream_headers.pop("Cookie", None)

            stream_cm = client.stream(
                "GET",
                current_url,
                headers=upstream_headers,
                follow_redirects=False,
            )
            upstream_resp = await stream_cm.__aenter__()
            status_code = upstream_resp.status_code
            if 300 <= status_code < 400:
                if is_loopback_media:
                    await stream_cm.__aexit__(None, None, None)
                    stream_cm = None
                    raise ValueError("Redirects are forbidden for loopback media proxy targets")
                location = (upstream_resp.headers.get("location") or "").strip()
                await stream_cm.__aexit__(None, None, None)
                stream_cm = None
                if not location:
                    await client.aclose()
                    return JSONResponse(
                        status_code=502,
                        content={"detail": f"Upstream redirect missing Location header (HTTP {status_code})"},
                    )
                next_url = urljoin(current_url, location)
                current_url = validate_proxy_url(next_url, allow_ephemeral_loopback_media=False)
                continue
            break
        else:
            raise ValueError("Too many redirects in media proxy")
    except Exception:
        if stream_cm is not None:
            await stream_cm.__aexit__(None, None, None)
        await client.aclose()
        raise

    assert upstream_resp is not None
    status_code = upstream_resp.status_code

    if is_loopback_media and status_code in (200, 206):
        ctype = (upstream_resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("video/"):
            await stream_cm.__aexit__(None, None, None)
            await client.aclose()
            raise ValueError(
                f"Loopback proxy target must serve video/* content-type, got {ctype!r}"
            )
    if status_code == 416:
        content_range = upstream_resp.headers.get("content-range", "bytes */0")
        await stream_cm.__aexit__(None, None, None)
        await client.aclose()
        return JSONResponse(
            status_code=416,
            content={"detail": "Range Not Satisfiable"},
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": content_range,
                "Cache-Control": "no-store",
            },
        )

    if status_code >= 400:
        await stream_cm.__aexit__(None, None, None)
        await client.aclose()
        return JSONResponse(
            status_code=status_code if status_code in (401, 403, 404) else 502,
            content={"detail": f"Upstream media error HTTP {status_code}"},
        )

    media_type = upstream_resp.headers.get("content-type") or "video/mp4"
    resp_headers: Dict[str, str] = {
        "Accept-Ranges": upstream_resp.headers.get("accept-ranges") or "bytes",
        "Cache-Control": "no-store",
    }
    if upstream_resp.headers.get("content-range"):
        resp_headers["Content-Range"] = upstream_resp.headers["content-range"]
    if upstream_resp.headers.get("content-length"):
        resp_headers["Content-Length"] = upstream_resp.headers["content-length"]

    async def _stream_chunks() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream_resp.aiter_bytes(65536):
                if chunk:
                    yield chunk
        finally:
            await stream_cm.__aexit__(None, None, None)
            await client.aclose()

    return StreamingResponse(
        _stream_chunks(),
        status_code=status_code if status_code in (200, 206) else 200,
        media_type=media_type,
        headers=resp_headers,
    )


def _download_youtube_short_sync(
    item: Dict[str, Any],
    out_dir: Path,
    allow_any_duration: bool = False,
) -> Path:
    ensure_craw_namespace()
    import crawVideoYoutube.core.youtube_engine as youtube_engine

    engine = youtube_engine.YouTubeEngine(download_dir=str(out_dir))
    res = engine.download_single_video(
        item,
        options={"shorts_only": not allow_any_duration, "output_dir": str(out_dir)},
    )
    fpath = res.get("file_path")
    if not fpath or not os.path.isfile(fpath):
        raise FileNotFoundError(f"YouTube download did not produce a file: {fpath}")
    return Path(fpath)


async def select_and_download_video(
    job_id: Optional[str],
    item: Dict[str, Any],
    cookies: Optional[Dict[str, Any]] = None,
    job_store: JobStore = default_job_store,
    allow_any_duration: bool = False,
) -> Dict[str, Any]:
    """
    Create or reuse `job_id`, download selected video, standardize to `source.mp4`
    (H.264 + AAC + yuv420p + faststart), validate strict 9:16 & <= 60.0s via ffprobe,
    and advance job to Stage 2.
    """
    if not isinstance(item, dict) or not item.get("source"):
        raise ValueError("Selected item must include 'source' and 'url'.")

    source = str(item.get("source") or "").strip().lower()
    if source not in SUPPORTED_SOURCES:
        raise ValueError(f"Unsupported video source: {source!r}")

    target_url = str(item.get("url") or item.get("preview_url") or "").strip()
    if not target_url:
        raise ValueError("Selected item must include 'url'.")
    target_url = validate_proxy_url(target_url, allow_ephemeral_loopback_media=True)
    preview_url_raw = str(item.get("preview_url") or "").strip()
    if preview_url_raw:
        validate_proxy_url(preview_url_raw, allow_ephemeral_loopback_media=True)

    created_new_job = False
    if job_id is not None and str(job_id).strip():
        resolved_job_id = str(job_id).strip()
        job_store.get_job_payload(resolved_job_id)  # Raises FileNotFoundError/ValueError
        job_store.invalidate_from_stage(resolved_job_id, 1)
    else:
        created = job_store.create_job(source_meta={"selected_item": item})
        resolved_job_id = created["job_id"]
        created_new_job = True

    cookie_map = cookies if isinstance(cookies, dict) else {}
    scratch_root = get_settings().scratch_tmp_dir
    tmp_dir = scratch_root / f"dl_{resolved_job_id}_{uuid4().hex[:8]}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    source_path = job_store.artifact_path(resolved_job_id, "source")

    try:
        try:
            if source == "youtube":
                downloaded = await asyncio.to_thread(
                    _download_youtube_short_sync,
                    item,
                    tmp_dir,
                    allow_any_duration,
                )
            elif source == "bilibili":
                downloaded = await asyncio.to_thread(
                    bilibili_crawler.download_bilibili_video,
                    target_url,
                    tmp_dir,
                    cookie_map.get("bilibili"),
                )
            elif source == "facebook_ads":
                dl_url = str(item.get("preview_url") or target_url)
                downloaded = await asyncio.to_thread(
                    fb_ads_crawler.download_fb_ads_video,
                    dl_url,
                    tmp_dir,
                    cookie_map.get("facebook_ads"),
                )
            else:
                raise ValueError(f"Unsupported source: {source}")
        except ValueError:
            raise
        except (
            yt_dlp.utils.YoutubeDLError,
            httpx.HTTPError,
            TimeoutError,
            OSError,
            RuntimeError,
            FileNotFoundError,
        ) as exc:
            raise UpstreamDownloadError(
                f"Upstream {source} video download failed: {exc}"
            ) from exc

        try:
            media_utils.ensure_standard_mp4(downloaded, source_path)
            probe = media_utils.probe_video(source_path)
        except ValueError:
            raise
        except (RuntimeError, OSError, FileNotFoundError, TimeoutError) as exc:
            raise UpstreamDownloadError(
                f"Downloaded {source} video could not be processed/probed: {exc}"
            ) from exc

        is_valid_video = (
            bool(probe.get("is_standard_mp4"))
            and int(probe.get("width") or 0) > 0
            and int(probe.get("height") or 0) > 0
            if allow_any_duration
            else (bool(probe.get("is_vertical_9_16")) and bool(probe.get("is_standard_mp4")))
        )
        if not is_valid_video:
            if source_path.is_file():
                try:
                    source_path.unlink()
                except OSError:
                    pass
            raise ValueError(
                f"Downloaded video failed strict 9:16 (<= 60.0s) / MP4 validation: "
                f"{probe.get('width')}x{probe.get('height')}, dur={probe.get('duration')}s"
            )
    except Exception:
        if source_path.is_file():
            try:
                source_path.unlink()
            except OSError:
                pass
        if created_new_job:
            try:
                job_store.delete_job(resolved_job_id)
            except Exception:
                pass
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    source_meta = {
        "source": source,
        "video_id": str(item.get("id") or ""),
        "title": str(item.get("title") or ""),
        "channel": str(item.get("channel") or ""),
        "url": target_url,
        "preview_url": str(item.get("preview_url") or target_url),
        "thumbnail_url": str(item.get("thumbnail_url") or ""),
        "duration": probe["duration"],
        "width": probe["width"],
        "height": probe["height"],
        "aspect_ratio": probe["aspect_ratio"],
        "probe": probe,
    }
    job_store.update_job(
        resolved_job_id,
        current_stage=2,
        status="stage1_completed",
        source_meta=source_meta,
    )
    return {
        "job_id": resolved_job_id,
        "source_path": str(source_path),
        "probe": probe,
        "source_url": f"/api/jobs/{resolved_job_id}/media/source.mp4",
    }


async def upload_local_video(
    temp_video_path: Path,
    original_filename: str,
    job_id: Optional[str] = None,
    job_store: JobStore = default_job_store,
) -> Dict[str, Any]:
    """
    Create or reuse `job_id`, standardize a user-uploaded local video to `source.mp4`
    (H.264 + AAC + yuv420p + faststart), probe metadata, and advance job to Stage 2.
    """
    created_new_job = False
    clean_name = Path(original_filename or "uploaded_video.mp4").name
    if job_id is not None and str(job_id).strip():
        resolved_job_id = str(job_id).strip()
        job_store.get_job_payload(resolved_job_id)
        job_store.invalidate_from_stage(resolved_job_id, 1)
    else:
        created = job_store.create_job(source_meta={"source": "local_upload", "title": clean_name})
        resolved_job_id = created["job_id"]
        created_new_job = True

    source_path = job_store.artifact_path(resolved_job_id, "source")
    try:
        await asyncio.to_thread(media_utils.ensure_standard_mp4, temp_video_path, source_path)
        probe = await asyncio.to_thread(media_utils.probe_video, source_path)
        if not probe.get("is_standard_mp4") or int(probe.get("width") or 0) <= 0 or int(probe.get("height") or 0) <= 0:
            raise ValueError("Uploaded file is not a valid video or could not be standardized to MP4.")
    except Exception:
        if source_path.is_file():
            try:
                source_path.unlink()
            except OSError:
                pass
        if created_new_job:
            try:
                job_store.delete_job(resolved_job_id)
            except Exception:
                pass
        raise

    source_meta = {
        "source": "local_upload",
        "video_id": resolved_job_id,
        "title": Path(clean_name).stem or clean_name,
        "channel": "Local Upload",
        "url": "",
        "preview_url": f"/api/jobs/{resolved_job_id}/media/source.mp4",
        "thumbnail_url": "",
        "duration": probe["duration"],
        "width": probe["width"],
        "height": probe["height"],
        "aspect_ratio": probe["aspect_ratio"],
        "probe": probe,
    }
    job_store.update_job(
        resolved_job_id,
        current_stage=2,
        status="stage1_completed",
        source_meta=source_meta,
    )
    return {
        "job_id": resolved_job_id,
        "source_path": str(source_path),
        "probe": probe,
        "source_url": f"/api/jobs/{resolved_job_id}/media/source.mp4",
    }
