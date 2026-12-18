import unittest

from core.subtitle_gen import CAPTION_PRESETS, _sentence_boundary_chunks
from core.broll_aggregator import _compact_search_query
from core.ffmpeg_utils import _escape_libass_path
from core.wikimedia_client import _license_is_reusable, _query_tokens
from modes.ai_content.content_engine import (_clamp_narration_to_word_budget,
                                             _deduplicate_narration_sentences)
from modes.ai_content.models import RetentionPlan, VisualBeat
from modes.ai_content.renderer import _resolution_for_output, _science_voice_segments
from modes.science_explainer.models import ScienceExplainerInputs
from modes.science_explainer.pipeline import validate_science_explainer_inputs
from modes.science_explainer.planner import (apply_science_visual_grammar,
                                             condense_science_beats, story_map)
from modes.science_explainer.research import (ScienceSource, _relevant_sources,
                                              _wikipedia_search_query,
                                              audit_science_claims)


class ScienceExplainerValidationTests(unittest.TestCase):
    def test_defaults_match_reference_style_without_paid_generation(self):
        inputs = ScienceExplainerInputs(topic="Why cats land on their feet")
        self.assertEqual(inputs.aspect_ratio, "16:9")
        self.assertEqual(inputs.caption_style, "science_yellow")
        self.assertTrue(inputs.strict_facts)
        self.assertTrue(inputs.background_music)
        self.assertEqual(inputs.music_volume, 0.10)

    def test_rejects_unknown_domain(self):
        inputs = ScienceExplainerInputs(topic="A real topic", science_domain="alchemy")
        with self.assertRaises(ValueError):
            validate_science_explainer_inputs(inputs)

    def test_rejects_music_that_can_overpower_narration(self):
        inputs = ScienceExplainerInputs(topic="A real topic", music_volume=0.5)
        with self.assertRaises(ValueError):
            validate_science_explainer_inputs(inputs)


class ScienceVisualGrammarTests(unittest.TestCase):
    def _plan(self):
        beats = [VisualBeat(
            beat_id=f"b{i}", narration_span=("It spans 35 metres." if i == 2 else "A visible mechanism changes the result."),
            semantic_subject="animal movement", visual_type="stock",
            queries=["generic"], start_sec=i * 5.0, duration=5.0,
        ) for i in range(12)]
        return RetentionPlan("giant animal", "scale", "explainer", "ai_research", "script", beats)

    def test_story_map_covers_the_full_duration(self):
        sections = story_map(120, "mystery_to_mechanism")
        self.assertEqual(sections[0]["start_sec"], 0)
        self.assertEqual(sections[-1]["end_sec"], 120)
        self.assertEqual(len(sections), 6)

    def test_visual_grammar_adds_diagrams_numbers_and_variety(self):
        plan = apply_science_visual_grammar(
            self._plan(), "animals", "scale_and_comparison", "Giant animal",
        )
        self.assertIn("diagram", {beat.visual_type for beat in plan.beats})
        self.assertIn("footage", {beat.visual_type for beat in plan.beats})
        self.assertEqual(plan.beats[2].text_emphasis, "35")
        self.assertEqual(plan.beats[2].retention_event.event_type, "number_reveal")
        self.assertEqual({beat.transition for beat in plan.beats}, {"hard_cut"})
        self.assertTrue(plan.metadata["science_story_map"])
        self.assertTrue(all(query.startswith("Giant animal") for query in plan.beats[0].queries))

    def test_reference_pacing_caps_network_asset_count(self):
        plan = self._plan()
        profile = type("Profile", (), {"average_shot_duration": 7.76})()
        condensed = condense_science_beats(plan, 40, profile)
        self.assertEqual(len(condensed.beats), 10)
        self.assertAlmostEqual(sum(beat.duration for beat in condensed.beats), 40, places=2)

    def test_runaway_llm_script_is_clamped_but_keeps_ending(self):
        text = " ".join(f"word{i}" for i in range(500)) + ". Final scientific takeaway remains clear."
        clipped, changed = _clamp_narration_to_word_budget(text, 120)
        self.assertTrue(changed)
        self.assertLessEqual(len(clipped.split()), 120)
        self.assertTrue(clipped.endswith("Final scientific takeaway remains clear."))

    def test_free_llm_sentence_loops_are_removed(self):
        text = "Muỗi tìm người bằng nhiều tín hiệu. Muỗi tìm người bằng nhiều tín hiệu. Nhiệt và CO2 cũng góp phần."
        cleaned, removed = _deduplicate_narration_sentences(text)
        self.assertEqual(removed, 1)
        self.assertEqual(cleaned.count("Muỗi tìm người"), 1)


class ScienceAuditAndRenderConfigTests(unittest.TestCase):
    def test_stock_query_uses_one_short_alternative(self):
        query = _compact_search_query([
            "Một câu tìm kiếm rất dài có nhiều từ không cần thiết cho kho video",
            "second alternative that must not be concatenated",
        ])
        self.assertLessEqual(len(query), 80)
        self.assertNotIn("second alternative", query)

    def test_claim_audit_links_overlapping_source(self):
        source = ScienceSource(
            "S1", "Cat righting reflex", "https://example.test/cat",
            "Cats use the righting reflex to orient their body during a fall. The spine bends and the legs rotate.",
            "test",
        )
        audit = audit_science_claims(
            "Cats use a righting reflex to orient their body during a fall.", [source],
        )
        self.assertEqual(audit["needs_human_review"], 0)
        self.assertEqual(audit["claims"][0]["source_ids"], ["S1"])

    def test_wikipedia_question_is_reduced_and_unrelated_result_rejected(self):
        topic = "Vì sao cùng ngồi một chỗ nhưng có người bị muỗi đốt liên tục, người khác lại không?"
        query = _wikipedia_search_query(topic)
        self.assertEqual(query, "muỗi đốt")
        unrelated = ScienceSource("S1", "Cá sấu tấn công", "", "Cá sấu săn mồi dưới nước.", "test")
        relevant = ScienceSource("S2", "Muỗi", "", "Muỗi cái hút máu và tìm vật chủ.", "test")
        self.assertEqual(_relevant_sources([unrelated, relevant], query), [relevant])

    def test_science_canvas_and_caption_preset_exist(self):
        self.assertEqual(_resolution_for_output("1080p", "16:9"), (1920, 1080))
        self.assertEqual(_resolution_for_output("720p", "1:1"), (720, 720))
        self.assertIn("science_yellow", CAPTION_PRESETS)
        self.assertEqual(CAPTION_PRESETS["science_yellow"]["PrimaryColour"], "&H00000000")

    def test_windows_drive_colon_is_escaped_for_libass_filter(self):
        escaped = _escape_libass_path(r"D:\ADS\pipeline\assets\fonts")
        self.assertIn(r"D\:/ADS/pipeline/assets/fonts", escaped)
        self.assertNotIn("D:/ADS", escaped)

    def test_sentence_timestamps_are_split_into_short_caption_cues(self):
        cues = _sentence_boundary_chunks([{
            "type": "SentenceBoundary",
            "text": "Một câu phụ đề dài cần được chia thành nhiều cụm ngắn dễ đọc.",
            "start": 1.0,
            "end": 5.0,
        }], max_words_per_cue=5)
        self.assertEqual(len(cues), 3)
        self.assertTrue(all(len(text.split()) <= 5 for _, _, text in cues))
        self.assertEqual(cues[0][0], 1.0)
        self.assertEqual(cues[-1][1], 5.0)

    def test_science_voice_segments_cover_target_duration(self):
        segments = _science_voice_segments(
            "Câu đầu rất ngắn. Câu thứ hai dài hơn một chút để giải thích.", 12.0,
        )
        self.assertEqual(segments[0]["start"], 0.0)
        self.assertEqual(segments[-1]["end"], 12.0)
        self.assertGreater(segments[1]["end"] - segments[1]["start"], segments[0]["end"])

    def test_wikimedia_license_filter_rejects_restricted_media(self):
        self.assertTrue(_license_is_reusable("CC BY-SA 4.0"))
        self.assertTrue(_license_is_reusable("Public domain"))
        self.assertFalse(_license_is_reusable("CC BY-NC 4.0", "NonCommercial"))
        self.assertFalse(_query_tokens("mosquito") & _query_tokens("human anatomy poster"))


if __name__ == "__main__":
    unittest.main()
