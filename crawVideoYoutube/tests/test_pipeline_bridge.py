import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core import pipeline_bridge, pipeline_worker  # noqa: E402
from core.pipeline_bridge import (  # noqa: E402
    _build_worker_env,
    _resolve_ffmpeg_bin_dir,
    _resolve_pipeline_dir,
    _resolve_pipeline_python,
    _run_worker,
    detect_video_language,
    process_crawled_video,
    process_crawled_videos,
)
from core.youtube_engine import YouTubeEngine, get_ffmpeg_path  # noqa: E402


def _subprocess_kwargs() -> dict:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _run_ffmpeg(ffmpeg_exe: str, args: list) -> None:
    proc = subprocess.run(
        [ffmpeg_exe, "-y", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        **_subprocess_kwargs(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr}")


def _synthesize_edge_tts_mp3(
    pipeline_python: str,
    text: str,
    voice: str,
    out_mp3: str,
    fallback_voice: str = None,
) -> None:
    import time

    code = (
        "import asyncio, sys, edge_tts; "
        "text, voice, out_path = sys.argv[1], sys.argv[2], sys.argv[3]; "
        "asyncio.run(edge_tts.Communicate(text, voice).save(out_path))"
    )
    voices = [voice]
    if fallback_voice and fallback_voice != voice:
        voices.append(fallback_voice)

    last_err = ""
    for v_idx, candidate_voice in enumerate(voices):
        if v_idx > 0:
            time.sleep(2.0)
        for attempt in range(1, 4):
            if os.path.isfile(out_mp3):
                try:
                    os.remove(out_mp3)
                except OSError:
                    pass
            proc = subprocess.run(
                [pipeline_python, "-c", code, text, candidate_voice, out_mp3],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                **_subprocess_kwargs(),
            )
            if (
                proc.returncode == 0
                and os.path.isfile(out_mp3)
                and os.path.getsize(out_mp3) > 0
            ):
                return
            last_err = (
                f"voice={candidate_voice} attempt={attempt} rc={proc.returncode}: "
                f"{proc.stderr or proc.stdout}"
            )
            if attempt < 3:
                time.sleep(2.0 * attempt)

    raise RuntimeError(f"edge-tts failed after retries: {last_err}")


def _mux_vertical_mp4_with_audio(
    ffmpeg_exe: str, audio_path: str, out_mp4: str, color: str = "navy"
) -> None:
    _run_ffmpeg(
        ffmpeg_exe,
        [
            "-f", "lavfi", "-i", f"color=c={color}:s=360x640:r=15",
            "-i", audio_path,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-ar", "44100", "-ac", "1",
            "-shortest",
            out_mp4,
        ],
    )


class TestPipelineBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir_obj = tempfile.TemporaryDirectory(prefix="m2_pipeline_bridge_")
        cls.tmpdir = cls._tmpdir_obj.name
        cls.ffmpeg_exe = get_ffmpeg_path()
        cls.pipeline_dir = _resolve_pipeline_dir()
        cls.pipeline_python = _resolve_pipeline_python(cls.pipeline_dir)
        cls.engine = YouTubeEngine(download_dir=cls.tmpdir)

        cls.vi_video = os.path.join(cls.tmpdir, "vi_sample_9_16.mp4")
        cls.en_video = os.path.join(cls.tmpdir, "en_sample_9_16.mp4")
        cls.noaudio_video = os.path.join(cls.tmpdir, "noaudio_9_16.mp4")
        cls.silent_audio_video = os.path.join(cls.tmpdir, "silent_audio_9_16.mp4")
        cls.tone_only_video = os.path.join(cls.tmpdir, "tone_440_9_16.mp4")

        vi_mp3 = os.path.join(cls.tmpdir, "vi_speech.mp3")
        en_mp3 = os.path.join(cls.tmpdir, "en_speech.mp3")

        _synthesize_edge_tts_mp3(
            cls.pipeline_python,
            "Xin chào mọi người, hôm nay chúng ta cùng xem video ngắn này nhé!",
            "vi-VN-HoaiMyNeural",
            vi_mp3,
            fallback_voice="vi-VN-NamMinhNeural",
        )
        _mux_vertical_mp4_with_audio(ffmpeg_exe=cls.ffmpeg_exe, audio_path=vi_mp3, out_mp4=cls.vi_video, color="darkgreen")

        _synthesize_edge_tts_mp3(
            cls.pipeline_python,
            "Hello everyone! Today we are testing automatic English speech detection and Vietnamese dubbing.",
            "en-US-AriaNeural",
            en_mp3,
            fallback_voice="en-US-GuyNeural",
        )
        _mux_vertical_mp4_with_audio(ffmpeg_exe=cls.ffmpeg_exe, audio_path=en_mp3, out_mp4=cls.en_video, color="darkblue")

        _run_ffmpeg(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "color=c=black:s=360x640:r=15:d=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-an", cls.noaudio_video,
            ],
        )
        _run_ffmpeg(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "color=c=gray:s=360x640:r=15:d=3",
                "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", cls.silent_audio_video,
            ],
        )
        _run_ffmpeg(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "color=c=darkred:s=360x640:r=15:d=3",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", cls.tone_only_video,
            ],
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir_obj.cleanup()

    def test_01_isolation_and_interpreter_resolution(self):
        # 1. pipeline_worker module is importable even in crawVideoYoutube venv (stdlib-only top-level)
        self.assertTrue(callable(pipeline_worker._prepare_pipeline_env))
        self.assertTrue(callable(pipeline_worker._ffmpeg_decode_audio))

        # 2. _resolve_pipeline_python must NOT select crawVideoYoutube\venv
        craw_venv_norm = os.path.normcase(
            os.path.abspath(os.path.join(PROJECT_ROOT, "venv"))
        )
        resolved_norm = os.path.normcase(os.path.abspath(self.pipeline_python))
        self.assertFalse(
            resolved_norm.startswith(craw_venv_norm + os.sep),
            f"Unexpectedly resolved crawVideoYoutube venv: {self.pipeline_python}",
        )

        # 3. _resolve_ffmpeg_bin_dir must find a directory with both ffmpeg and ffprobe
        ffmpeg_dir = _resolve_ffmpeg_bin_dir()
        self.assertIsNotNone(ffmpeg_dir)
        self.assertTrue(os.path.isdir(ffmpeg_dir))
        self.assertTrue(
            os.path.isfile(os.path.join(ffmpeg_dir, "ffmpeg.exe"))
            or os.path.isfile(os.path.join(ffmpeg_dir, "ffmpeg"))
        )
        self.assertTrue(
            os.path.isfile(os.path.join(ffmpeg_dir, "ffprobe.exe"))
            or os.path.isfile(os.path.join(ffmpeg_dir, "ffprobe"))
        )

        # 4. Verify _prepare_pipeline_env scrubs crawVideoYoutube and resolves pipeline\core
        worker_script = os.path.abspath(pipeline_worker.__file__)
        probe_script = (
            "import os, sys; "
            f"sys.path.insert(0, {PROJECT_ROOT!r}); "
            f"sys.path.insert(0, {os.path.join(PROJECT_ROOT, 'core')!r}); "
            "import core; "
            "from core import pipeline_worker as pw; "
            f"pw._prepare_pipeline_env({self.pipeline_dir!r}, ffmpeg_dir={ffmpeg_dir!r}); "
            "from core.config import TranslateDubInputs; "
            "from modes.translate_dub.translate_dub_pipeline import run_translate_dub_pipeline; "
            "assert any(os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(os.getcwd())) for p in sys.path[:1]); "
            f"assert not any(os.path.normcase(os.path.abspath(p)).startswith(os.path.normcase({PROJECT_ROOT!r})) for p in sys.path if p); "
            "print('ISOLATION_OK', TranslateDubInputs.__name__, callable(run_translate_dub_pipeline))"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            [PROJECT_ROOT, os.path.join(PROJECT_ROOT, "core")]
        )
        proc = subprocess.run(
            [self.pipeline_python, "-c", probe_script],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            **_subprocess_kwargs(),
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Isolation check failed ({worker_script}): {proc.stderr}\n{proc.stdout}",
        )
        self.assertIn("ISOLATION_OK TranslateDubInputs True", proc.stdout)

    def test_02_vietnamese_video_retains_original(self):
        lang = detect_video_language(self.vi_video, pipeline_dir=self.pipeline_dir)
        self.assertTrue(lang["has_audio"])
        self.assertTrue(lang["has_speech"])
        self.assertTrue(lang["is_vietnamese"], f"Expected Vietnamese, got {lang}")
        self.assertIn(lang["language"], pipeline_worker.VIETNAMESE_ALIASES)
        self.assertGreater(lang["confidence"], 0.4)

        events = []
        res = process_crawled_video(
            self.vi_video,
            enable_pipeline=True,
            output_dir=os.path.join(self.tmpdir, "vi_out"),
            progress_callback=events.append,
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(res["action"], "kept_vietnamese")
        self.assertTrue(res["is_vietnamese"])
        self.assertFalse(res["pipeline_triggered"])
        self.assertEqual(res["final_video_path"], self.vi_video)
        self.assertEqual(res["original_video_path"], self.vi_video)
        self.assertIn("kept_vietnamese", [e["stage"] for e in events])

    def test_03_silent_noaudio_and_tone_only_videos_graceful(self):
        # 1. No audio stream (-an)
        noaudio_lang = detect_video_language(
            self.noaudio_video, pipeline_dir=self.pipeline_dir
        )
        self.assertFalse(noaudio_lang["has_audio"])
        self.assertFalse(noaudio_lang["has_speech"])
        self.assertFalse(noaudio_lang["is_vietnamese"])
        self.assertIsNone(noaudio_lang["language"])
        self.assertEqual(noaudio_lang["reason"], "no_audio")

        res_noaudio = process_crawled_video(
            self.noaudio_video,
            enable_pipeline=True,
            output_dir=os.path.join(self.tmpdir, "noaudio_out"),
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(res_noaudio["action"], "kept_no_speech")
        self.assertFalse(res_noaudio["pipeline_triggered"])
        self.assertEqual(res_noaudio["final_video_path"], self.noaudio_video)

        # 2. Digital silence audio stream (anullsrc)
        silent_lang = detect_video_language(
            self.silent_audio_video, pipeline_dir=self.pipeline_dir
        )
        self.assertTrue(silent_lang["has_audio"])
        self.assertFalse(silent_lang["has_speech"])
        self.assertFalse(silent_lang["is_vietnamese"])
        self.assertIsNone(silent_lang["language"])

        res_silent = process_crawled_video(
            self.silent_audio_video,
            enable_pipeline=True,
            output_dir=os.path.join(self.tmpdir, "silent_out"),
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(res_silent["action"], "kept_no_speech")
        self.assertFalse(res_silent["pipeline_triggered"])
        self.assertEqual(res_silent["final_video_path"], self.silent_audio_video)

        # 3. Pure 440Hz sine tone (no speech)
        tone_lang = detect_video_language(
            self.tone_only_video, pipeline_dir=self.pipeline_dir
        )
        self.assertTrue(tone_lang["has_audio"])
        self.assertFalse(tone_lang["has_speech"])
        self.assertFalse(tone_lang["is_vietnamese"])
        self.assertIsNone(tone_lang["language"])
        self.assertEqual(tone_lang["reason"], "no_speech")

        res_tone = process_crawled_video(
            self.tone_only_video,
            enable_pipeline=True,
            output_dir=os.path.join(self.tmpdir, "tone_out"),
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(res_tone["action"], "kept_no_speech")
        self.assertFalse(res_tone["pipeline_triggered"])
        self.assertEqual(res_tone["final_video_path"], self.tone_only_video)

    def test_04_foreign_video_toggle_off_and_on_real_pipeline(self):
        # Toggle OFF: must keep original video untouched
        res_off = process_crawled_video(
            self.en_video,
            enable_pipeline=False,
            output_dir=os.path.join(self.tmpdir, "en_off_out"),
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(res_off["action"], "kept_foreign_toggle_off")
        self.assertEqual(res_off["detected_language"], "en")
        self.assertFalse(res_off["is_vietnamese"])
        self.assertFalse(res_off["pipeline_triggered"])
        self.assertEqual(res_off["final_video_path"], self.en_video)

        # Toggle ON: invokes real run_translate_dub_pipeline
        events = []
        out_dir = os.path.join(self.tmpdir, "en_on_out")
        res_on = process_crawled_video(
            self.en_video,
            enable_pipeline=True,
            output_dir=out_dir,
            progress_callback=events.append,
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(res_on["action"], "dubbed_by_pipeline")
        self.assertEqual(res_on["detected_language"], "en")
        self.assertFalse(res_on["is_vietnamese"])
        self.assertTrue(res_on["pipeline_triggered"])
        self.assertEqual(res_on["original_video_path"], self.en_video)

        dubbed_path = res_on["final_video_path"]
        self.assertNotEqual(os.path.abspath(dubbed_path), os.path.abspath(self.en_video))
        self.assertTrue(os.path.isfile(dubbed_path))
        self.assertGreater(os.path.getsize(dubbed_path), 0)
        self.assertEqual(
            os.path.dirname(os.path.abspath(dubbed_path)),
            os.path.abspath(out_dir),
        )

        probe = self.engine.probe_video_file(dubbed_path)
        self.assertGreater(probe["height"], probe["width"])
        self.assertTrue(probe["is_vertical_9_16"])
        self.assertLessEqual(probe["duration"], 60.0)
        self.assertTrue(probe["has_audio"])
        self.assertEqual(probe["video_codec"], "h264")
        self.assertEqual(probe["audio_codec"], "aac")

        dubbed_lang = detect_video_language(dubbed_path, pipeline_dir=self.pipeline_dir)
        self.assertTrue(dubbed_lang["has_audio"])
        self.assertTrue(dubbed_lang["has_speech"])
        self.assertTrue(
            dubbed_lang["is_vietnamese"],
            f"Expected dubbed output to be Vietnamese, got {dubbed_lang}",
        )

        stages = [e["stage"] for e in events]
        self.assertIn("detecting_language", stages)
        self.assertIn("running_pipeline", stages)
        self.assertIn("pipeline_complete", stages)

    def test_05_multi_video_batch_and_error_isolation(self):
        batch = [self.vi_video, self.en_video, self.noaudio_video]

        # Batch with toggle OFF
        res_off = process_crawled_videos(
            batch,
            enable_pipeline=False,
            output_dir=os.path.join(self.tmpdir, "batch_off"),
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(len(res_off), 3)
        self.assertEqual(res_off[0]["action"], "kept_vietnamese")
        self.assertEqual(res_off[1]["action"], "kept_foreign_toggle_off")
        self.assertEqual(res_off[2]["action"], "kept_no_speech")
        self.assertTrue(all(not r["pipeline_triggered"] for r in res_off))

        # Batch with toggle ON
        batch_on_dir = os.path.join(self.tmpdir, "batch_on")
        res_on = process_crawled_videos(
            batch,
            enable_pipeline=True,
            output_dir=batch_on_dir,
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(len(res_on), 3)
        self.assertEqual(res_on[0]["action"], "kept_vietnamese")
        self.assertFalse(res_on[0]["pipeline_triggered"])
        self.assertEqual(res_on[0]["final_video_path"], self.vi_video)

        self.assertEqual(
            res_on[1]["action"],
            "dubbed_by_pipeline",
            f"Expected dubbed_by_pipeline, got {res_on[1]}",
        )
        self.assertTrue(res_on[1]["pipeline_triggered"])
        self.assertTrue(os.path.isfile(res_on[1]["final_video_path"]))
        dubbed_probe = self.engine.probe_video_file(res_on[1]["final_video_path"])
        self.assertTrue(dubbed_probe["has_audio"])
        self.assertTrue(dubbed_probe["is_vertical_9_16"])

        self.assertEqual(res_on[2]["action"], "kept_no_speech")
        self.assertFalse(res_on[2]["pipeline_triggered"])
        self.assertEqual(res_on[2]["final_video_path"], self.noaudio_video)

        # Error isolation: missing file in batch does not abort subsequent videos
        missing_path = os.path.join(self.tmpdir, "nonexistent_short.mp4")
        res_err = process_crawled_videos(
            [missing_path, self.vi_video, self.noaudio_video],
            enable_pipeline=True,
            output_dir=os.path.join(self.tmpdir, "batch_err"),
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(len(res_err), 3)
        self.assertEqual(res_err[0]["action"], "error")
        self.assertFalse(res_err[0]["pipeline_triggered"])
        self.assertIn("error", res_err[0])
        self.assertEqual(res_err[0]["final_video_path"], missing_path)
        self.assertEqual(res_err[1]["action"], "kept_vietnamese")
        self.assertEqual(res_err[2]["action"], "kept_no_speech")

    def test_06_progress_callback_exception_safety(self):
        def exploding_cb(event):
            raise RuntimeError(f"UI closed at {event.get('stage')}")

        # 1. Single video (kept_vietnamese) does not crash on callback error
        res_vi = process_crawled_video(
            self.vi_video,
            enable_pipeline=True,
            output_dir=os.path.join(self.tmpdir, "cb_vi_out"),
            progress_callback=exploding_cb,
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(res_vi["action"], "kept_vietnamese")

        # 2. Single video (pipeline_complete) preserves dubbed output even if callback raises
        real_run_worker = pipeline_bridge._run_worker

        def fake_dub_worker(mode, pipeline_dir, video_path, **kwargs):
            if mode != "translate_dub":
                return real_run_worker(
                    mode=mode,
                    pipeline_dir=pipeline_dir,
                    video_path=video_path,
                    **kwargs,
                )
            extra = kwargs.get("extra_args") or []
            out_idx = extra.index("--output-dir") + 1
            staging_out = extra[out_idx]
            os.makedirs(staging_out, exist_ok=True)
            stem = os.path.splitext(os.path.basename(video_path))[0]
            staged_mp4 = os.path.join(staging_out, f"translated_vietnamese_{stem}.mp4")
            staged_json = os.path.join(staging_out, f"translated_vietnamese_{stem}.json")
            shutil.copy2(self.vi_video, staged_mp4)
            with open(staged_json, "w", encoding="utf-8") as f:
                json.dump({"source": os.path.abspath(video_path), "output": staged_mp4}, f)
            return {
                "success": True,
                "final_video_path": staged_mp4,
                "metadata_path": staged_json,
                "detected_language": "en",
                "tts_provider": "edge",
            }

        cb_out = os.path.join(self.tmpdir, "cb_dub_out")
        with mock.patch("core.pipeline_bridge._run_worker", side_effect=fake_dub_worker):
            res_dub = process_crawled_video(
                self.en_video,
                enable_pipeline=True,
                output_dir=cb_out,
                progress_callback=exploding_cb,
                pipeline_dir=self.pipeline_dir,
            )
        self.assertEqual(res_dub["action"], "dubbed_by_pipeline")
        self.assertTrue(os.path.isfile(res_dub["final_video_path"]))

        # 3. Batch mode isolates callback failures across detecting, error, and kept stages
        missing_path = os.path.join(self.tmpdir, "cb_missing.mp4")
        res_batch = process_crawled_videos(
            [self.vi_video, missing_path, self.en_video],
            enable_pipeline=False,
            output_dir=os.path.join(self.tmpdir, "cb_batch_out"),
            progress_callback=exploding_cb,
            pipeline_dir=self.pipeline_dir,
        )
        self.assertEqual(
            [r["action"] for r in res_batch],
            ["kept_vietnamese", "error", "kept_foreign_toggle_off"],
        )

    def test_07_same_stem_output_dir_collision_disambiguated(self):
        dir_a = os.path.join(self.tmpdir, "stem_dir_a")
        dir_b = os.path.join(self.tmpdir, "stem_dir_b")
        shared_out = os.path.join(self.tmpdir, "stem_shared_out")
        os.makedirs(dir_a, exist_ok=True)
        os.makedirs(dir_b, exist_ok=True)
        vid_a = os.path.join(dir_a, "same_stem.mp4")
        vid_b = os.path.join(dir_b, "same_stem.mp4")
        shutil.copy2(self.en_video, vid_a)
        shutil.copy2(self.en_video, vid_b)

        real_run_worker = pipeline_bridge._run_worker

        def fake_dub_worker(mode, pipeline_dir, video_path, **kwargs):
            if mode != "translate_dub":
                return real_run_worker(
                    mode=mode,
                    pipeline_dir=pipeline_dir,
                    video_path=video_path,
                    **kwargs,
                )
            extra = kwargs.get("extra_args") or []
            staging_out = extra[extra.index("--output-dir") + 1]
            os.makedirs(staging_out, exist_ok=True)
            stem = os.path.splitext(os.path.basename(video_path))[0]
            staged_mp4 = os.path.join(staging_out, f"translated_vietnamese_{stem}.mp4")
            staged_json = os.path.join(staging_out, f"translated_vietnamese_{stem}.json")
            shutil.copy2(self.vi_video, staged_mp4)
            with open(staged_json, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "source": os.path.abspath(video_path),
                        "output": staged_mp4,
                        "detected_language": "en",
                    },
                    f,
                )
            return {
                "success": True,
                "final_video_path": staged_mp4,
                "metadata_path": staged_json,
                "detected_language": "en",
                "tts_provider": "edge",
            }

        with mock.patch("core.pipeline_bridge._run_worker", side_effect=fake_dub_worker):
            res = process_crawled_videos(
                [vid_a, vid_b],
                enable_pipeline=True,
                output_dir=shared_out,
                pipeline_dir=self.pipeline_dir,
            )

        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["action"], "dubbed_by_pipeline")
        self.assertEqual(res[1]["action"], "dubbed_by_pipeline")
        self.assertNotEqual(
            os.path.normcase(res[0]["final_video_path"]),
            os.path.normcase(res[1]["final_video_path"]),
        )
        self.assertNotEqual(
            os.path.normcase(res[0]["metadata_path"]),
            os.path.normcase(res[1]["metadata_path"]),
        )
        self.assertTrue(os.path.isfile(res[0]["final_video_path"]))
        self.assertTrue(os.path.isfile(res[1]["final_video_path"]))
        self.assertTrue(os.path.isfile(res[0]["metadata_path"]))
        self.assertTrue(os.path.isfile(res[1]["metadata_path"]))

        with open(res[0]["metadata_path"], "r", encoding="utf-8") as f:
            meta0 = json.load(f)
        with open(res[1]["metadata_path"], "r", encoding="utf-8") as f:
            meta1 = json.load(f)
        self.assertEqual(os.path.abspath(meta0["source"]), os.path.abspath(vid_a))
        self.assertEqual(os.path.abspath(meta1["source"]), os.path.abspath(vid_b))
        self.assertEqual(os.path.abspath(meta0["output"]), os.path.abspath(res[0]["final_video_path"]))
        self.assertEqual(os.path.abspath(meta1["output"]), os.path.abspath(res[1]["final_video_path"]))

    def test_08_fast_python_resolution_timeout_diagnostics_and_craw_root_guard(self):
        # 1. Fast _resolve_pipeline_python finishes quickly and selects Python 3.11+
        pipeline_bridge._PIPELINE_PYTHON_CACHE.clear()
        t0 = time.perf_counter()
        resolved = _resolve_pipeline_python(self.pipeline_dir)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 5.0, f"_resolve_pipeline_python took too long: {elapsed:.2f}s")

        pipeline_venv_norm = os.path.normcase(
            os.path.abspath(os.path.join(self.pipeline_dir, "venv"))
        )
        self.assertFalse(
            os.path.normcase(os.path.abspath(resolved)).startswith(pipeline_venv_norm + os.sep),
            f"Should not fall back to Python 3.10 pipeline venv: {resolved}",
        )

        # 2. _build_worker_env bounds CONTENT_OS_TTS_TIMEOUT
        env = _build_worker_env(self.pipeline_dir, _resolve_ffmpeg_bin_dir())
        self.assertGreater(float(env.get("CONTENT_OS_TTS_TIMEOUT", "0")), 0.0)

        # 3. _run_worker includes stderr/stdout tail on subprocess.TimeoutExpired
        timeout_exc = subprocess.TimeoutExpired(
            cmd=["python.exe", "pipeline_worker.py"],
            timeout=12,
            output=b"stdout_ok\n",
            stderr=b"step1\nEdge TTS stall diagnostic line\n",
        )
        with mock.patch("core.pipeline_bridge.subprocess.run", side_effect=timeout_exc):
            with self.assertRaises(RuntimeError) as ctx:
                _run_worker(
                    mode="translate_dub",
                    pipeline_dir=self.pipeline_dir,
                    video_path=self.en_video,
                    timeout_s=12,
                )
        msg = str(ctx.exception)
        self.assertIn("timed out after 12s", msg)
        self.assertIn("Edge TTS stall diagnostic line", msg)
        self.assertIn("stdout_ok", msg)

        # 4. _prepare_pipeline_env does not scrub parent dir when worker is in non-'core' temp dir
        fake_temp_root = os.path.join(self.tmpdir, "non_core_parent")
        fake_worker_dir = os.path.join(fake_temp_root, "pipeline_worker_script_xyz")
        os.makedirs(fake_worker_dir, exist_ok=True)
        temp_worker_path = os.path.join(fake_worker_dir, "pipeline_worker.py")
        shutil.copy2(pipeline_worker.__file__, temp_worker_path)
        probe_code = (
            "import importlib.util, os, sys; "
            f"spec = importlib.util.spec_from_file_location('pw', {temp_worker_path!r}); "
            "pw = importlib.util.module_from_spec(spec); spec.loader.exec_module(pw); "
            f"sys.path.insert(0, {fake_temp_root!r}); "
            f"pw._prepare_pipeline_env({self.pipeline_dir!r}); "
            f"assert any(os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath({fake_temp_root!r})) for p in sys.path if p); "
            "print('TEMP_GUARD_OK')"
        )
        proc = subprocess.run(
            [resolved, "-c", probe_code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            **_subprocess_kwargs(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("TEMP_GUARD_OK", proc.stdout)

    def test_09_post_detection_error_preserves_metadata_in_batch(self):
        real_run_worker = pipeline_bridge._run_worker

        def failing_dub_worker(mode, pipeline_dir, video_path, **kwargs):
            if mode == "translate_dub":
                raise RuntimeError("Simulated translate_dub failure")
            return real_run_worker(
                mode=mode,
                pipeline_dir=pipeline_dir,
                video_path=video_path,
                **kwargs,
            )

        with mock.patch("core.pipeline_bridge._run_worker", side_effect=failing_dub_worker):
            res = process_crawled_videos(
                [self.en_video, self.vi_video],
                enable_pipeline=True,
                output_dir=os.path.join(self.tmpdir, "post_err_out"),
                pipeline_dir=self.pipeline_dir,
            )

        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["action"], "error")
        self.assertEqual(res[0]["detected_language"], "en")
        self.assertFalse(res[0]["is_vietnamese"])
        self.assertTrue(res[0]["has_audio"])
        self.assertTrue(res[0]["has_speech"])
        self.assertTrue(res[0]["pipeline_triggered"])
        self.assertGreater(res[0]["confidence"], 0.4)
        self.assertIn("Simulated translate_dub failure", res[0]["error"])
        self.assertEqual(res[1]["action"], "kept_vietnamese")

    def test_10_translate_dub_worker_blocks_triple_cascade_and_respects_disable_flag(self):
        ffmpeg_dir = _resolve_ffmpeg_bin_dir()
        worker_path = os.path.abspath(pipeline_worker.__file__)
        out_dir = os.path.join(self.tmpdir, "cascade_out")
        os.makedirs(out_dir, exist_ok=True)

        probe_script = "\n".join(
            [
                "import importlib.util, json, os, sys, tempfile",
                f"spec = importlib.util.spec_from_file_location('pw', {worker_path!r})",
                "pw = importlib.util.module_from_spec(spec)",
                "spec.loader.exec_module(pw)",
                f"pw._prepare_pipeline_env({self.pipeline_dir!r}, ffmpeg_dir={ffmpeg_dir!r})",
                "import modes.translate_dub.translate_dub_pipeline as td",
                "td._analyse_audio_chunked = lambda *a, **kw: {",
                "    'analysis_version': 'local-v1',",
                "    'detected_language': 'en',",
                "    'segments': [{'start': 0.2, 'end': 1.8, 'original': 'Hello', 'translated': 'Xin chào'}],",
                "    'regions': [],",
                "}",
                "td._audit_overlays = lambda *a, **kw: []",
                "tts_calls = []",
                "def fake_bvt(*args, **kwargs):",
                "    provider = kwargs.get('tts_provider')",
                "    tts_calls.append(provider)",
                "    if provider == 'edge':",
                "        raise RuntimeError('Edge TTS failed (simulated)')",
                "    if provider == 'gemini':",
                "        raise RuntimeError('Google AI Studio TTS failed (simulated)')",
                "    raise RuntimeError(f'Unexpected provider {provider}')",
                "td._build_voice_timeline = fake_bvt",
                "os.environ['GEMINI_API_KEY'] = 'dummy-test-key'",
                "os.environ.pop('TUBECRAWLER_DISABLE_GEMINI_TTS_FALLBACK', None)",
                "with tempfile.TemporaryDirectory() as td1:",
                "    err_both = None",
                "    try:",
                f"        pw.translate_dub_worker({self.en_video!r}, output_dir={out_dir!r}, temp_dir=td1, tts_provider='edge')",
                "    except Exception as exc:",
                "        err_both = f'{type(exc).__name__}: {exc}'",
                "calls_both = list(tts_calls)",
                "restored_after_both = (td._build_voice_timeline is fake_bvt)",
                "tts_calls.clear()",
                "os.environ['TUBECRAWLER_DISABLE_GEMINI_TTS_FALLBACK'] = '1'",
                "with tempfile.TemporaryDirectory() as td2:",
                "    err_disabled = None",
                "    try:",
                f"        pw.translate_dub_worker({self.en_video!r}, output_dir={out_dir!r}, temp_dir=td2, tts_provider='edge')",
                "    except Exception as exc:",
                "        err_disabled = f'{type(exc).__name__}: {exc}'",
                "calls_disabled = list(tts_calls)",
                "restored_after_disabled = (td._build_voice_timeline is fake_bvt)",
                "print('CASCADE_JSON=' + json.dumps({",
                "    'calls_both': calls_both,",
                "    'err_both': err_both,",
                "    'restored_after_both': restored_after_both,",
                "    'calls_disabled': calls_disabled,",
                "    'err_disabled': err_disabled,",
                "    'restored_after_disabled': restored_after_disabled,",
                "}))",
            ]
        )
        proc = subprocess.run(
            [self.pipeline_python, "-c", probe_script],
            cwd=self.pipeline_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            **_subprocess_kwargs(),
        )
        self.assertEqual(proc.returncode, 0, f"{proc.stderr}\n{proc.stdout}")
        marker = [
            line for line in proc.stdout.splitlines() if line.startswith("CASCADE_JSON=")
        ]
        self.assertTrue(marker, f"Missing CASCADE_JSON in stdout:\n{proc.stdout}")
        data = json.loads(marker[-1].split("=", 1)[1])

        self.assertEqual(data["calls_both"], ["edge", "gemini"], f"data={data!r}")
        self.assertIsNotNone(data["err_both"])
        self.assertIn("Google AI Studio TTS failed (simulated)", data["err_both"])
        self.assertNotIn("Edge TTS failed (simulated)", data["err_both"])
        self.assertTrue(data["restored_after_both"])

        self.assertEqual(data["calls_disabled"], ["edge"], f"data={data!r}")
        self.assertIsNotNone(data["err_disabled"])
        self.assertIn("Edge TTS failed (simulated)", data["err_disabled"])
        self.assertTrue(data["restored_after_disabled"])

    def test_11_invalid_output_dir_makedirs_failure_preserves_detection_metadata(self):
        invalid_out_file = os.path.join(self.tmpdir, "not_a_directory.txt")
        with open(invalid_out_file, "w", encoding="utf-8") as f:
            f.write("occupies output_dir path")

        res = process_crawled_videos(
            [self.en_video, self.vi_video],
            enable_pipeline=True,
            output_dir=invalid_out_file,
            pipeline_dir=self.pipeline_dir,
        )

        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["action"], "error")
        self.assertEqual(res[0]["detected_language"], "en")
        self.assertFalse(res[0]["is_vietnamese"])
        self.assertTrue(res[0]["has_audio"])
        self.assertTrue(res[0]["has_speech"])
        self.assertGreater(res[0]["confidence"], 0.4)
        self.assertFalse(res[0]["pipeline_triggered"])
        self.assertEqual(res[1]["action"], "kept_vietnamese")


if __name__ == "__main__":
    unittest.main()
