"""Tier 5 white-box adversarial & edge-case test suite (offline-safe).

Covers security (SSRF, redirect hops, obfuscated IPs, path traversal, DOM XSS),
concurrency races, FFmpeg/media boundary failures, AI OOM fallbacks, contract
alignments, UI CSS/JS state bugs, and previously untested error paths across
`d:\\ADS\\webapp\\` and reused bridge modules.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List

import httpx
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

ADS_ROOT = Path(__file__).resolve().parents[2]
if str(ADS_ROOT) not in sys.path:
    sys.path.insert(0, str(ADS_ROOT))

from webapp import llm_service, media_utils  # noqa: E402
from webapp.job_store import JobStore, default_job_store  # noqa: E402
from webapp.routers import stage5 as stage5_router  # noqa: E402
from webapp.server import create_app  # noqa: E402
from webapp.services import (  # noqa: E402
    bilibili_crawler,
    fb_ads_crawler,
    opencut_service,
    stage1_search,
    stage2_diarizer,
    stage2_dubbing,
    stage3_masker,
    stage5_cloner,
)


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


def _make_video(
    dst: Path,
    *,
    width: int = 360,
    height: int = 640,
    duration: float = 2.0,
    fps: int = 10,
    with_audio: bool = True,
    faststart: bool = True,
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
        f"color=c=navy:s={width}x{height}:d={duration}:r={fps}",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"])
    cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"])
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


# ===========================================================================
# PART 1 — Adversarial Bug & Security Probes (Target Bugs for Hardening)
# ===========================================================================


def test_t5_bug_proxy_redirect_hop_ssrf_blocked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """External proxy URL redirecting (302) to loopback/private IP must be blocked."""
    internal_hit = False

    def _mock_factory(**kwargs: Any) -> httpx.AsyncClient:
        def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal internal_hit
            url_str = str(request.url)
            if url_str == "https://cdn.public-example.com/clip.mp4":
                return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/api/jobs"})
            if "127.0.0.1:8000" in url_str:
                internal_hit = True
                return httpx.Response(
                    200,
                    headers={"Content-Type": "application/json"},
                    content=b'{"secret":"internal"}',
                )
            return httpx.Response(404)

        return httpx.AsyncClient(transport=httpx.MockTransport(_handler), **kwargs)

    monkeypatch.setattr(stage1_search, "create_async_proxy_client", _mock_factory)

    resp = client.get(
        "/api/stage1/proxy",
        params={"url": "https://cdn.public-example.com/clip.mp4", "source": "facebook_ads"},
    )
    assert resp.status_code == 400, f"Expected 400 on 302->127.0.0.1 SSRF, got {resp.status_code}"
    assert internal_hit is False, "Redirect hop reached internal 127.0.0.1:8000 target!"


@pytest.mark.parametrize(
    "obfuscated_url",
    [
        "http://0177.0.0.1:8000/api/health",
        "http://2130706433:8000/api/health",
        "http://127.1:8000/api/health",
        "http://0x7f000001:8000/api/health",
        "http://0x7f.0.0.1:8000/api/health",
    ],
)
def test_t5_bug_validate_proxy_url_blocks_obfuscated_ipv4(obfuscated_url: str) -> None:
    """Octal, decimal integer, hex, and shortened IPv4 literals must be rejected explicitly."""
    with pytest.raises(ValueError, match="Forbidden|Invalid"):
        stage1_search.validate_proxy_url(obfuscated_url)


@pytest.mark.parametrize(
    "ssrf_url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8000/api/jobs",
        "http://10.0.0.5/internal.mp4",
    ],
)
def test_t5_bug_select_download_ssrf_blocked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, ssrf_url: str
) -> None:
    """POST /api/stage1/select must validate URLs against SSRF before invoking downloaders."""
    downloader_called = False

    def _spy_fb_dl(*_a: Any, **_kw: Any) -> Path:
        nonlocal downloader_called
        downloader_called = True
        raise RuntimeError("Should never reach FB downloader for forbidden URL")

    monkeypatch.setattr(fb_ads_crawler, "download_fb_ads_video", _spy_fb_dl)

    resp = client.post(
        "/api/stage1/select",
        json={
            "item": {
                "id": "ssrf_1",
                "source": "facebook_ads",
                "url": ssrf_url,
                "preview_url": ssrf_url,
                "width": 720,
                "height": 1280,
                "duration": 10.0,
            }
        },
    )
    assert resp.status_code == 400, f"Expected 400 SSRF rejection for {ssrf_url}, got {resp.status_code}"
    assert downloader_called is False, f"Downloader was invoked for forbidden URL: {ssrf_url}"


def test_t5_bug_short_ocr_strips_leading_placeholder() -> None:
    """_build_keywords_from_identity must reject leading placeholder phrases in OCR fallback."""
    kws = stage1_search._build_keywords_from_identity(
        name_guess="",
        brand_guess="",
        category="",
        ocr_text="Unknown brand serum",
        product_name="",
    )
    assert all(not stage1_search._is_placeholder_keyword(k) for k in kws), (
        f"Leaked placeholder keyword in OCR fallback: {kws}"
    )


def test_t5_bug_fb_graphql_string_duration_ms_no_crash() -> None:
    """FB GraphQL walker must coerce string `playable_duration_in_ms` safely without TypeError."""
    collected: List[Dict[str, Any]] = []
    payload = {
        "video_hd_url": "https://video.fbcdn.net/ad_str.mp4",
        "playable_duration_in_ms": "15000",
        "original_width": 720,
        "original_height": 1280,
    }
    fb_ads_crawler._walk_graphql_for_ads(payload, collected)
    assert len(collected) == 1
    assert collected[0]["duration"] == 15.0


def test_t5_bug_diarizer_tiny_audio_and_whisper_oserror_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Diarizer must survive ultra-short WAV (<16 samples) and Whisper OSError must fall back to base."""
    tiny_wav = tmp_path / "tiny10.wav"
    sf.write(str(tiny_wav), np.zeros(10, dtype=np.float32), 16000)
    sc, speakers, segs = stage2_diarizer.diarize_and_classify_gender(
        tiny_wav,
        [{"id": 0, "start": 0.0, "end": 0.001, "original": "hi"}],
    )
    assert sc == 1
    assert len(speakers) == 1
    assert len(segs) == 1

    import faster_whisper

    tried_models: List[str] = []

    class _FakeWhisper:
        def __init__(self, model_name: str, **_kw: Any) -> None:
            tried_models.append(model_name)
            if model_name == "small":
                raise OSError("[WinError 1455] The paging file is too small for this operation to complete")

        def transcribe(self, *_a: Any, **_kw: Any):
            seg = type("Seg", (), {"start": 0.0, "end": 1.0, "text": "Hello world", "words": []})()
            info = type("Info", (), {"language": "en"})()
            return [seg], info

    monkeypatch.setattr(faster_whisper, "WhisperModel", _FakeWhisper)
    lang, raw_segs = stage2_diarizer._run_faster_whisper(
        tiny_wav, audio_array=np.ones(1600, dtype=np.float32)
    )
    assert tried_models[:2] == ["small", "base"], f"Expected fallback to 'base', got {tried_models}"
    assert lang == "en" and len(raw_segs) == 1


def test_t5_bug_stage2_overrides_speaker_count_zero_and_nan_timestamps(
    isolated_jobs_dir: Path,
) -> None:
    """speaker_count=0 must clear speakers, and NaN/Inf timestamps must be rejected."""
    job = default_job_store.create_job()
    job_id = job["job_id"]
    default_job_store.write_artifact_json(
        job_id,
        "asr",
        {
            "job_id": job_id,
            "detected_language": "en",
            "target_language": "vi",
            "audio_mode": "keep_bgm",
            "speaker_count": 1,
            "speakers": [
                {"speaker_id": 1, "detected_gender": "female", "gender": "female", "voice": "vi-VN-HoaiMyNeural"}
            ],
            "segments": [
                {
                    "id": 0,
                    "start": 0.0,
                    "end": 1.0,
                    "speaker_id": 1,
                    "speaker_gender": "female",
                    "original": "hello",
                    "translated": "xin chào",
                }
            ],
        },
    )

    res0 = stage2_dubbing.apply_overrides(job_id, {"speaker_count": 0})
    assert res0["speaker_count"] == 0
    assert res0["speakers"] == []

    with pytest.raises(ValueError):
        stage2_dubbing.apply_overrides(
            job_id,
            {"segments": [{"id": 0, "start": "nan", "end": 1.0, "original": "hello"}]},
        )
    raw_asr = default_job_store.artifact_path(job_id, "asr").read_text(encoding="utf-8")
    assert "NaN" not in raw_asr
    json.loads(raw_asr)


def test_t5_bug_stage3_omitted_end_uses_full_duration_and_nan_rejected(
    client: TestClient, tmp_path: Path
) -> None:
    """Omitting `end` in PUT /api/stage3/regions must span full video duration, not truncate to 0.5s."""
    job_id = default_job_store.create_job()["job_id"]
    src_path = default_job_store.artifact_path(job_id, "source")
    _make_video(src_path, width=360, height=640, duration=3.0)

    r_omit = client.put(
        "/api/stage3/regions",
        json={
            "job_id": job_id,
            "regions": [{"region_id": "r1", "type": "hardsub", "x": 10, "y": 500, "w": 200, "h": 40}],
        },
    )
    assert r_omit.status_code == 200, r_omit.text
    end_val = r_omit.json()["regions"][0]["end"]
    assert end_val >= 2.5, f"Omitted `end` was truncated to {end_val}s instead of full ~3.0s duration!"

    with pytest.raises(ValueError):
        stage3_masker.normalize_regions(
            [{"x": 10, "y": 10, "w": 50, "h": 50, "start": 0.0, "end": "nan"}],
            360,
            640,
            3.0,
        )


def test_t5_bug_stage3_2px_edge_delogo_does_not_crash_ffmpeg(
    isolated_jobs_dir: Path,
) -> None:
    """2px-wide edge `delogo` fallback must route to drawbox cleanly instead of invalid boxblur lr=1."""
    job_id = default_job_store.create_job()["job_id"]
    src_path = default_job_store.artifact_path(job_id, "source")
    _make_video(src_path, width=360, height=640, duration=1.5)

    res = stage3_masker.render_master(
        job_id,
        regions=[
            {
                "region_id": "edge_2px",
                "type": "watermark",
                "x": 0,
                "y": 0,
                "w": 2,
                "h": 40,
                "start": 0.0,
                "end": 1.5,
                "method": "delogo",
                "enabled": True,
            }
        ],
    )
    assert res["probe"]["is_standard_mp4"] is True


def test_t5_bug_stage4_concurrent_upload_unique_temp_paths(
    isolated_jobs_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent multipart uploads to POST /api/stage4/complete must not collide on temp file paths."""
    job_a = default_job_store.create_job()["job_id"]
    job_b = default_job_store.create_job()["job_id"]
    vid_a = _make_video(tmp_path / "edit_a.mp4", width=360, height=640, duration=1.0, faststart=False)
    vid_b = _make_video(tmp_path / "edit_b.mp4", width=360, height=640, duration=1.4, faststart=False)
    bytes_a = vid_a.read_bytes()
    bytes_b = vid_b.read_bytes()

    orig_complete = opencut_service.complete_stage4
    both_entered = threading.Barrier(2, timeout=5.0)

    def _synchronized_complete(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        both_entered.wait()
        return orig_complete(*args, **kwargs)

    monkeypatch.setattr(opencut_service, "complete_stage4", _synchronized_complete)

    app = create_app()

    async def _run_concurrent() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            task_a = ac.post(
                "/api/stage4/complete",
                data={"job_id": job_a},
                files={"file": ("edit_a.mp4", bytes_a, "video/mp4")},
            )
            task_b = ac.post(
                "/api/stage4/complete",
                data={"job_id": job_b},
                files={"file": ("edit_b.mp4", bytes_b, "video/mp4")},
            )
            return await asyncio.gather(task_a, task_b)

    res_a, res_b = asyncio.run(_run_concurrent())
    assert res_a.status_code == 200, f"Concurrent upload A failed: {res_a.status_code} {res_a.text}"
    assert res_b.status_code == 200, f"Concurrent upload B failed: {res_b.status_code} {res_b.text}"
    dur_a = float(res_a.json()["probe"]["duration"])
    dur_b = float(res_b.json()["probe"]["duration"])
    assert abs(dur_a - 1.0) <= 0.25, f"Upload A corrupted by concurrent upload B! Expected ~1.0s, got {dur_a}s"
    assert abs(dur_b - 1.4) <= 0.25, f"Upload B corrupted by concurrent upload A! Expected ~1.4s, got {dur_b}s"


def test_t5_bug_stage5_router_logs_500_and_aligns_num_variants_bound(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Stage 5 router must align max num_variants with MAX_CLONE_VARIANTS (10) and log 500 tracebacks."""
    job_id = default_job_store.create_job()["job_id"]

    # 1. Requesting > MAX_CLONE_VARIANTS (15 > 10) should be rejected (422) rather than silently clamped
    r_over = client.post("/api/stage5/clone", json={"job_id": job_id, "num_variants": 15})
    assert r_over.status_code == 422, (
        f"Expected 422 when num_variants=15 > MAX_CLONE_VARIANTS={stage5_cloner.MAX_CLONE_VARIANTS}, got {r_over.status_code}"
    )

    # 2. Unhandled exception in clone_variants must emit ERROR log via logger.exception
    monkeypatch.setattr(
        stage5_cloner,
        "clone_variants",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated_clone_500")),
    )
    with caplog.at_level(logging.ERROR):
        r_500 = client.post("/api/stage5/clone", json={"job_id": job_id, "num_variants": 2})
    assert r_500.status_code == 500
    assert any("simulated_clone_500" in rec.getMessage() or rec.exc_info for rec in caplog.records), (
        "Stage 5 router returned HTTP 500 without logging the exception!"
    )


def test_t5_bug_stage5_storyboard_repaired_order_preserves_scene_scripts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When LLM returns unreordered scene_order and gets repaired, script_segments must match by scene_id."""
    monkeypatch.setattr(
        llm_service,
        "generate_json",
        lambda **_kw: (
            {
                "variants": [
                    {
                        "variant_id": 1,
                        "strategy": "hook_reversal",
                        "scene_order": [1, 2, 3],  # Identity for idx=0 -> repaired to [3, 2, 1]
                        "script_segments": [
                            {"scene_id": 1, "speaker_id": 1, "text": "SCRIPT_FOR_SCENE_1"},
                            {"scene_id": 2, "speaker_id": 1, "text": "SCRIPT_FOR_SCENE_2"},
                            {"scene_id": 3, "speaker_id": 1, "text": "SCRIPT_FOR_SCENE_3"},
                        ],
                    }
                ]
            },
            {"provider": "mock", "model": "mock"},
        ),
    )
    scenes = [
        {"scene_id": 1, "start": 0.0, "end": 2.0, "duration": 2.0, "original_text": "orig 1"},
        {"scene_id": 2, "start": 2.0, "end": 4.0, "duration": 2.0, "original_text": "orig 2"},
        {"scene_id": 3, "start": 4.0, "end": 6.0, "duration": 2.0, "original_text": "orig 3"},
    ]
    variants = stage5_cloner._plan_storyboards(
        scenes=scenes,
        num_variants=1,
        target_language="vi",
        speakers=[{"speaker_id": 1, "gender": "female"}],
    )
    segs = variants[0]["script_segments"]
    by_sid = {s["scene_id"]: s["text"] for s in segs}
    assert by_sid[3] == "SCRIPT_FOR_SCENE_3", f"Scene 3 got wrong script: {segs}"
    assert by_sid[1] == "SCRIPT_FOR_SCENE_1", f"Scene 1 got wrong script: {segs}"


def test_t5_bug_stage5_extended_voice_routed_without_raw_edge_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Extended voice IDs (`omnivoice:*`, `edge-style:*`) must NOT be passed raw to Edge-TTS."""
    raw_edge_voices: List[str] = []

    def _spy_generate_tts(text: str, output_path: str, voice: str = "", provider: str = "edge", **_kw: Any) -> str:
        raw_edge_voices.append(voice)
        ffmpeg = media_utils.get_ffmpeg_bin()
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.8",
                "-c:a", "libmp3lame", "-b:a", "128k", str(out),
            ],
            check=True,
            timeout=20,
        )
        return str(out)

    monkeypatch.setattr(stage5_cloner, "generate_tts", _spy_generate_tts)

    from webapp.services import omnivoice_tts

    monkeypatch.setattr(
        omnivoice_tts,
        "synthesize_extended_voice",
        lambda **_kw: None,
    )

    out_wav = stage5_cloner._synthesize_segment_audio(
        text="Xin chào các bạn",
        voice="omnivoice:female-warm",
        gender="female",
        tts_cache_dir=tmp_path / "cache",
        scratch=tmp_path / "scratch",
        idx=0,
    )
    assert out_wav.is_file()
    assert all(not v.startswith(("omnivoice:", "edge-style:")) for v in raw_edge_voices), (
        f"Raw extended voice passed to Edge-TTS: {raw_edge_voices}"
    )


def test_t5_bug_ui_css_layout_vars_and_xss_and_stage3_reset(
    isolated_jobs_dir: Path, tmp_path: Path
) -> None:
    """Verify UI CSS (`--border`, `scrollbar-gutter: stable`, 1280px `.topbar`), DOM XSS escaping, and Stage 3 reset."""
    import uvicorn
    from playwright.sync_api import sync_playwright

    job_id = default_job_store.create_job()["job_id"]
    _make_video(default_job_store.artifact_path(job_id, "source"), width=360, height=640, duration=1.5)
    default_job_store.write_artifact_json(
        job_id,
        "asr",
        {
            "job_id": job_id,
            "detected_language": '<img src=x onerror="window.__xss_asr=true">',
            "target_language": "vi",
            "transcript_source": '<img src=x onerror="window.__xss_src=true">',
            "audio_mode": "keep_bgm",
            "speaker_count": 1,
            "speakers": [
                {
                    "speaker_id": 1,
                    "detected_gender": '<img src=x onerror="window.__xss_gen=true">',
                    "gender": "female",
                    "voice": "vi-VN-HoaiMyNeural",
                }
            ],
            "segments": [],
        },
    )
    default_job_store.write_artifact_json(
        job_id,
        "mask_regions",
        {
            "job_id": job_id,
            "video_width": 360,
            "video_height": 640,
            "regions": [
                {
                    "region_id": "reg_1",
                    "type": "hardsub",
                    "x": 10,
                    "y": 500,
                    "w": 100,
                    "h": 40,
                    "start": 0.0,
                    "end": 1.5,
                    "method": "boxblur",
                    "enabled": True,
                }
            ],
        },
    )

    port = _free_port()
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not server.started:
            time.sleep(0.05)
        assert server.started

        with sync_playwright() as p:
            browser = _launch_chromium(p)
            page = browser.new_page(viewport={"width": 1280, "height": 720})

            # Intercept search to return XSS payload in error detail
            page.route(
                "**/api/stage1/search",
                lambda route: route.fulfill(
                    status=500,
                    content_type="application/json",
                    body=json.dumps({"detail": '<img src=x onerror="window.__xss_s1=true">'}),
                ),
            )

            page.goto(f"http://127.0.0.1:{port}/?job_id={job_id}", wait_until="networkidle")

            # 1. CSS checks: scrollbar-gutter: stable, single-row topbar at 1280px, valid card border
            css_metrics = page.evaluate(
                """() => {
                    const htmlStyle = getComputedStyle(document.documentElement);
                    const bodyStyle = getComputedStyle(document.body);
                    const brandRect = document.querySelector('.brand').getBoundingClientRect();
                    const toolRect = document.querySelector('.job-toolbar').getBoundingClientRect();
                    const card = document.createElement('article');
                    card.className = 'video-card';
                    document.body.appendChild(card);
                    const cardBorder = getComputedStyle(card).borderTopWidth;
                    card.remove();
                    return {
                        htmlGutter: htmlStyle.scrollbarGutter,
                        bodyGutter: bodyStyle.scrollbarGutter,
                        topbarWrapped: Math.abs(brandRect.top - toolRect.top) > 25,
                        cardBorderWidth: cardBorder,
                    };
                }"""
            )
            assert css_metrics["htmlGutter"] == "stable" or css_metrics["bodyGutter"] == "stable", (
                f"Expected scrollbar-gutter: stable, got {css_metrics}"
            )
            assert css_metrics["topbarWrapped"] is False, (
                f".topbar wrapped onto multiple lines at 1280x720: {css_metrics}"
            )
            assert css_metrics["cardBorderWidth"] != "0px", (
                f".video-card border collapsed due to undefined --border var: {css_metrics}"
            )

            # 2. Stage 1 error XSS check
            page.fill("#keyword-input", "test")
            page.click("#search-btn")
            page.wait_for_timeout(300)
            assert page.evaluate("() => Boolean(window.__xss_s1)") is False, "DOM XSS executed in stage1.js!"

            # 3. Stage 2 ASR summary XSS check
            page.click('.step-btn[data-stage="2"]')
            page.wait_for_timeout(300)
            assert page.evaluate("() => Boolean(window.__xss_asr || window.__xss_src || window.__xss_gen)") is False, (
                "DOM XSS executed in stage2.js!"
            )

            # 4. Stage 3 same-job invalidation clears stale canvas preview
            page.click('.step-btn[data-stage="3"]')
            page.wait_for_function(
                "() => document.querySelectorAll('#mask-regions-list .mask-region-item').length === 1",
                timeout=10000,
            )
            default_job_store.invalidate_from_stage(job_id, 1)
            page.evaluate("() => window.WebStudio.refreshJob()")
            page.wait_for_timeout(300)
            assert page.locator("#mask-regions-list .mask-region-item").count() == 0, (
                "Stale Stage 3 regions persisted after same-job invalidate_from_stage(1)!"
            )

            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


# ===========================================================================
# PART 2 — Untested Edge-Case & Hardening Coverage (Passing Regression Guards)
# ===========================================================================


def test_t5_hardening_job_store_corrupt_json_and_path_guards(tmp_path: Path) -> None:
    """Verify corrupt job.json tolerance in list_jobs, invalid job_ids, and artifact path guards."""
    store = JobStore(tmp_path / "jobs")
    good = store.create_job(job_id="job_good_1")

    # Create a corrupted job directory -> list_jobs skips it cleanly
    bad_dir = store.jobs_root / "job_corrupt_1"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "job.json").write_text("{broken json", encoding="utf-8")

    listed = store.list_jobs()
    assert [j["job_id"] for j in listed] == [good["job_id"]]

    for bad_id in ("", "../escape", "bad/id", "a" * 65, "space id"):
        with pytest.raises(ValueError):
            store.get_job_payload(bad_id)

    for bad_key in ("", "../secret", "sub\\file"):
        with pytest.raises(ValueError):
            store.artifact_path(good["job_id"], bad_key)


def test_t5_hardening_jobs_range_streaming_edge_cases(client: TestClient) -> None:
    """Verify HTTP Range suffix, open-ended, single-byte, invalid syntax, and 0-byte 416 handling."""
    job_id = default_job_store.create_job()["job_id"]
    jdir = default_job_store.job_dir(job_id)
    bin_path = jdir / "sample.bin"
    bin_path.write_bytes(b"0123456789ABCDEF")  # 16 bytes
    empty_path = jdir / "empty.bin"
    empty_path.write_bytes(b"")

    r_suffix = client.get(f"/api/jobs/{job_id}/media/sample.bin", headers={"Range": "bytes=-4"})
    assert r_suffix.status_code == 206
    assert r_suffix.content == b"CDEF"
    assert r_suffix.headers["content-range"] == "bytes 12-15/16"

    r_open = client.get(f"/api/jobs/{job_id}/media/sample.bin", headers={"Range": "bytes=10-"})
    assert r_open.status_code == 206
    assert r_open.content == b"ABCDEF"

    r_one = client.get(f"/api/jobs/{job_id}/media/sample.bin", headers={"Range": "bytes=0-0"})
    assert r_one.status_code == 206
    assert r_one.content == b"0"

    for bad_hdr in ("bytes=-0", "bytes=-", "bytes=abc-def", "items=0-5", "bytes=10-5"):
        r_416 = client.get(f"/api/jobs/{job_id}/media/sample.bin", headers={"Range": bad_hdr})
        assert r_416.status_code == 416, f"Expected 416 for {bad_hdr}, got {r_416.status_code}"

    r_empty_416 = client.get(f"/api/jobs/{job_id}/media/empty.bin", headers={"Range": "bytes=0-0"})
    assert r_empty_416.status_code == 416


def test_t5_hardening_media_utils_faststart_and_probe_boundaries(tmp_path: Path) -> None:
    """Verify pure-Python MP4 box walker rejects truncated/non-ftyp/mdat-first files and handles missing files."""
    empty_mp4 = tmp_path / "empty.mp4"
    empty_mp4.write_bytes(b"")
    assert media_utils.check_mp4_faststart(empty_mp4) is False

    bad_header = tmp_path / "bad.mp4"
    bad_header.write_bytes(b"\x00\x00\x00\x04ftyp")  # invalid box_size < 8
    assert media_utils.check_mp4_faststart(bad_header) is False

    no_ftyp = tmp_path / "no_ftyp.mp4"
    no_ftyp.write_bytes(b"\x00\x00\x00\x08moov\x00\x00\x00\x08mdat")
    assert media_utils.check_mp4_faststart(no_ftyp) is False

    with pytest.raises(FileNotFoundError):
        media_utils.probe_video(tmp_path / "does_not_exist.mp4")


def test_t5_hardening_stage1_aspect_and_cookie_edge_cases() -> None:
    """Verify strict 9:16 + 60.0s boundary tolerances and malformed cookie resilience."""
    assert bilibili_crawler.is_valid_vertical_9_16(720, 1280, 60.0) is True
    assert bilibili_crawler.is_valid_vertical_9_16(720, 1280, 60.01) is False
    assert bilibili_crawler.is_valid_vertical_9_16(720, 1280, 0.0) is False
    assert bilibili_crawler.is_valid_vertical_9_16(1280, 720, 10.0) is False
    assert bilibili_crawler.is_valid_vertical_9_16(720, 720, 10.0) is False

    assert bilibili_crawler.parse_duration_seconds("01:02:03") == 3723.0
    assert bilibili_crawler.parse_duration_seconds("bad_str") == 0.0

    # Malformed JSON/empty cookies must not crash
    cred, cmap, hdr = bilibili_crawler.parse_bilibili_cookies("{not valid json")
    assert cred is None and cmap == {} and hdr == ""

    pw, fcmap, fhdr = fb_ads_crawler.parse_facebook_cookies(
        "# Netscape HTTP Cookie File\n#HttpOnly_.facebook.com\tTRUE\t/\tTRUE\t1999999999\tc_user\t42\n"
    )
    assert fcmap == {"c_user": "42"}
    assert len(pw) == 1 and "c_user=42" in fhdr


def test_t5_hardening_stage5_batch_zip_traversal_and_orders(
    isolated_jobs_dir: Path,
) -> None:
    """Verify build_batch_zip blocks scenes.json traversal and invalid variant_ids."""
    job_id = default_job_store.create_job()["job_id"]
    _make_video(default_job_store.artifact_path(job_id, "source"), width=360, height=640, duration=1.0)
    default_job_store.write_artifact_json(
        job_id,
        "scenes",
        {
            "job_id": job_id,
            "scenes": [{"scene_id": 1, "start": 0.0, "end": 1.0, "duration": 1.0}],
            "variants": [{"variant_id": 1, "output_file": "../source.mp4"}],
        },
    )

    with pytest.raises(ValueError, match="Invalid variant path"):
        stage5_cloner.build_batch_zip(job_id, [1], job_store=default_job_store)

    with pytest.raises(ValueError):
        stage5_cloner.build_batch_zip(job_id, [0], job_store=default_job_store)

    # _target_scene_orders preserves unique permutations up to N!
    orders_2 = stage5_cloner._target_scene_orders([1, 2], 3)
    assert len(orders_2) == 3
    assert orders_2[0] == [2, 1]
    assert set(tuple(o) for o in orders_2) == {(2, 1), (1, 2)}
