"""Repair an existing translation cache and probe its previously failing utterance."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parent / ".tools/python310/Lib/site-packages"), str(ROOT / ".venv/Lib/site-packages")]
os.environ["PATH"] = str(ROOT.parent / ".tools/ffmpeg/ffmpeg-9.0.1-essentials_build/bin") + os.pathsep + os.environ.get("PATH", "")
from dotenv import load_dotenv
from modes.translate_dub.local_asr import repair_cached_translations, untranslated_script
from core.tts_engine import generate_tts

if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    path = Path(sys.argv[1]).resolve()
    if not path.is_relative_to(ROOT / "temp/translate_dub_cache"):
        raise ValueError("Expected translation cache within the project")
    original = path.read_text(encoding="utf-8")
    analysis = json.loads(original)
    backup = path.with_suffix(".before_language_repair.json")
    if not backup.exists():
        backup.write_text(original, encoding="utf-8")

    def checkpoint():
        temporary = path.with_suffix(".repair.tmp")
        temporary.write_text(json.dumps(analysis, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
        print("Untranslated remaining:", sum(untranslated_script(s['translated'], 'vietnamese') for s in analysis['segments']), flush=True)

    repaired = repair_cached_translations(analysis, "vietnamese", checkpoint)
    print("REPAIRED:", repaired, flush=True)
    output = ROOT / "temp/translation_sentence_41_probe.mp3"
    generate_tts(analysis["segments"][40]["translated"], str(output), voice="vi-VN-NamMinhNeural", provider="edge")
    print("TTS PROBE PASSED:", output)
