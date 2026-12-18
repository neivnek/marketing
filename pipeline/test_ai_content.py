import unittest
import tempfile
from pathlib import Path

from modes.ai_content.asset_ranker import score_asset_candidate
from modes.ai_content.boring_risk import (calculate_retention_scores,
                                          repair_high_risk_sections,
                                          validate_boring_risk)
from modes.ai_content.hook_engine import score_hook, strengthen_hook
from modes.ai_content.graphic_engine import render_semantic_graphic
from modes.ai_content.models import AIContentInputs, ReferenceEditingProfile, RetentionPlan, VisualBeat
from modes.ai_content.pipeline import validate_ai_content_inputs
from modes.ai_content.planner import apply_visual_search_anchor, plan_retention
from modes.ai_content.storyboard import (build_visual_storyboard,
                                          stock_subject_query,
                                          strict_subject_terms)
from core.broll_aggregator import _processed_asset_key
from modes.ai_content.renderer import (_align_timeline_to_audio, _caption_config,
                                       _fit_timeline_to_audio,
                                       _font_for_language,
                                       _resolve_voice_and_rate)


SCRIPT = (
    "At 1:23 in the morning, a routine safety test began at Chernobyl. "
    "Engineers wanted to know whether the turbines could power the cooling system. "
    "But there was one problem. The reactor had already entered an unstable state."
)


class RetentionPlannerTests(unittest.TestCase):
    def test_one_sentence_can_create_multiple_visual_beats(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        spans = [b.narration_span for b in plan.beats]
        self.assertLess(len(set(spans)), len(spans))
        self.assertGreaterEqual(len(plan.beats), 6)
        self.assertGreaterEqual(len({b.visual_type for b in plan.beats}), 4)

    def test_durations_are_not_robotically_identical(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        self.assertGreater(len({round(b.duration, 1) for b in plan.beats}), 3)

    def test_reference_is_style_not_factual_source_by_contract(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        self.assertEqual(plan.source_mode, "existing_script")

    def test_reference_transition_is_applied_to_every_beat(self):
        profile = ReferenceEditingProfile(transition_distribution={"hard_cut": .2, "dissolve": .8})
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60, profile)
        self.assertEqual({beat.transition for beat in plan.beats}, {"dissolve"})

    def test_visual_beats_expose_editor_decisions(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        self.assertTrue(all(beat.semantic_intent for beat in plan.beats))
        self.assertTrue(all(beat.visual_function in {
            "show", "explain", "compare", "emphasize", "surprise", "transition",
        } for beat in plan.beats))
        self.assertTrue(all(0 <= beat.visual_density <= 1 for beat in plan.beats))
        self.assertTrue(all(len(beat.queries) >= 2 for beat in plan.beats))

    def test_style_changes_pacing_without_fixed_three_second_cuts(self):
        fast = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60, editing_style="fast")
        cinematic = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60, editing_style="cinematic")
        self.assertLess(sum(b.duration for b in fast.beats[:4]), sum(b.duration for b in cinematic.beats[:4]))
        self.assertGreater(len({round(b.duration, 1) for b in fast.beats}), 2)

    def test_search_anchor_binds_every_visual_query(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        apply_visual_search_anchor(plan, "Chernobyl disaster")
        self.assertTrue(all(q.startswith("Chernobyl disaster") for b in plan.beats for q in b.queries))

    def test_one_sentence_has_visual_progression_and_unique_primary_queries(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        first_span = plan.beats[0].narration_span
        same_sentence = [beat for beat in plan.beats if beat.narration_span == first_span]
        self.assertGreaterEqual(len({beat.visual_type for beat in same_sentence}), 3)
        self.assertEqual(len({beat.queries[0] for beat in same_sentence}), len(same_sentence))


class ReferenceRenderTests(unittest.TestCase):
    def test_voice_gender_and_rate_follow_reference_when_voice_is_auto(self):
        profile = ReferenceEditingProfile(narrator_gender="male", speech_rate_wpm=160)
        voice, rate = _resolve_voice_and_rate("", "+0%", "vietnamese", profile, True)
        self.assertEqual(voice, "vi-VN-NamMinhNeural")
        self.assertEqual(rate, "+10%")

    def test_visual_timeline_ends_exactly_with_continuous_audio(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        _fit_timeline_to_audio(plan, 17.25)
        self.assertAlmostEqual(plan.beats[-1].end_sec, 17.25, places=2)
        self.assertAlmostEqual(sum(beat.duration for beat in plan.beats), 17.25, places=2)

    def test_semantic_beats_follow_real_audio_group_timestamps(self):
        plan = plan_retention(SCRIPT, "Chernobyl", "mistakes", "history", "existing_script", 60)
        events = [
            {"text": "first spoken group", "start": 0.0, "end": 4.0},
            {"text": "second spoken group has more words", "start": 4.0, "end": 11.0},
        ]
        _align_timeline_to_audio(plan, 11.0, events)
        self.assertAlmostEqual(plan.beats[-1].end_sec, 11.0, places=2)
        self.assertEqual(plan.metadata["timeline_basis"], "audio_group_timestamps+semantic_beats")

    def test_vietnamese_uses_latin_font_instead_of_khmer_font(self):
        font_name, font_path = _font_for_language("vietnamese")
        self.assertEqual(font_name, "Noto Sans")
        self.assertTrue(font_path.endswith("NotoSans-Bold.ttf"))


class BoringRiskTests(unittest.TestCase):
    def _bad_plan(self):
        beats = [VisualBeat(
            beat_id=f"b{i}", narration_span="generic narration", semantic_subject="subject",
            visual_type="stock", queries=["generic"], start_sec=i * 2.5, duration=2.5,
            asset_id="same.mp4" if i < 3 else "", generic_match=True,
        ) for i in range(12)]
        return RetentionPlan("topic", "angle", "history", "existing_script", "script", beats)

    def test_validator_detects_structured_risks(self):
        risks = validate_boring_risk(self._bad_plan())
        names = {r.risk for r in risks}
        self.assertIn("REPEATED_ASSET", names)
        self.assertIn("TOO_MANY_CONSECUTIVE_STOCK_CLIPS", names)
        self.assertIn("LOW_VISUAL_VARIETY", names)
        self.assertIn("IDENTICAL_SHOT_DURATION_PATTERN", names)
        self.assertIn("LONG_MONOLOGUE_WITHOUT_RETENTION_EVENT", names)

    def test_repair_is_local_and_preserves_beat_ids(self):
        plan = self._bad_plan()
        before = [b.beat_id for b in plan.beats]
        repaired = repair_high_risk_sections(plan)
        self.assertEqual(before, [b.beat_id for b in repaired.beats])
        self.assertEqual(repaired.revision_count, 1)
        self.assertTrue(repaired.metadata["repaired_beat_ids"])
        self.assertTrue(any(b.visual_type != "stock" for b in repaired.beats))

    def test_retention_score_is_written_for_each_window_and_beat(self):
        plan = self._bad_plan()
        windows = calculate_retention_scores(plan)
        self.assertTrue(windows)
        self.assertIn("average_retention_score", plan.metadata)
        self.assertTrue(all(0 <= beat.retention_score <= 1 for beat in plan.beats))


class GeneralEditorContractTests(unittest.TestCase):
    def test_defaults_are_free_and_platform_aware(self):
        inputs = AIContentInputs(topic="A useful topic")
        self.assertTrue(inputs.free_only_llm)
        self.assertTrue(inputs.background_music)
        self.assertEqual(inputs.platform, "youtube")

    def test_validation_rejects_invalid_platform_and_music(self):
        with self.assertRaises(ValueError):
            validate_ai_content_inputs(AIContentInputs(topic="Topic", platform="pager"))
        with self.assertRaises(ValueError):
            validate_ai_content_inputs(AIContentInputs(topic="Topic", music_volume=.8))

    def test_hook_engine_removes_greeting_without_inventing_a_fact(self):
        script = "Xin chào các bạn. Đây là câu chuyện về một cửa hàng nhỏ."
        improved = strengthen_hook(script, "một cửa hàng nhỏ", "vietnamese")
        self.assertNotIn("Xin chào", improved)
        self.assertIn("?", improved.split(".")[0])
        self.assertGreater(score_hook(improved)["score"], score_hook(script)["score"])

    def test_asset_ranker_penalizes_duplicate_asset(self):
        beat = VisualBeat("b1", "city blackout", "city blackout", "footage", ["city blackout"], 0, 2)
        candidate = {"id": "clip-1", "title": "City blackout at night", "media_kind": "video",
                     "width": 1920, "height": 1080}
        fresh, _ = score_asset_candidate(beat, candidate)
        duplicate, components = score_asset_candidate(beat, candidate, ["clip-1"], [])
        self.assertGreater(fresh, duplicate)
        self.assertGreater(components["duplicate_penalty"], 0)

    def test_local_graphic_engine_creates_real_visual_asset(self):
        beat = VisualBeat(
            "b1", "expanded to 30 countries", "global expansion", "map",
            ["global retail expansion map"], 0, 2,
            visual_function="explain", text_emphasis="30",
        )
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "map.png"
            font = str(Path(__file__).parent / "assets" / "fonts" / "NotoSans-Bold.ttf")
            render_semantic_graphic(beat, str(output), 640, 360, font)
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 10_000)

    def test_broll_cache_key_preserves_query_variants(self):
        source = "same_source.mp4"
        self.assertNotEqual(
            _processed_asset_key(source, "wide context retail expansion"),
            _processed_asset_key(source, "close up detail retail expansion"),
        )

    def test_documentary_reference_builds_visual_arcs_before_search(self):
        draft = plan_retention(
            SCRIPT, "Chernobyl reactor", "how it failed", "documentary",
            "existing_script", 60, editing_style="documentary_explainer_reference",
        )
        before = len(draft.beats)
        plan = build_visual_storyboard(
            draft, "Chernobyl reactor", "documentary_explainer_reference", "Chernobyl reactor",
        )
        self.assertLess(len(plan.beats), before)
        self.assertTrue(plan.metadata["storyboard_before_asset_search"])
        self.assertEqual(plan.metadata["retention_metric"], "meaningful_visual_events")
        self.assertTrue(all(beat.arc_id and beat.visual_question and beat.visual_answer for beat in plan.beats))
        self.assertGreaterEqual(len({beat.shot_scale for beat in plan.beats}), 2)
        self.assertEqual(plan.beats[0].shot_scale, "wide")
        self.assertEqual(plan.beats[-1].shot_scale, "wide")
        self.assertTrue(all(len(beat.internal_events) >= 2 for beat in plan.beats))
        self.assertTrue(all("Chernobyl reactor" in beat.queries[0] for beat in plan.beats))

    def test_reference_stock_query_locks_the_entity_not_narration_fragments(self):
        query = stock_subject_query("blue whale heart circulation", "establish", "wide")
        self.assertEqual(strict_subject_terms("blue whale heart circulation"), ["whale"])
        self.assertIn("blue whale", query)
        self.assertNotIn("circulation", query)
        self.assertIn("underwater", query)
        self.assertIn(
            "aerial",
            stock_subject_query("blue whale heart circulation", "consequence", "wide"),
        )

    def test_progressive_long_scene_is_not_treated_as_dead_visual(self):
        beat = VisualBeat(
            "b1", "mechanism unfolds", "heart circulation", "diagram", ["heart circulation"],
            0, 6.5, internal_events=[
                {"time": 0, "event": "subject_context"},
                {"time": 1.5, "event": "camera_push"},
                {"time": 3.0, "event": "cross_section_reveal"},
                {"time": 5.0, "event": "flow_animation"},
            ],
        )
        plan = RetentionPlan("heart", "", "documentary", "existing_script", "script", [beat])
        risks = {item.risk for item in validate_boring_risk(plan)}
        self.assertNotIn("SAME_VISUAL_TOO_LONG", risks)
        self.assertNotIn("LONG_SHOT_WITHOUT_INTERNAL_PROGRESSION", risks)

    def test_graphic_internal_stages_reveal_new_information(self):
        beat = VisualBeat(
            "b1", "growth reaches 80 percent", "growth", "chart", ["growth chart"], 0, 6,
            visual_function="explain", visual_role="data", representation="data_animation",
            text_emphasis="80%", internal_events=[
                {"time": 0, "event": "axis_appears"},
                {"time": 2, "event": "curve_grows"},
                {"time": 4, "event": "number_updates"},
            ],
        )
        with tempfile.TemporaryDirectory() as directory:
            early = Path(directory) / "early.png"
            final = Path(directory) / "final.png"
            font = str(Path(__file__).parent / "assets" / "fonts" / "NotoSans-Bold.ttf")
            render_semantic_graphic(beat, str(early), 640, 360, font, progress=.2)
            render_semantic_graphic(beat, str(final), 640, 360, font, progress=1.0)
            self.assertNotEqual(early.read_bytes(), final.read_bytes())

    def test_portrait_reference_caption_uses_platform_safe_zone(self):
        landscape = _caption_config(None, "science_yellow", 1080, 1920)
        portrait = _caption_config(None, "science_yellow", 1920, 1080)
        self.assertGreater(portrait["margin_v"], landscape["margin_v"])


if __name__ == "__main__":
    unittest.main()
