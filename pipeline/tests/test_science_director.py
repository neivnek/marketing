import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from modes.science_explainer.director import validate_direction, build_directed_plan, audit_timeline, parse_director_json, request_json, review_science_story
from modes.science_explainer.models import ScienceExplainerInputs
from modes.science_explainer.research import ScienceSource
from modes.science_explainer.assets import candidate_matches, review_asset_frames, resolve_asset, VisualReviewUnavailable
from modes.science_explainer.visuals import validate_schematic


SOURCE = ScienceSource("S1", "Evidence", "https://example.org", "Short blue wavelengths scatter more strongly than long red wavelengths.", "test")


def shot(format="footage", weight=2):
    return {"format": format, "subject": "sky", "concept": "light passing through air", "purpose": "explain path",
            "action": "sun descending", "environment": "clear sky", "queries": ["sunset sky"], "required_terms": ["sky"],
            "weight": weight, "framing": "wide", "camera": "none"}


def payload():
    return {"groups": [{"unit_ids": [0], "evidence": [{"source_id": "S1", "quote": "blue wavelengths scatter more strongly than long red wavelengths", "certainty": "fact"}],
                        "shots": [shot(), shot("diagram", 4)]}]}


class ScienceDirectorTests(unittest.TestCase):
    def test_missing_comma_before_review_field_is_repaired_locally(self):
        raw = '{"corrections": []\n"unresolved": []}'
        self.assertEqual(parse_director_json(raw), {"corrections": [], "unresolved": []})

    def test_review_repairs_bad_quotes_and_rejects_empty_review(self):
        bad = '{"corrections":[{"original":"The "blue" light"}],"unresolved":[]}'
        with patch("core.gemini_pool.get_all_api_keys", return_value=[]), \
             patch("core.free_llm_pool.generate_content_with_free_llms", side_effect=[
                 SimpleNamespace(text=bad), SimpleNamespace(text='{}'),
                 SimpleNamespace(text='{"decisions":[{"unit_id":0,"status":"supported","evidence_ids":["S1:E0"],"reason":"Source supports scattering"}]}')]) as provider:
            script, review = review_science_story("Blue light scatters.", [SOURCE])
            self.assertEqual(script, "Blue light scatters.")
            self.assertEqual(review["corrections"], [])
            self.assertEqual(review["decisions"][0]["evidence"][0]["quote"], SOURCE.text)
            self.assertIn(json.dumps({"previous_invalid_response": bad}), provider.call_args_list[1].args[0])
            self.assertEqual(provider.call_count, 3)

    def test_review_never_applies_unsupported_correction(self):
        invalid = json.dumps({"decisions": [{"unit_id": 0, "status": "revise", "replacement": "Red never scatters.",
                    "evidence_ids": ["MADE_UP:E0"], "reason": "test"}]})
        with patch("core.gemini_pool.get_all_api_keys", return_value=[]), \
             patch("core.free_llm_pool.generate_content_with_free_llms", return_value=SimpleNamespace(text=invalid)) as provider:
            with self.assertRaises(ValueError):
                review_science_story("Blue light scatters.", [SOURCE])
            self.assertEqual(provider.call_count, 3)

    def test_control_characters_preserve_source_text(self):
        self.assertEqual(parse_director_json('{"quote":"first\nsecond\tthird"}'), {"quote": "first\nsecond\tthird"})

    def test_review_ids_resolve_originals_and_unicode_evidence_in_code(self):
        evidence = ScienceSource("S1", "Test", "", 'Mèo “có thể” xoay người.\nKhông phải lúc nào cũng an toàn.', "test")
        response = {"decisions": [{"unit_id": 0, "status": "revise", "evidence_ids": ["S1:E0"],
                    "reason": "Avoid absolute", "replacement": "Mèo có thể xoay người."}]}
        with patch("core.gemini_pool.get_all_api_keys", return_value=[]), \
             patch("core.free_llm_pool.generate_content_with_free_llms", return_value=SimpleNamespace(text=json.dumps(response))):
            result, review = review_science_story("Mèo luôn an toàn.", [evidence])
        self.assertEqual(result, "Mèo có thể xoay người.")
        self.assertEqual(review["corrections"][0]["original"], "Mèo luôn an toàn.")
        self.assertEqual(review["decisions"][0]["evidence"][0]["quote"], evidence.text)

    def test_unresolved_evidence_is_not_retried_as_json(self):
        response = {"decisions": [{"unit_id": 0, "status": "unresolved", "evidence_ids": [], "reason": "No source"}]}
        with patch("core.gemini_pool.get_all_api_keys", return_value=[]), \
             patch("core.free_llm_pool.generate_content_with_free_llms", return_value=SimpleNamespace(text=json.dumps(response))) as provider:
            with self.assertRaisesRegex(ValueError, "Nguồn chưa đủ"):
                review_science_story("A claim.", [SOURCE])
            self.assertEqual(provider.call_count, 1)

    def test_research_rejects_generic_article_despite_keyword_overlap(self):
        from modes.science_explainer.research import fetch_wikipedia_sources
        from unittest.mock import Mock
        response = Mock()
        response.json.return_value = {"query": {"pages": [
            {"title": "Reflex", "extract": "cat righting reflex is mentioned here. " * 15, "fullurl": "https://example.org/generic"},
            {"title": "Cat righting reflex", "extract": "cat righting reflex mechanism and observations. " * 15,
             "fullurl": "https://example.org/specific"}]}}
        with tempfile.TemporaryDirectory() as root, patch("modes.science_explainer.research.requests.get", return_value=response):
            sources = fetch_wikipedia_sources("cat righting reflex", "english", root)
            self.assertEqual([s.title for s in sources], ["Cat righting reflex"])

    def test_semantic_research_cache_prevents_repeated_llm_calls(self):
        from modes.science_explainer.research import collect_directed_sources
        inputs = ScienceExplainerInputs("A question")
        with tempfile.TemporaryDirectory() as root, \
             patch("modes.science_explainer.research.fetch_wikipedia_sources", return_value=[copy.deepcopy(SOURCE)]), \
             patch("modes.science_explainer.director.request_json", side_effect=[{"queries": ["specific phenomenon"]},
                 {"source_ids": ["S1"], "reason": "direct evidence"}]) as request:
            for _ in range(2):
                self.assertEqual(collect_directed_sources(inputs, root)[0].title, "Evidence")
            self.assertEqual(request.call_count, 2)

    def test_json_wrapper_and_ambiguous_or_truncated_outputs(self):
        self.assertEqual(parse_director_json('Here is the result:\n```json\n{"script":"Done."}\n```'), {"script": "Done."})
        self.assertEqual(parse_director_json('Here is the result:\n{"script":"Done."}\nFinished.'), {"script": "Done."})
        for raw in ('{"script":"one"}\n{"script":"two"}', '{"groups":[{"subject":"partial"}',
                    'Result: {"script":"one"}\n{"script":"two"}',
                    '```json\n{}\n```\n```json\n{}\n```'):
            with self.assertRaises(ValueError):
                parse_director_json(raw)

    def test_reasoning_only_is_not_returned_as_final_json(self):
        from core.free_llm_pool import _send_openai_compatible_request
        from unittest.mock import Mock
        response = Mock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": None, "reasoning_content": '{"draft":true}'}}]}
        with patch("core.free_llm_pool.requests.post", return_value=response):
            self.assertIsNone(_send_openai_compatible_request("unused", {}, "test", "test", "test"))

    def test_fallback_retains_provider_and_retry_skips_gemini(self):
        from core.gemini_pool import _try_free_llm_fallback
        invalid = SimpleNamespace(text='{"script":"one"}\n{"script":"two"}', provider="cloudflare", model="test")
        with patch("core.free_llm_pool.generate_content_with_free_llms", return_value=invalid):
            wrapped = _try_free_llm_fallback(["test"], {})
        self.assertEqual(wrapped.provider, "cloudflare")
        with patch("modes.science_explainer.director._GEMINI_COOLDOWN_UNTIL", 0), \
             patch("core.gemini_pool.get_all_api_keys", return_value=["test"]), \
             patch("core.gemini_pool.generate_content_with_pool", return_value=wrapped) as gemini, \
             patch("core.free_llm_pool.generate_content_with_free_llms", return_value=SimpleNamespace(text='{"script":"Done."}')) as fallback:
            self.assertEqual(request_json("write"), {"script": "Done."})
            self.assertEqual(gemini.call_count, 1)
            self.assertIn("Previous output was invalid", fallback.call_args.args[0])

    def test_missing_or_repeated_narration_is_rejected(self):
        for ids in ([1], [0, 0], []):
            p = payload()
            p["groups"][0]["unit_ids"] = ids
            with self.assertRaises(ValueError):
                validate_direction(p, ["One idea."], [SOURCE], True)

    def test_invented_evidence_rejected(self):
        p = payload()
        p["groups"][0]["evidence"][0]["quote"] = "A new study proves an entirely unsupported claim."
        with self.assertRaises(ValueError):
            validate_direction(p, ["One idea."], [SOURCE], True)

    def test_one_sentence_can_have_multiple_shots_and_domain_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as root, patch("modes.science_explainer.director.request_json", return_value=payload()):
            for domain in ("space", "human_body", "animals", "technology"):
                plan = build_directed_plan("One idea.", ScienceExplainerInputs("A topic", science_domain=domain, target_duration_sec=9), [SOURCE], None, root)
                self.assertEqual([b.visual_type for b in plan.beats], ["footage", "diagram"])
                self.assertEqual([b.duration for b in plan.beats], [3, 6])
                self.assertEqual(plan.beats[0].narration_span, plan.beats[1].narration_span)
                self.assertNotIn("ocean", plan.beats[0].queries[0])

    def test_unrelated_stock_is_rejected_even_when_query_matches(self):
        from modes.ai_content.models import VisualBeat
        beat = VisualBeat("b", "Narration", "sleep", "footage", ["sleep"], 0, 3, direction={"required_terms": ["sleep"]})
        self.assertFalse(candidate_matches(beat, {"title": "city panorama", "query": "sleep"}))
        self.assertTrue(candidate_matches(beat, {"title": "person in deep sleep"}))

    def test_unsafe_schematic_coordinates_rejected(self):
        p = {"objects": [{"shape": "line", "points": [[0, .3], [1, .6]], "color": "#ffffff"}] * 2}
        validate_schematic(p)
        p["objects"][0]["points"][0][0] = float("nan")
        with self.assertRaises(ValueError):
            validate_schematic(p)

    def test_director_cache_prevents_duplicate_api_usage(self):
        with tempfile.TemporaryDirectory() as root, patch("modes.science_explainer.director.request_json", return_value=payload()) as request:
            for _ in range(2):
                build_directed_plan("One idea.", ScienceExplainerInputs("Topic", target_duration_sec=9), [SOURCE], None, root)
            self.assertEqual(request.call_count, 1)

    def test_frame_review_cache_works_when_provider_is_unavailable(self):
        from modes.ai_content.models import VisualBeat
        beat = VisualBeat("b", "Narration", "sky", "footage", ["sky"], 0, 3)
        with tempfile.TemporaryDirectory() as folder, patch("core.gemini_pool.get_all_api_keys", return_value=[]):
            root = Path(folder)
            with self.assertRaises(VisualReviewUnavailable):
                review_asset_frames("unused.mp4", beat, root, {"id": "one"})
            key = hashlib.sha256(json.dumps(["one", beat.direction, 3, "frame-qa-v1"], sort_keys=True).encode()).hexdigest()[:24]
            review = {"usable": True, "method": "agent_manual_sampled_frame_review"}
            (root / f"vision_{key}.json").write_text(json.dumps(review), encoding="utf-8")
            self.assertEqual(review_asset_frames("unused.mp4", beat, root, {"id": "one"}), review)

    def test_vision_outage_does_not_try_more_candidates(self):
        from modes.ai_content.models import VisualBeat
        beat = VisualBeat("b", "Narration", "sky", "footage", ["sky"], 0, 3, direction={"required_terms": ["sky"]})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            assets = root / "science_assets"
            assets.mkdir()
            query = hashlib.sha256(json.dumps(beat.queries).encode()).hexdigest()[:20]
            (assets / f"search_{query}.json").write_text("[]")
            clip = root / "clip.mp4"
            clip.write_bytes(b"test asset")
            items = [{"id": str(i), "title": "sky", "media_kind": "video", "duration": 10,
                      "local_path": str(clip)} for i in range(3)]
            ranking = {"choices": [{"id": str(i), "score": .9} for i in range(3)]}
            with patch("modes.science_explainer.assets._local_candidates", return_value=items), \
                 patch("modes.science_explainer.assets.request_json", return_value=ranking), \
                 patch("modes.science_explainer.assets.review_asset_frames", side_effect=VisualReviewUnavailable("quota")) as review:
                with self.assertRaises(VisualReviewUnavailable):
                    resolve_asset(beat, folder, folder, set(), 1280, 720)
                self.assertEqual(review.call_count, 1)
