"""
====================================================================
  Hybrid Zero-Cost Video Pipeline
  File: core/news_context.py — RSS News Context Engine
====================================================================

Thu thập tin tức trending từ các nguồn RSS miễn phí (VnExpress,
Tuổi Trẻ, Dân Trí...) và trích xuất từ khóa trending để inject
vào prompt Gemini khi sinh kịch bản quảng cáo.

Mục tiêu: Làm cho script quảng cáo có context thực tế và thời sự,
tăng tính tương đồng với nhu cầu người dùng hiện tại.

API sử dụng:
  - RSS to JSON (https://rss-to-json-serverless-api.vercel.app) — MIỄN PHÍ, NO KEY
  - Các RSS feed tiếng Việt từ báo điện tử lớn

Cache SQLite: temp/news_context_cache.db — 6h TTL
(Tin tức refresh 6h/lần để không gọi API quá nhiều)
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Optional

import requests

logger = logging.getLogger(__name__)

RSS_TO_JSON_URL = "https://api.rss2json.com/v1/api.json"
_HEADERS        = {"User-Agent": "KhmerAdsGenerator/3.0"}
CACHE_HOURS     = 6   # Refresh news every 6 hours
MAX_ITEMS       = 10  # Max news items to fetch per source
_TIMEOUT        = 10


# ── Vietnamese News RSS Sources ───────────────────────────────────

NEWS_SOURCES = {
    "vnexpress_kinh_doanh": {
        "rss": "https://vnexpress.net/rss/kinh-doanh.rss",
        "desc": "VnExpress - Kinh doanh",
    },
    "vnexpress_suc_khoe": {
        "rss": "https://vnexpress.net/rss/suc-khoe.rss",
        "desc": "VnExpress - Sức khỏe",
    },
    "vnexpress_doi_song": {
        "rss": "https://vnexpress.net/rss/doi-song.rss",
        "desc": "VnExpress - Đời sống",
    },
    "tuoitre_kinh_doanh": {
        "rss": "https://tuoitre.vn/rss/kinh-doanh.rss",
        "desc": "Tuổi Trẻ - Kinh doanh",
    },
    "dantri_suc_khoe": {
        "rss": "https://dantri.com.vn/suc-khoe.rss",
        "desc": "Dân Trí - Sức khỏe",
    },
    "cafef_thi_truong": {
        "rss": "https://cafef.vn/thi-truong-chung-khoan.rss",
        "desc": "CafeF - Thị trường",
    },
}

# Category → relevant RSS sources mapping
CATEGORY_SOURCES = {
    "làm đẹp":    ["vnexpress_suc_khoe", "dantri_suc_khoe", "vnexpress_doi_song"],
    "beauty":     ["vnexpress_suc_khoe", "dantri_suc_khoe", "vnexpress_doi_song"],
    "sức khỏe":   ["vnexpress_suc_khoe", "dantri_suc_khoe"],
    "health":     ["vnexpress_suc_khoe", "dantri_suc_khoe"],
    "thực phẩm":  ["vnexpress_doi_song", "dantri_suc_khoe"],
    "food":       ["vnexpress_doi_song", "dantri_suc_khoe"],
    "kinh doanh": ["vnexpress_kinh_doanh", "tuoitre_kinh_doanh", "cafef_thi_truong"],
    "default":    ["vnexpress_kinh_doanh", "vnexpress_doi_song"],
}


# ── SQLite Cache ──────────────────────────────────────────────────

def _get_cache_db(temp_dir: str) -> sqlite3.Connection:
    """Open (or create) the news context cache database."""
    os.makedirs(temp_dir, exist_ok=True)
    db_path = os.path.join(temp_dir, "news_context_cache.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS news_cache (
            source_key TEXT PRIMARY KEY,
            items      TEXT NOT NULL,
            cached_at  TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn


def _read_cached_news(conn: sqlite3.Connection, source_key: str) -> Optional[list]:
    cutoff = (datetime.utcnow() - timedelta(hours=CACHE_HOURS)).isoformat()
    row = conn.execute(
        "SELECT items FROM news_cache WHERE source_key=? AND cached_at > ?",
        (source_key, cutoff),
    ).fetchone()
    if row:
        try:
            return json.loads(row[0])
        except Exception:
            return None
    return None


def _save_news_cache(conn: sqlite3.Connection, source_key: str, items: list) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO news_cache (source_key, items, cached_at) VALUES (?, ?, ?)",
        (source_key, json.dumps(items, ensure_ascii=False), datetime.utcnow().isoformat()),
    )
    conn.commit()


# ── RSS Fetch via rss2json ────────────────────────────────────────

def _fetch_rss_items(rss_url: str, source_key: str, conn: sqlite3.Connection) -> list[dict]:
    """
    Fetch and parse RSS feed via rss2json free API.
    Returns list of news items with title and description.
    """
    cached = _read_cached_news(conn, source_key)
    if cached is not None:
        logger.debug(f"[NewsContext] Cache HIT for '{source_key}'")
        return cached

    try:
        params = {
            "rss_url": rss_url,
            "api_key": "",          # Free plan (no key needed for basic use)
            "count": MAX_ITEMS,
        }
        resp = requests.get(RSS_TO_JSON_URL, params=params, timeout=_TIMEOUT, headers=_HEADERS)
        resp.raise_for_status()
        data = resp.json()

        items = []
        for item in data.get("items", []):
            items.append({
                "title":       item.get("title", ""),
                "description": item.get("description", ""),
                "pubDate":     item.get("pubDate", ""),
            })

        _save_news_cache(conn, source_key, items)
        logger.debug(f"[NewsContext] Fetched {len(items)} items from '{source_key}'")
        return items

    except Exception as exc:
        logger.warning(f"[NewsContext] RSS fetch failed for '{source_key}': {exc}")
        return []


# ── Keyword Extraction ────────────────────────────────────────────

# Vietnamese stopwords
_VN_STOPWORDS = {
    "và", "của", "cho", "với", "trong", "từ", "là", "có", "được", "tại",
    "đã", "sẽ", "đang", "này", "đó", "các", "một", "nhiều", "theo",
    "khi", "để", "về", "như", "bởi", "vì", "nhưng", "hay", "hoặc",
    "người", "năm", "tháng", "ngày", "giờ", "phút", "triệu", "tỷ",
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "shall", "can", "to", "of", "in", "for",
    "on", "with", "at", "by", "from", "up", "about", "into", "through",
}

def _extract_keywords(items: list[dict], min_word_len: int = 4, top_n: int = 15) -> list[str]:
    """
    Extract high-frequency keywords from news titles.
    Filters out stopwords and short words.
    """
    from collections import Counter

    all_text = " ".join(
        item.get("title", "") + " " + item.get("description", "")[:100]
        for item in items
    )

    # Clean HTML tags
    all_text = re.sub(r"<[^>]+>", " ", all_text)
    # Normalize whitespace
    all_text = re.sub(r"\s+", " ", all_text).strip().lower()

    # Tokenize (simple whitespace split for Vietnamese)
    words = re.findall(r"[a-zA-ZÀ-ỹ]{%d,}" % min_word_len, all_text)
    filtered = [w for w in words if w not in _VN_STOPWORDS and len(w) >= min_word_len]

    # Count and return top N
    counts = Counter(filtered)
    keywords = [word for word, _ in counts.most_common(top_n)]
    return keywords


# ── Public API ────────────────────────────────────────────────────

def get_trending_context(
    product_category: str = "default",
    temp_dir: str = "temp",
    max_keywords: int = 10,
) -> dict:
    """
    Lấy context tin tức trending cho một danh mục sản phẩm.

    Parameters
    ----------
    product_category : Tên danh mục (ví dụ: "làm đẹp", "sức khỏe", "thực phẩm")
    temp_dir         : Thư mục cache
    max_keywords     : Số từ khóa trending tối đa cần trả về

    Returns
    -------
    dict với các keys:
      - keywords (list[str]) : Trending keywords
      - headlines (list[str]): Top 5 tiêu đề tin tức
      - context_prompt (str) : Đoạn text sẵn sàng inject vào Gemini prompt
    """
    conn = _get_cache_db(temp_dir)

    # Find relevant sources for this category
    cat_lower = product_category.lower().strip()
    source_keys = None
    for cat_key, sources in CATEGORY_SOURCES.items():
        if cat_key in cat_lower or cat_lower in cat_key:
            source_keys = sources
            break
    if not source_keys:
        source_keys = CATEGORY_SOURCES["default"]

    # Fetch from all relevant sources
    all_items = []
    for key in source_keys:
        source_info = NEWS_SOURCES.get(key)
        if not source_info:
            continue
        items = _fetch_rss_items(source_info["rss"], key, conn)
        all_items.extend(items)

    conn.close()

    if not all_items:
        logger.warning("[NewsContext] No news items fetched — returning empty context")
        return {"keywords": [], "headlines": [], "context_prompt": ""}

    # Extract keywords and headlines
    keywords = _extract_keywords(all_items, top_n=max_keywords)
    headlines = [item["title"] for item in all_items[:5] if item.get("title")]

    # Build context prompt snippet for Gemini
    context_prompt = ""
    if keywords or headlines:
        kw_str = ", ".join(keywords[:8])
        hl_str = "\n".join(f"- {h}" for h in headlines[:3])
        context_prompt = (
            f"\n[CONTEXT THỰC TẾ - Tin tức trending hiện tại]\n"
            f"Từ khóa nổi bật: {kw_str}\n"
            f"Tiêu đề tin tức liên quan:\n{hl_str}\n"
            f"Hãy khéo léo lồng ghép sự liên quan với xu hướng này vào kịch bản quảng cáo.\n"
        )

    logger.info(
        f"[NewsContext] Context ready — {len(keywords)} keywords, "
        f"{len(headlines)} headlines for '{product_category}'"
    )

    return {
        "keywords":       keywords,
        "headlines":      headlines,
        "context_prompt": context_prompt,
    }


def get_trending_keywords_only(
    product_category: str = "default",
    temp_dir: str = "temp",
) -> list[str]:
    """
    Phiên bản rút gọn — chỉ trả về danh sách từ khóa trending.
    Dễ dùng khi chỉ cần bổ sung keywords vào B-roll query.
    """
    ctx = get_trending_context(product_category, temp_dir)
    return ctx.get("keywords", [])
