"""M4 verification suite: Stage 3 OCR frame scanning, mask toggles, FFmpeg render & UI."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest
from fastapi.testclient import TestClient

ADS_ROOT = Path(__file__).resolve().parents[2]
if str(ADS_ROOT) not in sys.path:
    sys.path.insert(0, str(ADS_ROOT))

from tests_e2e.helpers.ffprobe_utils import assert_mp4_standard  # noqa: E402
from tests_e2e.helpers.judge_utils import evaluate_stage3_masking  # noqa: E402
from tests_e2e.helpers.media_factory import MediaFactory  # noqa: E402
from webapp import media_utils  # noqa: E402
from webapp.job_store import default_job_store  # noqa: E402
from webapp.server import create_app  # noqa: E402
from webapp.services import stage3_masker, stage3_ocr  # noqa: E402


@pytest.fixture(scope="module")
def media_factory(tmp_path_factory: pytest.TempPathFactory) -> MediaFactory:
    root = tmp_path_factory.mktemp("m4_media_fixtures")
    return MediaFactory(root)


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


def _create_job_with_source(src_video: Path, source_meta: Dict[str, Any] | None = None) -> str:
    job = default_job_store.create_job(source_meta=source_meta or {"source": "test", "title": "Stage 3 Test"})
    job_id = job["job_id"]
    dst = default_job_store.artifact_path(job_id, "source")
    dst.write_bytes(src_video.read_bytes())
    return job_id


def _make_clean_solid_video(out_mp4: Path, duration_s: float = 3.0) -> Path:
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
        f"color=c=#1e3a5f:s=720x1280:d={duration_s:.3f}:r=15",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration_s:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"ffmpeg failed: {proc.stderr}"
    return out_mp4


def _make_tone_wav(out_wav: Path, freq_hz: float = 880.0, duration_s: float = 4.0) -> Path:
    sr = 48000
    n_samples = int(sr * duration_s)
    t = np.arange(n_samples, dtype=np.float32) / sr
    wave_mono = (0.35 * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)
    stereo = np.stack([wave_mono, wave_mono], axis=1)
    pcm16 = np.clip(stereo * 32767.0, -32768, 32767).astype("<i2")
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())
    return out_wav


# ---------------------------------------------------------------------------
# 1. Stage 3 OCR Scanning, Clustering & Caching
# ---------------------------------------------------------------------------


def test_stage3_ocr_scan_detects_hardsub_and_logo_and_caches(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    tmp_path: Path,
) -> None:
    src = media_factory.hardsub_and_logo_9_16()
    job_id = _create_job_with_source(src)

    res = stage3_ocr.scan_job_ocr(job_id, sample_fps=1.0, force=True)
    assert res["job_id"] == job_id
    assert res["video_width"] == 720
    assert res["video_height"] == 1280
    assert res["cached"] is False
    assert res["clamped_sample_fps"] == 1.0

    regions = res["regions"]
    assert len(regions) >= 2, f"Expected hardsub + logo regions, got {regions}"
    types = {r["type"] for r in regions}
    assert "hardsub" in types, f"Expected hardsub region, got {regions}"
    assert "channel_logo" in types, f"Expected channel_logo region, got {regions}"

    for r in regions:
        assert 0 <= r["x"] < 720 and 0 <= r["y"] < 1280
        assert r["w"] >= 16 and r["h"] >= 16
        assert r["x"] + r["w"] <= 720 and r["y"] + r["h"] <= 1280
        assert 0.0 <= r["start"] < r["end"] <= 6.5
        assert r["method"] == "boxblur"
        assert r["enabled"] is True

    mask_json = isolated_jobs_dir / job_id / "mask_regions.json"
    assert mask_json.is_file()
    preview_jpg = isolated_jobs_dir / job_id / "preview_frame.jpg"
    assert preview_jpg.is_file() and preview_jpg.stat().st_size > 0

    # Cached reuse when force=False
    cached_res = stage3_ocr.scan_job_ocr(job_id, sample_fps=2.0, force=False)
    assert cached_res["cached"] is True
    assert cached_res["regions"] == regions

    # Clean solid video returns empty regions list
    clean_mp4 = _make_clean_solid_video(tmp_path / "clean.mp4")
    clean_job = _create_job_with_source(clean_mp4)
    clean_res = stage3_ocr.scan_job_ocr(clean_job, sample_fps=1.0, force=True)
    assert clean_res["regions"] == []


def test_stage3_same_frame_and_temporal_bbox_merging() -> None:
    same_frame = stage3_ocr._merge_same_frame_detections(
        [
            {"bbox": (100, 980, 240, 1020), "text": "BUY"},
            {"bbox": (252, 982, 420, 1022), "text": "SERUM"},
            {"bbox": (450, 40, 650, 80), "text": "@DEMO"},
        ],
        width=720,
        height=1280,
    )
    assert len(same_frame) == 2
    texts = sorted(item["text"] for item in same_frame)
    assert "@DEMO" in texts
    assert any("BUY" in t and "SERUM" in t for t in texts)

    tracks = stage3_ocr._merge_temporal_tracks(
        [
            (0.0, [{"bbox": (90, 970, 430, 1030), "text": "BUY SERUM"}]),
            (1.0, [{"bbox": (94, 972, 435, 1032), "text": "BUY SERUM"}]),
            (2.0, [{"bbox": (92, 968, 428, 1028), "text": "BUY SERUM"}]),
        ],
        width=720,
        height=1280,
        duration=3.0,
        step=1.0,
    )
    assert len(tracks) == 1
    assert tracks[0]["start"] == 0.0
    assert tracks[0]["end"] == 3.0
    assert tracks[0]["type"] == "hardsub"


# ---------------------------------------------------------------------------
# 2. Stage 3 Router Validation & Preview Frame Endpoint
# ---------------------------------------------------------------------------


def test_stage3_api_validation_errors_and_clamping(
    client: TestClient,
    media_factory: MediaFactory,
) -> None:
    src = media_factory.hardsub_and_logo_9_16()
    job_id = _create_job_with_source(src)

    # 422 on sample_fps <= 0
    r_bad_fps = client.post("/api/stage3/scan", json={"job_id": job_id, "sample_fps": 0.0})
    assert r_bad_fps.status_code == 422

    # 404 on unknown job / missing source.mp4
    r_missing_job = client.post("/api/stage3/scan", json={"job_id": "nonexistent_job", "sample_fps": 1.0})
    assert r_missing_job.status_code == 404

    empty_job = default_job_store.create_job()["job_id"]
    r_missing_src = client.post("/api/stage3/scan", json={"job_id": empty_job, "sample_fps": 1.0})
    assert r_missing_src.status_code == 404
    r_missing_prev = client.get(f"/api/stage3/preview-frame/{empty_job}")
    assert r_missing_prev.status_code == 404

    # High sample_fps is clamped to 5.0
    r_high_fps = client.post("/api/stage3/scan", json={"job_id": job_id, "sample_fps": 30.0, "force": True})
    assert r_high_fps.status_code == 200, r_high_fps.text
    assert r_high_fps.json()["clamped_sample_fps"] == 5.0

    # Preview frame extracted & served as JPEG
    r_prev = client.get(f"/api/stage3/preview-frame/{job_id}")
    assert r_prev.status_code == 200
    assert r_prev.headers["content-type"].startswith("image/jpeg")
    assert len(r_prev.content) > 500

    # PUT /api/stage3/regions validation
    r_bad_method = client.put(
        "/api/stage3/regions",
        json={
            "job_id": job_id,
            "regions": [
                {"region_id": "r1", "type": "hardsub", "x": 10, "y": 10, "w": 100, "h": 50, "method": "invalid_fx", "enabled": True}
            ],
        },
    )
    assert r_bad_method.status_code == 422

    r_bad_dims = client.put(
        "/api/stage3/regions",
        json={
            "job_id": job_id,
            "regions": [
                {"region_id": "r1", "type": "hardsub", "x": 10, "y": 10, "w": 0, "h": 50, "method": "boxblur", "enabled": True}
            ],
        },
    )
    assert r_bad_dims.status_code == 422

    # Out-of-bounds clamping
    r_oob = client.put(
        "/api/stage3/regions",
        json={
            "job_id": job_id,
            "regions": [
                {"region_id": "r_oob", "type": "channel_logo", "x": -20, "y": 1200, "w": 300, "h": 200, "method": "delogo", "enabled": True}
            ],
        },
    )
    assert r_oob.status_code == 200, r_oob.text
    saved_reg = r_oob.json()["regions"][0]
    assert saved_reg["x"] == 0
    assert saved_reg["y"] == 1200
    assert saved_reg["x"] + saved_reg["w"] <= 720
    assert saved_reg["y"] + saved_reg["h"] <= 1280


# ---------------------------------------------------------------------------
# 3. Masking Methods, Selective Toggle, Odd Dims, Audio Mux & Invalidation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["boxblur", "delogo", "drawbox"])
def test_stage3_render_methods_and_edge_delogo_pass_judge(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    tmp_path: Path,
    method: str,
) -> None:
    src = media_factory.hardsub_and_logo_9_16()
    meta = media_factory.hardsub_and_logo_metadata()
    job_id = _create_job_with_source(src)

    regions = [
        {**meta["hardsub_box"], "method": method, "enabled": True},
        {**meta["logo_box"], "method": method, "enabled": True},
    ]
    if method == "delogo":
        # Verify edge-touching box (x=0, y=0) does not abort FFmpeg delogo with -22
        regions.append(
            {
                "region_id": "edge_logo",
                "type": "watermark",
                "x": 0,
                "y": 0,
                "w": 120,
                "h": 40,
                "start": 0.0,
                "end": meta["duration"],
                "text_sample": "",
                "method": "delogo",
                "enabled": True,
            }
        )

    res = stage3_masker.render_master(job_id, regions=regions)
    master = Path(res["master_path"])
    assert master.is_file()
    assert_mp4_standard(master)

    judge = evaluate_stage3_masking(
        src,
        master,
        {"regions": regions[:2]},
        work_dir=tmp_path / f"judge_{method}",
        use_llm=False,
    )
    assert judge["passed"] is True, judge


def test_stage3_selective_toggle_and_all_disabled_passthrough(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    tmp_path: Path,
) -> None:
    src = media_factory.hardsub_and_logo_9_16()
    meta = media_factory.hardsub_and_logo_metadata()

    # Selective toggle: hardsub ON, logo OFF -> logo pixels remain unmasked
    job_sel = _create_job_with_source(src)
    sel_regions = [
        {**meta["hardsub_box"], "method": "boxblur", "enabled": True},
        {**meta["logo_box"], "method": "boxblur", "enabled": False},
    ]
    res_sel = stage3_masker.render_master(job_sel, regions=sel_regions)
    master_sel = Path(res_sel["master_path"])
    assert_mp4_standard(master_sel)
    judge_sel = evaluate_stage3_masking(
        src,
        master_sel,
        {"regions": sel_regions},
        work_dir=tmp_path / "judge_sel",
        use_llm=False,
    )
    assert judge_sel["passed"] is True, judge_sel
    assert res_sel["enabled_count"] == 1
    assert res_sel["regions_count"] == 2

    # All-disabled passthrough
    job_off = _create_job_with_source(src)
    off_regions = [
        {**meta["hardsub_box"], "method": "boxblur", "enabled": False},
        {**meta["logo_box"], "method": "boxblur", "enabled": False},
    ]
    res_off = stage3_masker.render_master(job_off, regions=off_regions)
    master_off = Path(res_off["master_path"])
    assert_mp4_standard(master_off)
    judge_off = evaluate_stage3_masking(
        src,
        master_off,
        {"regions": off_regions},
        work_dir=tmp_path / "judge_off",
        use_llm=False,
    )
    assert judge_off["passed"] is True, judge_off

    # Empty regions passthrough
    job_empty = _create_job_with_source(src)
    res_empty = stage3_masker.render_master(job_empty, regions=[])
    assert_mp4_standard(Path(res_empty["master_path"]))


def test_stage3_odd_dims_dubbed_audio_mux_and_stage5_invalidation(
    isolated_jobs_dir: Path,
    client: TestClient,
    media_factory: MediaFactory,
    tmp_path: Path,
) -> None:
    # 1. Odd dimensions input (719x1279) -> even H.264/AAC standard MP4
    odd_src = media_factory.odd_dimension_9_16()
    job_odd = _create_job_with_source(odd_src)
    res_odd = stage3_masker.render_master(
        job_odd,
        regions=[
            {"region_id": "r1", "type": "hardsub", "x": 40, "y": 900, "w": 640, "h": 140, "start": 0.0, "end": 4.0, "method": "boxblur", "enabled": True}
        ],
    )
    assert_mp4_standard(Path(res_odd["master_path"]))

    # 2. Stage 2 dubbed_audio.wav muxed cleanly & Stage 5 artifacts invalidated on re-render
    src = media_factory.hardsub_and_logo_9_16()
    job_id = _create_job_with_source(src)
    dub_wav = default_job_store.artifact_path(job_id, "dubbed_audio")
    _make_tone_wav(dub_wav, freq_hz=880.0, duration_s=5.5)

    # Seed stale Stage 5 files to verify invalidation preserves mask_regions.json & master.mp4
    default_job_store.write_artifact_json(job_id, "scenes", {"job_id": job_id, "scenes": [], "variants": []})
    stale_variant = default_job_store.variants_dir(job_id) / "variant_1.mp4"
    stale_variant.write_bytes(b"stale")

    meta = media_factory.hardsub_and_logo_metadata()
    r = client.post(
        "/api/stage3/render",
        json={"job_id": job_id, "regions": [{**meta["hardsub_box"], "enabled": True}]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["audio_source"] == "dubbed_audio"

    master = Path(body["master_path"])
    assert_mp4_standard(master)
    probe = media_utils.probe_video(master)
    assert abs(probe["duration"] - media_utils.probe_video(src)["duration"]) <= 0.3

    # Verify Stage 5 cleared while mask_regions.json & master.mp4 remain intact
    assert (isolated_jobs_dir / job_id / "mask_regions.json").is_file()
    assert (isolated_jobs_dir / job_id / "master.mp4").is_file()
    assert not (isolated_jobs_dir / job_id / "scenes.json").exists()
    assert not stale_variant.exists()
    job_payload = default_job_store.get_job_payload(job_id)
    assert job_payload["current_stage"] == 4
    assert job_payload["status"] == "stage3_completed"

    # 3. Silent/no-audio source without dubbed_audio.wav
    no_audio_src = media_factory.no_audio_9_16()
    job_silent = _create_job_with_source(no_audio_src)
    res_silent = stage3_masker.render_master(job_silent, regions=[])
    assert res_silent["audio_source"] == "silent"
    assert_mp4_standard(Path(res_silent["master_path"]), require_audio=False)


# ---------------------------------------------------------------------------
# 4. Playwright Stage 3 UI End-to-End Flow
# ---------------------------------------------------------------------------


def test_stage3_playwright_ui_scan_toggle_render(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    tmp_path: Path,
) -> None:
    import uvicorn
    from playwright.sync_api import sync_playwright

    src = media_factory.hardsub_and_logo_9_16()
    job_id = _create_job_with_source(src, {"source": "test", "title": "Stage 3 UI Test"})

    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.time() + 10.0
        while time.time() < deadline and not server.started:
            time.sleep(0.05)
        assert server.started, "Uvicorn failed to start"

        base_url = f"http://127.0.0.1:{port}/?job_id={job_id}"
        page_errors: list[str] = []

        with sync_playwright() as p:
            browser = _launch_chromium(p)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(base_url, wait_until="networkidle")
            page.click('.step-btn[data-stage="3"]')
            page.wait_for_selector("#ocr-scan-btn", state="visible")

            # Click OCR scan
            page.click("#ocr-scan-btn")
            page.wait_for_function(
                "() => document.querySelectorAll('#mask-regions-list input[type=\"checkbox\"]').length >= 2",
                timeout=60000,
            )

            checkboxes = page.locator('#mask-regions-list input[type="checkbox"]')
            assert checkboxes.count() >= 2
            checkboxes.nth(0).check()
            checkboxes.nth(1).uncheck()

            # Immediately click render (verifies zero race condition with PUT /regions)
            page.click("#render-master-btn")
            page.wait_for_selector('#stage3-master-preview[src*="master.mp4"]', timeout=60000)
            page.wait_for_function(
                "() => !document.getElementById('render-master-btn').disabled",
                timeout=60000,
            )

            master_mp4 = isolated_jobs_dir / job_id / "master.mp4"
            assert master_mp4.is_file()
            assert_mp4_standard(master_mp4)

            mask_data = json.loads((isolated_jobs_dir / job_id / "mask_regions.json").read_text(encoding="utf-8"))
            assert mask_data["regions"][0]["enabled"] is True
            assert mask_data["regions"][1]["enabled"] is False

            judge = evaluate_stage3_masking(
                isolated_jobs_dir / job_id / "source.mp4",
                master_mp4,
                mask_data,
                work_dir=tmp_path / "judge_pw",
                use_llm=False,
            )
            assert judge["passed"] is True, judge
            assert page_errors == [], f"Unexpected pageerrors: {page_errors}"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
