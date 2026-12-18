"""Render director-authored shots and continuous schematic motion."""
import json
import hashlib
import math
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def validate_schematic(spec):
    if not isinstance(spec, dict) or not 2 <= len(spec.get("objects", [])) <= 16:
        raise ValueError("A schematic needs 2–16 meaningful objects")
    for obj in spec["objects"]:
        if obj.get("shape") not in {"ellipse", "rect", "line", "polygon", "wave"}:
            raise ValueError("Unsupported schematic geometry")
        points = obj.get("points", [])
        if not 2 <= len(points) <= 32:
            raise ValueError("Invalid schematic points")
        for point in points:
            if len(point) != 2 or any(not math.isfinite(float(v)) or not 0 <= float(v) <= 1 for v in point):
                raise ValueError("Schematic coordinates must be normalized")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", obj.get("color", "")):
            raise ValueError("Schematic color must be hex")
        if len(str(obj.get("label", ""))) > 60:
            raise ValueError("Schematic label too long")
    return spec


def render_schematic(beat, output, width, height, font_file):
    spec = validate_schematic(beat.direction["schematic"])
    frames = max(1, round(beat.duration * 30))
    font = ImageFont.truetype(font_file, max(18, round(height * .035)))
    small = ImageFont.truetype(font_file, max(14, round(height * .024)))
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{width}x{height}", "-r", "30", "-i", "pipe:0", "-an",
           "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", output]
    error_path = Path(output).with_suffix(".ffmpeg.log")
    with error_path.open("wb") as errors:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errors)
        try:
            for frame in range(frames):
                t = frame / max(1, frames - 1)
                image = Image.new("RGB", (width, height), "#08131f")
                draw = ImageDraw.Draw(image)
                label_boxes = []
                for obj in spec["objects"]:
                    appear = max(0, min(.85, float(obj.get("appear", 0))))
                    if t < appear:
                        continue
                    progress = min(1., (t - appear) / .22)
                    move = obj.get("move", [0, 0])
                    points = [(round((x + max(-.2, min(.2, float(move[0]))) * t) * width),
                               round((y + max(-.2, min(.2, float(move[1]))) * t) * height)) for x, y in obj["points"]]
                    color = obj["color"]
                    stroke = max(2, width // 250)
                    if obj["shape"] in {"ellipse", "rect"}:
                        a, b = points[:2]
                        box = [min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])]
                        fn = draw.ellipse if obj["shape"] == "ellipse" else draw.rectangle
                        fn(box, fill=color, outline="#dbeafe", width=stroke)
                    elif obj["shape"] == "polygon":
                        draw.polygon(points, fill=color)
                    elif obj["shape"] == "wave":
                        a, b = points[:2]
                        cycles = max(.5, min(16., float(obj.get("cycles", 3))))
                        amplitude = max(.005, min(.08, float(obj.get("amplitude", .025)))) * height
                        path = []
                        for wi in range(160):
                            u = wi/159
                            path.append((a[0] + (b[0]-a[0])*u, a[1]+(b[1]-a[1])*u + amplitude*math.sin(2*math.pi*(cycles*u-t*.6))))
                        draw.line(path, fill=color, width=stroke+1)
                    else:
                        count = max(2, math.ceil(len(points) * progress))
                        partial = points[:count]
                        if len(points) == 2:
                            a, b = points
                            partial = [a, (a[0]+round((b[0]-a[0])*progress), a[1]+round((b[1]-a[1])*progress))]
                        draw.line(partial, fill=color, width=stroke+2, joint="curve")
                        if obj.get("arrow") and len(partial) >= 2:
                            a, b = partial[-2:]
                            angle = math.atan2(b[1]-a[1], b[0]-a[0])
                            head = max(8, width*.012)
                            draw.polygon([b, (b[0]-head*math.cos(angle-.45), b[1]-head*math.sin(angle-.45)),
                                          (b[0]-head*math.cos(angle+.45), b[1]-head*math.sin(angle+.45))], fill=color)
                    label = str(obj.get("label", ""))
                    if label:
                        x, y = points[0]
                        label_font = font
                        while draw.textlength(label, font=label_font) > width*.42 and label_font.size > 16:
                            label_font = ImageFont.truetype(font_file, label_font.size-1)
                        tw = draw.textlength(label, font=label_font)
                        x = max(width*.06, min(width*.94-tw, x))
                        y = max(height*.15, min(height*.68, y - label_font.size*1.3))
                        origin = (x, y)
                        for step in range(20):
                            box = (x-4, y-3, x+tw+4, y+label_font.size+7)
                            if not any(box[0]<r[2] and box[2]>r[0] and box[1]<r[3] and box[3]>r[1] for r in label_boxes):
                                break
                            y = height*.16 + (step % 10)*(label_font.size+12)
                            x = width*.06 if step < 10 else max(width*.06, width*.94-tw)
                        label_boxes.append(box)
                        if (x,y) != origin:
                            draw.line([points[0], (x, y+label_font.size*.5)], fill="#8094a6", width=1)
                        draw.rectangle(box, fill="#08131f")
                        draw.text((x, y), label, font=label_font, fill="white")
                draw.text((width*.06, height*.07), str(spec.get("label", ""))[:70], font=font, fill="#facc15")
                draw.text((width*.06, height*.74), str(spec.get("disclaimer", ""))[:80], font=small, fill="#a5b4c5")
                proc.stdin.write(image.tobytes())
        finally:
            proc.stdin.close()
            code = proc.wait()
        if code:
            raise RuntimeError(error_path.read_text(errors="replace")[-1500:])


def render_asset(path, record, beat, output, width, height):
    video = record.get("media_kind") == "video"
    base = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x08131f,setsar=1"
    if video:
        # Real motion first. Never loop or freeze an undersized source clip.
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", path, "-vf", base + ",fps=30"]
    else:
        frames = max(1, round(beat.duration * 30))
        motion = beat.motion
        z = {"push_in": f"1+.045*on/{frames}", "pull_out": f"1.045-.045*on/{frames}"}.get(motion, "1.035" if "pan" in motion else "1")
        x = f"(iw-iw/zoom)*on/{frames}" if motion == "pan_right" else f"(iw-iw/zoom)*(1-on/{frames})" if motion == "pan_left" else "(iw-iw/zoom)/2"
        vf = base + f",zoompan=z='{z}':x='{x}':y='(ih-ih/zoom)/2':d={frames}:s={width}x{height}:fps=30"
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", path, "-vf", vf]
    cmd += ["-t", f"{beat.duration:.3f}", "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", output]
    subprocess.run(cmd, capture_output=True, check=True)


def render_directed_shot(beat, output, width, height, font_file, cache_dir, local_dir, used):
    from .assets import resolve_asset
    from core.ffmpeg_utils import get_video_duration
    if beat.direction.get("schematic"):
        render_schematic(beat, output, width, height, font_file)
        record = {"id": f"schematic:{beat.beat_id}", "media_kind": "schematic", "license": "original schematic",
                  "review_method": "director_source_grounded_schematic_not_photographic_evidence"}
    else:
        result = resolve_asset(beat, cache_dir, local_dir, used, width, height)
        if not result:
            from .director import request_json
            key = hashlib.sha256(json.dumps(["semantic-repair-v3", beat.direction], sort_keys=True).encode()).hexdigest()[:24]
            repair_path = Path(cache_dir) / "science_assets" / f"repair_{key}.json"
            if repair_path.is_file():
                repair = json.loads(repair_path.read_text(encoding="utf-8"))
            else:
                repair = request_json(
                    "This shot has no suitable stock asset. Preserve this shot's PURPOSE and position in the story, "
                    "as well as the narration's meaning and evidence. Never invent facts. "
                    "Do not replace a sensory opening or payoff with a later mechanism explanation just because "
                    "the narration group contains both ideas. All on-screen labels must use the narration language. "
                    "The original environment, camera and staging are creative suggestions, not factual requirements: "
                    "replace unnecessarily specific staging with a readily obtainable depiction of the same idea. "
                    "Provide two simpler, realistic English stock queries and a concise subject whose REQUIRED "
                    "terms actually distinguish it (avoid lens/shot/style/time-lapse qualifiers). Alternatively "
                    "design a scientifically meaningful schematic if it genuinely explains the narration. "
                    "No generic concept circles, title cards, placeholder text or unrelated comparison. "
                    "Return {\"subject\":\"simplified subject\",\"concept\":\"equivalent visual answer\",\"action\":\"...\",\"environment\":\"...\",\"queries\":[...],\"required_terms\":[...],\"reason\":\"...\",\"schematic\":null}. "
                    "Optional schematic: {label:localized title,disclaimer:localized not-to-scale label,objects:"
                    "[{shape:ellipse|rect|line|polygon|wave,points:[[0.1,0.3],[0.5,0.6]],color:'#22d3ee',"
                    "label:localized label,appear:0.0,move:[0,0]}]}. 2–10 meaningful objects; x=.08–.92,y=.2–.65. "
                    "Never draw a map/anatomy as arbitrary shapes. If no honest alternative exists return empty queries.\n"
                    + json.dumps({"shot": beat.direction, "narration": beat.narration_span}, ensure_ascii=False), max_tokens=8192,
                )
                repair_path.parent.mkdir(parents=True, exist_ok=True)
                repair_path.write_text(json.dumps(repair, ensure_ascii=False), encoding="utf-8")
            if repair.get("schematic"):
                beat.direction["schematic"] = repair["schematic"]
                beat.direction["asset_repair"] = repair.get("reason", "")
                render_schematic(beat, output, width, height, font_file)
                record = {"id": f"schematic:{beat.beat_id}", "media_kind": "schematic", "license": "original schematic", "fallback": True}
                beat.asset_id = record["id"]
                beat.direction.update(actual_kind="schematic", asset_provenance=record)
                return record
            if repair.get("queries"):
                beat.queries = [str(q) for q in repair["queries"][:2]]
                beat.direction["required_terms"] = repair.get("required_terms", [])
                for field in ("subject", "concept", "action", "environment"):
                    if repair.get(field):
                        beat.direction[field] = str(repair[field])
                beat.semantic_subject = beat.direction.get("subject", beat.semantic_subject)
                beat.semantic_intent = beat.direction.get("concept", beat.semantic_intent)
                result = resolve_asset(beat, cache_dir, local_dir, used, width, height)
            if not result:
                raise RuntimeError(
                    f"Cảnh {beat.beat_id}: chưa có asset phù hợp cho '{beat.semantic_subject}' sau khi đổi truy vấn. "
                    "Đã lưu brief và cache; bổ sung asset trong assets/science_broll/manifest.json để tiếp tục."
                )
        path, record = result
        if record.get("media_kind") == "video" and get_video_duration(path) + .1 < beat.duration:
            raise ValueError(f"Asset quá ngắn cho cảnh {beat.beat_id}; không kéo dài hoặc lặp clip.")
        render_asset(path, record, beat, output, width, height)
    beat.asset_id = record["id"]
    beat.direction["actual_kind"] = record["media_kind"]
    beat.direction["asset_provenance"] = record
    beat.asset_score = float(record.get("selection", {}).get("score", 0))
    beat.generic_match = False
    return record
