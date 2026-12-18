"""Offline FFmpeg smoke test for schematic motion, labels and mixed cuts."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parent / ".tools/python310/Lib/site-packages"), str(ROOT / ".venv/Lib/site-packages")]
os.environ["PATH"] = str(ROOT.parent / ".tools/ffmpeg/ffmpeg-9.0.1-essentials_build/bin") + os.pathsep + os.environ.get("PATH", "")
from modes.ai_content.models import RetentionPlan, VisualBeat
from modes.ai_content.renderer import _assemble_directed_visuals
from modes.science_explainer.visuals import render_schematic
from core.ffmpeg_utils import get_video_duration

if __name__ == "__main__":
    work = ROOT / "temp/science_upgrade/offline_smoke"
    work.mkdir(parents=True, exist_ok=True)
    beats, clips = [], []
    for i, transition in enumerate(("hard_cut", "dissolve", "hard_cut")):
        spec = {"label": "Kiểm tra sóng và nhãn", "disclaimer": "Mô hình không đúng tỷ lệ", "objects": [
            {"shape": "wave", "points": [[.15,.35],[.8,.35]], "color": "#22d3ee", "label": "Bước sóng ngắn", "cycles": 6},
            {"shape": "wave", "points": [[.15,.55],[.8,.55]], "color": "#ff7777", "label": "Bước sóng dài", "cycles": 2},
        ]}
        beat = VisualBeat(str(i), "Test", "waves", "diagram", [], i*2, 2, transition=transition, direction={"schematic": spec})
        path = str(work / f"shot{i}.mp4")
        render_schematic(beat, path, 640, 360, str(ROOT / "assets/fonts/NotoSans-Bold.ttf"))
        clips.append(path)
        beats.append(beat)
    plan = RetentionPlan("test", "", "explainer", "existing_script", "Test", beats, metadata={"director_version": "test"})
    output = str(work / "transitions.mp4")
    _assemble_directed_visuals(clips, plan, output, str(work), 640, 360)
    duration = get_video_duration(output)
    assert abs(duration - 6) < .12, duration
    print(f"Offline render OK: {duration:.3f}s; continuous wave motion + dissolve + hard cut")
