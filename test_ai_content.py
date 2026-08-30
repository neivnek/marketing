import unittest

from modes.ai_content.boring_risk import repair_high_risk_sections, validate_boring_risk
from modes.ai_content.models import ReferenceEditingProfile, RetentionPlan, VisualBeat
from modes.ai_content.planner import plan_retention
from modes.ai_content.renderer import _fit_timeline_to_audio, _font_for_language, _resolve_voice_and_rate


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


if __name__ == "__main__":
    unittest.main()
