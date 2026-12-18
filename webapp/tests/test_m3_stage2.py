"""M3 verification suite: Stage 2 multi-language, diarization, BGM separation, dubbing & UI."""

from __future__ import annotations

import hashlib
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
import soundfile as sf
from fastapi.testclient import TestClient

ADS_ROOT = Path(__file__).resolve().parents[2]
if str(ADS_ROOT) not in sys.path:
    sys.path.insert(0, str(ADS_ROOT))

from tests_e2e.helpers.media_factory import MediaFactory  # noqa: E402
from webapp import media_utils  # noqa: E402
from webapp.config import ensure_pipeline_sys_path  # noqa: E402
from webapp.job_store import default_job_store  # noqa: E402
from webapp.server import create_app  # noqa: E402
from webapp.services import stage2_audio_sep, stage2_diarizer, stage2_dubbing  # noqa: E402

ensure_pipeline_sys_path()
from core import language_resolver  # noqa: E402


@pytest.fixture(scope="module")
def media_factory(tmp_path_factory: pytest.TempPathFactory) -> MediaFactory:
    root = tmp_path_factory.mktemp("m3_media_fixtures")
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


def _make_single_speaker_video(factory: MediaFactory, out_mp4: Path) -> Path:
    wav = out_mp4.with_suffix(".wav")
    factory._synthesize_sapi_wav(
        "Hello everyone! Today we review this hydrating face serum for daily skincare.",
        wav,
    )
    dur = max(4.0, factory._wav_duration_s(wav) + 0.5)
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
        f"color=c=navy:s=720x1280:d={dur:.3f}:r=15",
        "-i",
        str(wav),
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
        "-shortest",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"ffmpeg failed: {proc.stderr}"
    return out_mp4


def _create_job_with_source(src_video: Path, source_meta: Dict[str, Any] | None = None) -> str:
    job = default_job_store.create_job(source_meta=source_meta or {"source": "test", "title": "Test Video"})
    job_id = job["job_id"]
    dst = default_job_store.artifact_path(job_id, "source")
    dst.write_bytes(src_video.read_bytes())
    return job_id


def _wav_rms(path: Path) -> float:
    data, _sr = sf.read(str(path), dtype="float32")
    if len(data) == 0:
        return 0.0
    return float(np.sqrt(np.mean(data ** 2)))


# ---------------------------------------------------------------------------
# 1. Language Resolver (Backward Compatibility + Dynamic Catalog)
# ---------------------------------------------------------------------------


def test_language_resolver_legacy_compatibility() -> None:
    expected_keys = {
        "khmer", "vietnamese", "english", "thai", "indonesian", "chinese",
        "malay", "tagalog", "hindi", "korean", "japanese", "burmese",
    }
    assert set(language_resolver.get_supported_languages()) == expected_keys
    assert set(language_resolver.LANGUAGE_VOICE_MAP.keys()) == expected_keys
    assert set(language_resolver.LANGUAGE_DISPLAY_NAMES.keys()) == expected_keys
    assert set(language_resolver.LANGUAGE_FONT_MAP.keys()) == expected_keys

    for key in expected_keys:
        fem = language_resolver.resolve_voice(key, "female")
        mal = language_resolver.resolve_voice(key, "male")
        assert fem == language_resolver.LANGUAGE_VOICE_MAP[key][0]
        assert mal == language_resolver.LANGUAGE_VOICE_MAP[key][1]
        assert isinstance(language_resolver.resolve_gemini_translate_prompt(key), str)
        assert len(language_resolver.resolve_gemini_translate_prompt(key)) > 10
        assert language_resolver.resolve_font(key)

    options = language_resolver.get_language_display_options()
    assert len(options) == 12
    assert language_resolver.display_name_to_key(options[1]) == "vietnamese"
    assert language_resolver.display_name_to_key("unknown_xyz") == "khmer"


def test_language_resolver_dynamic_catalog_and_offline_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = language_resolver.get_language_catalog()
    assert len(catalog) >= 120
    by_code = {item["code"]: item for item in catalog}
    assert "vi" in by_code and len(by_code["vi"]["voices"]) >= 2
    assert "es" in by_code and len(by_code["es"]["voices"]) >= 2
    assert "zh-CN" in by_code

    assert language_resolver.normalize_language_code("Spanish") == "es"
    assert language_resolver.normalize_language_code("vi-VN") == "vi"
    assert language_resolver.try_normalize_language_code("nonexistent_lang_xyz") is None
    with pytest.raises(ValueError):
        language_resolver.normalize_language_code("nonexistent_lang_xyz")

    assert language_resolver.resolve_voice("es", "male").startswith("es-")
    assert language_resolver.resolve_voice("fr", "female").startswith("fr-")
    assert "Spanish" in language_resolver.resolve_gemini_translate_prompt("es")

    # Verify offline seed fallback when edge_tts.list_voices fails and cache is absent
    monkeypatch.setattr(language_resolver, "EDGE_VOICES_CACHE_PATH", tmp_path / "missing_cache.json")
    monkeypatch.setattr(language_resolver, "_CACHED_VOICES", None)
    monkeypatch.setattr(
        language_resolver,
        "_fetch_edge_voices_sync",
        lambda: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    offline_voices = language_resolver.list_edge_voices(force_refresh=True)
    assert len(offline_voices) >= 40
    assert any(v["short_name"] == "vi-VN-HoaiMyNeural" for v in offline_voices)


# ---------------------------------------------------------------------------
# 2. Stage 2 Audio Separation (`audioread` shim + DSP fallback + no-audio)
# ---------------------------------------------------------------------------


def test_audioread_shim_and_audio_separator_import() -> None:
    shim = stage2_audio_sep.ensure_audioread_shim()
    assert shim is sys.modules["audioread"]
    from audio_separator.separator import Separator  # noqa: F401

    assert Separator is not None


def test_stage2_audio_sep_no_audio_and_dsp_fallback_cache(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No-audio video produces silent stereo 44.1 kHz bgm.wav
    no_audio_mp4 = media_factory.no_audio_9_16()
    job_dir_no_audio = isolated_jobs_dir / "sep_no_audio"
    res_no = stage2_audio_sep.separate_bgm_and_vocals(no_audio_mp4, job_dir_no_audio)
    assert res_no["has_audio"] is False
    assert res_no["backend"] == "silent"
    bgm_no = Path(res_no["bgm_path"])
    assert bgm_no.is_file() and bgm_no.stat().st_size > 44
    with wave.open(str(bgm_no), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 44100

    # Audio separation with offline ONNX failure falls back cleanly to DSP and caches bgm.wav
    ms_mp4 = media_factory.multi_speaker_bgm_9_16()
    job_dir_ms = isolated_jobs_dir / "sep_ms"
    monkeypatch.setattr(
        stage2_audio_sep,
        "_run_audio_separator",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline model download")),
    )
    res_dsp = stage2_audio_sep.separate_bgm_and_vocals(ms_mp4, job_dir_ms)
    assert res_dsp["has_audio"] is True
    assert res_dsp["backend"] == "dsp_fallback"
    assert Path(res_dsp["bgm_path"]).is_file()
    assert _wav_rms(Path(res_dsp["bgm_path"])) > 0.0

    # Second call with force=False reuses cached bgm.wav
    res_cached = stage2_audio_sep.separate_bgm_and_vocals(ms_mp4, job_dir_ms, force=False)
    assert res_cached["backend"] == "cached"


# ---------------------------------------------------------------------------
# 3. Stage 2 Diarizer (Multi-speaker Male/Female, Single-speaker, Silent)
# ---------------------------------------------------------------------------


def test_diarizer_multi_speaker_male_female_and_single_speaker(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    tmp_path: Path,
) -> None:
    # Multi-speaker Male + Female + BGM
    ms_mp4 = media_factory.multi_speaker_bgm_9_16()
    job_ms = _create_job_with_source(ms_mp4, {"source": "test", "title": "Serum Review"})
    asr_ms = stage2_dubbing.analyze_job(job_ms, force=True, target_language="vi")

    assert asr_ms["job_id"] == job_ms
    assert asr_ms["transcript_source"] == "faster_whisper"
    assert asr_ms["speaker_count"] >= 2
    assert len(asr_ms["speakers"]) >= 2
    genders = {sp["detected_gender"] for sp in asr_ms["speakers"]}
    assert genders == {"male", "female"}, f"Expected male & female, got {asr_ms['speakers']}"
    assert len(asr_ms["segments"]) >= 2

    # Regression (p23): 4-segment split on multi-speaker + BGM must still separate Male/Female
    split_4_segs = [
        {"id": 0, "start": 0.0, "end": 0.62, "original": "Welcome,"},
        {"id": 1, "start": 1.0, "end": 2.24, "original": "today we test the serum."},
        {"id": 2, "start": 2.84, "end": 3.38, "original": "Yes,"},
        {"id": 3, "start": 3.78, "end": 5.46, "original": "it feels light and absorbs fast."},
    ]
    wav_4 = tmp_path / "ms_4seg.wav"
    assert stage2_diarizer.extract_16k_wav(ms_mp4, wav_4)
    sc4, sp4, segs4 = stage2_diarizer.diarize_and_classify_gender(wav_4, split_4_segs, target_language="vi")
    assert sc4 == 2
    assert {s["detected_gender"] for s in sp4} == {"male", "female"}
    assert len({s["speaker_id"] for s in segs4}) == 2

    # Single-speaker video must keep speaker_count == 1
    single_mp4 = _make_single_speaker_video(media_factory, tmp_path / "single_speaker.mp4")
    job_single = _create_job_with_source(single_mp4, {"source": "test", "title": "Single Speaker"})
    asr_single = stage2_dubbing.analyze_job(job_single, force=True, target_language="vi")
    assert asr_single["speaker_count"] == 1
    assert len(asr_single["speakers"]) == 1
    assert len(asr_single["segments"]) >= 1

    # Silent & no-audio videos handled cleanly
    silent_mp4 = media_factory.silent_audio_9_16()
    job_silent = _create_job_with_source(silent_mp4)
    asr_silent = stage2_dubbing.analyze_job(job_silent, force=True)
    assert asr_silent["transcript_source"] == "silent"
    assert asr_silent["speaker_count"] == 0
    assert asr_silent["segments"] == []

    no_audio_mp4 = media_factory.no_audio_9_16()
    job_no_audio = _create_job_with_source(no_audio_mp4)
    asr_no_audio = stage2_dubbing.analyze_job(job_no_audio, force=True)
    assert asr_no_audio["transcript_source"] == "no_audio"
    assert asr_no_audio["speaker_count"] == 0


# ---------------------------------------------------------------------------
# 4. Stage 2 Translation QA + API Endpoints + Override Cache Reuse + Dub Sync
# ---------------------------------------------------------------------------


def test_translate_segments_same_language_and_llm_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    segs = [{"id": 0, "original": "Hello world, welcome!", "translated": ""}]
    same = stage2_dubbing.translate_segments(segs, source_lang="en", target_lang="en")
    assert same[0]["translated"] == "Hello world, welcome!"

    # Force GoogleTranslator failure -> verify free LLM fallback is invoked
    monkeypatch.setattr(
        stage2_dubbing,
        "_translate_via_google",
        lambda texts, target: (_ for _ in ()).throw(RuntimeError("google blocked")),
    )
    monkeypatch.setattr(
        stage2_dubbing.llm_service,
        "generate_json",
        lambda **kwargs: ({"translations": [{"id": 0, "text": "Xin chào thế giới!"}]}, {"provider": "mock", "model": "m"}),
    )
    zh_segs = [{"id": 0, "original": "你好世界", "translated": ""}]
    out = stage2_dubbing.translate_segments(zh_segs, source_lang="zh-CN", target_lang="vi")
    assert out[0]["translated"] == "Xin chào thế giới!"


def test_stage2_api_endpoints_overrides_and_dub_modes(
    client: TestClient,
    media_factory: MediaFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # GET /api/stage2/languages
    lang_resp = client.get("/api/stage2/languages")
    assert lang_resp.status_code == 200
    langs = lang_resp.json()["languages"]
    assert len(langs) >= 120

    ms_mp4 = media_factory.multi_speaker_bgm_9_16()
    job_id = _create_job_with_source(ms_mp4, {"source": "test", "title": "Multi Speaker Dub"})

    # POST /api/stage2/analyze
    r_analyze = client.post("/api/stage2/analyze", json={"job_id": job_id, "force": False, "target_language": "vi"})
    assert r_analyze.status_code == 200, r_analyze.text
    asr_data = r_analyze.json()
    assert asr_data["speaker_count"] >= 2

    # Cached analyze reuse without re-running ASR
    monkeypatch.setattr(
        stage2_diarizer,
        "transcribe_audio",
        lambda *a, **k: pytest.fail("ASR should NOT re-run when cached asr.json exists and force=False"),
    )
    r_analyze_cached = client.post("/api/stage2/analyze", json={"job_id": job_id, "force": False})
    assert r_analyze_cached.status_code == 200
    assert r_analyze_cached.json()["speaker_count"] == asr_data["speaker_count"]

    # Validation errors on PUT /api/stage2/overrides
    r_bad_mode = client.put(
        "/api/stage2/overrides",
        json={"job_id": job_id, "audio_mode": "invalid_audio_mode"},
    )
    assert r_bad_mode.status_code == 422

    r_bad_lang = client.put(
        "/api/stage2/overrides",
        json={"job_id": job_id, "target_language": "invalid_lang_999"},
    )
    assert r_bad_lang.status_code == 400

    # Valid override updates asr.json without re-running ASR
    speakers_override = [
        {"speaker_id": sp["speaker_id"], "gender": "female", "voice": "es-ES-ElviraNeural"}
        if idx == 0
        else {"speaker_id": sp["speaker_id"], "gender": "male", "voice": "es-ES-AlvaroNeural"}
        for idx, sp in enumerate(asr_data["speakers"])
    ]
    r_ok_override = client.put(
        "/api/stage2/overrides",
        json={
            "job_id": job_id,
            "target_language": "es",
            "audio_mode": "keep_bgm",
            "speakers": speakers_override,
        },
    )
    assert r_ok_override.status_code == 200, r_ok_override.text
    overridden = r_ok_override.json()
    assert overridden["target_language"] == "es"
    assert overridden["speakers"][0]["voice"] == "es-ES-ElviraNeural"

    # Offline DSP BGM fallback if model isn't cached
    monkeypatch.setattr(
        stage2_audio_sep,
        "_run_audio_separator",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")),
    )

    # POST /api/stage2/dub in keep_bgm mode
    r_dub_bgm = client.post("/api/stage2/dub", json={"job_id": job_id})
    assert r_dub_bgm.status_code == 200, r_dub_bgm.text
    dub_bgm = r_dub_bgm.json()
    assert dub_bgm["audio_mode"] == "keep_bgm"
    assert dub_bgm["duration_drift"] <= 1.0
    assert Path(dub_bgm["bgm_path"]).is_file()
    assert Path(dub_bgm["dubbed_audio_path"]).is_file()
    assert Path(dub_bgm["dubbed_preview_path"]).is_file()
    preview_probe = media_utils.probe_video(dub_bgm["dubbed_preview_path"])
    assert preview_probe["is_standard_mp4"] is True
    assert preview_probe["has_audio"] is True

    # Switch to mute_original mode on the same job_id without re-ASR or re-downloading source.mp4
    r_dub_mute = client.post(
        "/api/stage2/dub",
        json={"job_id": job_id, "audio_mode": "mute_original", "target_language": "es"},
    )
    assert r_dub_mute.status_code == 200, r_dub_mute.text
    dub_mute = r_dub_mute.json()
    assert dub_mute["audio_mode"] == "mute_original"
    assert dub_mute["bgm_path"] is None
    assert dub_mute["duration_drift"] <= 1.0


def test_stage2_language_switch_redub_and_speaker_id_zero(
    client: TestClient,
    media_factory: MediaFactory,
    isolated_jobs_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Keep test offline-safe & deterministic against external rate limits
    monkeypatch.setattr(
        stage2_audio_sep,
        "_run_audio_separator",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    monkeypatch.setattr(
        stage2_dubbing,
        "_translate_via_google",
        lambda texts, target: [f"[{target}] {t}" for t in texts],
    )

    tts_calls: list[tuple[str, str]] = []
    ffmpeg_bin = media_utils.get_ffmpeg_bin()

    def _local_mp3_tts(text: str, out_path: str, voice: str = "", **kwargs: Any) -> str:
        tts_calls.append((text, voice))
        out_file = Path(out_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=0.7",
                "-c:a",
                "libmp3lame",
                "-ar",
                "24000",
                str(out_file),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"local mp3 tts failed: {proc.stderr}"
        return str(out_file)

    monkeypatch.setattr(stage2_dubbing, "generate_tts", _local_mp3_tts)

    ms_mp4 = media_factory.multi_speaker_bgm_9_16()
    job_id = _create_job_with_source(ms_mp4, {"source": "test", "title": "Lang Switch & SID 0"})
    source_path = default_job_store.artifact_path(job_id, "source")
    source_sha_before = hashlib.sha256(source_path.read_bytes()).hexdigest()

    # 1. Analyze & dub in language A ("vi")
    r_analyze = client.post("/api/stage2/analyze", json={"job_id": job_id, "force": False, "target_language": "vi"})
    assert r_analyze.status_code == 200, r_analyze.text

    r_dub_vi = client.post(
        "/api/stage2/dub",
        json={"job_id": job_id, "target_language": "vi", "audio_mode": "mute_original"},
    )
    assert r_dub_vi.status_code == 200, r_dub_vi.text
    asr_vi = r_dub_vi.json()["asr"]
    assert asr_vi["target_language"] == "vi"
    vi_texts = [s["translated"] for s in asr_vi["segments"]]
    assert all(t.startswith("[vi] ") for t in vi_texts)

    # Guard: neither source.mp4 nor ASR should be re-run on cached re-dub
    monkeypatch.setattr(
        stage2_diarizer,
        "transcribe_audio",
        lambda *a, **k: pytest.fail("ASR must NOT re-run when switching target language on cached job"),
    )

    tts_calls.clear()

    # 2. Switch target language to B ("es") while echoing stale language A `segments` payload (like UI does)
    r_dub_es = client.post(
        "/api/stage2/dub",
        json={
            "job_id": job_id,
            "target_language": "es",
            "audio_mode": "mute_original",
            "speakers": [
                {"speaker_id": sp["speaker_id"], "gender": sp["gender"], "voice": "es-ES-ElviraNeural"}
                for sp in asr_vi["speakers"]
            ],
            "segments": asr_vi["segments"],
        },
    )
    assert r_dub_es.status_code == 200, r_dub_es.text
    asr_es = r_dub_es.json()["asr"]
    assert asr_es["target_language"] == "es"
    es_texts = [s["translated"] for s in asr_es["segments"]]
    assert all(t.startswith("[es] ") for t in es_texts), f"Expected Spanish translations, got: {es_texts}"
    assert es_texts != vi_texts, f"Stale language A translations were preserved: {es_texts}"
    assert any(text.startswith("[es] ") and voice == "es-ES-ElviraNeural" for text, voice in tts_calls)

    persisted_asr = json.loads((isolated_jobs_dir / job_id / "asr.json").read_text(encoding="utf-8"))
    assert persisted_asr["target_language"] == "es"
    assert [s["translated"] for s in persisted_asr["segments"]] == es_texts
    assert hashlib.sha256(source_path.read_bytes()).hexdigest() == source_sha_before

    # 3. Genuine manual edit on language switch ("es" -> "fr") must be honored instead of overwritten
    edited_segs = [dict(s) for s in asr_es["segments"]]
    edited_segs[0]["translated"] = "Bonjour tout le monde, ceci est un test manuel."
    r_override_fr = client.put(
        "/api/stage2/overrides",
        json={
            "job_id": job_id,
            "target_language": "fr",
            "audio_mode": "mute_original",
            "segments": edited_segs,
        },
    )
    assert r_override_fr.status_code == 200, r_override_fr.text
    fr_asr = r_override_fr.json()
    assert fr_asr["segments"][0]["translated"] == "Bonjour tout le monde, ceci est un test manuel."
    if len(fr_asr["segments"]) > 1:
        # Unedited segment echoing stale Spanish text was cleared so dubbing translates it to French
        assert fr_asr["segments"][1]["translated"] == ""

    # 4. speaker_id == 0 is accepted in overrides & dubbing (and NOT coerced to 1), while -1 is rejected
    r_neg = client.put(
        "/api/stage2/overrides",
        json={
            "job_id": job_id,
            "speakers": [{"speaker_id": -1, "gender": "male", "voice": "es-ES-AlvaroNeural"}],
        },
    )
    assert r_neg.status_code == 400

    # Empty speakers + segment referencing speaker_id: 0
    r_zero_empty_sp = client.put(
        "/api/stage2/overrides",
        json={
            "job_id": job_id,
            "target_language": "es",
            "speakers": [],
            "segments": [
                {
                    "id": 0,
                    "start": 0.0,
                    "end": 1.5,
                    "speaker_id": 0,
                    "speaker_gender": "male",
                    "original": "Hola amigos",
                    "translated": "Hola amigos",
                }
            ],
        },
    )
    assert r_zero_empty_sp.status_code == 200, r_zero_empty_sp.text
    assert r_zero_empty_sp.json()["segments"][0]["speaker_id"] == 0

    # Explicit speaker_id: 0 in speakers + segments + /api/stage2/dub voice lookup
    tts_calls.clear()
    r_zero_dub = client.post(
        "/api/stage2/dub",
        json={
            "job_id": job_id,
            "target_language": "es",
            "audio_mode": "mute_original",
            "speakers": [{"speaker_id": 0, "gender": "male", "voice": "es-ES-AlvaroNeural"}],
            "segments": [
                {
                    "id": 0,
                    "start": 0.0,
                    "end": 1.5,
                    "speaker_id": 0,
                    "speaker_gender": "male",
                    "original": "Hola amigos de prueba cero",
                    "translated": "Hola amigos de prueba cero",
                }
            ],
        },
    )
    assert r_zero_dub.status_code == 200, r_zero_dub.text
    zero_asr = r_zero_dub.json()["asr"]
    assert zero_asr["speakers"][0]["speaker_id"] == 0
    assert zero_asr["segments"][0]["speaker_id"] == 0
    assert ("Hola amigos de prueba cero", "es-ES-AlvaroNeural") in tts_calls


# ---------------------------------------------------------------------------
# 5. Playwright Stage 2 UI Verification
# ---------------------------------------------------------------------------


def test_stage2_playwright_ui_flow(
    isolated_jobs_dir: Path,
    media_factory: MediaFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uvicorn
    from playwright.sync_api import sync_playwright

    # Keep test fast & offline-safe for DSP BGM fallback
    monkeypatch.setattr(
        stage2_audio_sep,
        "_run_audio_separator",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")),
    )

    ms_mp4 = media_factory.multi_speaker_bgm_9_16()
    job_id = _create_job_with_source(ms_mp4, {"source": "test", "title": "UI Test Clip"})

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
            page.click('.step-btn[data-stage="2"]')
            page.wait_for_selector("#target-language-select option", state="attached")

            option_count = page.locator("#target-language-select option").count()
            assert option_count >= 120

            page.click("#analyze-btn")
            page.wait_for_selector("#speaker-override-list .speaker-card", timeout=45000)
            speaker_cards = page.locator("#speaker-override-list .speaker-card").count()
            assert speaker_cards >= 2

            # Change language & audio mode and save override
            page.select_option("#target-language-select", "en")
            page.check("#audio-mode-mute")
            page.click("#save-overrides-btn")
            page.wait_for_timeout(400)

            # Run dubbing from UI in "en"
            page.click("#dub-btn")
            page.wait_for_selector("#stage2-dubbed-video", timeout=45000)
            page.wait_for_function(
                "() => !document.getElementById('dub-btn').disabled",
                timeout=45000,
            )

            asr_en = json.loads((isolated_jobs_dir / job_id / "asr.json").read_text(encoding="utf-8"))
            assert asr_en["target_language"] == "en"
            en_translated = [s["translated"] for s in asr_en["segments"]]
            assert all(t.strip() for t in en_translated)

            # Switch target language to "es" in UI -> stale translated textareas cleared -> re-dub
            page.select_option("#target-language-select", "es")
            page.wait_for_timeout(150)
            cleared_vals = page.locator(".segment-translated-input").evaluate_all(
                "els => els.map(el => el.value)"
            )
            assert cleared_vals and all(v == "" for v in cleared_vals), (
                f"Expected cleared translated textareas on language change, got {cleared_vals}"
            )

            page.click("#dub-btn")
            page.wait_for_function(
                "() => document.getElementById('dub-btn').disabled === false",
                timeout=45000,
            )
            page.wait_for_selector("#stage2-dubbed-video", timeout=45000)

            asr_es = json.loads((isolated_jobs_dir / job_id / "asr.json").read_text(encoding="utf-8"))
            assert asr_es["target_language"] == "es"
            es_translated = [s["translated"] for s in asr_es["segments"]]
            assert all(t.strip() for t in es_translated)
            assert es_translated != en_translated

            audio_src = page.get_attribute("#stage2-dubbed-audio", "src") or ""
            video_src = page.get_attribute("#stage2-dubbed-video", "src") or ""
            assert "dubbed_audio.wav" in audio_src
            assert "dubbed_preview.mp4" in video_src
            assert page_errors == [], f"Unexpected browser pageerrors: {page_errors}"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
