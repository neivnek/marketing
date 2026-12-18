"""M1 verification suite: config/isolation, job_store, media_utils, FastAPI, Stage 4, and UI."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ADS_ROOT = Path(__file__).resolve().parents[2]
if str(ADS_ROOT) not in sys.path:
    sys.path.insert(0, str(ADS_ROOT))

from webapp import config as web_config  # noqa: E402
from webapp import llm_service, media_utils  # noqa: E402
from webapp.job_store import JobStore, default_job_store  # noqa: E402
from webapp.server import create_app  # noqa: E402
from webapp.services import opencut_service  # noqa: E402


def _make_video(
    dst: Path,
    *,
    width: int = 720,
    height: int = 1280,
    duration: float = 1.2,
    fps: int = 15,
    codec: str = "libx264",
    pix_fmt: str = "yuv420p",
    faststart: bool = True,
    with_audio: bool = True,
    rotate: int | None = None,
) -> Path:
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
        f"color=c=blue:s={width}x{height}:d={duration}:r={fps}",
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

    if rotate is not None:
        raw_tmp = dst.with_name(f".raw_{dst.name}")
        cmd.append(str(raw_tmp))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"ffmpeg test fixture failed: {proc.stderr}"
        rot_cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-display_rotation:v:0",
            str(rotate),
            "-noautorotate",
            "-i",
            str(raw_tmp),
            "-c",
            "copy",
        ]
        if dst.suffix.lower() == ".mp4" and faststart:
            rot_cmd.extend(["-movflags", "+faststart"])
        rot_cmd.append(str(dst))
        proc2 = subprocess.run(rot_cmd, capture_output=True, text=True, timeout=60)
        if raw_tmp.exists():
            raw_tmp.unlink()
        assert proc2.returncode == 0, f"ffmpeg rotate fixture failed: {proc2.stderr}"
        return dst

    cmd.append(str(dst))

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"ffmpeg test fixture failed: {proc.stderr}"
    return dst


@pytest.fixture()
def isolated_jobs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("WEB_STUDIO_JOBS_DIR", str(jobs_dir))
    monkeypatch.setenv("WEB_STUDIO_TMP_DIR", str(tmp_path / "_tmp"))
    return jobs_dir


def test_core_namespace_isolation_and_env_loading() -> None:
    web_config.ensure_pipeline_sys_path()
    web_config.ensure_craw_namespace()

    assert "crawVideoYoutube.core.opencut_bridge" in sys.modules
    core_mod = sys.modules.get("core")
    assert core_mod is not None
    assert "pipeline" in str(core_mod).lower()
    assert "crawvideoyoutube" not in str(core_mod).lower()

    assert os.environ.get("OMP_NUM_THREADS") == "2"
    assert os.environ.get("CONTENT_OS_FFMPEG_THREADS") == "2"

    status = llm_service.get_llm_status()
    assert set(status.keys()) == {"gemini_keys", "groq_keys", "free_providers"}
    assert isinstance(status["gemini_keys"], int)
    assert isinstance(status["groq_keys"], int)
    assert isinstance(status["free_providers"], list)
    # Must never expose raw API key strings
    serialized = json.dumps(status)
    assert "AIza" not in serialized
    assert "gsk_" not in serialized


def test_llm_service_json_extraction_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    parsed = llm_service._extract_json_value('```json\n{"ok": true, "items": [1, 2,]}\n```')
    assert parsed == {"ok": True, "items": [1, 2]}

    monkeypatch.setattr(llm_service.gemini_pool, "get_all_api_keys", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        llm_service.groq_client,
        "generate_content_with_groq",
        lambda **kwargs: '{"hello": "world"}',
    )
    data, meta = llm_service.generate_json("Return greeting JSON")
    assert data == {"hello": "world"}
    assert meta["provider"] == "groq"


def test_job_store_crud_concurrency_and_invalidation(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs")
    job = store.create_job(job_id="job_alpha", source_meta={"title": "Test"}, config={"lang": "vi"})
    assert job["job_id"] == "job_alpha"
    assert job["has_source"] is False
    assert job["has_master"] is False

    # Concurrent atomic writes
    def _worker(idx: int) -> None:
        store.update_job("job_alpha", config={f"k_{idx}": idx})
        store.write_artifact_json("job_alpha", "asr", {"idx": idx})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_worker, range(12)))

    jdir = store.job_dir("job_alpha")
    leftover_tmps = [p for p in jdir.iterdir() if ".tmp." in p.name]
    assert leftover_tmps == []

    # Populate all stage artifacts
    for key in ("source", "asr", "bgm", "vocals", "dubbed_audio", "mask_regions", "master", "scenes"):
        p = store.artifact_path("job_alpha", key)
        p.write_text("dummy", encoding="utf-8")
    variant_file = store.variants_dir("job_alpha") / "variant_1.mp4"
    variant_file.write_bytes(b"mp4bytes")

    full = store.get_job_payload("job_alpha")
    for flag in (
        "has_source",
        "has_asr",
        "has_bgm",
        "has_vocals",
        "has_dubbed_audio",
        "has_mask_regions",
        "has_master",
        "has_scenes",
    ):
        assert full[flag] is True
    assert full["variant_files"] == ["variants/variant_1.mp4"]

    # Dubbing-only invalidation preserves source, asr, bgm, vocals, mask_regions
    after_dub = store.invalidate_dubbing_outputs("job_alpha")
    assert after_dub["has_source"] is True
    assert after_dub["has_asr"] is True
    assert after_dub["has_bgm"] is True
    assert after_dub["has_mask_regions"] is True
    assert after_dub["has_dubbed_audio"] is False
    assert after_dub["has_master"] is False
    assert after_dub["has_scenes"] is False
    assert after_dub["variant_files"] == []

    # Re-populate and test invalidate_from_stage(3)
    store.artifact_path("job_alpha", "dubbed_audio").write_text("dub", encoding="utf-8")
    store.artifact_path("job_alpha", "master").write_text("m", encoding="utf-8")
    store.artifact_path("job_alpha", "scenes").write_text("s", encoding="utf-8")
    after_s3 = store.invalidate_from_stage("job_alpha", 3)
    assert after_s3["has_source"] is True
    assert after_s3["has_dubbed_audio"] is True
    assert after_s3["has_mask_regions"] is False
    assert after_s3["has_master"] is False
    assert after_s3["has_scenes"] is False


def test_media_utils_probing_rotation_faststart_and_transcode(tmp_path: Path) -> None:
    v_ok = _make_video(tmp_path / "ok_916.mp4", width=360, height=640, duration=1.2, faststart=True)
    p_ok = media_utils.probe_video(v_ok)
    assert p_ok["width"] == 360
    assert p_ok["height"] == 640
    assert p_ok["is_vertical_9_16"] is True
    assert p_ok["is_faststart"] is True
    assert p_ok["is_standard_mp4"] is True

    v_horiz = _make_video(tmp_path / "horiz.mp4", width=640, height=360, duration=1.0)
    assert media_utils.probe_video(v_horiz)["is_vertical_9_16"] is False

    # > 60s video must fail is_vertical_9_16
    v_long = _make_video(
        tmp_path / "too_long.mp4", width=90, height=160, duration=61.0, fps=1, with_audio=False
    )
    assert media_utils.probe_video(v_long)["is_vertical_9_16"] is False

    # Rotated 640x360 with rotate=90 -> effective 360x640 vertical 9:16
    v_rot = _make_video(tmp_path / "rotated.mp4", width=640, height=360, duration=1.0, rotate=90)
    p_rot = media_utils.probe_video(v_rot)
    assert p_rot["width"] == 360
    assert p_rot["height"] == 640
    assert p_rot["is_vertical_9_16"] is True

    # Non-faststart MP4 must report is_faststart=False & is_standard_mp4=False
    v_nofs = _make_video(tmp_path / "nofs.mp4", width=360, height=640, duration=1.0, faststart=False)
    p_nofs = media_utils.probe_video(v_nofs)
    assert p_nofs["is_faststart"] is False
    assert p_nofs["is_standard_mp4"] is False

    # Odd dimensions MKV -> transcode_standard_mp4 fixes even dims, h264, yuv420p, aac, faststart
    v_odd_mkv = _make_video(
        tmp_path / "odd.mkv",
        width=361,
        height=641,
        duration=1.0,
        codec="ffv1",
        pix_fmt="yuv420p",
        faststart=False,
    )
    out_probe = media_utils.transcode_standard_mp4(v_odd_mkv, tmp_path / "fixed.mp4")
    assert out_probe["width"] % 2 == 0
    assert out_probe["height"] % 2 == 0
    assert out_probe["video_codec"] == "h264"
    assert out_probe["pix_fmt"] == "yuv420p"
    assert out_probe["audio_codec"] == "aac"
    assert out_probe["is_faststart"] is True
    assert out_probe["is_standard_mp4"] is True


def test_api_jobs_range_streaming_and_traversal_blocked(isolated_jobs_dir: Path, tmp_path: Path) -> None:
    app = create_app()
    client = TestClient(app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["status"] == "ok"
    assert h["version"] == "1.0.0"
    assert "opencut_url" in h

    r_create = client.post("/api/jobs", json={})
    assert r_create.status_code == 200
    job_id = r_create.json()["job_id"]

    # Write a synthetic master.mp4 into the job
    master_path = default_job_store.artifact_path(job_id, "master")
    _make_video(master_path, width=360, height=640, duration=1.2)

    r_get = client.get(f"/api/jobs/{job_id}")
    assert r_get.status_code == 200
    assert r_get.json()["has_master"] is True

    # Range 206 streaming
    r_range = client.get(
        f"/api/jobs/{job_id}/media/master.mp4",
        headers={"Range": "bytes=0-1023"},
    )
    assert r_range.status_code == 206
    assert r_range.headers["accept-ranges"] == "bytes"
    assert r_range.headers["content-range"].startswith("bytes 0-1023/")
    assert len(r_range.content) == 1024

    # Out-of-bounds range -> 416
    r_416 = client.get(
        f"/api/jobs/{job_id}/media/master.mp4",
        headers={"Range": "bytes=999999999-"},
    )
    assert r_416.status_code == 416

    # Path traversal attempts must NEVER return 200
    for bad_path in (
        "../job.json",
        "%2e%2e/job.json",
        "..%5c..%5cWindows/win.ini",
        "C:/Windows/win.ini",
    ):
        r_bad = client.get(f"/api/jobs/{job_id}/media/{bad_path}")
        assert r_bad.status_code in (400, 403, 404)

    r_del = client.delete(f"/api/jobs/{job_id}")
    assert r_del.status_code == 200
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


def test_stage4_endpoints_opencut_bridge_and_complete(
    isolated_jobs_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app()
    client = TestClient(app)

    job_id = client.post("/api/jobs", json={}).json()["job_id"]
    master_path = default_job_store.artifact_path(job_id, "master")
    _make_video(master_path, width=360, height=640, duration=1.0)

    monkeypatch.setattr(opencut_service.opencut_bridge, "_check_health", lambda *a, **kw: False)
    r_status = client.get(f"/api/stage4/status?job_id={job_id}")
    assert r_status.status_code == 200
    st = r_status.json()
    assert st["master_ready"] is True
    assert st["master_url"] == f"/api/jobs/{job_id}/media/master.mp4"
    assert st["opencut_running"] is False

    def _fake_open(video_path: str, opencut_dir=None, open_browser=False, timeout_s=60.0):
        url = opencut_service.opencut_bridge.build_opencut_editor_url(video_path, "http://localhost:3000")
        return {
            "success": True,
            "url": url,
            "base_url": "http://localhost:3000",
            "file_path": video_path,
            "original_file_path": video_path,
            "transcoded": False,
            "browser_opened": False,
        }

    monkeypatch.setattr(opencut_service.opencut_bridge, "open_video_in_opencut", _fake_open)
    r_open = client.post("/api/stage4/open-opencut", json={"job_id": job_id, "open_browser": False})
    assert r_open.status_code == 200
    open_data = r_open.json()
    assert open_data["editor_url"].startswith("http://localhost:3000/editor/new?importPath=")
    assert urllib.parse.unquote(open_data["editor_url"].split("importPath=")[1]) == str(master_path)

    # Path 1: Finish Now (JSON)
    r_finish = client.post("/api/stage4/complete", json={"job_id": job_id, "edited_video_path": None})
    assert r_finish.status_code == 200
    fin = r_finish.json()
    assert fin["current_stage"] == 5
    assert fin["stage4_mode"] == "finish_now"
    assert fin["probe"]["is_standard_mp4"] is True

    # Path 2a: Multipart upload of edited MKV -> standardized master.mp4
    edited_mkv = _make_video(
        tmp_path / "opencut_export.mkv",
        width=360,
        height=640,
        duration=1.1,
        codec="ffv1",
        faststart=False,
    )
    with open(edited_mkv, "rb") as fh:
        r_upload = client.post(
            "/api/stage4/complete",
            data={"job_id": job_id},
            files={"file": ("opencut_export.mkv", fh, "video/x-matroska")},
        )
    assert r_upload.status_code == 200
    up_data = r_upload.json()
    assert up_data["stage4_mode"] == "opencut_upload"
    assert up_data["current_stage"] == 5
    assert up_data["probe"]["is_standard_mp4"] is True
    assert media_utils.probe_video(master_path)["is_standard_mp4"] is True

    # Path 2b: Local edited_video_path via JSON
    edited_local = _make_video(tmp_path / "local_edit.mp4", width=360, height=640, duration=1.3, faststart=False)
    r_local = client.post(
        "/api/stage4/complete",
        json={"job_id": job_id, "edited_video_path": str(edited_local)},
    )
    assert r_local.status_code == 200
    assert r_local.json()["stage4_mode"] == "opencut_local_path"
    assert media_utils.probe_video(master_path)["is_standard_mp4"] is True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _launch_chromium(p):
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


def test_playwright_ui_shell_all_24_ids_and_stage4_flow(
    isolated_jobs_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(opencut_service.opencut_bridge, "_check_health", lambda *a, **kw: False)

    port = _free_port()
    app = create_app()
    uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(uv_config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        # Wait for server socket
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
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.localStorage.getItem('web_studio_job_id'))")

            job_id_before = page.evaluate("() => window.localStorage.getItem('web_studio_job_id')")
            assert job_id_before
            assert f"job_id={job_id_before}" in page.url

            # Verify all 5 stepper buttons & all 24 required DOM IDs
            for s in range(1, 6):
                assert page.locator(f'.stepper [data-stage="{s}"]').count() == 1

            required_ids = [
                "keyword-input",
                "image-upload",
                "search-btn",
                "cookies-toggle",
                "results-grid",
                "preview-modal",
                "select-download-btn",
                "target-language-select",
                "audio-mode-keep-bgm",
                "audio-mode-mute",
                "speaker-override-list",
                "analyze-btn",
                "dub-btn",
                "ocr-scan-btn",
                "mask-regions-list",
                "render-master-btn",
                "finish-now-btn",
                "open-opencut-btn",
                "continue-stage5-btn",
                "download-master-btn",
                "clone-count-input",
                "clone-btn",
                "variants-grid",
                "batch-download-btn",
            ]
            for dom_id in required_ids:
                assert page.locator(f"#{dom_id}").count() == 1, f"Missing required DOM ID #{dom_id}"

            # Reload and verify job_id persistence
            page.reload(wait_until="networkidle")
            job_id_after = page.evaluate("() => window.localStorage.getItem('web_studio_job_id')")
            assert job_id_after == job_id_before

            # Populate master.mp4 for this job and walk Stage 4 -> Stage 5 via Finish Now
            master_path = default_job_store.artifact_path(job_id_after, "master")
            _make_video(master_path, width=360, height=640, duration=1.0)

            page.locator('.stepper [data-stage="4"]').click()
            page.wait_for_selector("#stage-panel-4.active")
            page.wait_for_function(
                "() => (document.getElementById('stage4-master-preview').getAttribute('src') || '').includes('master.mp4')"
            )
            assert page.locator("#finish-now-btn").is_visible()
            assert page.locator("#open-opencut-btn").is_visible()
            assert page.locator("#continue-stage5-btn").is_visible()

            page.locator("#finish-now-btn").click()
            page.wait_for_selector("#stage-panel-5.active")
            assert page.locator('.stepper [data-stage="5"].active').count() == 1

            browser.close()
            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_health_latency_and_launch_web_ready(
    isolated_jobs_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:19999")
    t0 = time.perf_counter()
    status = llm_service.get_llm_status()
    assert time.perf_counter() - t0 < 0.5
    assert "Ollama Local (Configured)" in status["free_providers"]

    app = create_app()
    client = TestClient(app)
    t1 = time.perf_counter()
    resp = client.get("/api/health")
    assert time.perf_counter() - t1 < 0.5
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    # Reviewer 2 Finding 1: fast-path resolve_python312 uses zero subprocesses on Py 3.12 with deps
    import launch_web

    with monkeypatch.context() as mp:
        mp.setattr(
            launch_web.subprocess,
            "run",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("unexpected subprocess spawn")),
        )
        fast_resolved = launch_web.resolve_python312()
        assert Path(fast_resolved).is_file()

    # Reviewer Minor #4: resolve_python312 rejects non-3.12 sys.executable
    with monkeypatch.context() as mp:
        mp.setattr(launch_web.sys, "version_info", (3, 11, 9, "final", 0))
        resolved = launch_web.resolve_python312()
        assert Path(resolved).is_file()
        ver_out = subprocess.check_output(
            [resolved, "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
            text=True,
            timeout=10,
        ).strip()
        assert ver_out == "3.12"

    # Live launch_web.py --port <free_port> --no-browser reaches ready state without 25s warning
    port = _free_port()
    env = os.environ.copy()
    env["WEB_STUDIO_JOBS_DIR"] = str(isolated_jobs_dir)
    env["OLLAMA_BASE_URL"] = "http://localhost:19999"
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [
            sys.executable,
            str(ADS_ROOT / "launch_web.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-browser",
        ],
        cwd=str(ADS_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        output_lines: list[str] = []
        ready_seen = False
        warning_seen = False
        q_lines: list[str] = []

        def _reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                q_lines.append(line)

        t_reader = threading.Thread(target=_reader, daemon=True)
        t_reader.start()

        deadline = time.monotonic() + 40.0
        while time.monotonic() < deadline:
            while q_lines:
                line = q_lines.pop(0)
                output_lines.append(line)
                if "did not respond" in line:
                    warning_seen = True
                if "[WebStudio] Server is ready" in line:
                    ready_seen = True
            if ready_seen or warning_seen or proc.poll() is not None:
                break
            time.sleep(0.1)

        assert warning_seen is False, f"Unexpected health warning in launch_web output: {output_lines}"
        assert ready_seen is True, f"launch_web did not become ready in time: {output_lines}"

        t_req = time.perf_counter()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2.0) as h_resp:
            assert h_resp.status == 200
            assert time.perf_counter() - t_req < 0.5
    finally:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
            )
        else:
            proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_transcode_yuvj420p_mjpeg_and_attached_pic(tmp_path: Path) -> None:
    ffmpeg = media_utils.get_ffmpeg_bin()
    ffprobe = media_utils.get_ffprobe_bin()

    # Challenge 2: 361x641 MJPEG .avi (yuvj420p) -> standard yuv420p MP4 with even dims
    mjpeg_avi = tmp_path / "odd_mjpeg.avi"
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
            "color=c=yellow:s=361x641:d=0.5",
            "-c:v",
            "mjpeg",
            str(mjpeg_avi),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    in_probe = media_utils.probe_video(mjpeg_avi)
    assert in_probe["pix_fmt"] == "yuvj420p"

    out_mjpeg = media_utils.transcode_standard_mp4(mjpeg_avi, tmp_path / "fixed_mjpeg.mp4")
    assert out_mjpeg["width"] == 360
    assert out_mjpeg["height"] == 640
    assert out_mjpeg["pix_fmt"] == "yuv420p"
    assert out_mjpeg["is_standard_mp4"] is True

    # Reviewer Minor #2: input with attached_pic cover art drops the 2nd video stream cleanly
    base_mp4 = _make_video(tmp_path / "base.mp4", width=360, height=640, duration=0.8)
    cover_png = tmp_path / "cover.png"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=120x120:d=0.1",
            "-frames:v",
            "1",
            str(cover_png),
        ],
        check=True,
        timeout=30,
    )
    with_cover = tmp_path / "with_cover.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(base_mp4),
            "-i",
            str(cover_png),
            "-map",
            "0",
            "-map",
            "1",
            "-c",
            "copy",
            "-disposition:v:1",
            "attached_pic",
            str(with_cover),
        ],
        check=True,
        timeout=30,
    )
    out_cover = tmp_path / "no_cover_out.mp4"
    cover_probe = media_utils.transcode_standard_mp4(with_cover, out_cover)
    assert cover_probe["is_standard_mp4"] is True

    streams_json = subprocess.check_output(
        [ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", str(out_cover)],
        text=True,
        timeout=20,
    )
    v_streams = [s for s in json.loads(streams_json)["streams"] if s.get("codec_type") == "video"]
    assert len(v_streams) == 1

    # Reviewer 2 Finding 2: attached_pic precedes main video (0:v:0 = attached_pic, 0:v:1 = main video)
    import struct

    raw_mp4 = bytearray(with_cover.read_bytes())
    pos = 0
    moov_start = moov_end = -1
    while pos + 8 <= len(raw_mp4):
        sz, bt = struct.unpack(">I4s", raw_mp4[pos : pos + 8])
        if bt == b"moov":
            moov_start, moov_end = pos, pos + sz
            break
        pos += sz
    assert moov_start >= 0
    children: list[tuple[bytes, bytes]] = []
    cpos = moov_start + 8
    while cpos + 8 <= moov_end:
        csz, cbt = struct.unpack(">I4s", raw_mp4[cpos : cpos + 8])
        children.append((cbt, bytes(raw_mp4[cpos : cpos + csz])))
        cpos += csz
    reordered = (
        [c for c in children if c[0] == b"mvhd"]
        + [c for c in children if c[0] == b"udta"]
        + [c for c in children if c[0] not in (b"mvhd", b"udta")]
    )
    raw_mp4[moov_start + 8 : moov_end] = b"".join(c[1] for c in reordered)
    cover_first = tmp_path / "cover_first.mp4"
    cover_first.write_bytes(raw_mp4)
    in_streams = json.loads(
        subprocess.check_output(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", str(cover_first)],
            text=True,
            timeout=20,
        )
    )["streams"]
    in_video = [s for s in in_streams if s.get("codec_type") == "video"]
    assert len(in_video) == 2
    assert (in_video[0].get("disposition") or {}).get("attached_pic") == 1
    assert (in_video[1].get("disposition") or {}).get("attached_pic", 0) == 0

    out_cover_first = tmp_path / "cover_first_out.mp4"
    cover_first_probe = media_utils.transcode_standard_mp4(cover_first, out_cover_first)
    assert cover_first_probe["is_standard_mp4"] is True
    assert cover_first_probe["width"] == 360
    assert cover_first_probe["height"] == 640

    out_streams = json.loads(
        subprocess.check_output(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", str(out_cover_first)],
            text=True,
            timeout=20,
        )
    )["streams"]
    out_video = [s for s in out_streams if s.get("codec_type") == "video"]
    assert len(out_video) == 1
    assert (out_video[0].get("disposition") or {}).get("attached_pic", 0) == 0


def test_stage4_complete_rejects_corrupt_inputs_and_invalidates_stage5(
    isolated_jobs_dir: Path, tmp_path: Path
) -> None:
    app = create_app()
    client = TestClient(app)

    job_id = client.post("/api/jobs", json={}).json()["job_id"]
    master_path = default_job_store.artifact_path(job_id, "master")
    _make_video(master_path, width=360, height=640, duration=1.0)
    orig_sha = hashlib.sha256(master_path.read_bytes()).hexdigest()

    # Seed stale Stage 5 outputs
    scenes_path = default_job_store.artifact_path(job_id, "scenes")
    scenes_path.write_text('{"scenes": []}', encoding="utf-8")
    variant_path = default_job_store.variants_dir(job_id) / "variant_1.mp4"
    variant_path.write_bytes(b"stale-variant")

    # 1. Corrupt bytes upload -> HTTP 400/422 (never 500), master.mp4 & Stage 5 intact
    r_corrupt = client.post(
        "/api/stage4/complete",
        data={"job_id": job_id},
        files={"file": ("evil.mp4", b"NOT_A_VIDEO_JUST_TEXT_BYTES", "video/mp4")},
    )
    assert r_corrupt.status_code in (400, 422)
    assert hashlib.sha256(master_path.read_bytes()).hexdigest() == orig_sha
    assert scenes_path.is_file()
    assert variant_path.is_file()

    # 2. Existing .txt file path -> HTTP 400/422 (never 500), master.mp4 & Stage 5 intact
    txt_file = tmp_path / "not_video.txt"
    txt_file.write_text("plain text file", encoding="utf-8")
    r_txt = client.post(
        "/api/stage4/complete",
        json={"job_id": job_id, "edited_video_path": str(txt_file)},
    )
    assert r_txt.status_code in (400, 422)
    assert hashlib.sha256(master_path.read_bytes()).hexdigest() == orig_sha
    assert scenes_path.is_file()
    assert variant_path.is_file()

    # 3. Valid replacement invalidates stale Stage 5 cache (Reviewer Minor #1)
    edited_ok = _make_video(tmp_path / "edited_ok.mp4", width=360, height=640, duration=1.4, faststart=False)
    r_ok = client.post(
        "/api/stage4/complete",
        json={"job_id": job_id, "edited_video_path": str(edited_ok)},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["current_stage"] == 5
    job_payload = client.get(f"/api/jobs/{job_id}").json()
    assert job_payload["has_scenes"] is False
    assert job_payload["variant_files"] == []


def test_playwright_query_job_id_switches_to_job_current_stage(
    isolated_jobs_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(opencut_service.opencut_bridge, "_check_health", lambda *a, **kw: False)

    default_job_store.create_job(job_id="job_alpha")
    default_job_store.create_job(job_id="job_beta")
    beta_master = default_job_store.artifact_path("job_beta", "master")
    _make_video(beta_master, width=360, height=640, duration=1.0)
    default_job_store.update_job("job_beta", current_stage=4, status="stage3_completed")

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
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # Load job_alpha (Stage 1) -> sets localStorage web_studio_active_stage=1
            page.goto(f"http://127.0.0.1:{port}/?job_id=job_alpha", wait_until="networkidle")
            page.wait_for_selector('.stepper [data-stage="1"].active')
            assert page.evaluate("() => window.localStorage.getItem('web_studio_job_id')") == "job_alpha"

            # Switch via ?job_id=job_beta (current_stage=4) -> must activate Stage 4
            page.goto(f"http://127.0.0.1:{port}/?job_id=job_beta", wait_until="networkidle")
            page.wait_for_selector('.stepper [data-stage="4"].active')
            page.wait_for_selector("#stage-panel-4.active")
            assert page.evaluate("() => window.localStorage.getItem('web_studio_job_id')") == "job_beta"
            assert page.locator("#job-id-badge").text_content() == "job: job_beta"

            browser.close()
            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
