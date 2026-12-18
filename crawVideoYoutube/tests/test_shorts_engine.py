import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core import (  # noqa: E402
    YouTubeEngine,
    format_duration,
    format_views,
    get_ffmpeg_path,
    get_ffprobe_path,
    update_excel_summary,
)


def _run_ffmpeg_gen(ffmpeg_exe: str, args: list) -> None:
    kwargs = {}
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.run(
        [ffmpeg_exe, "-y", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        **kwargs,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr}")


class TestShortsEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir_obj = tempfile.TemporaryDirectory()
        cls.tmpdir = cls._tmpdir_obj.name
        cls.ffmpeg_exe = get_ffmpeg_path()

        cls.short_9_16 = os.path.join(cls.tmpdir, "short_9_16.mp4")
        cls.long_9_16 = os.path.join(cls.tmpdir, "long_9_16.mp4")
        cls.landscape_16_9 = os.path.join(cls.tmpdir, "landscape_16_9.mp4")
        cls.square_1_1 = os.path.join(cls.tmpdir, "square_1_1.mp4")
        cls.silent_9_16 = os.path.join(cls.tmpdir, "silent_9_16.mp4")
        cls.rotated_9_16 = os.path.join(cls.tmpdir, "rotated_9_16.mp4")

        _run_ffmpeg_gen(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "testsrc=duration=5:size=720x1280:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", cls.short_9_16,
            ],
        )
        _run_ffmpeg_gen(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "testsrc=duration=65:size=720x1280:rate=5",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=65",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", cls.long_9_16,
            ],
        )
        _run_ffmpeg_gen(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "testsrc=duration=10:size=1280x720:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", cls.landscape_16_9,
            ],
        )
        _run_ffmpeg_gen(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "testsrc=duration=10:size=720x720:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest", cls.square_1_1,
            ],
        )
        _run_ffmpeg_gen(
            cls.ffmpeg_exe,
            [
                "-f", "lavfi", "-i", "testsrc=duration=5:size=720x1280:rate=15",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-an", cls.silent_9_16,
            ],
        )
        # 1280x720 stream-copied with -90 Display Matrix rotation -> stored 1280x720, effective 720x1280 portrait
        _run_ffmpeg_gen(
            cls.ffmpeg_exe,
            [
                "-display_rotation:v:0", "-90",
                "-i", cls.landscape_16_9,
                "-c", "copy",
                cls.rotated_9_16,
            ],
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir_obj.cleanup()

    def test_core_package_exports(self):
        from core.youtube_engine import _is_vertical_9_16

        self.assertTrue(callable(get_ffmpeg_path))
        self.assertTrue(callable(get_ffprobe_path))
        self.assertEqual(format_duration(65), "01:05")
        self.assertEqual(format_views(1500), "1.5K views")
        self.assertTrue(callable(update_excel_summary))
        self.assertTrue(_is_vertical_9_16(720, 1280, 60.0004))
        self.assertFalse(_is_vertical_9_16(720, 1280, 60.5))

    def test_probe_video_file_real_media_cases(self):
        with tempfile.TemporaryDirectory() as work_dir:
            engine = YouTubeEngine(download_dir=work_dir)

            res_short = engine.probe_video_file(self.short_9_16)
            self.assertEqual(res_short["width"], 720)
            self.assertEqual(res_short["height"], 1280)
            self.assertGreaterEqual(res_short["duration"], 4.5)
            self.assertLessEqual(res_short["duration"], 5.5)
            self.assertAlmostEqual(res_short["aspect_ratio"], 9 / 16, delta=0.01)
            self.assertEqual(res_short["video_codec"], "h264")
            self.assertEqual(res_short["audio_codec"], "aac")
            self.assertTrue(res_short["has_audio"])
            self.assertTrue(res_short["is_vertical_9_16"])

            res_long = engine.probe_video_file(self.long_9_16)
            self.assertEqual(res_long["width"], 720)
            self.assertEqual(res_long["height"], 1280)
            self.assertGreater(res_long["duration"], 60.0)
            self.assertFalse(res_long["is_vertical_9_16"])

            res_land = engine.probe_video_file(self.landscape_16_9)
            self.assertEqual(res_land["width"], 1280)
            self.assertEqual(res_land["height"], 720)
            self.assertFalse(res_land["is_vertical_9_16"])

            res_square = engine.probe_video_file(self.square_1_1)
            self.assertEqual(res_square["width"], 720)
            self.assertEqual(res_square["height"], 720)
            self.assertFalse(res_square["is_vertical_9_16"])

            res_silent = engine.probe_video_file(self.silent_9_16)
            self.assertEqual(res_silent["width"], 720)
            self.assertEqual(res_silent["height"], 1280)
            self.assertFalse(res_silent["has_audio"])
            self.assertIsNone(res_silent["audio_codec"])
            self.assertTrue(res_silent["is_vertical_9_16"])

            # Verify rotated_9_16 actually stores 1280x720 coded frames with Display Matrix side data
            if engine.ffprobe_path:
                import json

                raw_probe = subprocess.run(
                    [
                        engine.ffprobe_path,
                        "-v", "quiet",
                        "-print_format", "json",
                        "-show_streams",
                        self.rotated_9_16,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                self.assertEqual(raw_probe.returncode, 0)
                v_streams = [
                    s for s in json.loads(raw_probe.stdout).get("streams", [])
                    if s.get("codec_type") == "video"
                ]
                self.assertEqual(len(v_streams), 1)
                self.assertEqual(v_streams[0]["width"], 1280)
                self.assertEqual(v_streams[0]["height"], 720)
                self.assertTrue(
                    any(
                        "display matrix" in str(sd.get("side_data_type") or "").lower()
                        for sd in (v_streams[0].get("side_data_list") or [])
                    )
                )

            res_rot = engine.probe_video_file(self.rotated_9_16)
            self.assertEqual(res_rot["width"], 720)
            self.assertEqual(res_rot["height"], 1280)
            self.assertTrue(res_rot["is_vertical_9_16"])

    def test_probe_video_file_missing_and_empty_and_ffmpeg_fallback(self):
        with tempfile.TemporaryDirectory() as work_dir:
            engine = YouTubeEngine(download_dir=work_dir)
            with self.assertRaises(FileNotFoundError):
                engine.probe_video_file(os.path.join(work_dir, "does_not_exist.mp4"))

            empty_file = os.path.join(work_dir, "empty.mp4")
            with open(empty_file, "wb"):
                pass
            with self.assertRaises(ValueError):
                engine.probe_video_file(empty_file)

            # Force ffmpeg -i fallback (exit code 1)
            engine.ffprobe_path = None
            res_short = engine.probe_video_file(self.short_9_16)
            self.assertEqual(res_short["width"], 720)
            self.assertEqual(res_short["height"], 1280)
            self.assertEqual(res_short["video_codec"], "h264")
            self.assertEqual(res_short["audio_codec"], "aac")
            self.assertTrue(res_short["has_audio"])
            self.assertTrue(res_short["is_vertical_9_16"])

            res_silent = engine.probe_video_file(self.silent_9_16)
            self.assertFalse(res_silent["has_audio"])
            self.assertIsNone(res_silent["audio_codec"])
            self.assertTrue(res_silent["is_vertical_9_16"])

            res_rot = engine.probe_video_file(self.rotated_9_16)
            self.assertEqual(res_rot["width"], 720)
            self.assertEqual(res_rot["height"], 1280)
            self.assertTrue(res_rot["is_vertical_9_16"])

    def test_search_shorts_strict_filtering_and_date_sort(self):
        flat_entries = [
            {"id": "short_new", "url": "https://www.youtube.com/shorts/short_new"},
            {"id": "short_old", "url": "https://www.youtube.com/shorts/short_old"},
            {"id": "land_short", "url": "https://www.youtube.com/shorts/land_short"},
            {"id": "sq_short", "url": "https://www.youtube.com/shorts/sq_short"},
            {"id": "long_vert", "url": "https://www.youtube.com/shorts/long_vert"},
        ]
        full_map = {
            "https://www.youtube.com/shorts/short_new": {
                "id": "short_new",
                "title": "New Vertical Short",
                "width": 720,
                "height": 1280,
                "duration": 30,
                "upload_date": "20260115",
                "view_count": 1000,
                "uploader": "Channel A",
                "language": "en",
            },
            "https://www.youtube.com/shorts/short_old": {
                "id": "short_old",
                "title": "Older Vertical Short",
                "width": 1080,
                "height": 1920,
                "duration": 45,
                "upload_date": "20251220",
                "view_count": 5000,
                "uploader": "Channel B",
                "language": "vi",
            },
            "https://www.youtube.com/shorts/land_short": {
                "id": "land_short",
                "title": "Landscape Short Duration",
                "width": 1280,
                "height": 720,
                "duration": 30,
                "upload_date": "20260201",
            },
            "https://www.youtube.com/shorts/sq_short": {
                "id": "sq_short",
                "title": "Square Video",
                "width": 720,
                "height": 720,
                "duration": 25,
                "upload_date": "20260201",
            },
            "https://www.youtube.com/shorts/long_vert": {
                "id": "long_vert",
                "title": "Long Vertical Video",
                "width": 1080,
                "height": 1920,
                "duration": 95,
                "upload_date": "20260201",
            },
        }

        def fake_extract_info(url, download=False):
            if "results?search_query=" in url:
                return {"entries": flat_entries}
            return full_map.get(url)

        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.__exit__.return_value = False
        mock_ydl.extract_info.side_effect = fake_extract_info

        with tempfile.TemporaryDirectory() as work_dir, patch(
            "core.youtube_engine.yt_dlp.YoutubeDL", return_value=mock_ydl
        ):
            engine = YouTubeEngine(download_dir=work_dir)
            results = engine.search("cooking", limit=5, video_type="shorts", sort_by="date")

        self.assertEqual([r["id"] for r in results], ["short_new", "short_old"])
        self.assertEqual(results[0]["upload_date"], "15/01/2026")
        self.assertEqual(results[1]["upload_date"], "20/12/2025")
        self.assertEqual(results[0]["width"], 720)
        self.assertEqual(results[0]["height"], 1280)
        self.assertAlmostEqual(results[0]["aspect_ratio"], 9 / 16, delta=0.01)
        self.assertTrue(results[0]["is_short"])
        self.assertEqual(results[0]["youtube_language"], "en")

    def test_search_shorts_innertube_gridshelf_fallback(self):
        innertube_resp = {
            "contents": {
                "twoColumnSearchResultsRenderer": {
                    "primaryContents": {
                        "sectionListRenderer": {
                            "contents": [
                                {
                                    "itemSectionRenderer": {
                                        "contents": [
                                            {
                                                "gridShelfViewModel": {
                                                    "contents": [
                                                        {
                                                            "shortsLockupViewModel": {
                                                                "onTap": {
                                                                    "innertubeCommand": {
                                                                        "reelWatchEndpoint": {
                                                                            "videoId": "grid_vid_1",
                                                                        }
                                                                    }
                                                                },
                                                                "overlayMetadata": {
                                                                    "primaryText": {
                                                                        "content": "Grid Short"
                                                                    }
                                                                },
                                                            }
                                                        }
                                                    ]
                                                }
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    }
                }
            }
        }
        mock_ie = MagicMock()
        mock_ie._download_ytcfg.return_value = {"cfg": True}
        mock_ie._extract_response.return_value = innertube_resp

        def fake_extract_info(url, download=False):
            if "results?search_query=" in url:
                return {"entries": []}
            if url == "https://www.youtube.com/shorts/grid_vid_1":
                return {
                    "id": "grid_vid_1",
                    "title": "Grid Short",
                    "width": 1080,
                    "height": 1920,
                    "duration": 18,
                    "upload_date": "20260301",
                }
            return None

        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.__exit__.return_value = False
        mock_ydl.extract_info.side_effect = fake_extract_info
        mock_ydl.get_info_extractor.return_value = mock_ie

        with tempfile.TemporaryDirectory() as work_dir, patch(
            "core.youtube_engine.yt_dlp.YoutubeDL", return_value=mock_ydl
        ):
            engine = YouTubeEngine(download_dir=work_dir)
            results = engine.search("cooking shorts", limit=1, video_type="shorts")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], "grid_vid_1")
        self.assertEqual(results[0]["width"], 1080)
        self.assertEqual(results[0]["height"], 1920)

    def test_search_shorts_fallback2_skips_non_numeric_duration(self):
        def fake_extract_info(url, download=False):
            if "results?search_query=" in url:
                return {"entries": []}
            if url.startswith("ytsearch"):
                return {
                    "entries": [
                        {
                            "id": "bad_dur_str",
                            "url": "https://www.youtube.com/watch?v=bad_dur_str",
                            "duration": "not_a_num",
                        },
                        {
                            "id": "valid_after_bad",
                            "url": "https://www.youtube.com/shorts/valid_after_bad",
                            "duration": 20,
                        },
                    ]
                }
            if url == "https://www.youtube.com/shorts/valid_after_bad":
                return {
                    "id": "valid_after_bad",
                    "title": "Valid After Bad Duration",
                    "width": 720,
                    "height": 1280,
                    "duration": 20,
                    "upload_date": "20260405",
                }
            return None

        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.__exit__.return_value = False
        mock_ydl.extract_info.side_effect = fake_extract_info
        mock_ydl.get_info_extractor.return_value = None

        with tempfile.TemporaryDirectory() as work_dir, patch(
            "core.youtube_engine.yt_dlp.YoutubeDL", return_value=mock_ydl
        ):
            engine = YouTubeEngine(download_dir=work_dir)
            results = engine.search("fallback test", limit=5, video_type="shorts")

        self.assertEqual([r["id"] for r in results], ["valid_after_bad"])
        self.assertEqual(results[0]["width"], 720)
        self.assertEqual(results[0]["height"], 1280)

    def test_search_all_and_standard_handles_missing_thumbnail_url(self):
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.__exit__.return_value = False
        mock_ydl.extract_info.return_value = {
            "entries": [
                {"id": "t1", "title": "T1", "duration": 120, "thumbnails": [{}]},
                {"id": "t2", "title": "T2", "duration": 150, "thumbnails": None},
                {"id": "t3", "title": "T3", "duration": 30, "thumbnails": ["invalid"]},
            ]
        }

        with tempfile.TemporaryDirectory() as work_dir, patch(
            "core.youtube_engine.yt_dlp.YoutubeDL", return_value=mock_ydl
        ):
            engine = YouTubeEngine(download_dir=work_dir)
            all_res = engine.search("thumb test", limit=5, video_type="all")
            std_res = engine.search("thumb test", limit=5, video_type="standard")

        self.assertEqual([r["id"] for r in all_res], ["t1", "t2", "t3"])
        self.assertEqual(all_res[0]["thumbnail"], "https://i.ytimg.com/vi/t1/hqdefault.jpg")
        self.assertEqual(all_res[1]["thumbnail"], "https://i.ytimg.com/vi/t2/hqdefault.jpg")
        self.assertEqual(all_res[2]["thumbnail"], "https://i.ytimg.com/vi/t3/hqdefault.jpg")
        self.assertEqual([r["id"] for r in std_res], ["t1", "t2"])

    def test_download_single_video_match_filter_and_audio_only_guard(self):
        with tempfile.TemporaryDirectory() as work_dir:
            engine = YouTubeEngine(download_dir=work_dir)

            with self.assertRaises(ValueError):
                engine.download_single_video(
                    {"id": "abc", "url": "https://www.youtube.com/shorts/abc"},
                    {"shorts_only": True, "quality": "audio_only"},
                )

            captured_opts = {}

            def fake_ydl_factory(opts):
                captured_opts.clear()
                captured_opts.update(opts)
                mock_ydl = MagicMock()
                mock_ydl.__enter__.return_value = mock_ydl
                mock_ydl.__exit__.return_value = False
                # Simulate process_video_result still returning info_dict even after match_filter rejection
                mock_ydl.extract_info.side_effect = (
                    lambda url, download=True: (
                        opts["match_filter"]({"width": 1280, "height": 720, "duration": 20}, incomplete=False)
                        or {"id": "land1", "title": "Land"}
                    )
                )
                return mock_ydl

            with patch("core.youtube_engine.yt_dlp.YoutubeDL", side_effect=fake_ydl_factory):
                with self.assertRaises(ValueError):
                    engine.download_single_video(
                        {"id": "land1", "url": "https://www.youtube.com/shorts/land1"},
                        {"shorts_only": True, "quality": "720p"},
                    )

            self.assertIn("[width<=720]", captured_opts["format"])
            self.assertIn("vcodec^=avc1", captured_opts["format"])
            self.assertIn("acodec^=mp4a", captured_opts["format"])

            mf = captured_opts["match_filter"]
            self.assertIsNone(mf({"width": 720, "height": 1280, "duration": 30}, incomplete=False))
            self.assertIsNotNone(mf({"width": 720, "height": 1280, "duration": 65}, incomplete=False))
            self.assertIsNotNone(mf({"width": 1280, "height": 720, "duration": 20}, incomplete=False))
            self.assertIsNotNone(mf({"width": 720, "height": 720, "duration": 20}, incomplete=False))

    def test_download_single_video_probe_accept_and_reject_cleanup_and_legacy_sig(self):
        with tempfile.TemporaryDirectory() as work_dir:
            engine = YouTubeEngine(download_dir=work_dir)
            valid_target = os.path.join(work_dir, "Valid Short [v1].mp4")

            def make_ydl_mock(src_fixture: str, target_path: str, info_overrides: dict):
                mock_ydl = MagicMock()
                mock_ydl.__enter__.return_value = mock_ydl
                mock_ydl.__exit__.return_value = False

                def fake_extract(url, download=True):
                    shutil.copy2(src_fixture, target_path)
                    return {
                        "id": "v1",
                        "title": "Test Short",
                        "uploader": "Creator",
                        "view_count": 200,
                        "duration": 5,
                        "upload_date": "20260401",
                        "webpage_url": url,
                        "requested_downloads": [{"filepath": target_path}],
                        **info_overrides,
                    }

                mock_ydl.extract_info.side_effect = fake_extract
                mock_ydl.prepare_filename.return_value = target_path
                return mock_ydl

            # 1. Valid 9:16 Short accepted & enriched
            ydl_ok = make_ydl_mock(self.short_9_16, valid_target, {"language": "en"})
            with patch("core.youtube_engine.yt_dlp.YoutubeDL", return_value=ydl_ok):
                res = engine.download_single_video(
                    {"id": "v1", "url": "https://www.youtube.com/shorts/v1"},
                    {"shorts_only": True},
                )
            self.assertTrue(os.path.exists(res["file_path"]))
            self.assertEqual(res["width"], 720)
            self.assertEqual(res["height"], 1280)
            self.assertAlmostEqual(res["aspect_ratio"], 9 / 16, delta=0.01)
            self.assertTrue(res["has_audio"])
            self.assertEqual(res["video_codec"], "h264")
            self.assertEqual(res["audio_codec"], "aac")
            self.assertTrue(res["is_vertical_9_16"])
            self.assertEqual(res["youtube_language"], "en")

            # 2. Non-conforming 16:9 file deleted + ValueError raised
            bad_land = os.path.join(work_dir, "Bad Land [b1].mp4")
            ydl_bad_land = make_ydl_mock(self.landscape_16_9, bad_land, {})
            with patch("core.youtube_engine.yt_dlp.YoutubeDL", return_value=ydl_bad_land):
                with self.assertRaises(ValueError):
                    engine.download_single_video(
                        {"id": "b1", "url": "https://www.youtube.com/shorts/b1"},
                        {"shorts_only": True},
                    )
            self.assertFalse(os.path.exists(bad_land))

            # 3. Non-conforming >60s 9:16 file deleted + ValueError raised
            bad_long = os.path.join(work_dir, "Bad Long [b2].mp4")
            ydl_bad_long = make_ydl_mock(self.long_9_16, bad_long, {})
            with patch("core.youtube_engine.yt_dlp.YoutubeDL", return_value=ydl_bad_long):
                with self.assertRaises(ValueError):
                    engine.download_single_video(
                        {"id": "b2", "url": "https://www.youtube.com/shorts/b2"},
                        {"shorts_only": True},
                    )
            self.assertFalse(os.path.exists(bad_long))

            # 4. Legacy app.py keyword signature compatibility + progress_hook invocation
            legacy_target = os.path.join(work_dir, "Legacy [l1].mp4")
            hook_calls = []

            def fake_ydl_legacy_factory(opts):
                mock_ydl = MagicMock()
                mock_ydl.__enter__.return_value = mock_ydl
                mock_ydl.__exit__.return_value = False

                def fake_extract(url, download=True):
                    for h in opts.get("progress_hooks") or []:
                        h({
                            "status": "downloading",
                            "downloaded_bytes": 512,
                            "total_bytes": 1024,
                            "speed": 2048,
                            "eta": 2,
                            "filename": legacy_target,
                        })
                    shutil.copy2(self.landscape_16_9, legacy_target)
                    return {
                        "id": "l1",
                        "title": "Legacy Video",
                        "uploader": "Creator",
                        "view_count": 200,
                        "duration": 10,
                        "upload_date": "20260401",
                        "webpage_url": url,
                        "requested_downloads": [{"filepath": legacy_target}],
                    }

                mock_ydl.extract_info.side_effect = fake_extract
                mock_ydl.prepare_filename.return_value = legacy_target
                return mock_ydl

            with patch("core.youtube_engine.yt_dlp.YoutubeDL", side_effect=fake_ydl_legacy_factory):
                legacy_res = engine.download_single_video(
                    video_url="https://www.youtube.com/watch?v=l1",
                    quality="720p",
                    download_subtitles=False,
                    save_metadata=False,
                    progress_hook=hook_calls.append,
                )
            self.assertEqual(legacy_res["file_path"], legacy_target)
            self.assertEqual(legacy_res["width"], 1280)
            self.assertEqual(legacy_res["height"], 720)
            self.assertEqual(len(hook_calls), 1)
            self.assertEqual(hook_calls[0]["status"], "downloading")
            self.assertEqual(hook_calls[0]["percent"], 50.0)
            self.assertEqual(hook_calls[0]["filename"], os.path.basename(legacy_target))

    def test_download_single_video_defers_none_metadata_to_probe_and_rejects_partial_invalid(self):
        with tempfile.TemporaryDirectory() as work_dir:
            engine = YouTubeEngine(download_dir=work_dir)
            captured_opts = {}

            def make_generic_ydl(src_fixture: str, target_path: str):
                def factory(opts):
                    captured_opts.clear()
                    captured_opts.update(opts)
                    mock_ydl = MagicMock()
                    mock_ydl.__enter__.return_value = mock_ydl
                    mock_ydl.__exit__.return_value = False

                    def fake_extract(url, download=True):
                        # Direct .mp4 generic extractor yields None dims/duration pre-download
                        info = {
                            "id": "direct_mp4",
                            "title": "Direct MP4",
                            "webpage_url": url,
                            "width": None,
                            "height": None,
                            "duration": None,
                        }
                        rej = opts["match_filter"](info, incomplete=False)
                        if rej:
                            raise yt_dlp.utils.RejectedVideoReached(rej)
                        shutil.copy2(src_fixture, target_path)
                        info["requested_downloads"] = [{"filepath": target_path}]
                        return info

                    mock_ydl.extract_info.side_effect = fake_extract
                    mock_ydl.prepare_filename.return_value = target_path
                    return mock_ydl

                return factory

            # 1. Valid 9:16 direct MP4 with None metadata passes match_filter & probe_video_file
            ok_target = os.path.join(work_dir, "Direct OK [ok].mp4")
            with patch("core.youtube_engine.yt_dlp.YoutubeDL", side_effect=make_generic_ydl(self.short_9_16, ok_target)):
                res = engine.download_single_video(
                    {"id": "ok", "url": "http://127.0.0.1:57260/short_9_16.mp4"},
                    {"shorts_only": True},
                )
            self.assertTrue(os.path.exists(ok_target))
            self.assertTrue(res["is_vertical_9_16"])
            self.assertEqual(res["width"], 720)
            self.assertEqual(res["height"], 1280)

            mf = captured_opts["match_filter"]
            self.assertIsNone(mf({}, incomplete=False))
            self.assertIsNone(mf({"width": None, "height": None, "duration": None}, incomplete=False))
            self.assertIsNone(mf({"width": 720, "height": 1280}, incomplete=False))
            self.assertIsNotNone(mf({"duration": 90}, incomplete=False))
            self.assertIsNotNone(mf({"duration": -5}, incomplete=False))
            self.assertIsNotNone(mf({"width": 1280, "height": 720}, incomplete=False))

            # 2. Landscape 16:9 direct MP4 with None metadata is downloaded, rejected by probe_video_file, and deleted
            bad_target = os.path.join(work_dir, "Direct Bad [bad].mp4")
            with patch("core.youtube_engine.yt_dlp.YoutubeDL", side_effect=make_generic_ydl(self.landscape_16_9, bad_target)):
                with self.assertRaises(ValueError):
                    engine.download_single_video(
                        {"id": "bad", "url": "http://127.0.0.1:57260/landscape_16_9.mp4"},
                        {"shorts_only": True},
                    )
            self.assertFalse(os.path.exists(bad_target))


if __name__ == "__main__":
    unittest.main()
