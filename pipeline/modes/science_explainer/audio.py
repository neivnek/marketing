"""Narrative music envelope with speech-driven ducking; no automatic SFX spam."""
import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)


def mix_directed_music(video, output, plan, duration, volume):
    from core.music_library import pick_track
    track = pick_track("calm")
    if not track:
        plan.metadata["music"] = {"status": "no_local_track"}
        shutil.copy2(video, output)
        return
    level = max(0., min(.3, volume))
    # Per-shot energy envelope. The voice also sidechains
    # the entire bed so dramatic music cannot obscure the explanation.
    expression = str(level * .5)
    for beat in reversed(plan.beats):
        energy = max(.15, min(1., float(beat.direction.get("music_energy", .5))))
        expression = f"if(between(t,{beat.start_sec:.3f},{beat.end_sec:.3f}),{level*energy:.4f},{expression})"
    graph = (
        f"[1:a]atrim=duration={duration:.3f},asetpts=PTS-STARTPTS,volume='{expression}':eval=frame,"
        f"afade=t=in:d=.5,afade=t=out:st={max(0,duration-1.2):.3f}:d=1.2[bed];"
        "[0:a]asplit=2[voice][control];[bed][control]sidechaincompress=threshold=.025:ratio=8:attack=20:release=300[ducked];"
        "[voice][ducked]amix=inputs=2:duration=first:normalize=0,alimiter=limit=.95[a]"
    )
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", video, "-stream_loop", "-1", "-i", track,
                    "-filter_complex", graph, "-map", "0:v:0", "-map", "[a]", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k", "-t", str(duration), output], capture_output=True, check=True)
    plan.metadata["music"] = {"status": "mixed", "track": track, "mode": "director_energy+speech_ducking", "sfx": "none"}
