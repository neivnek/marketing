import tempfile
import asyncio
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.tts_engine import _clean_tts_text, _run_synthesis, generate_gemini_tts, synthesize_khmer


class TTSEngineUnitTests(unittest.TestCase):
    def test_cloud_timeout_cancels_stalled_speech_request(self):
        cancelled = []
        async def stalled(*args):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)
        with patch.dict(os.environ, {"CONTENT_OS_TTS_TIMEOUT": "0.02"}), \
             patch("core.tts_engine._synthesize_async", side_effect=stalled):
            with self.assertRaises(TimeoutError):
                _run_synthesis("Xin chào", "vi-VN-HoaiMyNeural", "+0%", "unused.mp3")
        self.assertEqual(cancelled, [True])

    def test_clean_tts_text_removes_invisible_control_characters(self):
        self.assertEqual(_clean_tts_text("  Xin\u200b  chào\x00 bạn  "), "Xin chào bạn")

    def test_no_audio_is_retried_and_output_is_atomic(self):
        calls = []

        async def fake_synthesis(text, voice, rate, output_path):
            calls.append(voice)
            if len(calls) < 3:
                raise RuntimeError("No audio was received")
            Path(output_path).write_bytes(b"valid-mp3-placeholder")

        with tempfile.TemporaryDirectory() as folder:
            output = str(Path(folder) / "voice.mp3")
            with patch("core.tts_engine._synthesize_async", side_effect=fake_synthesis), \
                 patch("core.tts_engine.time.sleep"), \
                 patch("core.tts_engine.get_audio_duration", return_value=1.0):
                result = synthesize_khmer("Xin chào", output, "vi-VN-NamMinhNeural")
            self.assertEqual(result, output)
            self.assertEqual(len(calls), 3)
            self.assertTrue(Path(output).is_file())
            self.assertFalse(Path(output + ".part").exists())

    def test_gemini_tts_writes_pcm_response_as_valid_wav(self):
        pcm = b"\x00\x00" * 2400
        response = SimpleNamespace(candidates=[SimpleNamespace(
            content=SimpleNamespace(parts=[SimpleNamespace(
                inline_data=SimpleNamespace(data=pcm)
            )])
        )])
        with tempfile.TemporaryDirectory() as folder:
            output = str(Path(folder) / "gemini.wav")
            with patch("google.genai.Client") as client:
                client.return_value.models.generate_content.return_value = response
                result = generate_gemini_tts(
                    "Xin chào", output, voice="Sulafat", api_key="test-key",
                    model="gemini-2.5-flash-preview-tts",
                )
            self.assertEqual(result, str(Path(output).resolve()))
            self.assertTrue(Path(output).is_file())
            self.assertGreater(Path(output).stat().st_size, len(pcm))
            self.assertFalse(Path(output + ".part.wav").exists())

    def test_gemini_31_interaction_audio_is_decoded_to_wav(self):
        import base64
        pcm = b"\x00\x00" * 2400
        interaction = SimpleNamespace(
            output_audio=SimpleNamespace(data=base64.b64encode(pcm).decode("ascii"))
        )
        with tempfile.TemporaryDirectory() as folder:
            output = str(Path(folder) / "gemini31.wav")
            with patch("google.genai.Client") as client:
                client.return_value.interactions.create.return_value = interaction
                result = generate_gemini_tts(
                    "Xin chào", output, voice="Sulafat", api_key="test-key"
                )
            self.assertEqual(result, str(Path(output).resolve()))
            self.assertGreater(Path(output).stat().st_size, len(pcm))


if __name__ == "__main__":
    unittest.main()
