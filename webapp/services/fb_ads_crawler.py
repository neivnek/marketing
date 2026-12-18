"""Free OSS Facebook Ads Library 9:16 crawler (Meta API if token exists + Playwright fallback)."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus, urljoin, urlparse
from uuid import uuid4

import httpx
import yt_dlp

from webapp.config import ensure_pipeline_sys_path
from webapp.media_utils import get_ffprobe_bin
from webapp.services.bilibili_crawler import is_valid_vertical_9_16

DEFAULT_FB_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
FB_REFERER = "https://www.facebook.com/"


def parse_facebook_cookies(cookies: Any) -> Tuple[List[Dict[str, Any]], Dict[str, str], str]:
    """
    Parse flexible cookie input (raw Cookie header string, Netscape cookies,
    JSON dict, or Playwright cookie dict list) into:
      (playwright_cookies_list, cookies_dict, cookie_header_str)
    """
    pw_cookies: List[Dict[str, Any]] = []
    cookie_map: Dict[str, str] = {}

    if isinstance(cookies, dict):
        for k, v in cookies.items():
            key = str(k).strip()
            val = str(v).strip() if v is not None else ""
            if key and val:
                cookie_map[key] = val
                pw_cookies.append(
                    {
                        "name": key,
                        "value": val,
                        "domain": ".facebook.com",
                        "path": "/",
                    }
                )
    elif isinstance(cookies, list):
        for entry in cookies:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            val = str(entry.get("value") or "").strip()
            if not name or not val:
                continue
            cookie_map[name] = val
            domain = str(entry.get("domain") or ".facebook.com").strip() or ".facebook.com"
            path = str(entry.get("path") or "/").strip() or "/"
            pw_cookies.append(
                {
                    "name": name,
                    "value": val,
                    "domain": domain,
                    "path": path,
                }
            )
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
                return parse_facebook_cookies(parsed_json)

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
                        domain = cols[0].strip() or ".facebook.com"
                        path = cols[2].strip() or "/"
                        name = cols[5].strip()
                        val = cols[6].strip()
                        if name and val:
                            cookie_map[name] = val
                            pw_cookies.append(
                                {
                                    "name": name,
                                    "value": val,
                                    "domain": domain,
                                    "path": path,
                                }
                            )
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
                        pw_cookies.append(
                            {
                                "name": name,
                                "value": val,
                                "domain": ".facebook.com",
                                "path": "/",
                            }
                        )

    cookie_header = "; ".join(f"{k}={v}" for k, v in cookie_map.items())
    return pw_cookies, cookie_map, cookie_header


def _launch_chromium(p: Any) -> Any:
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        ms_pw = Path.home() / "AppData" / "Local" / "ms-playwright"
        candidates = sorted(
            list(ms_pw.glob("chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"))
            + list(ms_pw.glob("chromium-*/chrome-win64/chrome.exe"))
        )
        if candidates:
            return p.chromium.launch(headless=True, executable_path=str(candidates[-1]))
        raise


def _build_ads_library_url(query: str, country: str = "ALL") -> str:
    c = (country or "ALL").strip().upper() or "ALL"
    return (
        "https://www.facebook.com/ads/library/"
        f"?active_status=active&ad_type=all&country={quote_plus(c)}"
        f"&q={quote_plus(query)}&search_type=keyword_unordered&media_type=video"
    )


def _walk_graphql_for_ads(obj: Any, collected: List[Dict[str, Any]], context_meta: Optional[Dict[str, Any]] = None) -> None:
    """Recursively extract video ad candidate records from FB Ads Library GraphQL JSON."""
    if isinstance(obj, list):
        for item in obj:
            _walk_graphql_for_ads(item, collected, context_meta)
        return
    if not isinstance(obj, dict):
        return

    meta = dict(context_meta or {})
    if obj.get("ad_archive_id") or obj.get("adArchiveID"):
        meta["ad_id"] = str(obj.get("ad_archive_id") or obj.get("adArchiveID"))
    if obj.get("page_name") or obj.get("pageName"):
        meta["page_name"] = str(obj.get("page_name") or obj.get("pageName"))

    snapshot = obj.get("snapshot") if isinstance(obj.get("snapshot"), dict) else None
    if snapshot:
        if snapshot.get("page_name"):
            meta["page_name"] = str(snapshot["page_name"])
        if snapshot.get("title"):
            meta["title"] = str(snapshot["title"])
        body_obj = snapshot.get("body")
        if isinstance(body_obj, dict) and body_obj.get("text"):
            meta["body"] = str(body_obj["text"])

    video_url = (
        obj.get("video_hd_url")
        or obj.get("video_sd_url")
        or obj.get("watermarked_video_hd_url")
        or obj.get("watermarked_video_sd_url")
        or obj.get("playable_url_quality_hd")
        or obj.get("playable_url")
    )
    if isinstance(video_url, str) and video_url.startswith(("http://", "https://")):
        width = (
            obj.get("original_width")
            or obj.get("width")
            or obj.get("video_width")
            or 0
        )
        height = (
            obj.get("original_height")
            or obj.get("height")
            or obj.get("video_height")
            or 0
        )
        raw_dur = obj.get("video_duration") or obj.get("duration")
        try:
            duration = float(raw_dur) if raw_dur is not None else 0.0
            if not math.isfinite(duration):
                duration = 0.0
        except (TypeError, ValueError):
            duration = 0.0
        if duration <= 0.0 and obj.get("playable_duration_in_ms") is not None:
            try:
                ms_val = float(obj.get("playable_duration_in_ms"))
                if math.isfinite(ms_val) and ms_val > 0.0:
                    duration = ms_val / 1000.0
            except (TypeError, ValueError):
                pass
        ad_id = str(
            meta.get("ad_id")
            or obj.get("ad_archive_id")
            or obj.get("id")
            or f"fb_{len(collected) + 1}"
        )
        title = str(
            obj.get("title")
            or meta.get("title")
            or meta.get("body")
            or meta.get("page_name")
            or "Facebook Ad Video"
        ).strip()
        collected.append(
            {
                "id": ad_id,
                "title": title[:160],
                "url": video_url,
                "preview_url": video_url,
                "thumbnail_url": str(
                    obj.get("video_preview_image_url")
                    or obj.get("thumbnail_url")
                    or ""
                ),
                "channel": str(meta.get("page_name") or obj.get("page_name") or "Facebook Ads"),
                "width": width,
                "height": height,
                "duration": duration,
                "views": 0,
            }
        )

    for val in obj.values():
        if isinstance(val, (dict, list)):
            _walk_graphql_for_ads(val, collected, meta)


def _probe_remote_video_dims(url: str, cookie_header: str = "") -> Tuple[int, int, float]:
    """Quick ffprobe inspection of remote MP4 URL headers when DOM/JSON lacks dims/duration."""
    try:
        ffprobe_exe = get_ffprobe_bin()
        cmd = [ffprobe_exe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams"]
        headers = f"User-Agent: {DEFAULT_FB_USER_AGENT}\r\nReferer: {FB_REFERER}\r\n"
        if cookie_header:
            headers += f"Cookie: {cookie_header}\r\n"
        cmd.extend(["-headers", headers, url])
        kwargs: Dict[str, Any] = {}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            **kwargs,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return 0, 0, 0.0
        data = json.loads(proc.stdout)
        streams = data.get("streams") or []
        v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
        if not v_stream:
            return 0, 0, 0.0
        w = int(v_stream.get("width") or 0)
        h = int(v_stream.get("height") or 0)
        dur = max(
            float(v_stream.get("duration") or 0.0),
            float((data.get("format") or {}).get("duration") or 0.0),
        )
        return w, h, dur
    except Exception:
        return 0, 0, 0.0


def _detect_fb_page_state(current_url: str, body_text: str, status_code: Optional[int]) -> Optional[Tuple[str, str]]:
    low_url = (current_url or "").lower()
    low_text = (body_text or "").lower()
    if any(tok in low_url for tok in ("/login", "login_attempt", "/checkpoint")) or (
        "log in to facebook" in low_text and "ads library" not in low_text
    ):
        return (
            "auth_required",
            "Facebook Ads Library yêu cầu đăng nhập / cookie phiên để xem nội dung.",
        )
    if status_code in (403, 429) or any(
        tok in low_text
        for tok in (
            "temporarily blocked",
            "you're temporarily blocked",
            "rate limit",
            "security check",
            "enter the characters",
        )
    ):
        return (
            "blocked",
            "Facebook Ads Library đang giới hạn / chặn tự động (anti-bot). Hãy thử nạp cookie hoặc thử lại sau.",
        )
    return None


def _scrape_fb_ads_sync(
    query: str,
    limit: int,
    country: str,
    cookies: Any,
) -> Dict[str, Any]:
    from playwright.sync_api import sync_playwright

    pw_cookies, _cookie_map, cookie_header = parse_facebook_cookies(cookies)
    target_url = _build_ads_library_url(query, country)
    graphql_candidates: List[Dict[str, Any]] = []
    dom_candidates: List[Dict[str, Any]] = []
    http_status: Optional[int] = None
    final_url = target_url
    body_text = ""

    with sync_playwright() as p:
        browser = _launch_chromium(p)
        try:
            context = browser.new_context(
                user_agent=DEFAULT_FB_USER_AGENT,
                viewport={"width": 1280, "height": 900},
                locale="en-US",
            )
            if pw_cookies:
                try:
                    context.add_cookies(pw_cookies)
                except Exception:
                    pass

            page = context.new_page()

            def _on_response(resp: Any) -> None:
                try:
                    rurl = resp.url or ""
                    if not any(tok in rurl for tok in ("graphql", "ads/library", "ad_library")):
                        return
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "json" not in ctype and "javascript" not in ctype and "text" not in ctype:
                        return
                    raw_text = resp.text()
                    if not raw_text:
                        return
                    for line in raw_text.splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        if line.startswith("for (;;);"):
                            line = line[len("for (;;);") :].strip()
                        if not (line.startswith("{") or line.startswith("[")):
                            continue
                        try:
                            payload = json.loads(line)
                            _walk_graphql_for_ads(payload, graphql_candidates)
                        except json.JSONDecodeError:
                            continue
                except Exception:
                    pass

            page.on("response", _on_response)
            resp = page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            if resp is not None:
                http_status = resp.status
            page.wait_for_timeout(2500)
            try:
                page.mouse.wheel(0, 1400)
                page.wait_for_timeout(1500)
            except Exception:
                pass

            final_url = page.url or target_url
            try:
                body_text = page.inner_text("body")[:4000]
            except Exception:
                body_text = ""

            dom_candidates = page.evaluate(
                """() => {
                    const out = [];
                    const videos = Array.from(document.querySelectorAll('video'));
                    videos.forEach((v, idx) => {
                        const src = v.currentSrc || v.src || (v.querySelector('source') ? v.querySelector('source').src : '');
                        if (!src || !src.startsWith('http')) return;
                        const card = v.closest('[role="article"], div[class*="xh8yej3"], div') || v.parentElement;
                        const rawText = card ? (card.innerText || '').trim() : '';
                        const lines = rawText.split(/\\n+/).map(s => s.trim()).filter(Boolean);
                        out.push({
                            id: 'fb_dom_' + (idx + 1),
                            url: src,
                            preview_url: src,
                            thumbnail_url: v.poster || '',
                            title: lines[1] || lines[0] || 'Facebook Ad Video',
                            channel: lines[0] || 'Facebook Ads',
                            width: Number(v.videoWidth || 0),
                            height: Number(v.videoHeight || 0),
                            duration: Number.isFinite(v.duration) ? Number(v.duration) : 0,
                            views: 0
                        });
                    });
                    return out;
                }"""
            ) or []
        finally:
            browser.close()

    state = _detect_fb_page_state(final_url, body_text, http_status)
    raw_pool = graphql_candidates + dom_candidates
    seen_urls = set()
    verified_items: List[Dict[str, Any]] = []
    probes_done = 0

    for cand in raw_pool:
        u = str(cand.get("url") or "").strip()
        if not u or u in seen_urls or u.startswith("blob:"):
            continue
        seen_urls.add(u)

        w = cand.get("width") or 0
        h = cand.get("height") or 0
        dur = cand.get("duration") or 0.0

        if (not w or not h or not dur) and probes_done < 8:
            pw, ph, pdur = _probe_remote_video_dims(u, cookie_header)
            probes_done += 1
            w = w or pw
            h = h or ph
            dur = dur or pdur

        if not is_valid_vertical_9_16(w, h, dur):
            continue

        verified_items.append(
            {
                "id": str(cand.get("id") or f"fb_{len(verified_items) + 1}"),
                "source": "facebook_ads",
                "title": str(cand.get("title") or "Facebook Ad Video")[:160],
                "url": u,
                "preview_url": str(cand.get("preview_url") or u),
                "thumbnail_url": str(cand.get("thumbnail_url") or ""),
                "channel": str(cand.get("channel") or "Facebook Ads"),
                "duration": round(float(dur), 3),
                "width": int(w),
                "height": int(h),
                "aspect_ratio": round(int(w) / int(h), 4),
                "views": int(cand.get("views") or 0),
                "requires_proxy": True,
            }
        )
        if len(verified_items) >= limit:
            break

    if verified_items:
        return {
            "items": verified_items,
            "status": {
                "status": "ok",
                "count": len(verified_items),
                "message": f"Tìm thấy {len(verified_items)} video quảng cáo 9:16 từ Facebook Ads Library.",
            },
        }

    if state is not None:
        st, msg = state
        return {"items": [], "status": {"status": st, "count": 0, "message": msg}}

    return {
        "items": [],
        "status": {
            "status": "empty",
            "count": 0,
            "message": "Không tìm thấy video dọc 9:16 (<= 60s) trên Facebook Ads Library cho từ khóa này.",
        },
    }


def _scrape_snapshot_video_sync(snapshot_url: str, cookies: Any = None) -> Optional[Dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    pw_cookies, _cookie_map, cookie_header = parse_facebook_cookies(cookies)
    with sync_playwright() as p:
        browser = _launch_chromium(p)
        try:
            context = browser.new_context(user_agent=DEFAULT_FB_USER_AGENT)
            if pw_cookies:
                try:
                    context.add_cookies(pw_cookies)
                except Exception:
                    pass
            page = context.new_page()
            page.goto(snapshot_url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(1500)
            info = page.evaluate(
                """() => {
                    const v = document.querySelector('video');
                    if (!v) return null;
                    const src = v.currentSrc || v.src || (v.querySelector('source') ? v.querySelector('source').src : '');
                    return {
                        src: src || '',
                        poster: v.poster || '',
                        width: Number(v.videoWidth || 0),
                        height: Number(v.videoHeight || 0),
                        duration: Number.isFinite(v.duration) ? Number(v.duration) : 0
                    };
                }"""
            )
            if not info or not info.get("src") or str(info["src"]).startswith("blob:"):
                return None
            w, h, dur = info["width"], info["height"], info["duration"]
            if not w or not h or not dur:
                w, h, dur = _probe_remote_video_dims(info["src"], cookie_header)
            if not is_valid_vertical_9_16(w, h, dur):
                return None
            return {
                "url": info["src"],
                "thumbnail_url": info.get("poster") or "",
                "width": int(w),
                "height": int(h),
                "duration": round(float(dur), 3),
            }
        finally:
            browser.close()


async def search_fb_ads_916(
    query: str,
    limit: int = 10,
    country: str = "ALL",
    cookies: Any = None,
) -> Dict[str, Any]:
    """
    Search Facebook Ads Library for strict 9:16 (<= 60.0s) video ads.
    Uses `pipeline/core/ad_library_client.py` if `META_AD_ACCESS_TOKEN` is set,
    and otherwise falls back to tokenless Playwright GraphQL/DOM scraping.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query or limit <= 0:
        return {
            "items": [],
            "status": {"status": "empty", "count": 0, "message": "Từ khóa trống."},
        }

    token = (os.getenv("META_AD_ACCESS_TOKEN") or "").strip()
    if token:
        try:
            ensure_pipeline_sys_path()
            from core.ad_library_client import MetaAdLibraryClient

            def _query_meta_api() -> List[Dict[str, Any]]:
                client = MetaAdLibraryClient(access_token=token)
                raw_ads = client.search_ads(
                    keyword=cleaned_query,
                    country="VN" if country.upper() == "ALL" else country.upper(),
                    limit=limit,
                )
                return [client.extract_ad_content(ad) for ad in raw_ads]

            extracted = await asyncio.to_thread(_query_meta_api)
            api_items: List[Dict[str, Any]] = []
            for ad in extracted:
                snap = str(ad.get("snapshot_url") or "").strip()
                if not snap:
                    continue
                resolved = await asyncio.to_thread(_scrape_snapshot_video_sync, snap, cookies)
                if not resolved:
                    continue
                api_items.append(
                    {
                        "id": str(ad.get("ad_id") or f"fb_api_{len(api_items) + 1}"),
                        "source": "facebook_ads",
                        "title": str(ad.get("headline") or ad.get("primary_text") or ad.get("page_name") or "Facebook Ad")[:160],
                        "url": resolved["url"],
                        "preview_url": resolved["url"],
                        "thumbnail_url": resolved["thumbnail_url"],
                        "channel": str(ad.get("page_name") or "Facebook Ads"),
                        "duration": resolved["duration"],
                        "width": resolved["width"],
                        "height": resolved["height"],
                        "aspect_ratio": round(resolved["width"] / resolved["height"], 4),
                        "views": 0,
                        "requires_proxy": True,
                    }
                )
                if len(api_items) >= limit:
                    break

            if api_items:
                return {
                    "items": api_items,
                    "status": {
                        "status": "ok",
                        "count": len(api_items),
                        "message": f"Tìm thấy {len(api_items)} video quảng cáo 9:16 từ Meta Ad Library API.",
                    },
                }
        except Exception:
            # Fall through to Playwright tokenless scraper
            pass

    try:
        return await asyncio.to_thread(_scrape_fb_ads_sync, cleaned_query, limit, country, cookies)
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if any(tok in low for tok in ("login", "auth", "401")):
            status_code = "auth_required"
        elif any(tok in low for tok in ("403", "429", "blocked", "captcha")):
            status_code = "blocked"
        else:
            status_code = "error"
        return {
            "items": [],
            "status": {
                "status": status_code,
                "count": 0,
                "message": f"Facebook Ads Library lỗi khi thu thập: {msg[:180]}",
            },
        }


def download_fb_ads_video(url: str, out_dir: Path | str, cookies: Any = None) -> Path:
    """Download a Facebook Ads Library video URL via httpx stream or yt-dlp fallback."""
    from webapp.services.stage1_search import validate_proxy_url

    current_url = validate_proxy_url((url or "").strip(), allow_ephemeral_loopback_media=True)

    target_dir = Path(out_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    _, _, cookie_header = parse_facebook_cookies(cookies)

    headers: Dict[str, str] = {
        "User-Agent": DEFAULT_FB_USER_AGENT,
        "Referer": FB_REFERER,
    }
    if cookie_header:
        headers["Cookie"] = cookie_header

    # Direct CDN MP4 / media stream attempt via httpx with SSRF-safe redirect checks
    out_file = target_dir / f"fb_{uuid4().hex[:8]}.mp4"
    try:
        with httpx.Client(follow_redirects=False, timeout=30.0) as client:
            for _hop in range(6):
                with client.stream("GET", current_url, headers=headers, follow_redirects=False) as resp:
                    if 300 <= resp.status_code < 400:
                        loc = (resp.headers.get("location") or "").strip()
                        if not loc:
                            break
                        next_url = urljoin(current_url, loc)
                        current_url = validate_proxy_url(next_url, allow_ephemeral_loopback_media=False)
                        continue
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if resp.status_code in (200, 206) and (
                        "video" in ctype or "octet-stream" in ctype or ".mp4" in current_url.lower()
                    ):
                        with open(out_file, "wb") as fh:
                            for chunk in resp.iter_bytes(65536):
                                if chunk:
                                    fh.write(chunk)
                        if out_file.is_file() and out_file.stat().st_size > 0:
                            return out_file
                    break
    except ValueError:
        if out_file.exists():
            try:
                out_file.unlink()
            except OSError:
                pass
        raise
    except Exception:
        if out_file.exists():
            try:
                out_file.unlink()
            except OSError:
                pass

    # Fallback via yt-dlp
    ydl_opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": False,
        "http_headers": headers,
        "outtmpl": str(target_dir / "fb_%(id)s.%(ext)s"),
        "merge_output_format": "mp4",
    }
    node_path = shutil.which("node")
    if node_path:
        ydl_opts["js_runtimes"] = {"node": {"path": node_path}}

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if not info:
            raise RuntimeError("Facebook Ads download returned no metadata")
        for rd in info.get("requested_downloads") or []:
            fpath = rd.get("filepath")
            if fpath and os.path.isfile(fpath) and os.path.getsize(fpath) > 0:
                return Path(fpath)
        prepared = Path(ydl.prepare_filename(info))
        mp4_cand = prepared.with_suffix(".mp4")
        if mp4_cand.is_file() and mp4_cand.stat().st_size > 0:
            return mp4_cand
        if prepared.is_file() and prepared.stat().st_size > 0:
            return prepared

    raise FileNotFoundError(f"Failed to download Facebook Ads video from {url}")
