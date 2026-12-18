"""FFprobe inspection, MP4 faststart atom verification, and standard MP4 transcoding."""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from webapp.config import ASPECT_TOLERANCE, MAX_DURATION_SEC


def _subprocess_kwargs() -> Dict[str, Any]:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def get_ffmpeg_bin() -> str:
    found = shutil.which("ffmpeg")
    if found and os.path.isfile(found):
        return found
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    raise FileNotFoundError("Could not locate 'ffmpeg' binary on PATH or imageio_ffmpeg")


def get_ffprobe_bin() -> str:
    found = shutil.which("ffprobe")
    if found and os.path.isfile(found):
        return found
    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        sibling = Path(ffmpeg_path).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if sibling.is_file():
            return str(sibling)
    raise FileNotFoundError("Could not locate 'ffprobe' binary on PATH")


def check_mp4_faststart(file_path: str | Path) -> bool:
    """
    Walk top-level ISO BMFF boxes in pure Python to verify `moov` appears before `mdat`.
    Supports both 32-bit sizes and 64-bit extended sizes (`size == 1`).
    """
    path = Path(file_path)
    if not path.is_file():
        return False

    try:
        file_size = path.stat().st_size
    except OSError:
        return False
    if file_size < 8:
        return False

    moov_offset: Optional[int] = None
    mdat_offset: Optional[int] = None
    saw_ftyp = False
    offset = 0

    try:
        with open(path, "rb") as fh:
            while offset + 8 <= file_size:
                fh.seek(offset)
                header = fh.read(8)
                if len(header) < 8:
                    break
                size32, box_type = struct.unpack(">I4s", header)
                header_len = 8
                if size32 == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    box_size = struct.unpack(">Q", ext)[0]
                    header_len = 16
                elif size32 == 0:
                    box_size = file_size - offset
                else:
                    box_size = size32

                if box_size < header_len or offset + box_size > file_size:
                    break

                if box_type == b"ftyp":
                    saw_ftyp = True
                elif box_type == b"moov" and moov_offset is None:
                    moov_offset = offset
                elif box_type == b"mdat" and mdat_offset is None:
                    mdat_offset = offset

                if moov_offset is not None and mdat_offset is not None:
                    break
                offset += box_size
    except OSError:
        return False

    if not saw_ftyp or moov_offset is None:
        return False
    if mdat_offset is None:
        return True
    return moov_offset < mdat_offset


def _extract_rotation(stream: Dict[str, Any]) -> float:
    tags = stream.get("tags") or {}
    raw_rot = tags.get("rotate")
    if raw_rot is not None:
        try:
            return float(raw_rot)
        except (TypeError, ValueError):
            pass

    for side in stream.get("side_data_list") or []:
        if not isinstance(side, dict):
            continue
        if "rotation" in side:
            try:
                return float(side["rotation"])
            except (TypeError, ValueError):
                pass
    return 0.0


def _parse_fps(rate_str: Any) -> float:
    if not rate_str or not isinstance(rate_str, str):
        return 0.0
    if "/" in rate_str:
        parts = rate_str.split("/", 1)
        try:
            num = float(parts[0])
            den = float(parts[1])
            return round(num / den, 4) if den > 0 else 0.0
        except (TypeError, ValueError):
            return 0.0
    try:
        return round(float(rate_str), 4)
    except (TypeError, ValueError):
        return 0.0


def probe_video(file_path: str | Path) -> Dict[str, Any]:
    """
    Inspect a media file using `ffprobe` and pure-Python MP4 box parsing.
    Respects display-matrix/tag rotation and ignores `attached_pic` streams.
    """
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Media file not found: {path}")

    ffprobe_exe = get_ffprobe_bin()
    cmd = [
        ffprobe_exe,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        **_subprocess_kwargs(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {proc.stderr.strip()}")

    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    video_stream: Optional[Dict[str, Any]] = None
    audio_stream: Optional[Dict[str, Any]] = None
    for s in streams:
        if not isinstance(s, dict):
            continue
        ctype = (s.get("codec_type") or "").lower()
        disp = s.get("disposition") or {}
        if ctype == "video" and disp.get("attached_pic") != 1 and video_stream is None:
            video_stream = s
        elif ctype == "audio" and audio_stream is None:
            audio_stream = s

    has_video = video_stream is not None
    has_audio = audio_stream is not None

    width = int((video_stream or {}).get("width") or 0)
    height = int((video_stream or {}).get("height") or 0)
    rotation = _extract_rotation(video_stream) if video_stream else 0.0
    if has_video and abs(round(rotation)) % 180 == 90:
        width, height = height, width

    duration = 0.0
    for cand in (
        fmt.get("duration"),
        (video_stream or {}).get("duration"),
        (audio_stream or {}).get("duration"),
    ):
        if cand is not None:
            try:
                val = float(cand)
                if val > 0:
                    duration = round(val, 4)
                    break
            except (TypeError, ValueError):
                pass

    aspect_ratio = round(width / height, 4) if (width > 0 and height > 0) else 0.0
    video_codec = ((video_stream or {}).get("codec_name") or "").lower()
    pix_fmt = ((video_stream or {}).get("pix_fmt") or "").lower()
    fps = _parse_fps((video_stream or {}).get("avg_frame_rate") or (video_stream or {}).get("r_frame_rate"))

    audio_codec = ((audio_stream or {}).get("codec_name") or "").lower()
    audio_sample_rate = 0
    if audio_stream and audio_stream.get("sample_rate") is not None:
        try:
            audio_sample_rate = int(audio_stream["sample_rate"])
        except (TypeError, ValueError):
            audio_sample_rate = 0

    format_name = (fmt.get("format_name") or "").lower()
    size_bytes = int(fmt.get("size") or path.stat().st_size)
    ext = path.suffix.lower()

    is_faststart = check_mp4_faststart(path) if ext == ".mp4" else False
    is_vertical_9_16 = (
        has_video
        and width > 0
        and height > width
        and abs((width / height) - (9.0 / 16.0)) <= ASPECT_TOLERANCE
        and 0.0 < duration <= MAX_DURATION_SEC
    )
    is_standard_mp4 = (
        ext == ".mp4"
        and has_video
        and video_codec == "h264"
        and pix_fmt == "yuv420p"
        and (not has_audio or audio_codec == "aac")
        and is_faststart
    )

    return {
        "path": str(path),
        "has_video": has_video,
        "has_audio": has_audio,
        "width": width,
        "height": height,
        "rotation": rotation,
        "duration": duration,
        "aspect_ratio": aspect_ratio,
        "fps": fps,
        "video_codec": video_codec,
        "pix_fmt": pix_fmt,
        "audio_codec": audio_codec,
        "audio_sample_rate": audio_sample_rate,
        "format_name": format_name,
        "size_bytes": size_bytes,
        "is_faststart": is_faststart,
        "is_vertical_9_16": is_vertical_9_16,
        "is_standard_mp4": is_standard_mp4,
    }


def transcode_standard_mp4(
    src: str | Path,
    dst: str | Path,
    crf: int = 22,
    preset: str = "veryfast",
    timeout_s: int = 240,
) -> Dict[str, Any]:
    """
    Transcode `src` atomically to a standard browser-safe `.mp4`
    (`libx264` + `yuv420p` + `aac` 192k + even dimensions + `-movflags +faststart`).
    """
    src_path = Path(src).resolve()
    dst_path = Path(dst).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Source media not found: {src_path}")

    src_probe = probe_video(src_path)
    if not src_probe["has_video"]:
        raise ValueError(f"Input media has no video stream: {src_path}")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.with_name(f".{dst_path.stem}.tmp.{os.getpid()}.{threading.get_ident()}.mp4")
    ffmpeg_exe = get_ffmpeg_bin()
    threads = os.getenv("CONTENT_OS_FFMPEG_THREADS", "2")

    cmd = [
        ffmpeg_exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        str(threads),
        "-i",
        str(src_path),
        "-map",
        "0:V:0",
    ]
    if src_probe["has_audio"]:
        cmd.extend(["-map", "0:a:0?"])
    cmd.extend([
        "-vf",
        "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-color_range",
        "tv",
    ])
    if src_probe["has_audio"]:
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
    else:
        cmd.append("-an")
    cmd.extend(["-movflags", "+faststart", str(tmp_path)])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            **_subprocess_kwargs(),
        )
        if proc.returncode != 0 or not tmp_path.is_file():
            raise RuntimeError(f"ffmpeg transcode failed ({proc.returncode}): {proc.stderr.strip()}")
        os.replace(tmp_path, dst_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    out_probe = probe_video(dst_path)
    if not out_probe["is_standard_mp4"]:
        raise RuntimeError(f"Output failed standard MP4 verification: {out_probe}")
    return out_probe


def ensure_standard_mp4(
    src: str | Path,
    dst: Optional[str | Path] = None,
    crf: int = 22,
    preset: str = "veryfast",
) -> Dict[str, Any]:
    """
    Ensure `src` (copied or transcoded to `dst` if provided) is standard MP4
    (`H.264 + AAC + yuv420p + faststart`).
    """
    src_path = Path(src).resolve()
    dst_path = Path(dst).resolve() if dst is not None else src_path
    src_probe = probe_video(src_path)

    if src_probe["is_standard_mp4"]:
        if dst_path != src_path:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = dst_path.with_name(f".{dst_path.stem}.copy.{os.getpid()}.{threading.get_ident()}.mp4")
            try:
                shutil.copy2(src_path, tmp_path)
                os.replace(tmp_path, dst_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
            return probe_video(dst_path)
        return src_probe

    return transcode_standard_mp4(src_path, dst_path, crf=crf, preset=preset)
