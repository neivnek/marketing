import unittest
import json
import tempfile
from pathlib import Path

from core.config import (
    resolve_translate_dub_subtitle_mode,
    resolve_translate_dub_timing_style,
)
from modes.translate_dub.translate_dub_pipeline import (
    _atempo_chain,
    _translation_chunk_windows,
    _stitch_translation_chunks,
    _normalise_segments,
    _group_gemini_tts_segments,
    _plan_natural_timeline,
    _parse_json,
    _select_regions,
    _merge_overlay_regions,
    _boxblur_radii,
    _same_language,
    _safe_spoken_end,
    _should_group_tts_segments,
    _enforce_same_language_translation,
    _make_analysis_proxy,
    _make_translation_audio_proxy,
)


class TranslateDubUnitTests(unittest.TestCase):
    def test_long_audio_windows_cover_the_complete_duration(self):
        windows = _translation_chunk_windows(487.3145, chunk_seconds=75, overlap=2)
        self.assertEqual(windows[0], (0.0, 75.0))
        self.assertAlmostEqual(windows[-1][1], 487.3145)
        self.assertTrue(all(
            current[0] < previous[1]
            for previous, current in zip(windows, windows[1:])
        ))

    def test_chunk_stitching_offsets_timestamps_and_removes_boundary_duplicate(self):
        stitched = _stitch_translation_chunks([
            {
                "start": 0.0, "end": 75.0,
                "segments": [
                    {"start": 70.0, "end": 74.0, "original": "Xin chào", "translated": "Xin chào"},
                ],
            },
            {
                "start": 73.0, "end": 148.0,
                "segments": [
                    {"start": 0.0, "end": 1.2, "original": "Xin chào!", "translated": "Xin chào!"},
                    {"start": 2.0, "end": 5.0, "original": "Câu tiếp theo", "translated": "Câu tiếp theo"},
                ],
            },
        ], 148.0)
        self.assertEqual(len(stitched), 2)
        self.assertEqual(stitched[0]["original"], "Xin chào")
        self.assertAlmostEqual(stitched[1]["start"], 75.0)

    def test_auto_subtitle_mode_hides_old_and_adds_translated_subtitles(self):
        self.assertEqual(
            resolve_translate_dub_subtitle_mode("auto_generate"),
            (True, True),
        )

    def test_hide_only_subtitle_mode_never_adds_new_subtitles(self):
        self.assertEqual(
            resolve_translate_dub_subtitle_mode("hide_only"),
            (True, False),
        )

    def test_dubbing_only_subtitle_mode_does_not_touch_subtitles(self):
        self.assertEqual(
            resolve_translate_dub_subtitle_mode("dubbing_only"),
            (False, False),
        )

    def test_dubbing_only_always_uses_precise_dialogue_timing(self):
        self.assertEqual(
            resolve_translate_dub_timing_style("dubbing_only", "natural"),
            "precise",
        )
        self.assertFalse(
            _should_group_tts_segments("gemini", "precise", force_dialogue_sync=True)
        )

    def test_other_subtitle_modes_keep_selected_timing_style(self):
        self.assertEqual(
            resolve_translate_dub_timing_style("auto_generate", "natural"),
            "natural",
        )

    def test_unknown_subtitle_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_translate_dub_subtitle_mode("unexpected")

    def test_parses_fenced_json(self):
        data = _parse_json('```json\n{"segments": [{"start": 0, "end": 1}]}\n```')
        self.assertEqual(len(data["segments"]), 1)

    def test_repairs_missing_comma_between_objects(self):
        data = _parse_json(
            '{"detected_language":"en","segments":['
            '{"start":0,"end":1,"original":"a","translated":"A"}'
            '{"start":1,"end":2,"original":"b","translated":"B"}'
            '],"regions":[]}'
        )
        self.assertEqual(len(data["segments"]), 2)

    def test_salvages_complete_segments_from_truncated_tail(self):
        data = _parse_json(
            '{"detected_language":"zh","segments":['
            '{"start":0,"end":1,"original":"a","translated":"A"},'
            '{"start":1,"end":2,"original":"b","translated":"B"},'
            '{"start":2,"end":3,"original":"broken'
        )
        self.assertEqual(len(data["segments"]), 2)
        self.assertEqual(data["detected_language"], "zh")

    def test_segments_are_sorted_and_non_overlapping(self):
        segments = _normalise_segments([
            {"start": 2, "end": 4, "translated": "hai"},
            {"start": 0, "end": 3, "translated": "một"},
        ], 5)
        self.assertEqual(segments[0]["translated"], "một")
        self.assertLessEqual(segments[0]["end"], segments[1]["start"])

    def test_overlong_ai_timeline_is_scaled_instead_of_collapsed_at_end(self):
        segments = _normalise_segments([
            {"start": 0, "end": 5, "translated": "một"},
            {"start": 100, "end": 110, "translated": "hai"},
            {"start": 225, "end": 233.5, "translated": "ba"},
        ], 193.908)
        self.assertAlmostEqual(segments[-1]["end"], 193.908, places=3)
        self.assertLess(segments[-1]["start"], 190)
        self.assertLessEqual(segments[-2]["end"], segments[-1]["start"])

    def test_gemini_tts_groups_many_short_cues_into_fewer_requests(self):
        segments = [
            {"start": i * 2.0, "end": i * 2.0 + 1.5,
             "original": str(i), "translated": f"Câu số {i}."}
            for i in range(30)
        ]
        groups = _group_gemini_tts_segments(segments, max_chars=200, max_span=12)
        self.assertLess(len(groups), len(segments) // 2)
        self.assertEqual(groups[0]["start"], segments[0]["start"])
        self.assertEqual(groups[-1]["end"], segments[-1]["end"])
        self.assertIn("Câu số 0.", groups[0]["translated"])

    def test_natural_timeline_preserves_source_gaps(self):
        segments = [
            {"start": 0.0, "end": 2.0},
            {"start": 5.0, "end": 7.0},
            {"start": 10.0, "end": 12.0},
        ]
        ratio, planned = _plan_natural_timeline(segments, [1.5, 1.5, 1.5], 12.0)
        self.assertEqual(ratio, 1.0)
        self.assertEqual(planned[1][0], 5.0)
        self.assertEqual(planned[2][0], 10.0)

    def test_natural_timeline_uses_one_stable_ratio_only_when_overflowing(self):
        segments = [{"start": 0.0, "end": 1.0}, {"start": 1.0, "end": 2.0}]
        ratio, planned = _plan_natural_timeline(segments, [1.5, 1.5], 2.0)
        self.assertGreater(ratio, 1.0)
        self.assertLessEqual(planned[-1][1], 2.01)

    def test_word_boundary_trim_keeps_safe_tail_after_final_phoneme(self):
        with tempfile.TemporaryDirectory() as folder:
            audio = Path(folder) / "voice.mp3"
            audio.with_suffix(".words.json").write_text(json.dumps([
                {"type": "WordBoundary", "end": 1.72},
                {"type": "SentenceBoundary", "end": 1.80},
            ]), encoding="utf-8")
            self.assertAlmostEqual(_safe_spoken_end(audio, 2.5), 2.08)

    def test_no_subtitle_fallback_when_audit_detects_none(self):
        regions = _select_regions([], 10, 1080, 1920, True, True)
        self.assertEqual(regions, [])

    def test_detected_subtitle_region_uses_padded_caption_box_not_full_width(self):
        regions = _select_regions([
            {"kind": "subtitle", "x": 250, "y": 850, "w": 500, "h": 80,
             "start": 0, "end": 10}
        ], 10, 888, 576, True, True)
        region = regions[0]
        self.assertLess(region["x"], round(250 * 888 / 1000))
        self.assertGreater(region["w"], round(500 * 888 / 1000))
        self.assertLess(region["w"], 888)
        self.assertLess(region["y"], round(850 * 576 / 1000))
        self.assertGreaterEqual(
            region["y"] + region["h"],
            round((850 + 80) * 576 / 1000),
        )
        self.assertGreaterEqual(region["h"], round(576 * .075))
        self.assertLessEqual(region["h"], round(576 * .11))

    def test_small_ai_subtitle_box_expands_upward_to_cover_missed_glyphs(self):
        regions = _select_regions([
            {"kind": "subtitle", "x": 222, "y": 925, "w": 556, "h": 50,
             "start": 0, "end": 193.5}
        ], 193.908, 1024, 576, True, True)
        region = regions[0]
        detected_top = round(925 * 576 / 1000)
        self.assertLess(region["y"], detected_top)
        self.assertGreaterEqual(region["h"], round(576 * .075))
        self.assertGreaterEqual(
            region["y"] + region["h"],
            round((925 + 50) * 576 / 1000),
        )

    def test_large_ai_subtitle_box_never_blurs_half_portrait_video(self):
        regions = _select_regions([
            {"kind": "subtitle", "x": 150, "y": 600, "w": 700, "h": 200,
             "start": 0, "end": 100}
        ], 100, 368, 654, True, True)
        region = regions[0]
        self.assertLessEqual(region["h"], round(654 * .11))
        self.assertGreater(region["w"], round(368 * .70))
        self.assertLess(region["w"], 368)

    def test_persistent_duplicate_subtitle_band_keeps_only_lowest_region(self):
        duration = 141.873991
        regions = _select_regions([
            {"kind": "subtitle", "x": 100, "y": 800, "w": 800, "h": 150,
             "start": 0, "end": 141.0},
            {"kind": "subtitle", "x": 150, "y": 760, "w": 700, "h": 60,
             "start": 0, "end": 141.874},
        ], duration, 720, 1280, True, True)
        subtitles = [r for r in regions if r["kind"] == "subtitle"]
        self.assertEqual(len(subtitles), 1)
        self.assertGreater(subtitles[0]["y"], 1000)
        self.assertEqual(subtitles[0]["end"], duration)

    def test_overlay_audit_merges_duplicate_boxes_but_keeps_logo_separate(self):
        regions = _merge_overlay_regions([
            {"kind": "subtitle", "x": 200, "y": 820, "w": 600, "h": 100,
             "start": 0, "end": 10, "confidence": .8},
            {"kind": "subtitle", "x": 210, "y": 825, "w": 590, "h": 105,
             "start": 9.5, "end": 20, "confidence": .9},
            {"kind": "logo", "x": 780, "y": 20, "w": 190, "h": 90,
             "start": 0, "end": 20, "confidence": .95},
        ])
        self.assertEqual(sum(r["kind"] == "subtitle" for r in regions), 1)
        self.assertEqual(sum(r["kind"] == "logo" for r in regions), 1)
        self.assertEqual(regions[0]["end"], 20)

    def test_atempo_chain_stays_in_ffmpeg_limits(self):
        chain = _atempo_chain(5.0)
        values = [float(item.split("=")[1]) for item in chain.split(",")]
        self.assertTrue(all(0.5 <= value <= 2.0 for value in values))

    def test_boxblur_radius_accounts_for_odd_yuv420_crop(self):
        luma, chroma = _boxblur_radii(368, 49)
        self.assertEqual(luma, 23)
        self.assertLess(luma, 48 // 2)
        self.assertLess(chroma, (48 // 2) // 2)

    def test_same_language_guard_replaces_wrong_english_translation(self):
        analysis = {
            "detected_language": "Vietnamese",
            "segments": [{"original": "Xin chào bạn", "translated": "Hello friend"}],
        }
        self.assertTrue(_same_language("Vietnamese", "vietnamese"))
        self.assertTrue(_enforce_same_language_translation(analysis, "vietnamese"))
        self.assertEqual(analysis["segments"][0]["translated"], "Xin chào bạn")

    def test_same_language_guard_does_not_block_real_translation(self):
        analysis = {
            "detected_language": "English",
            "segments": [{"original": "Hello", "translated": "Xin chào"}],
        }
        self.assertFalse(_enforce_same_language_translation(analysis, "vietnamese"))
        self.assertEqual(analysis["segments"][0]["translated"], "Xin chào")

    def test_large_video_proxy_is_reused_within_the_same_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "large.mp4"
            with source.open("wb") as handle:
                handle.truncate(19 * 1024 * 1024)
            proxy = root / "analysis_proxy.mp4"
            proxy.write_bytes(b"already encoded")
            self.assertEqual(_make_analysis_proxy(str(source), root, 240), str(proxy))

    def test_translation_audio_proxy_is_reused_within_the_same_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.mp4"
            source.write_bytes(b"video placeholder")
            proxy = root / "translation_audio.mp3"
            proxy.write_bytes(b"cached audio")
            self.assertEqual(_make_translation_audio_proxy(str(source), root), str(proxy))


if __name__ == "__main__":
    unittest.main()
