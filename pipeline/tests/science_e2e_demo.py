"""Manual live end-to-end science smoke test (uses configured API providers)."""
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parent / ".tools/python310/Lib/site-packages"), str(ROOT / ".venv/Lib/site-packages")]
os.chdir(ROOT)
os.environ["PATH"] = str(ROOT.parent / ".tools/ffmpeg/ffmpeg-9.0.1-essentials_build/bin") + os.pathsep + os.environ.get("PATH", "")
from dotenv import load_dotenv
load_dotenv(ROOT / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
from modes.science_explainer.models import ScienceExplainerInputs
from modes.science_explainer.pipeline import run_science_explainer_pipeline

if __name__ == "__main__":
    print(run_science_explainer_pipeline(ScienceExplainerInputs(
        topic="Vì sao cùng một Mặt Trời, trưa trắng mà hoàng hôn đỏ?",
        guiding_question="Điều gì đã thay đổi trên đường ánh sáng tới mắt?",
        science_domain="earth", story_structure="mystery_to_mechanism",
        source_mode="multiple_urls", source_content="https://spaceplace.nasa.gov/blue-sky/en/ https://www.weather.gov/fgz/SkyBlue",
        target_duration_sec=45, target_language="vietnamese", output_quality="720p",
        aspect_ratio="16:9", background_music=False, strict_facts=True,
    ), str(ROOT / "output/science_upgrade"), str(ROOT / "temp/science_upgrade/live")))
