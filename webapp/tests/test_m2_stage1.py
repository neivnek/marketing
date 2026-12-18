"""M2 verification suite: Stage 1 multi-platform 9:16 search, cookies, proxy, select, and UI."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

ADS_ROOT = Path(__file__).resolve().parents[2]
if str(ADS_ROOT) not in sys.path:
    sys.path.insert(0, str(ADS_ROOT))

from webapp import media_utils  # noqa: E402
from webapp.config import ensure_pipeline_sys_path  # noqa: E402
from webapp.job_store import default_job_store  # noqa: E402
from webapp.server import create_app  # noqa: E402
from webapp.services import bilibili_crawler, fb_ads_crawler, stage1_search  # noqa: E402


def _make_video(
    dst: Path,
    *,
    width: int = 720,
    height: int = 1280,
    duration: float = 2.0,
    fps: int = 10,
    codec: str = "libx264",
    pix_fmt: str = "yuv420p",
    faststart: bool = True,
    with_audio: bool = True,
) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = media_utils.get_ffmpeg_bin()
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c=teal:s={width}x{height}:d={duration}:r={fps}",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"])
    cmd.extend(["-c:v", codec])
    if codec == "libx264":
        cmd.extend(["-preset", "ultrafast", "-pix_fmt", pix_fmt])
    elif pix_fmt:
        cmd.extend(["-pix_fmt", pix_fmt])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "128k"])
    else:
        cmd.append("-an")
    if dst.suffix.lower() == ".mp4" and faststart:
        cmd.extend(["-movflags", "+faststart"])
    cmd.append(str(dst))

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"ffmpeg failed: {proc.stderr}"
    return dst


def _make_png(dst: Path, size: tuple[int, int] = (120, 120)) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=(20, 130, 210))
    img.save(dst, format="PNG")
    return dst


@pytest.fixture()
def isolated_jobs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    jobs_dir = tmp_path / "jobs"
    tmp_dir = tmp_path / "_tmp"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("WEB_STUDIO_JOBS_DIR", str(jobs_dir))
    monkeypatch.setenv("WEB_STUDIO_TMP_DIR", str(tmp_dir))
    return jobs_dir


@pytest.fixture()
def client(isolated_jobs_dir: Path) -> TestClient:
    return TestClient(create_app())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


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


# ---------------------------------------------------------------------------
# 1. Cookie parsers & crawler unit tests
# ---------------------------------------------------------------------------


def test_bilibili_cookie_parsers_flexible_formats() -> None:
    cred1, map1, hdr1 = bilibili_crawler.parse_bilibili_cookies(
        "Cookie: SESSDATA=abc123; bili_jct=jct456; buvid3=b3; dedeuserid=999"
    )
    assert map1["SESSDATA"] == "abc123"
    assert map1["dedeuserid"] == "999"
    assert "SESSDATA=abc123" in hdr1
    assert cred1 is not None and cred1.sessdata == "abc123"

    netscape = (
        "# Netscape HTTP Cookie File\n"
        ".bilibili.com\tTRUE\t/\tTRUE\t1999999999\tSESSDATA\tns_sess\n"
        ".bilibili.com\tTRUE\t/\tFALSE\t1999999999\tbuvid4\tns_b4\n"
    )
    cred2, map2, _ = bilibili_crawler.parse_bilibili_cookies(netscape)
    assert map2 == {"SESSDATA": "ns_sess", "buvid4": "ns_b4"}
    assert cred2 is not None and cred2.buvid4 == "ns_b4"

    cred3, map3, _ = bilibili_crawler.parse_bilibili_cookies(
        {"SESSDATA": "dict_sess", "bili_jct": "dict_jct"}
    )
    assert map3["bili_jct"] == "dict_jct"
    assert cred3 is not None and cred3.bili_jct == "dict_jct"


def test_facebook_cookie_parsers_and_graphql_walker() -> None:
    pw, cmap, hdr = fb_ads_crawler.parse_facebook_cookies("c_user=1001; xs=secret_xs")
    assert cmap == {"c_user": "1001", "xs": "secret_xs"}
    assert "c_user=1001" in hdr
    assert len(pw) == 2 and all(c["domain"] == ".facebook.com" for c in pw)

    payload = {
        "data": {
            "ad_library_main": {
                "search_results_connection": {
                    "edges": [
                        {
                            "node": {
                                "collated_results": [
                                    {
                                        "ad_archive_id": "ad_916",
                                        "page_name": "Glow Skincare",
                                        "snapshot": {
                                            "title": "Serum 9:16 Ad",
                                            "videos": [
                                                {
                                                    "video_hd_url": "https://video.fbcdn.net/ad_916.mp4",
                                                    "original_width": 720,
                                                    "original_height": 1280,
                                                    "video_duration": 18.5,
                                                    "video_preview_image_url": "https://img.fbcdn.net/916.jpg",
                                                }
                                            ],
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            }
        }
    }
    found: List[Dict[str, Any]] = []
    fb_ads_crawler._walk_graphql_for_ads(payload, found)
    assert len(found) == 1
    assert found[0]["id"] == "ad_916"
    assert found[0]["width"] == 720
    assert found[0]["height"] == 1280
    assert found[0]["duration"] == 18.5

    assert fb_ads_crawler._detect_fb_page_state("https://www.facebook.com/login/", "", 200)[0] == "auth_required"
    assert fb_ads_crawler._detect_fb_page_state("https://www.facebook.com/ads/library/", "You're temporarily blocked", 429)[0] == "blocked"


def test_bilibili_crawler_filters_rotated_and_non916_and_handles_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import bilibili_api

    monkeypatch.setattr(bilibili_api, "select_client", lambda name: None)

    async def fake_search_by_type(*args, **kwargs):
        return {
            "result": [
                {"bvid": "BV_WIDE", "title": "Wide 16:9", "duration": "0:20"},
                {"bvid": "BV_LONG", "title": "Too Long", "duration": "1:05"},
                {"bvid": "BV_ROT916", "title": "<b>Rotated</b> 9:16", "duration": "0:25"},
            ]
        }

    class FakeVideo:
        def __init__(self, bvid: str, credential: Any = None) -> None:
            self.bvid = bvid

        async def get_info(self) -> Dict[str, Any]:
            if self.bvid == "BV_WIDE":
                return {"dimension": {"width": 1920, "height": 1080, "rotate": 0}, "duration": 20}
            if self.bvid == "BV_ROT916":
                return {
                    "title": "Serum Vertical",
                    "dimension": {"width": 1920, "height": 1080, "rotate": 90},
                    "duration": 25,
                    "pic": "//i0.hdslb.com/bfs/archive/test.jpg",
                    "owner": {"name": "BiliTester"},
                    "stat": {"view": 1234},
                }
            return {"dimension": {"width": 720, "height": 1280, "rotate": 0}, "duration": 65}

        async def get_download_url(self, page_index: int = 0) -> Dict[str, Any]:
            return {"durl": [{"url": "https://upos-sz.bilivideo.com/test916.mp4"}]}

    monkeypatch.setattr(bilibili_api.search, "search_by_type", fake_search_by_type)
    monkeypatch.setattr(bilibili_api.video, "Video", FakeVideo)

    res = asyncio.run(bilibili_crawler.search_bilibili_916("serum", limit=5))
    assert res["status"]["status"] == "ok"
    assert len(res["items"]) == 1
    item = res["items"][0]
    assert item["id"] == "BV_ROT916"
    assert item["width"] == 1080 and item["height"] == 1920
    assert item["thumbnail_url"] == "https://i0.hdslb.com/bfs/archive/test.jpg"

    async def fake_blocked(*args, **kwargs):
        raise RuntimeError("Error code: -412, 请求被拦截")

    monkeypatch.setattr(bilibili_api.search, "search_by_type", fake_blocked)
    monkeypatch.setattr(bilibili_crawler, "_ytdlp_search_sync", lambda *a, **kw: ([], None))
    blocked_res = asyncio.run(bilibili_crawler.search_bilibili_916("serum", limit=5))
    assert blocked_res["items"] == []
    assert blocked_res["status"]["status"] == "blocked"


# ---------------------------------------------------------------------------
# 2. POST /api/stage1/extract-keywords
# ---------------------------------------------------------------------------


def test_extract_keywords_valid_image_and_error_cases(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_pipeline_sys_path()
    from core import gemini_pool, product_intelligence

    monkeypatch.setattr(gemini_pool, "get_all_api_keys", lambda preferred_key="": ["fake-key"])

    def fake_identify(image_path: str, api_key: str, product_name: str = ""):
        assert Path(image_path).is_file()
        assert Path(image_path).stat().st_size > 0
        return product_intelligence.ProductIdentity(
            name_guess="Vitamin C Serum",
            brand_guess="GlowLab",
            category="Skincare",
            ocr_text="20% Vitamin C Brightening",
            visual_description="Orange dropper bottle",
            confidence=0.92,
        )

    monkeypatch.setattr(product_intelligence, "identify_product_from_image", fake_identify)

    png_path = _make_png(tmp_path / "product.png")
    with open(png_path, "rb") as fh:
        r_ok = client.post(
            "/api/stage1/extract-keywords",
            files={"file": ("product.png", fh, "image/png")},
            data={"product_name": "serum"},
        )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["primary_keyword"]
    assert "GlowLab Vitamin C Serum" in body["keywords"]
    assert body["identity"]["name_guess"] == "Vitamin C Serum"
    # Verify temp file cleaned up
    assert list((tmp_path / "_tmp").glob("stage1_img_*")) == []

    # Empty 0-byte upload -> 400
    r_empty = client.post(
        "/api/stage1/extract-keywords",
        files={"file": ("empty.png", b"", "image/png")},
    )
    assert r_empty.status_code == 400

    # Non-image MIME -> 400
    r_txt = client.post(
        "/api/stage1/extract-keywords",
        files={"file": ("notes.txt", b"hello world", "text/plain")},
    )
    assert r_txt.status_code == 400

    # Corrupt image bytes with image/png MIME -> 400
    r_corrupt = client.post(
        "/api/stage1/extract-keywords",
        files={"file": ("broken.png", b"not-a-real-png-header", "image/png")},
    )
    assert r_corrupt.status_code == 400


# ---------------------------------------------------------------------------
# 3. POST /api/stage1/search (strict 9:16, <=60s, partial source failure, cookies)
# ---------------------------------------------------------------------------


def test_stage1_search_strict_filtering_degradation_and_cookies(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Empty/whitespace query -> 400
    r_blank = client.post("/api/stage1/search", json={"query": "   "})
    assert r_blank.status_code == 400

    captured_cookies: Dict[str, Any] = {}

    def fake_yt_search(query: str, limit: int, allow_any_duration: bool = False) -> Dict[str, Any]:
        assert limit == 50  # clamped from 999 -> 50
        raw_candidates = [
            {
                "id": "yt_valid_15",
                "title": "Valid YT Short 15s",
                "url": "https://www.youtube.com/shorts/yt_valid_15",
                "width": 720,
                "height": 1280,
                "duration": 15.0,
                "channel": "YTChan",
                "views": 1000,
            },
            {
                "id": "yt_bva_60_0",
                "title": "Valid YT Short 60.0s",
                "url": "https://www.youtube.com/shorts/yt_bva_60_0",
                "width": 1080,
                "height": 1920,
                "duration": 60.0,
            },
            {
                "id": "yt_bva_60_1",
                "title": "Invalid 60.1s",
                "url": "https://www.youtube.com/shorts/yt_bva_60_1",
                "width": 1080,
                "height": 1920,
                "duration": 60.1,
            },
            {
                "id": "yt_zero_dur",
                "title": "Invalid 0s",
                "url": "https://www.youtube.com/shorts/yt_zero_dur",
                "width": 720,
                "height": 1280,
                "duration": 0.0,
            },
            {
                "id": "yt_16_9",
                "title": "Invalid 16:9",
                "url": "https://www.youtube.com/watch?v=yt_16_9",
                "width": 1920,
                "height": 1080,
                "duration": 12.0,
            },
            {
                "id": "yt_1_1",
                "title": "Invalid 1:1",
                "url": "https://www.youtube.com/watch?v=yt_1_1",
                "width": 1080,
                "height": 1080,
                "duration": 12.0,
            },
            {
                "id": "yt_4_5",
                "title": "Invalid 4:5",
                "url": "https://www.youtube.com/watch?v=yt_4_5",
                "width": 1080,
                "height": 1350,
                "duration": 12.0,
            },
        ]
        valid = [
            item
            for item in (stage1_search.normalize_video_item(c, "youtube") for c in raw_candidates)
            if item is not None
        ]
        return {
            "items": valid,
            "status": {"status": "ok", "count": len(valid), "message": "OK"},
        }

    async def fake_bili_search(
        query: str,
        limit: int = 10,
        cookies: Any = None,
        allow_any_duration: bool = False,
    ) -> Dict[str, Any]:
        captured_cookies["bilibili"] = cookies
        return {
            "items": [
                {
                    "id": "BV123",
                    "source": "bilibili",
                    "title": "Bili 9:16",
                    "url": "https://www.bilibili.com/video/BV123",
                    "preview_url": "https://cdn.bilivideo.com/bili123.mp4",
                    "thumbnail_url": "",
                    "channel": "BiliUser",
                    "duration": 22.0,
                    "width": 720,
                    "height": 1280,
                    "aspect_ratio": 0.5625,
                    "views": 500,
                    "requires_proxy": True,
                }
            ],
            "status": {"status": "ok", "count": 1, "message": "OK"},
        }

    async def fake_fb_search(
        query: str, limit: int = 10, country: str = "ALL", cookies: Any = None
    ) -> Dict[str, Any]:
        captured_cookies["facebook_ads"] = cookies
        return {
            "items": [],
            "status": {
                "status": "auth_required",
                "count": 0,
                "message": "Login required",
            },
        }

    monkeypatch.setattr(stage1_search, "_search_youtube_shorts_sync", fake_yt_search)
    monkeypatch.setattr(bilibili_crawler, "search_bilibili_916", fake_bili_search)
    monkeypatch.setattr(fb_ads_crawler, "search_fb_ads_916", fake_fb_search)

    r_ok = client.post(
        "/api/stage1/search",
        json={
            "query": "serum duong da",
            "sources": ["youtube", "bilibili", "facebook_ads"],
            "limit_per_source": 999,
            "cookies": {
                "bilibili": "SESSDATA=test_bili",
                "facebook_ads": "c_user=123; xs=abc",
            },
        },
    )
    assert r_ok.status_code == 200
    data = r_ok.json()
    assert captured_cookies == {
        "bilibili": "SESSDATA=test_bili",
        "facebook_ads": "c_user=123; xs=abc",
    }

    items = data["items"]
    assert {i["id"] for i in items} == {"yt_valid_15", "yt_bva_60_0", "BV123"}
    for it in items:
        assert it["height"] > it["width"]
        assert abs((it["width"] / it["height"]) - (9.0 / 16.0)) <= 0.12
        assert 0.0 < it["duration"] <= 60.0

    statuses = data["source_statuses"]
    assert statuses["youtube"]["status"] == "ok" and statuses["youtube"]["count"] == 2
    assert statuses["bilibili"]["status"] == "ok" and statuses["bilibili"]["count"] == 1
    assert statuses["facebook_ads"]["status"] == "auth_required" and statuses["facebook_ads"]["count"] == 0

    # Verify even if normalize is bypassed by a buggy crawler, search_all_sources still strips non-9:16
    async def fake_leaky_bili(*args, **kwargs):
        return {
            "items": [
                {
                    "id": "LEAK_16_9",
                    "url": "https://www.bilibili.com/video/LEAK",
                    "width": 1920,
                    "height": 1080,
                    "duration": 10.0,
                }
            ],
            "status": {"status": "ok", "count": 1, "message": "raw"},
        }

    monkeypatch.setattr(bilibili_crawler, "search_bilibili_916", fake_leaky_bili)
    r_leak = client.post(
        "/api/stage1/search",
        json={"query": "serum", "sources": ["bilibili"]},
    )
    assert r_leak.status_code == 200
    assert r_leak.json()["items"] == []
    assert r_leak.json()["source_statuses"]["bilibili"]["status"] == "empty"


# ---------------------------------------------------------------------------
# 4. GET /api/stage1/proxy (Range 206 / 416, headers, YT resolve, SSRF)
# ---------------------------------------------------------------------------


def test_stage1_proxy_range_headers_and_ssrf_rejection(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload_bytes = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    seen_requests: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        path = request.url.path
        if path.endswith("/fake.mp4"):
            return httpx.Response(
                200,
                content=b'{"secret": true}',
                headers={"Content-Type": "application/json"},
            )
        if path.endswith("/redir.mp4"):
            return httpx.Response(
                302,
                headers={"Location": "http://127.0.0.1:8000/api/health"},
            )
        rng = request.headers.get("range")
        if rng == "bytes=0-9":
            return httpx.Response(
                206,
                content=payload_bytes[0:10],
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes 0-9/{len(payload_bytes)}",
                    "Content-Length": "10",
                    "Accept-Ranges": "bytes",
                },
            )
        if rng == "bytes=999-1000":
            return httpx.Response(
                416,
                headers={
                    "Content-Range": f"bytes */{len(payload_bytes)}",
                    "Accept-Ranges": "bytes",
                },
            )
        return httpx.Response(
            200,
            content=payload_bytes,
            headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(len(payload_bytes)),
            },
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        stage1_search,
        "create_async_proxy_client",
        lambda **kw: httpx.AsyncClient(transport=transport),
    )

    # Bilibili Range 206 + Referer/Cookie injection
    r_206 = client.get(
        "/api/stage1/proxy",
        params={
            "url": "https://mock-cdn.bilivideo.invalid/video.mp4",
            "source": "bilibili",
            "cookie": "SESSDATA=bili_proxy_tok",
        },
        headers={"Range": "bytes=0-9"},
    )
    assert r_206.status_code == 206
    assert r_206.content == payload_bytes[0:10]
    assert r_206.headers["content-range"] == f"bytes 0-9/{len(payload_bytes)}"
    assert r_206.headers["accept-ranges"] == "bytes"
    assert seen_requests[-1].headers["referer"] == "https://www.bilibili.com/"
    assert "SESSDATA=bili_proxy_tok" in seen_requests[-1].headers["cookie"]

    # Range 416
    r_416 = client.get(
        "/api/stage1/proxy",
        params={"url": "https://mock-cdn.bilivideo.invalid/video.mp4", "source": "bilibili"},
        headers={"Range": "bytes=999-1000"},
    )
    assert r_416.status_code == 416

    # YouTube stream resolution before proxy
    monkeypatch.setattr(
        stage1_search,
        "_resolve_youtube_stream_sync",
        lambda page_url: "https://rr1.googlevideo.invalid/videoplayback?id=yt123",
    )
    r_yt = client.get(
        "/api/stage1/proxy",
        params={"url": "https://www.youtube.com/shorts/yt123", "source": "youtube"},
    )
    assert r_yt.status_code == 200
    assert r_yt.content == payload_bytes
    assert "googlevideo.invalid" in str(seen_requests[-1].url)

    # SSRF rejections -> 400
    for bad_url in (
        "file:///C:/Windows/win.ini",
        "ftp://example.com/video.mp4",
        "http://127.0.0.1:8000/api/health",
        "http://127.0.0.1:8000/api/jobs/1/media/source.mp4",
        "http://127.0.0.1:3000/video.mp4",
        "http://127.0.0.1:57260/api/secret",
        "http://127.0.0.1:57260/api/secret?x=.mp4",
        "http://127.0.0.1:57260/fake.mp4",
        "http://127.0.0.1:57260/redir.mp4",
        "http://127.0.0.2:57260/short_9_16.mp4",
        "http://user:pass@127.0.0.1:57260/short_9_16.mp4",
        "http://127.0.0.1:57260/../secret.mp4",
        "http://localhost/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal.mp4",
    ):
        r_bad = client.get("/api/stage1/proxy", params={"url": bad_url, "source": "facebook_ads"})
        assert r_bad.status_code == 400, f"SSRF URL was not blocked: {bad_url}"

    # YouTube URL resolution must NEVER resolve into 127.0.0.1 loopback media
    monkeypatch.setattr(
        stage1_search,
        "_resolve_youtube_stream_sync",
        lambda page_url: "http://127.0.0.1:57260/short_9_16.mp4",
    )
    r_yt_loopback = client.get(
        "/api/stage1/proxy",
        params={"url": "https://www.youtube.com/shorts/yt123", "source": "youtube"},
    )
    assert r_yt_loopback.status_code == 400

    # Ephemeral 127.0.0.1 media server with video/mp4 + Range 206 -> allowed
    r_loopback_206 = client.get(
        "/api/stage1/proxy",
        params={"url": "http://127.0.0.1:57260/short_9_16.mp4", "source": "youtube"},
        headers={"Range": "bytes=0-9"},
    )
    assert r_loopback_206.status_code == 206
    assert r_loopback_206.content == payload_bytes[0:10]
    assert r_loopback_206.headers["content-range"] == f"bytes 0-9/{len(payload_bytes)}"


# ---------------------------------------------------------------------------
# 5. POST /api/stage1/select (real FFmpeg source.mp4 + ffprobe + invalidation + rejection)
# ---------------------------------------------------------------------------


def test_stage1_select_downloads_standardizes_and_validates(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid_clip = _make_video(tmp_path / "raw_916.mp4", width=720, height=1280, duration=2.2)
    wide_clip = _make_video(tmp_path / "raw_169.mp4", width=1280, height=720, duration=2.0)

    def fake_bili_dl(url: str, out_dir: Path, cookies: Any = None) -> Path:
        dst = Path(out_dir) / "dl.mp4"
        shutil.copy2(valid_clip if "good" in url else wide_clip, dst)
        return dst

    monkeypatch.setattr(bilibili_crawler, "download_bilibili_video", fake_bili_dl)

    # Missing explicit job_id -> 404
    r_404 = client.post(
        "/api/stage1/select",
        json={
            "job_id": "nonexistent_job_404",
            "item": {
                "id": "BVgood",
                "source": "bilibili",
                "title": "Good 9:16",
                "url": "https://www.bilibili.com/video/BVgood",
            },
        },
    )
    assert r_404.status_code == 404

    # Create job implicitly when job_id=None
    r_ok = client.post(
        "/api/stage1/select",
        json={
            "job_id": None,
            "item": {
                "id": "BVgood",
                "source": "bilibili",
                "title": "Good 9:16",
                "url": "https://www.bilibili.com/video/BVgood",
                "channel": "BiliCreator",
            },
        },
    )
    assert r_ok.status_code == 200
    sel = r_ok.json()
    job_id = sel["job_id"]
    source_path = Path(sel["source_path"])
    assert source_path.is_file() and source_path.name == "source.mp4"
    probe = media_utils.probe_video(source_path)
    assert probe["is_vertical_9_16"] is True
    assert probe["is_standard_mp4"] is True

    job_payload = client.get(f"/api/jobs/{job_id}").json()
    assert job_payload["current_stage"] == 2
    assert job_payload["status"] == "stage1_completed"
    assert job_payload["has_source"] is True

    # Range 206 streaming on source_url works
    r_range = client.get(sel["source_url"], headers={"Range": "bytes=0-1023"})
    assert r_range.status_code == 206
    assert len(r_range.content) == 1024

    # Re-selection invalidates downstream artifacts
    default_job_store.write_artifact_json(job_id, "asr", {"dummy": True})
    assert default_job_store.artifact_path(job_id, "asr").is_file()

    r_reselect = client.post(
        "/api/stage1/select",
        json={
            "job_id": job_id,
            "item": {
                "id": "BVgood2",
                "source": "bilibili",
                "title": "Good 9:16 Reselect",
                "url": "https://www.bilibili.com/video/BVgood2",
            },
        },
    )
    assert r_reselect.status_code == 200
    assert not default_job_store.artifact_path(job_id, "asr").is_file()

    # Non-9:16 downloaded video rejected with 400 and source.mp4 removed
    r_bad = client.post(
        "/api/stage1/select",
        json={
            "job_id": job_id,
            "item": {
                "id": "BVwide",
                "source": "bilibili",
                "title": "Bad 16:9",
                "url": "https://www.bilibili.com/video/BVwide",
            },
        },
    )
    assert r_bad.status_code == 400
    assert not source_path.exists()


# ---------------------------------------------------------------------------
# 6. Playwright Browser UI End-to-End Stage 1 Flow
# ---------------------------------------------------------------------------


def test_playwright_stage1_ui_full_flow(
    isolated_jobs_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn
    from playwright.sync_api import sync_playwright

    sample_video = _make_video(tmp_path / "ui_sample_916.mp4", width=720, height=1280, duration=2.0)
    sample_png = _make_png(tmp_path / "ui_product.png")
    sample_bytes = sample_video.read_bytes()

    monkeypatch.setattr(
        stage1_search,
        "extract_keywords_from_image",
        lambda path, product_name="": {
            "identity": {"name_guess": "Foam Cleanser", "brand_guess": "PureSkin", "category": "Skincare"},
            "keywords": ["PureSkin Foam Cleanser", "Foam Cleanser", "Skincare"],
            "primary_keyword": "PureSkin Foam Cleanser",
        },
    )

    async def fake_search_all(
        query: str,
        sources: Any = None,
        limit_per_source: int = 10,
        country: str = "ALL",
        cookies: Any = None,
        allow_any_duration: bool = False,
        multilingual_search: bool = False,
    ) -> Dict[str, Any]:
        assert query == "PureSkin Foam Cleanser"
        assert cookies == {"bilibili": "SESSDATA=ui_cookie", "facebook_ads": "c_user=42"}
        return {
            "items": [
                {
                    "id": "yt_ui_1",
                    "source": "youtube",
                    "title": "PureSkin Foam Cleanser Review",
                    "url": "https://www.youtube.com/shorts/yt_ui_1",
                    "preview_url": "https://cdn.example.invalid/ui_sample_916.mp4",
                    "thumbnail_url": "",
                    "channel": "BeautyLab",
                    "duration": 2.0,
                    "width": 720,
                    "height": 1280,
                    "aspect_ratio": 0.5625,
                    "views": 15200,
                    "requires_proxy": True,
                }
            ],
            "source_statuses": {
                "youtube": {"status": "ok", "count": 1, "message": "OK"},
                "bilibili": {"status": "auth_required", "count": 0, "message": "Cần cookie"},
                "facebook_ads": {"status": "blocked", "count": 0, "message": "Anti-bot"},
            },
        }

    def proxy_handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        if rng and rng.startswith("bytes="):
            spec = rng.replace("bytes=", "").split("-")
            start = int(spec[0] or 0)
            end = int(spec[1]) if len(spec) > 1 and spec[1] else len(sample_bytes) - 1
            end = min(end, len(sample_bytes) - 1)
            chunk = sample_bytes[start : end + 1]
            return httpx.Response(
                206,
                content=chunk,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes {start}-{end}/{len(sample_bytes)}",
                    "Content-Length": str(len(chunk)),
                    "Accept-Ranges": "bytes",
                },
            )
        return httpx.Response(
            200,
            content=sample_bytes,
            headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(len(sample_bytes)),
                "Accept-Ranges": "bytes",
            },
        )

    transport = httpx.MockTransport(proxy_handler)
    monkeypatch.setattr(stage1_search, "search_all_sources", fake_search_all)
    monkeypatch.setattr(
        stage1_search,
        "create_async_proxy_client",
        lambda **kw: httpx.AsyncClient(transport=transport),
    )

    def fake_yt_dl(item: Dict[str, Any], out_dir: Path) -> Path:
        dst = Path(out_dir) / "yt_ui_1.mp4"
        shutil.copy2(sample_video, dst)
        return dst

    monkeypatch.setattr(stage1_search, "_download_youtube_short_sync", fake_yt_dl)

    port = _free_port()
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.1)

        with sync_playwright() as p:
            browser = _launch_chromium(p)
            page = browser.new_page()
            console_errors: List[str] = []
            page_errors: List[str] = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")

            # 1. Image upload -> keyword populated
            page.set_input_files("#image-upload", str(sample_png))
            page.wait_for_function(
                "() => document.getElementById('keyword-input').value === 'PureSkin Foam Cleanser'",
                timeout=8000,
            )
            assert page.locator("#stage1-keyword-chips .keyword-chip").count() == 3

            # 2. Cookies toggle + input
            page.click("#cookies-toggle")
            assert not page.locator("#cookies-panel").evaluate("el => el.classList.contains('hidden')")
            page.fill("#cookie-bilibili", "SESSDATA=ui_cookie")
            page.fill("#cookie-facebook", "c_user=42")

            # 3. Search -> source statuses + 9:16 card
            page.click("#search-btn")
            page.wait_for_selector("#results-grid .video-card", timeout=8000)
            assert page.locator("#stage1-source-statuses .source-status-badge").count() == 3
            assert page.locator("#results-grid .video-card").count() == 1

            # 4. Card click -> Preview Modal & real video playback metadata
            page.click("#results-grid .video-card")
            page.wait_for_function(
                "() => !document.getElementById('preview-modal').classList.contains('hidden')",
                timeout=5000,
            )
            assert "PureSkin Foam Cleanser Review" in page.inner_text("#preview-modal-title")
            vid_src = page.get_attribute("#preview-modal-video", "src") or ""
            assert "/api/stage1/proxy" in vid_src
            page.wait_for_function(
                "() => { const v = document.getElementById('preview-modal-video'); return v && v.readyState >= 1 && v.videoWidth === 720 && v.videoHeight === 1280; }",
                timeout=8000,
            )

            # 5. Select & Download -> source.mp4 verified & auto-navigates to Stage 2
            page.click("#select-download-btn")
            page.wait_for_function(
                "() => document.getElementById('stage-panel-2').classList.contains('active')",
                timeout=10000,
            )
            assert page.locator(".artifact-pill[data-artifact='has_source']").evaluate(
                "el => el.classList.contains('ready')"
            )

            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def test_stage1_select_upstream_errors_return_502_and_cleanup_orphan_jobs(
    isolated_jobs_dir: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yt_dlp

    cases = [
        ("youtube", yt_dlp.utils.DownloadError("Connection refused")),
        ("bilibili", httpx.ConnectError("Upstream bilibili unreachable")),
        ("bilibili", TimeoutError("Bilibili download timed out")),
        ("facebook_ads", RuntimeError("Facebook Ads download returned no metadata")),
        ("facebook_ads", OSError("Network unreachable")),
    ]

    for source, exc_to_raise in cases:
        def _raise_err(*_args: Any, _exc: Exception = exc_to_raise, **_kwargs: Any) -> Path:
            raise _exc

        if source == "youtube":
            monkeypatch.setattr(stage1_search, "_download_youtube_short_sync", _raise_err)
        elif source == "bilibili":
            monkeypatch.setattr(bilibili_crawler, "download_bilibili_video", _raise_err)
        else:
            monkeypatch.setattr(fb_ads_crawler, "download_fb_ads_video", _raise_err)

        resp = client.post(
            "/api/stage1/select",
            json={
                "job_id": None,
                "item": {
                    "id": f"err_{source}",
                    "source": source,
                    "url": "https://example.invalid/unreachable.mp4",
                    "width": 720,
                    "height": 1280,
                    "duration": 10.0,
                },
            },
        )
        assert resp.status_code == 502, f"{source} raised {type(exc_to_raise).__name__}, got {resp.status_code}: {resp.text}"
        assert list(isolated_jobs_dir.iterdir()) == [], f"Leaked job dir after {source} failure"

    # Invalid URL -> 400 and no leaked job dir
    r_bad_url = client.post(
        "/api/stage1/select",
        json={
            "job_id": None,
            "item": {
                "id": "bad_scheme",
                "source": "youtube",
                "url": "ftp://example.invalid/video.mp4",
            },
        },
    )
    assert r_bad_url.status_code == 400
    assert list(isolated_jobs_dir.iterdir()) == []


def test_build_keywords_from_identity_strips_placeholder_brands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for placeholder in (
        "Unknown",
        "unknown",
        "N/A",
        "na",
        "None",
        "null",
        "Generic",
        "Unbranded",
        "TBD",
    ):
        kws = stage1_search._build_keywords_from_identity(
            name_guess="Vitamin C Serum",
            brand_guess=placeholder,
            category="Skincare",
            ocr_text="SERUM VITAMINC 30ML",
            product_name="",
        )
        assert kws[0] == "Vitamin C Serum", f"Expected clean primary keyword for brand={placeholder!r}, got {kws}"
        assert all(not k.lower().startswith(placeholder.lower()) for k in kws), f"Placeholder leaked into {kws}"

    # Verify category/name placeholders are also ignored cleanly
    kws_cat = stage1_search._build_keywords_from_identity(
        name_guess="Vitamin C Serum",
        brand_guess="N/A",
        category="Unknown",
        ocr_text="none",
        product_name="None",
    )
    assert kws_cat == ["Vitamin C Serum"]

    # Verify extract_keywords_from_image LLM fallback sanitizes placeholder brand_guess & polluted extra_kws
    ensure_pipeline_sys_path()
    from core import gemini_pool, product_intelligence

    monkeypatch.setattr(gemini_pool, "get_all_api_keys", lambda preferred_key="": [])
    monkeypatch.setattr(
        product_intelligence,
        "identify_product_from_image",
        lambda **kw: product_intelligence.ProductIdentity(name_guess="product", category="general", confidence=0.3),
    )
    monkeypatch.setattr(stage1_search, "_extract_ocr_hint_safe", lambda p: "SERUM VITAMINC 30ML")
    monkeypatch.setattr(
        stage1_search.llm_service,
        "get_llm_status",
        lambda probe_network=False: {"free_providers": ["Groq Cloud (1 keys)"]},
    )
    monkeypatch.setattr(
        stage1_search.llm_service,
        "generate_json",
        lambda **kw: (
            {
                "name_guess": "Vitamin C Serum",
                "brand_guess": "Unknown",
                "category": "N/A",
                "keywords": ["Unknown Vitamin C Serum", "Vitamin C Serum", "N/A"],
            },
            {"provider": "mock"},
        ),
    )

    png_path = _make_png(tmp_path / "vitc.png")
    res = stage1_search.extract_keywords_from_image(png_path)
    assert res["primary_keyword"] == "Vitamin C Serum"
    assert res["identity"]["brand_guess"] == ""
    assert "Unknown Vitamin C Serum" not in res["keywords"]
    assert "N/A" not in res["keywords"]


def test_stage1_crawlers_soft_deadline_returns_partial_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bilibili_api
    from unittest.mock import MagicMock
    from webapp.config import ensure_craw_namespace

    # 1. Bilibili soft deadline returns fast valid item when another candidate hangs
    monkeypatch.setattr(bilibili_api, "select_client", lambda name: None)

    async def fake_bili_search(*args, **kwargs):
        return {
            "result": [
                {"bvid": "BV_FAST", "title": "Fast 9:16", "duration": "0:20"},
                {"bvid": "BV_SLOW", "title": "Slow 9:16", "duration": "0:20"},
            ]
        }

    class FakeSlowFastVideo:
        def __init__(self, bvid: str, credential: Any = None) -> None:
            self.bvid = bvid

        async def get_info(self) -> Dict[str, Any]:
            if self.bvid == "BV_SLOW":
                await asyncio.sleep(5.0)
            return {
                "title": "Fast Serum Short",
                "dimension": {"width": 720, "height": 1280, "rotate": 0},
                "duration": 20,
                "pic": "https://i0.hdslb.com/fast.jpg",
                "owner": {"name": "FastBili"},
                "stat": {"view": 100},
            }

        async def get_download_url(self, page_index: int = 0) -> Dict[str, Any]:
            return {"durl": [{"url": "https://cdn.bilivideo.com/fast.mp4"}]}

    monkeypatch.setattr(bilibili_api.search, "search_by_type", fake_bili_search)
    monkeypatch.setattr(bilibili_api.video, "Video", FakeSlowFastVideo)

    t0 = time.monotonic()
    bili_res = asyncio.run(bilibili_crawler.search_bilibili_916("serum", limit=2, soft_timeout=0.4))
    elapsed_bili = time.monotonic() - t0
    assert elapsed_bili < 2.0
    assert bili_res["status"]["status"] == "ok"
    assert [it["id"] for it in bili_res["items"]] == ["BV_FAST"]

    # 2. YouTubeEngine shorts soft deadline returns fast valid item when another candidate hangs
    ensure_craw_namespace()
    import crawVideoYoutube.core.youtube_engine as youtube_engine

    def fake_yt_extract(url: str, download: bool = False):
        if "results?search_query=" in url:
            return {
                "entries": [
                    {"id": "yt_fast_1", "url": "https://www.youtube.com/shorts/yt_fast_1"},
                    {"id": "yt_slow_2", "url": "https://www.youtube.com/shorts/yt_slow_2"},
                ]
            }
        if "yt_slow_2" in url:
            time.sleep(3.0)
            return None
        return {
            "id": "yt_fast_1",
            "title": "Fast YT Short",
            "width": 720,
            "height": 1280,
            "duration": 18,
            "upload_date": "20260401",
        }

    mock_ydl = MagicMock()
    mock_ydl.__enter__.return_value = mock_ydl
    mock_ydl.__exit__.return_value = False
    mock_ydl.extract_info.side_effect = fake_yt_extract
    monkeypatch.setattr(youtube_engine.yt_dlp, "YoutubeDL", lambda *a, **kw: mock_ydl)

    engine = youtube_engine.YouTubeEngine(download_dir=str(tmp_path))
    t1 = time.monotonic()
    yt_items = engine.search("serum", limit=2, video_type="shorts", soft_timeout=0.4)
    elapsed_yt = time.monotonic() - t1
    assert elapsed_yt < 2.0
    assert [it["id"] for it in yt_items] == ["yt_fast_1"]
