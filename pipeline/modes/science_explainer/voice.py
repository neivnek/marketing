"""Render semantic narration groups first; shots inherit measured group timing."""
import hashlib
import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def directed_voice(plan, voice, rate, work, cache_dir):
    from core.tts_engine import generate_tts
    from core.ffmpeg_utils import get_video_duration
    cache = Path(cache_dir) / "science_voice_cache"
    cache.mkdir(parents=True, exist_ok=True)
    groups = []
    for beat in plan.beats:
        if not groups or groups[-1][0].arc_id != beat.arc_id:
            groups.append([beat])
        else:
            groups[-1].append(beat)
    cursor, events, clips = 0., [], []
    for index, group in enumerate(groups):
        text = group[0].narration_span
        digest = hashlib.sha256(json.dumps([text, voice, rate, "edge-v1"]).encode()).hexdigest()[:24]
        audio = cache / f"{digest}.mp3"
        if not audio.is_file() or audio.stat().st_size == 0:
            logger.info("[Science voice %d/%d] Tạo giọng cho nhóm ý...", index + 1, len(groups))
            generate_tts(text, str(audio), voice=voice, rate=rate, provider="edge")
        duration = get_video_duration(str(audio))
        if duration <= 0:
            raise ValueError("TTS returned empty audio")
        wav = Path(work) / f"voice_group_{index:03d}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(audio), "-ar", "48000", "-ac", "2", str(wav)], capture_output=True, check=True)
        duration = get_video_duration(str(wav))
        clips.append(wav)
        boundaries = audio.with_suffix(".words.json")
        local_events = json.loads(boundaries.read_text(encoding="utf-8")) if boundaries.is_file() else []
        if not local_events:
            local_events = [{"type": "SentenceBoundary", "text": text, "start": 0, "end": duration}]
        for event in local_events:
            start = max(0., min(duration, float(event.get("start", 0))))
            end = max(start, min(duration, float(event.get("end", duration))))
            events.append({**event, "start": cursor + start, "end": cursor + end, "duration": end-start})
        weight = sum(b.duration for b in group)
        start = cursor
        for bi, beat in enumerate(group):
            beat.start_sec = start
            end = cursor + duration if bi == len(group)-1 else start + duration * beat.duration / weight
            beat.duration = end - start
            start = end
        cursor += duration
    listing = Path(work) / "voice_concat.txt"
    listing.write_text("\n".join("file '" + str(p.resolve()).replace("\\", "/").replace("'", "'\\''") + "'" for p in clips), encoding="utf-8")
    master = str(Path(work) / "science_narration.wav")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-af", "loudnorm=I=-16:TP=-1.5:LRA=9", "-ar", "48000", "-ac", "2", master], capture_output=True, check=True)
    plan.metadata["voice_timeline"] = {"mode": "measured_semantic_groups", "groups": len(groups),
                                        "caption_precision": "word" if any(e.get("type") == "WordBoundary" for e in events) else "sentence_interpolated_phrases"}
    plan.metadata["timeline_basis"] = "actual_TTS_group_duration+director_shot_weights"
    return master, events
