"""Free OSS Bilibili 9:16 vertical short-video crawler with optional cookie support."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import yt_dlp

from webapp.config import ASPECT_TOLERANCE, MAX_DURATION_SEC

DEFAULT_BILI_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
BILIBILI_REFERER = "https://www.bilibili.com/"
_TARGET_ASPECT = 9.0 / 16.0

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str) -> str:
    return _HTML_TAG_RE.sub("", text or "").strip()


def is_valid_vertical_9_16(
    width: Any,
    height: Any,
    duration: Any,
    allow_any_duration: bool = False,
) -> bool:
    """Verify vertical 9:16 framing (height > width) and duration (<= 60.0s unless allow_any_duration=True)."""
    try:
        w = float(width or 0)
        h = float(height or 0)
        dur = float(duration or 0)
    except (TypeError, ValueError):
        return False

    if w <= 0 or h <= 0 or dur <= 0:
        return False
    if not allow_any_duration and dur > MAX_DURATION_SEC:
        return False
    if h <= w:
        return False
    return abs((w / h) - _TARGET_ASPECT) <= ASPECT_TOLERANCE


def parse_duration_seconds(raw: Any) -> float:
    """Parse numeric seconds or Bilibili 'MM:SS' / 'HH:MM:SS' duration strings."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw) if raw > 0 else 0.0
    text = str(raw).strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        pass
    parts = text.split(":")
    if all(p.strip().isdigit() for p in parts) and 2 <= len(parts) <= 3:
        total = 0.0
        for p in parts:
            total = total * 60.0 + float(int(p.strip()))
        return total
    return 0.0


def parse_bilibili_cookies(cookies: Any) -> Tuple[Optional[Any], Dict[str, str], str]:
    """
    Parse flexible cookie input (raw Cookie header string, Netscape cookie text,
    JSON dict, or JSON list of cookie dicts) into:
      (Credential | None, cookies_dict, cookie_header_str)
    """
    cookie_map: Dict[str, str] = {}

    if isinstance(cookies, dict):
        for k, v in cookies.items():
            key = str(k).strip()
            val = str(v).strip() if v is not None else ""
            if key and val:
                cookie_map[key] = val
    elif isinstance(cookies, list):
        for entry in cookies:
            if isinstance(entry, dict) and entry.get("name"):
                val = str(entry.get("value") or "").strip()
                if val:
                    cookie_map[str(entry["name"]).strip()] = val
    elif isinstance(cookies, str):
        raw = cookies.strip()
        if raw:
            parsed_json = None
            if raw.startswith("{") or raw.startswith("["):
                try:
                    parsed_json = json.loads(raw)
                except json.JSONDecodeError:
                    parsed_json = None
            if isinstance(parsed_json, (dict, list)):
                return parse_bilibili_cookies(parsed_json)

            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            is_netscape = any(
                "\t" in ln and (not ln.startswith("#") or ln.startswith("#HttpOnly_"))
                for ln in lines
            )
            if is_netscape:
                for ln in lines:
                    if ln.startswith("#HttpOnly_"):
                        ln = ln[len("#HttpOnly_") :]
                    elif ln.startswith("#"):
                        continue
                    cols = ln.split("\t")
                    if len(cols) >= 7:
                        name = cols[5].strip()
                        val = cols[6].strip()
                        if name and val:
                            cookie_map[name] = val
            else:
                header_val = raw
                if header_val.lower().startswith("cookie:"):
                    header_val = header_val.split(":", 1)[1].strip()
                for pair in header_val.split(";"):
                    if "=" not in pair:
                        continue
                    name, val = pair.split("=", 1)
                    name = name.strip()
                    val = val.strip()
                    if name and val:
                        cookie_map[name] = val

    cookie_header = "; ".join(f"{k}={v}" for k, v in cookie_map.items())
    if not cookie_map:
        return None, {}, ""

    lowered = {k.lower(): v for k, v in cookie_map.items()}
    sessdata = lowered.get("sessdata")
    bili_jct = lowered.get("bili_jct")
    buvid3 = lowered.get("buvid3")
    buvid4 = lowered.get("buvid4")
    dedeuserid = lowered.get("dedeuserid")

    credential = None
    if any((sessdata, bili_jct, buvid3, buvid4, dedeuserid)):
        try:
            from bilibili_api import Credential

            credential = Credential(
                sessdata=sessdata,
                bili_jct=bili_jct,
                buvid3=buvid3,
                buvid4=buvid4,
                dedeuserid=dedeuserid,
            )
        except Exception:
            credential = None

    return credential, cookie_map, cookie_header


def _normalize_thumbnail(url: Any) -> str:
    text = str(url or "").strip()
    if text.startswith("//"):
        return f"https:{text}"
    return text


def _normalize_dims(width: Any, height: Any, rotate: Any = 0) -> Tuple[int, int]:
    try:
        w = int(width or 0)
        h = int(height or 0)
        rot = int(rotate or 0)
    except (TypeError, ValueError):
        return 0, 0
    if abs(rot) % 180 == 90:
        w, h = h, w
    return w, h


def _classify_bili_exception(exc: Exception) -> Tuple[str, str]:
    msg = str(exc)
    low = msg.lower()
    if any(tok in low for tok in ("-101", "login", "sessdata", "auth", "401", "未登录")):
        return "auth_required", f"Bilibili yêu cầu đăng nhập / cookie SESSDATA: {msg[:180]}"
    if any(tok in low for tok in ("-412", "-352", "412", "captcha", "risk", "blocked", "请求被拦截", "风控")):
        return "blocked", f"Bilibili tạm chặn truy cập (-412/-352), hãy thử nạp cookie: {msg[:180]}"
    return "error", f"Lỗi tìm kiếm Bilibili: {msg[:180]}"


def _base_ydl_opts(cookie_header: str = "") -> Dict[str, Any]:
    headers: Dict[str, str] = {
        "User-Agent": DEFAULT_BILI_USER_AGENT,
        "Referer": BILIBILI_REFERER,
    }
    if cookie_header:
        headers["Cookie"] = cookie_header
    opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "http_headers": headers,
        "socket_timeout": 8,
        "retries": 1,
        "extractor_retries": 1,
    }
    node_path = shutil.which("node")
    if node_path:
        opts["js_runtimes"] = {"node": {"path": node_path}}
    return opts


def _extract_stream_url_from_ytdlp_info(info: Dict[str, Any]) -> str:
    direct = info.get("url")
    if isinstance(direct, str) and direct.startswith(("http://", "https://")) and ".mp4" in direct.lower():
        return direct
    for fmt in reversed(info.get("formats") or []):
        if not isinstance(fmt, dict):
            continue
        u = fmt.get("url")
        if (
            isinstance(u, str)
            and u.startswith(("http://", "https://"))
            and fmt.get("vcodec") not in (None, "none")
            and fmt.get("acodec") not in (None, "none")
        ):
            return u
    return ""


def _ytdlp_search_sync(
    query: str,
    limit: int,
    cookie_header: str,
    deadline: Optional[float] = None,
) -> Tuple[List[Dict[str, Any]], Optional[Exception]]:
    """Fallback Bilibili search & dimension verification via yt-dlp (`bilisearch<N>:<query>`)."""
    results: List[Dict[str, Any]] = []
    if deadline is not None and time.monotonic() >= deadline:
        return [], None
    search_limit = max(limit * 3, 12)
    flat_opts = {
        **_base_ydl_opts(cookie_header),
        "extract_flat": True,
        "skip_download": True,
    }
    candidates: List[Dict[str, Any]] = []
    try:
        with yt_dlp.YoutubeDL(flat_opts) as ydl:
            data = ydl.extract_info(f"bilisearch{search_limit}:{query}", download=False)
            for entry in (data or {}).get("entries") or []:
                if isinstance(entry, dict):
                    candidates.append(entry)
    except Exception as exc:
        return [], exc

    if not candidates:
        return [], None

    detail_opts = {
        **_base_ydl_opts(cookie_header),
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(detail_opts) as ydl:
        for entry in candidates:
            if len(results) >= limit:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            entry_dur = parse_duration_seconds(entry.get("duration"))
            if entry_dur > MAX_DURATION_SEC:
                continue

            entry_url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
            vid = str(entry.get("id") or "").strip()
            if not entry_url and vid:
                entry_url = f"https://www.bilibili.com/video/{vid}"
            if not entry_url:
                continue

            info = entry
            if not (entry.get("width") and entry.get("height") and entry_dur > 0):
                try:
                    extracted = ydl.extract_info(entry_url, download=False)
                    if isinstance(extracted, dict):
                        info = extracted
                except Exception:
                    continue

            w = info.get("width")
            h = info.get("height")
            if not (w and h):
                for fmt in info.get("formats") or []:
                    if isinstance(fmt, dict) and fmt.get("width") and fmt.get("height"):
                        w, h = fmt.get("width"), fmt.get("height")
                        break
            dur = parse_duration_seconds(info.get("duration") or entry_dur)
            if not is_valid_vertical_9_16(w, h, dur):
                continue

            bvid = str(info.get("id") or vid or "")
            canonical_url = str(info.get("webpage_url") or entry_url)
            stream_url = _extract_stream_url_from_ytdlp_info(info) or canonical_url
            results.append(
                {
                    "id": bvid,
                    "source": "bilibili",
                    "title": _strip_html(str(info.get("title") or entry.get("title") or "Bilibili Video")),
                    "url": canonical_url,
                    "preview_url": stream_url,
                    "thumbnail_url": _normalize_thumbnail(info.get("thumbnail") or entry.get("thumbnail")),
                    "channel": str(info.get("uploader") or info.get("channel") or entry.get("uploader") or "Bilibili"),
                    "duration": round(float(dur), 3),
                    "width": int(w),
                    "height": int(h),
                    "aspect_ratio": round(int(w) / int(h), 4),
                    "views": int(info.get("view_count") or entry.get("view_count") or 0),
                    "requires_proxy": True,
                }
            )

    return results, None


async def search_bilibili_916(
    query: str,
    limit: int = 10,
    cookies: Any = None,
    soft_timeout: float = 22.0,
    allow_any_duration: bool = False,
) -> Dict[str, Any]:
    """
    Search Bilibili for strict vertical 9:16 videos (<= 60.0s).
    Uses `bilibili-api-python` (`httpx` client) + `Video.get_info()` dimension check,
    falling back to `yt-dlp` (`bilisearch`), with a soft deadline that returns partial valid results.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query or limit <= 0:
        return {
            "items": [],
            "status": {"status": "empty", "count": 0, "message": "Từ khóa trống."},
        }

    deadline = time.monotonic() + max(0.2, float(soft_timeout))
    credential, _cookie_map, cookie_header = parse_bilibili_cookies(cookies)
    api_items: List[Dict[str, Any]] = []
    api_exc: Optional[Exception] = None

    try:
        from bilibili_api import search, select_client, video

        select_client("httpx")
        page_size = min(max(limit * 3, 20), 42)
        search_timeout = min(10.0, max(0.2, deadline - time.monotonic()))
        resp = await asyncio.wait_for(
            search.search_by_type(
                cleaned_query,
                search_type=search.SearchObjectType.VIDEO,
                order_type=search.OrderVideo.TOTALRANK,
                page=1,
                page_size=page_size,
            ),
            timeout=search_timeout,
        )
        raw_entries = (resp or {}).get("result") or []

        candidates: List[Dict[str, Any]] = []
        for entry in raw_entries:
            if not isinstance(entry, dict):
                continue
            bvid = str(entry.get("bvid") or "").strip()
            if not bvid:
                continue
            pre_dur = parse_duration_seconds(entry.get("duration"))
            if not allow_any_duration and pre_dur > MAX_DURATION_SEC:
                continue
            candidates.append(entry)

        sem = asyncio.Semaphore(4)

        async def _inspect_candidate(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            if time.monotonic() >= deadline:
                return None
            bvid = str(entry["bvid"]).strip()
            async with sem:
                remaining = deadline - time.monotonic()
                if remaining <= 0.1:
                    return None
                try:
                    v = video.Video(bvid=bvid, credential=credential)
                    info = await asyncio.wait_for(
                        v.get_info(), timeout=min(6.0, remaining)
                    )
                except Exception:
                    return None
            if not isinstance(info, dict):
                return None

            dim = info.get("dimension") or {}
            if not dim and isinstance(info.get("pages"), list) and info["pages"]:
                dim = (info["pages"][0] or {}).get("dimension") or {}
            w, h = _normalize_dims(dim.get("width"), dim.get("height"), dim.get("rotate", 0))
            dur = parse_duration_seconds(info.get("duration") or entry.get("duration"))
            if not is_valid_vertical_9_16(w, h, dur):
                return None

            canonical_url = f"https://www.bilibili.com/video/{bvid}"
            preview_url = canonical_url
            remaining = deadline - time.monotonic()
            if remaining > 0.3:
                try:
                    dl_info = await asyncio.wait_for(
                        v.get_download_url(page_index=0),
                        timeout=min(5.0, remaining),
                    )
                    durl = (dl_info or {}).get("durl") or []
                    if durl and isinstance(durl[0], dict) and durl[0].get("url"):
                        preview_url = str(durl[0]["url"])
                    else:
                        dash = (dl_info or {}).get("dash") or {}
                        v_list = dash.get("video") or []
                        if v_list and isinstance(v_list[0], dict) and v_list[0].get("baseUrl"):
                            preview_url = str(v_list[0]["baseUrl"])
                except Exception:
                    preview_url = canonical_url

            owner = info.get("owner") or {}
            stat = info.get("stat") or {}
            return {
                "id": bvid,
                "source": "bilibili",
                "title": _strip_html(str(info.get("title") or entry.get("title") or "Bilibili Video")),
                "url": canonical_url,
                "preview_url": preview_url,
                "thumbnail_url": _normalize_thumbnail(info.get("pic") or entry.get("pic")),
                "channel": str(owner.get("name") or entry.get("author") or "Bilibili"),
                "duration": round(float(dur), 3),
                "width": w,
                "height": h,
                "aspect_ratio": round(w / h, 4),
                "views": int(stat.get("view") or entry.get("play") or 0),
                "requires_proxy": True,
            }

        pending = {
            asyncio.create_task(_inspect_candidate(c))
            for c in candidates[: max(limit * 3, 15)]
        }
        try:
            while pending and len(api_items) < limit:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                done, pending = await asyncio.wait(
                    pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    break
                for task in done:
                    try:
                        item = task.result()
                    except Exception:
                        item = None
                    if item is not None:
                        api_items.append(item)
                        if len(api_items) >= limit:
                            break
        finally:
            if pending:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
    except Exception as exc:
        api_exc = exc

    if api_items:
        return {
            "items": api_items[:limit],
            "status": {
                "status": "ok",
                "count": len(api_items[:limit]),
                "message": f"Tìm thấy {len(api_items[:limit])} video dọc 9:16 từ Bilibili.",
            },
        }

    # Fallback to yt-dlp search only if budget remains
    if (deadline - time.monotonic()) > 2.0:
        ydl_items, ydl_exc = await asyncio.to_thread(
            _ytdlp_search_sync, cleaned_query, limit, cookie_header, deadline
        )
    else:
        ydl_items, ydl_exc = [], None
    if ydl_items:
        return {
            "items": ydl_items[:limit],
            "status": {
                "status": "ok",
                "count": len(ydl_items[:limit]),
                "message": f"Tìm thấy {len(ydl_items[:limit])} video dọc 9:16 từ Bilibili (yt-dlp).",
            },
        }

    err = api_exc or ydl_exc
    if err is not None:
        st, msg = _classify_bili_exception(err)
        return {"items": [], "status": {"status": st, "count": 0, "message": msg}}

    return {
        "items": [],
        "status": {
            "status": "empty",
            "count": 0,
            "message": "Không tìm thấy video Bilibili 9:16 (<= 60s) phù hợp.",
        },
    }


def download_bilibili_video(url: str, out_dir: Path | str, cookies: Any = None) -> Path:
    """Download a Bilibili video to `out_dir` via yt-dlp with required Referer/Cookie headers."""
    from webapp.services.stage1_search import validate_proxy_url

    url = validate_proxy_url((url or "").strip(), allow_ephemeral_loopback_media=True)

    target_dir = Path(out_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    _, _, cookie_header = parse_bilibili_cookies(cookies)

    ydl_opts = {
        **_base_ydl_opts(cookie_header),
        "ignoreerrors": False,
        "outtmpl": str(target_dir / "bili_%(id)s.%(ext)s"),
        "format": (
            "bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo+bestaudio/best[ext=mp4]/best"
        ),
        "merge_output_format": "mp4",
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if not info:
            raise RuntimeError("Bilibili download returned no video metadata")

        downloaded_path: Optional[Path] = None
        for rd in info.get("requested_downloads") or []:
            fpath = rd.get("filepath")
            if fpath and os.path.isfile(fpath) and os.path.getsize(fpath) > 0:
                downloaded_path = Path(fpath)
                break

        if downloaded_path is None:
            prepared = Path(ydl.prepare_filename(info))
            mp4_candidate = prepared.with_suffix(".mp4")
            if mp4_candidate.is_file() and mp4_candidate.stat().st_size > 0:
                downloaded_path = mp4_candidate
            elif prepared.is_file() and prepared.stat().st_size > 0:
                downloaded_path = prepared

    if downloaded_path is None or not downloaded_path.is_file():
        raise FileNotFoundError(f"Downloaded Bilibili file missing for {url}")
    return downloaded_path
