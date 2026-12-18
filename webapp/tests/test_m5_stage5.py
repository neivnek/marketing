"""M5 verification suite: Stage 5 Direct Download, PySceneDetect, Smart Cloning, Batch ZIP & UI."""

from __future__ import annotations

import hashlib
import io
import json
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict

import pytest
import uvicorn
from fastapi.testclient import TestClient

ADS_ROOT = Path(__file__).resolve().parents[2]
if str(ADS_ROOT) not in sys.path:
    sys.path.insert(0, str(ADS_ROOT))

from tests_e2e.helpers.judge_utils import evaluate_stage5_cloning  # noqa: E402
from tests_e2e.helpers.media_factory import MediaFactory  # noqa: E402
from webapp import llm_service, media_utils  # noqa: E402
from webapp.job_store import default_job_store  # noqa: E402
from webapp.server import create_app  # noqa: E402
from webapp.services import stage5_cloner  # noqa: E402


@pytest.fixture(scope="module")
def media_factory(tmp_path_factory: pytest.TempPathFactory) -> MediaFactory:
    root = tmp_path_factory.mktemp("m5_media_fixtures")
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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_sine_wav(out_wav: Path, duration: float = 4.0) -> Path:
    ffmpeg = media_utils.get_ffmpeg_bin()
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=260:sample_rate=48000:duration={duration:.3f}",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return out_wav


def _seed_master_job(
    master_src: Path,
    *,
    target_language: str = "vi",
    audio_mode: str = "mute_original",
    with_asr: bool = True,
    with_bgm: bool = False,
) -> str:
    job = default_job_store.create_job(
        source_meta={"source": "test", "title": "Stage 5 Test Master"},
        config={"target_language": target_language, "audio_mode": audio_mode},
    )
    job_id = job["job_id"]
    master_dst = default_job_store.artifact_path(job_id, "master")
    media_utils.ensure_standard_mp4(master_src, master_dst)

    if with_asr:
        asr_payload = {
            "job_id": job_id,
            "detected_language": "en",
            "target_language": target_language,
            "transcript_source": "test_seed",
            "audio_mode": audio_mode,
            "speaker_count": 1,
            "speakers": [
                {
                    "speaker_id": 1,
                    "detected_gender": "female",
                    "gender": "female",
                    "voice": "vi-VN-HoaiMyNeural" if target_language == "vi" else "en-US-JennyNeural",
                }
            ],
            "segments": [
                {
                    "id": 0,
                    "start": 0.0,
                    "end": 2.4,
                    "speaker_id": 1,
                    "speaker_gender": "female",
                    "original": "First look at our daily glowing skincare routine.",
                    "translated": "Cận cảnh quy trình chăm sóc da rạng rỡ mỗi ngày."
                    if target_language == "vi"
                    else "First look at our daily glowing skincare routine.",
                },
                {
                    "id": 1,
                    "start": 2.5,
                    "end": 4.9,
                    "speaker_id": 1,
                    "speaker_gender": "female",
                    "original": "Apply two drops evenly for instant hydration.",
                    "translated": "Thoa đều hai giọt tinh chất giúp cấp ẩm tức thì."
                    if target_language == "vi"
                    else "Apply two drops evenly for instant hydration.",
                },
                {
                    "id": 2,
                    "start": 5.0,
                    "end": 7.5,
                    "speaker_id": 1,
                    "speaker_gender": "female",
                    "original": "Tap the link below to get yours today.",
                    "translated": "Nhấn vào liên kết bên dưới để đặt mua ngay hôm nay."
                    if target_language == "vi"
                    else "Tap the link below to get yours today.",
                },
            ],
        }
        default_job_store.write_artifact_json(job_id, "asr", asr_payload)

    if with_bgm:
        bgm_path = default_job_store.artifact_path(job_id, "bgm")
        _make_sine_wav(bgm_path, duration=3.0)

    default_job_store.update_job(job_id, current_stage=4, status="stage4_completed")
    return job_id


def _mock_offline_tts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force deterministic fast offline TTS via sine/speech WAV instead of hitting Edge-TTS network."""

    def _fake_generate_tts(text: str, output_path: str, voice: str = "", provider: str = "edge") -> str:
        ffmpeg = media_utils.get_ffmpeg_bin()
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000:duration=1.1",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "128k",
                str(out),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
        return str(out)

    monkeypatch.setattr(stage5_cloner, "generate_tts", _fake_generate_tts)


# ---------------------------------------------------------------------------
# 1. Option A: Direct Master Download & 404/400 Error Handling
# ---------------------------------------------------------------------------


def test_stage5_download_master_and_errors(client: TestClient, media_factory: MediaFactory) -> None:
    # Unknown job_id -> 404
    r_missing_job = client.get("/api/stage5/download-master/nonexistent_job_999")
    assert r_missing_job.status_code == 404

    # Job exists without master.mp4 -> 404
    empty_job = default_job_store.create_job()
    r_missing_master = client.get(f"/api/stage5/download-master/{empty_job['job_id']}")
    assert r_missing_master.status_code == 404

    # Valid job with master.mp4 -> 200 attachment matching SHA-256
    job_id = _seed_master_job(media_factory.short_9_16())
    master_bytes = default_job_store.artifact_path(job_id, "master").read_bytes()

    resp = client.get(f"/api/stage5/download-master/{job_id}")
    assert resp.status_code == 200
    assert "attachment" in resp.headers.get("content-disposition", "").lower()
    assert resp.headers.get("content-type", "").startswith("video/mp4")
    assert _sha256_bytes(resp.content) == _sha256_bytes(master_bytes)


# ---------------------------------------------------------------------------
# 2. Scene Detection (Multi-scene, Single-shot Fallback, Cache Reuse)
# ---------------------------------------------------------------------------


def test_stage5_scene_detection_multishot_single_fallback_and_cache(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Multi-scene (>=3 cuts) + ASR alignment
    multi_job_id = _seed_master_job(media_factory.multi_scene_9_16(3), target_language="vi")
    res_multi = stage5_cloner.detect_scenes(multi_job_id, force=False, job_store=default_job_store)
    assert res_multi["job_id"] == multi_job_id
    scenes = res_multi["scenes"]
    assert len(scenes) >= 3
    for sc in scenes:
        assert {"scene_id", "start", "end", "duration", "original_text", "summary"}.issubset(sc.keys())
        assert sc["end"] > sc["start"]
        assert sc["duration"] >= 0.4
    assert any(sc["original_text"] for sc in scenes)

    # Cache reuse when force=False (spy on scenedetect.detect)
    detect_calls = 0

    def _spy_detect(*_args: Any, **_kwargs: Any) -> list[Any]:
        nonlocal detect_calls
        detect_calls += 1
        return []

    with monkeypatch.context() as mp:
        mp.setattr(stage5_cloner, "detect", _spy_detect)
        cached = stage5_cloner.detect_scenes(multi_job_id, force=False, job_store=default_job_store)
        assert detect_calls == 0
        assert len(cached["scenes"]) == len(scenes)

        # force=True triggers re-detection
        stage5_cloner.detect_scenes(multi_job_id, force=True, job_store=default_job_store)
        assert detect_calls == 1

    # Single-shot fallback on static short clip
    single_job_id = _seed_master_job(media_factory.short_9_16(), with_asr=False)
    res_single = stage5_cloner.detect_scenes(single_job_id, force=False, job_store=default_job_store)
    assert len(res_single["scenes"]) == 1
    assert res_single["scenes"][0]["scene_id"] == 1
    assert res_single["scenes"][0]["start"] == 0.0
    assert res_single["scenes"][0]["duration"] > 0.5


# ---------------------------------------------------------------------------
# 3. Storyboard Planner (Mocked LLM + Repair + Offline Fallback) & FFmpeg Remix
# ---------------------------------------------------------------------------


def test_stage5_clone_mocked_llm_and_offline_fallback_and_mp4_compliance(
    client: TestClient,
    media_factory: MediaFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_offline_tts(monkeypatch)
    job_id = _seed_master_job(media_factory.multi_scene_9_16(3), target_language="vi", audio_mode="keep_bgm", with_bgm=True)

    # Validation check: num_variants <= 0 -> 422
    r_bad = client.post("/api/stage5/clone", json={"job_id": job_id, "num_variants": 0})
    assert r_bad.status_code == 422

    # Case A: Mocked LLM returns intentionally duplicate scene_order & verbatim copy on 1 segment to test repair
    def _mock_llm_with_defects(*_args: Any, **_kwargs: Any) -> tuple[dict[str, Any], dict[str, str]]:
        return (
            {
                "variants": [
                    {
                        "variant_id": 1,
                        "strategy": "hook_first",
                        "scene_order": [3, 1, 2],
                        "script_segments": [
                            {"scene_id": 3, "speaker_id": 1, "text": "Nhấn liên kết ngay để nhận ưu đãi làm đẹp hôm nay."},
                            {"scene_id": 1, "speaker_id": 1, "text": "Cận cảnh quy trình chăm sóc da rạng rỡ mỗi ngày."},  # verbatim -> repaired
                            {"scene_id": 2, "speaker_id": 1, "text": "Chỉ hai giọt tinh chất giúp làn da mềm mịn tức thì."},
                        ],
                    },
                    {
                        "variant_id": 2,
                        "strategy": "benefit_lead",
                        "scene_order": [3, 1, 2],  # duplicate order -> repaired to unique permutation
                        "script_segments": [
                            {"scene_id": 3, "speaker_id": 1, "text": "Đặt mua nhanh qua link bên dưới trước khi hết hàng."},
                            {"scene_id": 1, "speaker_id": 1, "text": "Khám phá bí quyết chăm da sáng khỏe chỉ sau vài giây."},
                            {"scene_id": 2, "speaker_id": 1, "text": "Thấm nhanh không nhờn rít với hai giọt dưỡng chất."},
                        ],
                    },
                ]
            },
            {"provider": "mock", "model": "mock-1"},
        )

    monkeypatch.setattr(llm_service, "generate_json", _mock_llm_with_defects)
    resp = client.post("/api/stage5/clone", json={"job_id": job_id, "num_variants": 2, "force_scene_detect": False})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["variants"]) == 2

    judge_a = evaluate_stage5_cloning(data, target_language="vi", min_variants=2, use_llm=False)
    assert judge_a["passed"] is True, judge_a
    assert judge_a["structural_checks"]["structural_passed"] is True

    hashes_a = set()
    for var in data["variants"]:
        vpath = default_job_store.job_dir(job_id) / var["output_file"]
        assert vpath.is_file()
        probe = media_utils.probe_video(vpath)
        assert probe["is_standard_mp4"] is True, probe
        assert probe["is_vertical_9_16"] is True, probe
        assert probe["has_audio"] is True, probe
        hashes_a.add(_sha256_bytes(vpath.read_bytes()))
    assert len(hashes_a) == 2

    # Case B: Offline LLM failure -> deterministic coherent fallback with N=3 -> then N=2 clears stale variant_3
    def _failing_llm(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Offline LLM simulated outage")

    monkeypatch.setattr(llm_service, "generate_json", _failing_llm)
    resp3 = client.post("/api/stage5/clone", json={"job_id": job_id, "num_variants": 3, "force_scene_detect": False})
    assert resp3.status_code == 200, resp3.text
    data3 = resp3.json()
    assert len(data3["variants"]) == 3
    judge_b = evaluate_stage5_cloning(data3, target_language="vi", min_variants=3, use_llm=False)
    assert judge_b["passed"] is True, judge_b
    assert (default_job_store.variants_dir(job_id) / "variant_3.mp4").is_file()

    # Re-clone with N=2 & mute_original mode: stale variant_3.mp4 must be removed
    default_job_store.update_job(job_id, config={"audio_mode": "mute_original"})
    asr = default_job_store.read_artifact_json(job_id, "asr")
    asr["audio_mode"] = "mute_original"
    default_job_store.write_artifact_json(job_id, "asr", asr)

    resp2 = client.post("/api/stage5/clone", json={"job_id": job_id, "num_variants": 2, "force_scene_detect": False})
    assert resp2.status_code == 200
    assert len(resp2.json()["variants"]) == 2
    assert not (default_job_store.variants_dir(job_id) / "variant_3.mp4").exists()


# ---------------------------------------------------------------------------
# 4. Batch ZIP Download & Validation Errors
# ---------------------------------------------------------------------------


def test_stage5_batch_download_zip_and_errors(client: TestClient, media_factory: MediaFactory, tmp_path: Path) -> None:
    job_id = _seed_master_job(media_factory.short_9_16())
    vdir = default_job_store.variants_dir(job_id)
    vdir.mkdir(parents=True, exist_ok=True)
    v1_path = vdir / "variant_1.mp4"
    v2_path = vdir / "variant_2.mp4"
    media_utils.ensure_standard_mp4(media_factory.short_9_16(), v1_path)
    media_utils.ensure_standard_mp4(media_factory.short_1s(), v2_path)

    # Empty variant_ids -> 422
    r_empty = client.post("/api/stage5/batch-download", json={"job_id": job_id, "variant_ids": []})
    assert r_empty.status_code == 422

    # Non-existent variant_id -> 400
    r_invalid = client.post("/api/stage5/batch-download", json={"job_id": job_id, "variant_ids": [99]})
    assert r_invalid.status_code == 400

    # Unknown job_id -> 404
    r_unknown_job = client.post("/api/stage5/batch-download", json={"job_id": "missing_job", "variant_ids": [1]})
    assert r_unknown_job.status_code == 404

    # Selective download [2]
    r_one = client.post("/api/stage5/batch-download", json={"job_id": job_id, "variant_ids": [2]})
    assert r_one.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_one.content), "r") as zf:
        assert zf.testzip() is None
        assert zf.namelist() == ["variant_2.mp4"]
        assert _sha256_bytes(zf.read("variant_2.mp4")) == _sha256_bytes(v2_path.read_bytes())

    # Multi-download with duplicate ID [1, 2, 1] -> deduplicated cleanly
    r_two = client.post("/api/stage5/batch-download", json={"job_id": job_id, "variant_ids": [1, 2, 1]})
    assert r_two.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_two.content), "r") as zf:
        assert zf.testzip() is None
        assert sorted(zf.namelist()) == ["variant_1.mp4", "variant_2.mp4"]
        zf.extractall(tmp_path / "zip_out")
        assert media_utils.probe_video(tmp_path / "zip_out" / "variant_1.mp4")["is_standard_mp4"] is True
        assert media_utils.probe_video(tmp_path / "zip_out" / "variant_2.mp4")["is_standard_mp4"] is True


# ---------------------------------------------------------------------------
# 5. Live Playwright Stage 5 UI Flow
# ---------------------------------------------------------------------------


def test_stage5_playwright_ui_flow(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from playwright.sync_api import sync_playwright

    _mock_offline_tts(monkeypatch)
    monkeypatch.setattr(
        llm_service,
        "generate_json",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("Offline UI test fallback")),
    )

    job_id = _seed_master_job(media_factory.multi_scene_9_16(3), target_language="en")
    master_bytes = default_job_store.artifact_path(job_id, "master").read_bytes()

    port = _free_port()
    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not server.started:
            time.sleep(0.05)
        assert server.started

        page_errors: list[str] = []
        with sync_playwright() as p:
            browser = _launch_chromium(p)
            context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"http://127.0.0.1:{port}/?job_id={job_id}", wait_until="domcontentloaded")
            page.locator('[data-stage="5"]').click()
            page.locator("#download-master-btn").wait_for(state="visible", timeout=10000)

            # 1) Direct master download matches SHA-256
            with page.expect_download(timeout=20000) as dl_master:
                page.locator("#download-master-btn").click()
            dl_master_path = tmp_path / "ui_master.mp4"
            dl_master.value.save_as(str(dl_master_path))
            assert _sha256_bytes(dl_master_path.read_bytes()) == _sha256_bytes(master_bytes)

            # 2) Clone N=2 variants -> #variants-grid displays 2 playable <video> cards + checkboxes
            page.locator("#clone-count-input").fill("2")
            page.locator("#clone-btn").click()
            page.wait_for_function(
                "() => document.querySelectorAll('#variants-grid video').length >= 2",
                timeout=90000,
            )
            for idx in range(2):
                page.wait_for_function(
                    """(i) => {
                        const v = document.querySelectorAll('#variants-grid video')[i];
                        return v && v.readyState >= 1 && v.videoWidth > 0 && v.videoHeight > 0 && !v.error;
                    }""",
                    arg=idx,
                    timeout=15000,
                )

            cbs = page.locator("#variants-grid input.variant-select-cb")
            assert cbs.count() == 2
            cbs.nth(0).check()
            cbs.nth(1).check()

            # 3) Batch ZIP download
            with page.expect_download(timeout=20000) as dl_zip:
                page.locator("#batch-download-btn").click()
            dl_zip_path = tmp_path / "ui_variants.zip"
            dl_zip.value.save_as(str(dl_zip_path))

            with zipfile.ZipFile(dl_zip_path, "r") as zf:
                assert zf.testzip() is None
                assert sorted(zf.namelist()) == ["variant_1.mp4", "variant_2.mp4"]

            context.close()
            browser.close()

        assert not page_errors, f"Unexpected browser page errors: {page_errors}"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
