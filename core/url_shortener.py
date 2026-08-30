"""
====================================================================
  Hybrid Zero-Cost Video Pipeline
  File: core/url_shortener.py — URL Shortener (Zero-Cost, No Key)
====================================================================

Rút gọn URL sản phẩm để chèn vào CTA overlay trong video quảng cáo.
Sử dụng is.gd API — hoàn toàn MIỄN PHÍ, KHÔNG cần API key.

Ví dụ:
  https://shopee.vn/product/123456789/very-long-url...
  → https://is.gd/AbCdEf

Docs: https://is.gd/apishorteningreference.php

Cache SQLite: temp/url_shortener_cache.db — tránh gọi API trùng lặp.

Fallback hierarchy (nếu is.gd thất bại):
  1. is.gd      — no key, CORS-friendly, stable
  2. tinyurl    — no key, simple GET endpoint
  3. URL gốc   — trả về nguyên URL nếu cả 2 đều thất bại
"""

import hashlib
import logging
import os
import sqlite3
import urllib.parse
from typing import Optional

import requests

logger = logging.getLogger(__name__)

IS_GD_URL    = "https://is.gd/create.php"
TINYURL_URL  = "https://tinyurl.com/api-create.php"
_HEADERS     = {"User-Agent": "KhmerAdsGenerator/3.0"}
_TIMEOUT     = 8   # seconds


# ── SQLite Cache ──────────────────────────────────────────────────

def _get_cache_db(temp_dir: str = "temp") -> sqlite3.Connection:
    """Open (or create) the URL shortener SQLite cache."""
    os.makedirs(temp_dir, exist_ok=True)
    db_path = os.path.join(temp_dir, "url_shortener_cache.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS short_urls (
            url_hash   TEXT PRIMARY KEY,
            original   TEXT NOT NULL,
            short_url  TEXT NOT NULL,
            provider   TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().encode()).hexdigest()[:20]


def _get_cached(conn: sqlite3.Connection, url: str) -> Optional[str]:
    row = conn.execute(
        "SELECT short_url FROM short_urls WHERE url_hash=?",
        (_url_hash(url),),
    ).fetchone()
    return row[0] if row else None


def _save_cached(conn: sqlite3.Connection, url: str, short: str, provider: str) -> None:
    from datetime import datetime
    conn.execute(
        """INSERT OR REPLACE INTO short_urls (url_hash, original, short_url, provider, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (_url_hash(url), url, short, provider, datetime.utcnow().isoformat()),
    )
    conn.commit()


# ── Provider Functions ────────────────────────────────────────────

def _shorten_isgd(url: str) -> Optional[str]:
    """Shorten via is.gd — no API key required."""
    try:
        params = {"format": "simple", "url": url}
        resp = requests.get(IS_GD_URL, params=params, timeout=_TIMEOUT, headers=_HEADERS)
        resp.raise_for_status()
        result = resp.text.strip()
        if result.startswith("https://is.gd/") or result.startswith("http://is.gd/"):
            return result
        logger.warning(f"[URLShortener] is.gd unexpected response: {result[:80]}")
        return None
    except Exception as exc:
        logger.warning(f"[URLShortener] is.gd failed: {exc}")
        return None


def _shorten_tinyurl(url: str) -> Optional[str]:
    """Fallback: shorten via TinyURL — no API key required."""
    try:
        params = {"url": url}
        resp = requests.get(TINYURL_URL, params=params, timeout=_TIMEOUT, headers=_HEADERS)
        resp.raise_for_status()
        result = resp.text.strip()
        if result.startswith("https://tinyurl.com/") or result.startswith("http://tinyurl.com/"):
            return result
        return None
    except Exception as exc:
        logger.warning(f"[URLShortener] TinyURL failed: {exc}")
        return None


# ── Public API ────────────────────────────────────────────────────

def shorten_url(
    url: str,
    temp_dir: str = "temp",
    use_cache: bool = True,
) -> str:
    """
    Rút gọn một URL dài thành short link.

    Ưu tiên: is.gd → TinyURL → URL gốc (graceful fallback).

    Parameters
    ----------
    url       : URL đầy đủ cần rút gọn
    temp_dir  : Thư mục chứa SQLite cache
    use_cache : Nếu True, kiểm tra cache trước khi gọi API

    Returns
    -------
    str — Short URL hoặc URL gốc nếu thất bại
    """
    if not url or not url.startswith("http"):
        return url

    conn = _get_cache_db(temp_dir)

    # Check cache first
    if use_cache:
        cached = _get_cached(conn, url)
        if cached:
            logger.debug(f"[URLShortener] Cache hit: {url[:50]}... → {cached}")
            conn.close()
            return cached

    # Try is.gd first
    short = _shorten_isgd(url)
    if short:
        logger.info(f"[URLShortener] is.gd: {url[:50]}... → {short}")
        _save_cached(conn, url, short, "is.gd")
        conn.close()
        return short

    # Fallback to TinyURL
    short = _shorten_tinyurl(url)
    if short:
        logger.info(f"[URLShortener] TinyURL: {url[:50]}... → {short}")
        _save_cached(conn, url, short, "tinyurl")
        conn.close()
        return short

    # Final fallback: return original URL
    logger.warning(f"[URLShortener] All providers failed, returning original URL")
    conn.close()
    return url


def shorten_for_cta(
    url: str,
    max_display_length: int = 25,
    temp_dir: str = "temp",
) -> str:
    """
    Rút gọn URL và format để hiển thị trong CTA overlay video.

    Bỏ 'https://' prefix để trông gọn hơn trên màn hình.

    Ví dụ:
      Input:  "https://shopee.vn/product/123456789/very-long-product-name"
      Output: "is.gd/AbCdEf"

    Parameters
    ----------
    url                : URL sản phẩm gốc
    max_display_length : Độ dài tối đa khi hiển thị
    temp_dir           : Thư mục cache

    Returns
    -------
    str — URL rút gọn đã bỏ prefix, sẵn sàng để dùng trong FFmpeg drawtext
    """
    short = shorten_url(url, temp_dir=temp_dir)
    # Remove https:// or http:// prefix for cleaner display
    display = short.replace("https://", "").replace("http://", "")
    if len(display) > max_display_length:
        display = display[:max_display_length - 2] + ".."
    return display


def shorten_batch(
    urls: list[str],
    temp_dir: str = "temp",
) -> dict[str, str]:
    """
    Rút gọn nhiều URL cùng lúc.

    Parameters
    ----------
    urls     : Danh sách URL cần rút gọn
    temp_dir : Thư mục cache

    Returns
    -------
    dict[str, str] — Mapping {original_url: short_url}
    """
    result = {}
    for url in urls:
        result[url] = shorten_url(url, temp_dir=temp_dir)
    return result
