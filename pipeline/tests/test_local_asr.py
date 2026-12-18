import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from modes.translate_dub.local_asr import _cached, _translate, analyse_local, untranslated_script, repair_cached_translations, _transcribe_with_memory_fallback


class LocalAsrTests(unittest.TestCase):
    def test_memory_failure_loads_smaller_model_and_records_actual_model(self):
        model = unittest.mock.Mock()
        model.transcribe.return_value = (iter([SimpleNamespace(start=0, end=1, text="hello")]), SimpleNamespace(language="en"))
        factory = unittest.mock.Mock(side_effect=[RuntimeError("mkl_malloc: failed to allocate memory"), model])
        result = _transcribe_with_memory_fallback(factory, "small", "unused", None)
        self.assertEqual([c.args[0] for c in factory.call_args_list], ["small", "base"])
        self.assertEqual(result["asr_model"], "base")
        self.assertEqual(factory.call_args.kwargs["num_workers"], 1)

    def test_all_memory_failures_stop_after_tiny(self):
        factory = unittest.mock.Mock(side_effect=MemoryError("failed to allocate memory"))
        with self.assertRaisesRegex(RuntimeError, "Không đủ bộ nhớ"):
            _transcribe_with_memory_fallback(factory, "small", "unused", None)
        self.assertEqual([c.args[0] for c in factory.call_args_list], ["small", "base", "tiny"])

    def test_non_memory_failure_is_not_hidden_by_fallback(self):
        factory = unittest.mock.Mock(side_effect=RuntimeError("Model download failed"))
        with self.assertRaisesRegex(RuntimeError, "Model download failed"):
            _transcribe_with_memory_fallback(factory, "small", "unused", None)
        self.assertEqual(factory.call_count, 1)

    def test_copied_chinese_is_rejected_for_vietnamese(self):
        text = "洞內沙拉方才磕碰留下的那幾滴新鮮血液"
        self.assertTrue(untranslated_script(text, "vietnamese"))
        self.assertFalse(untranslated_script(text, "chinese"))
        self.assertFalse(untranslated_script("Nhân vật tên 王 đến đây.", "vietnamese"))
        with patch("core.gemini_pool.get_all_api_keys", return_value=["test"]), \
             patch("core.gemini_pool.generate_content_with_pool", side_effect=[
                SimpleNamespace(text=json.dumps({"translations": [{"id": 0, "text": text}]})),
                SimpleNamespace(text=json.dumps({"translations": [{"id": 0, "text": "Những giọt máu còn lại trong hang."}]}))]) as api:
            self.assertEqual(_translate([{"original": text}], "vietnamese"), ["Những giọt máu còn lại trong hang."])
            self.assertEqual(api.call_count, 2)

    def test_repair_preserves_good_sentences_and_checkpoints_progress(self):
        analysis = {"segments": [{"original": "你好", "translated": "Xin chào", "start": 1, "end": 2}] +
                    [{"original": "你好", "translated": "你好", "start": i+2, "end": i+3} for i in range(12)]}
        saved = []
        with patch("modes.translate_dub.local_asr._translate", side_effect=[["Chào bạn"]*10, RuntimeError("network")]) as api:
            with self.assertRaises(RuntimeError):
                repair_cached_translations(analysis, "vietnamese", lambda: saved.append(json.dumps(analysis)))
            self.assertEqual(len(saved), 1)
            self.assertEqual(analysis["segments"][0]["translated"], "Xin chào")
            self.assertEqual(analysis["segments"][1]["start"], 2)
        with patch("modes.translate_dub.local_asr._translate", return_value=["Chào bạn"]*2) as api:
            self.assertEqual(repair_cached_translations(analysis, "vietnamese"), 2)
            self.assertEqual(len(api.call_args.args[0]), 2)

    @patch("core.gemini_pool.get_all_api_keys", return_value=["test"])
    @patch("core.gemini_pool.generate_content_with_pool")
    def test_malformed_json_retries_and_recovers(self, generate, keys):
        generate.side_effect = [SimpleNamespace(text='{"translations" BROKEN'),
                                SimpleNamespace(text='{"translations":[{"id":0,"text":"xin chào"}]}')]
        self.assertEqual(_translate([{"original": "hello"}], "vietnamese"), ["xin chào"])
        self.assertEqual(generate.call_count, 2)

    @patch("core.gemini_pool.get_all_api_keys", return_value=["test"])
    @patch("core.gemini_pool.generate_content_with_pool")
    def test_bad_output_stops_after_three_requests(self, generate, keys):
        generate.return_value = SimpleNamespace(text='invalid')
        with self.assertRaises(ValueError):
            _translate([{"original": "hello"}], "vietnamese")
        self.assertEqual(generate.call_count, 3)
        generate.reset_mock()
        generate.side_effect = RuntimeError("quota")
        with self.assertRaises(RuntimeError):
            _translate([{"original": "hello"}], "vietnamese")
        self.assertEqual(generate.call_count, 1)

    def test_local_transcript_survives_translation_failure(self):
        model = unittest.mock.Mock()
        model.transcribe.return_value = (iter([SimpleNamespace(start=2, end=4, text="hello")]), SimpleNamespace(language="en"))
        factory = unittest.mock.Mock(return_value=model)
        with tempfile.TemporaryDirectory() as root, patch.dict("sys.modules", {"faster_whisper": SimpleNamespace(WhisperModel=factory)}):
            media = Path(root) / "audio"
            media.write_bytes(b"audio")
            with patch("modes.translate_dub.local_asr._translate", side_effect=RuntimeError("quota")):
                with self.assertRaises(RuntimeError):
                    analyse_local(str(media), "vietnamese", "auto", root)
            with patch("modes.translate_dub.local_asr._translate", return_value=["xin chào"]):
                result = analyse_local(str(media), "vietnamese", "auto", root)
            self.assertEqual(factory.call_count, 1)
            self.assertEqual(result["segments"][0], {"start": 2, "end": 4, "original": "hello", "translated": "xin chào"})
            with patch("modes.translate_dub.local_asr._translate", side_effect=AssertionError("unnecessary API")):
                result = analyse_local(str(media), "english", "auto", root)
            self.assertEqual(result["segments"][0]["translated"], "hello")

    def test_failed_batch_does_not_erase_completed_progress(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "batch.json"
            with self.assertRaises(RuntimeError):
                _cached(path, lambda: (_ for _ in ()).throw(RuntimeError("quota")))
            self.assertFalse(path.exists())
            self.assertEqual(_cached(path, lambda: ["xin chào"]), ["xin chào"])
            self.assertEqual(_cached(path, lambda: self.fail("cache ignored")), ["xin chào"])

    @patch("core.gemini_pool.get_all_api_keys", return_value=["test"])
    @patch("core.gemini_pool.generate_content_with_pool")
    def test_translation_reorders_ids_without_changing_timing(self, generate, keys):
        batch = [{"original": "hello", "start": 1, "end": 2}, {"original": "bye", "start": 3, "end": 4}]
        generate.return_value = SimpleNamespace(text=json.dumps({"translations": [{"id": 1, "text": "tạm biệt"}, {"id": 0, "text": "xin chào"}]}))
        self.assertEqual(_translate(batch, "vietnamese"), ["xin chào", "tạm biệt"])
        self.assertEqual(batch[0]["start"], 1)
        generate.return_value = SimpleNamespace(text='{"translations":[{"id":0,"text":"a"},{"id":0,"text":"b"}]}')
        with self.assertRaises(ValueError):
            _translate(batch, "vietnamese")
