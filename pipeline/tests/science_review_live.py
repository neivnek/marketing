"""Replay ONLY science review on the cached failing job, without rewriting/rendering."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parent / ".tools/python310/Lib/site-packages"), str(ROOT / ".venv/Lib/site-packages")]
from dotenv import load_dotenv
from modes.science_explainer.director import review_science_story
from modes.science_explainer.research import ScienceSource

if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    if sys.argv[1] == "--rebuild":
        from modes.science_explainer.models import ScienceExplainerInputs
        from modes.science_explainer.research import collect_science_sources
        from modes.science_explainer.director import write_science_story
        from modes.science_explainer.planner import science_editorial_directives
        from dataclasses import asdict
        inputs = ScienceExplainerInputs("Vì sao mèo luôn hướng tiếp đất bằng chân?", target_duration_sec=60,
            guiding_question="Điều gì xảy ra trong cơ thể và giới hạn của phản xạ này là gì?")
        sources = collect_science_sources(inputs, str(ROOT / "temp"))
        print("SOURCES:", ", ".join(s.title for s in sources), flush=True)
        script, _ = write_science_story(inputs, sources, science_editorial_directives(inputs))
        cached = {"script": script}
        (ROOT / "temp/science_rebuild_inputs.json").write_text(json.dumps({"script": script,
            "sources": [asdict(s) for s in sources]}, ensure_ascii=False), encoding="utf-8")
    else:
        cached = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        sources = [ScienceSource(**s) for s in json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))]
    script, review = review_science_story(cached["script"], sources)
    output = ROOT / "temp/science_review_live_result.json"
    output.write_text(json.dumps({"script": script, "review": review}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"LIVE REVIEW PASSED: {len(review['decisions'])} sentences, {len(review['corrections'])} corrections. {output}")
