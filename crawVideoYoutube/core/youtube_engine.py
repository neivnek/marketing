import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Any, Callable, Dict, List, Optional, Union

import imageio_ffmpeg
import yt_dlp

SHORTS_MAX_DURATION = 60.0
SHORTS_DURATION_TOLERANCE = 0.0  # Strict <= 60.0s per PRD §4 & media_utils.py
SHORTS_TARGET_ASPECT = 9.0 / 16.0
SHORTS_ASPECT_TOLERANCE = 0.12
YT_SHORTS_SEARCH_SP = "EgIQCQ=="


def _subprocess_kwargs() -> Dict[str, Any]:
    """Return Windows-safe subprocess kwargs without spawning console windows."""
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _is_vertical_9_16(
    width: Optional[Union[int, float]],
    height: Optional[Union[int, float]],
    duration: Optional[Union[int, float]],
) -> bool:
    """Return True iff dimensions match vertical 9:16 and 0 < duration <= 60.0s."""
    try:
        w = float(width or 0)
        h = float(height or 0)
        dur = float(duration) if duration is not None else 0.0
    except (TypeError, ValueError):
        return False

    if w <= 0 or h <= 0 or dur <= 0 or dur > (SHORTS_MAX_DURATION + SHORTS_DURATION_TOLERANCE):
        return False
    if h <= w:
        return False
    return abs((w / h) - SHORTS_TARGET_ASPECT) <= SHORTS_ASPECT_TOLERANCE


def _parse_date_sort_key(item: Dict[str, Any]) -> str:
    """Return YYYYMMDD sort key from upload_date_raw or DD/MM/YYYY upload_date."""
    raw = str(item.get("upload_date_raw") or "").strip()
    if re.fullmatch(r"\d{8}", raw):
        return raw
    formatted = str(item.get("upload_date") or "").strip()
    match = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", formatted)
    if match:
        day, month, year = match.groups()
        return f"{year}{month}{day}"
    if re.fullmatch(r"\d{8}", formatted):
        return formatted
    return ""


def _format_upload_date(raw_date: Optional[str]) -> str:
    """Format YYYYMMDD upload_date into DD/MM/YYYY for UI display."""
    raw = str(raw_date or "").strip()
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[6:8]}/{raw[4:6]}/{raw[0:4]}"
    return raw


def get_ffmpeg_path() -> str:
    """Get bundled ffmpeg executable path from local directory, imageio-ffmpeg, or PATH."""
    try:
        if getattr(sys, "frozen", False):
            base_dirs = [
                os.path.dirname(sys.executable),
                getattr(sys, "_MEIPASS", ""),
            ]
        else:
            base_dirs = [
                os.path.dirname(os.path.abspath(__file__)),
                os.path.abspath(os.path.join(os.path.dirname(__file__), "..")),
            ]

        exe_names = ["ffmpeg.exe", "ffmpeg"] if sys.platform == "win32" else ["ffmpeg"]
        for bdir in base_dirs:
            if bdir:
                for exe_name in exe_names:
                    cand = os.path.join(bdir, exe_name)
                    if os.path.isfile(cand):
                        return cand

        path = imageio_ffmpeg.get_ffmpeg_exe()
        if path and os.path.isfile(path):
            return path
    except Exception:
        pass

    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg:
        return which_ffmpeg
    return "ffmpeg"


def get_ffprobe_path() -> Optional[str]:
    """Get bundled or system ffprobe executable path, or None if unavailable."""
    exe_names = ["ffprobe.exe", "ffprobe"] if sys.platform == "win32" else ["ffprobe"]
    base_dirs: List[str] = []

    try:
        if getattr(sys, "frozen", False):
            base_dirs.extend([
                os.path.dirname(sys.executable),
                getattr(sys, "_MEIPASS", ""),
                os.path.join(os.path.dirname(sys.executable), "_internal"),
            ])
        else:
            core_dir = os.path.dirname(os.path.abspath(__file__))
            root_dir = os.path.abspath(os.path.join(core_dir, ".."))
            base_dirs.extend([
                core_dir,
                root_dir,
                os.path.join(root_dir, "bin"),
            ])

        ffmpeg_path = get_ffmpeg_path()
        if ffmpeg_path and os.path.isfile(ffmpeg_path):
            base_dirs.append(os.path.dirname(os.path.abspath(ffmpeg_path)))

        for bdir in base_dirs:
            if not bdir:
                continue
            for exe_name in exe_names:
                cand = os.path.join(bdir, exe_name)
                if os.path.isfile(cand):
                    return cand

        for exe_name in exe_names:
            found = shutil.which(exe_name)
            if found:
                return found
    except Exception:
        pass

    return None


def format_duration(seconds: Optional[Union[int, float]]) -> str:
    """Format seconds into HH:MM:SS or MM:SS."""
    if not seconds:
        return "00:00"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_views(view_count: Optional[int]) -> str:
    """Format view count into friendly string (e.g., 1.2M, 45K)."""
    if not view_count:
        return "0 views"
    if view_count >= 1_000_000:
        return f"{view_count / 1_000_000:.1f}M views"
    if view_count >= 1_000:
        return f"{view_count / 1_000:.1f}K views"
    return f"{view_count:,} views"


def _extract_rotation_from_ffprobe_stream(video_stream: Dict[str, Any]) -> float:
    """Extract display rotation angle in degrees from ffprobe video stream metadata."""
    tags = video_stream.get("tags") or {}
    if tags.get("rotate") is not None:
        try:
            return float(tags["rotate"])
        except (TypeError, ValueError):
            pass

    for sd in video_stream.get("side_data_list") or []:
        sd_type = str(sd.get("side_data_type") or "").lower()
        if "display matrix" in sd_type and sd.get("rotation") is not None:
            try:
                return float(sd["rotation"])
            except (TypeError, ValueError):
                pass
    return 0.0


def _extract_dimensions_from_info(info: Dict[str, Any]) -> tuple[Optional[int], Optional[int]]:
    """Extract (width, height) from yt-dlp info dict, falling back to formats list."""
    width = info.get("width")
    height = info.get("height")
    if width and height:
        return int(width), int(height)

    for container_key in ("requested_downloads", "requested_formats"):
        for fmt in info.get(container_key) or []:
            if fmt.get("vcodec") != "none" and fmt.get("width") and fmt.get("height"):
                return int(fmt["width"]), int(fmt["height"])

    best_w: Optional[int] = None
    best_h: Optional[int] = None
    best_area = -1
    for fmt in info.get("formats") or []:
        if fmt.get("vcodec") != "none" and fmt.get("width") and fmt.get("height"):
            fw = int(fmt["width"])
            fh = int(fmt["height"])
            area = fw * fh
            if area > best_area:
                best_area = area
                best_w, best_h = fw, fh
    return best_w, best_h


def _extract_youtube_language(info: Dict[str, Any]) -> Optional[str]:
    """Extract spoken/metadata language code from yt-dlp info dict if present."""
    lang = info.get("language")
    if isinstance(lang, str) and lang.strip():
        return lang.strip()

    for container_key in ("requested_downloads", "requested_formats", "formats"):
        for fmt in info.get(container_key) or []:
            if fmt.get("acodec") != "none":
                fmt_lang = fmt.get("language")
                if isinstance(fmt_lang, str) and fmt_lang.strip():
                    return fmt_lang.strip()
    return None


def _collect_innertube_shorts_entries(node: Any, out: List[Dict[str, Any]]) -> None:
    """Recursively collect Shorts entries from raw YouTube Innertube search JSON."""
    if isinstance(node, list):
        for item in node:
            _collect_innertube_shorts_entries(item, out)
        return
    if not isinstance(node, dict):
        return

    if "shortsLockupViewModel" in node:
        vm = node["shortsLockupViewModel"] or {}
        on_tap = vm.get("onTap") or {}
        cmd = on_tap.get("innertubeCommand") or {}
        reel = cmd.get("reelWatchEndpoint") or {}
        vid = reel.get("videoId")
        if vid:
            overlay = vm.get("overlayMetadata") or {}
            primary_text = (overlay.get("primaryText") or {}).get("content")
            acc_text = vm.get("accessibilityText") or ""
            thumbs = ((vm.get("thumbnail") or {}).get("sources") or []) or (
                (reel.get("thumbnail") or {}).get("thumbnails") or []
            )
            out.append({
                "id": vid,
                "title": primary_text or acc_text or "YouTube Short",
                "url": f"https://www.youtube.com/shorts/{vid}",
                "thumbnails": thumbs,
            })
        return

    if "reelItemRenderer" in node:
        rr = node["reelItemRenderer"] or {}
        vid = rr.get("videoId")
        if vid:
            headline = rr.get("headline") or {}
            title = headline.get("simpleText") or "".join(
                run.get("text", "") for run in (headline.get("runs") or [])
            )
            thumbs = ((rr.get("thumbnail") or {}).get("thumbnails") or [])
            out.append({
                "id": vid,
                "title": title or "YouTube Short",
                "url": f"https://www.youtube.com/shorts/{vid}",
                "thumbnails": thumbs,
            })
        return

    if "videoRenderer" in node:
        vr = node["videoRenderer"] or {}
        vid = vr.get("videoId")
        nav_url = (((vr.get("navigationEndpoint") or {}).get("commandMetadata") or {})
                   .get("webCommandMetadata") or {}).get("url") or ""
        if vid and "/shorts/" in nav_url:
            title_obj = vr.get("title") or {}
            title = title_obj.get("simpleText") or "".join(
                run.get("text", "") for run in (title_obj.get("runs") or [])
            )
            thumbs = ((vr.get("thumbnail") or {}).get("thumbnails") or [])
            out.append({
                "id": vid,
                "title": title or "YouTube Short",
                "url": f"https://www.youtube.com/shorts/{vid}",
                "thumbnails": thumbs,
            })
        return

    for val in node.values():
        if isinstance(val, (dict, list)):
            _collect_innertube_shorts_entries(val, out)


class YouTubeEngine:
    def __init__(self, download_dir: Optional[str] = None):
        self.download_dir = download_dir or os.path.join(
            os.path.expanduser("~"), "Downloads", "TubeCrawler"
        )
        os.makedirs(self.download_dir, exist_ok=True)
        self.ffmpeg_path = get_ffmpeg_path()
        self.ffprobe_path = get_ffprobe_path()
        self.is_cancelled = False

    def cancel_download(self):
        """Signal to cancel ongoing operations."""
        self.is_cancelled = True

    def _base_ydl_opts(self) -> Dict[str, Any]:
        opts: Dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
        }
        node_path = shutil.which("node")
        if node_path:
            opts["js_runtimes"] = {"node": {"path": node_path}}
        return opts

    def probe_video_file(self, file_path: str) -> Dict[str, Any]:
        """
        Probe a local video file using ffprobe (JSON) with ffmpeg -i stderr fallback.
        Returns dimensions, duration, aspect_ratio, codecs, audio presence, and 9:16 Shorts flag.
        """
        if not file_path or not isinstance(file_path, str):
            raise ValueError("Invalid file_path")
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"Video file not found: {file_path}")
        if os.path.getsize(file_path) == 0:
            raise ValueError(f"Empty video file: {file_path}")

        # 1. Primary path: ffprobe JSON
        if self.ffprobe_path:
            try:
                proc = subprocess.run(
                    [
                        self.ffprobe_path,
                        "-v", "quiet",
                        "-print_format", "json",
                        "-show_format",
                        "-show_streams",
                        file_path,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    **_subprocess_kwargs(),
                )
                if proc.returncode == 0 and proc.stdout and proc.stdout.strip():
                    data = json.loads(proc.stdout)
                    streams = data.get("streams") or []
                    video_stream = next(
                        (
                            s for s in streams
                            if s.get("codec_type") == "video"
                            and (s.get("disposition") or {}).get("attached_pic") != 1
                        ),
                        None,
                    )
                    audio_stream = next(
                        (s for s in streams if s.get("codec_type") == "audio"),
                        None,
                    )
                    if video_stream:
                        w = int(video_stream.get("width") or 0)
                        h = int(video_stream.get("height") or 0)
                        rotation = _extract_rotation_from_ffprobe_stream(video_stream)
                        if abs(round(rotation)) % 180 == 90:
                            w, h = h, w

                        def _safe_dur(val: Any) -> float:
                            try:
                                f = float(val)
                                return f if f > 0 else 0.0
                            except (TypeError, ValueError):
                                return 0.0

                        video_dur = _safe_dur(video_stream.get("duration"))
                        format_dur = _safe_dur((data.get("format") or {}).get("duration"))
                        duration = max(video_dur, format_dur)

                        if w > 0 and h > 0:
                            video_codec = str(video_stream.get("codec_name") or "unknown").lower()
                            audio_codec = (
                                str(audio_stream.get("codec_name")).lower()
                                if audio_stream and audio_stream.get("codec_name")
                                else None
                            )
                            has_audio = audio_stream is not None
                            return {
                                "width": w,
                                "height": h,
                                "duration": duration,
                                "aspect_ratio": round(w / h, 4),
                                "video_codec": video_codec,
                                "audio_codec": audio_codec,
                                "has_audio": has_audio,
                                "is_vertical_9_16": _is_vertical_9_16(w, h, duration),
                            }
            except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError, TypeError):
                pass

        # 2. Fallback path: ffmpeg -i stderr parsing (ffmpeg -i exits with code 1 when no output is given)
        ffmpeg_exe = self.ffmpeg_path or get_ffmpeg_path()
        try:
            proc = subprocess.run(
                [ffmpeg_exe, "-i", file_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                **_subprocess_kwargs(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"Could not execute ffmpeg to probe '{file_path}': {exc}") from exc

        output = f"{proc.stderr or ''}\n{proc.stdout or ''}"

        duration = 0.0
        dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", output)
        if dur_match:
            hh, mm, ss = dur_match.groups()
            duration = int(hh) * 3600 + int(mm) * 60 + float(ss)

        video_codec: Optional[str] = None
        w = 0
        h = 0
        for line in output.splitlines():
            if "(attached pic)" in line.lower():
                continue
            vm = re.search(
                r"Stream\s+#\d+:\d+[^:]*:\s*Video:\s*([a-zA-Z0-9_.-]+).*?,\s*(\d{2,5})x(\d{2,5})(?=[\s,\[])",
                line,
            )
            if vm:
                video_codec = vm.group(1).lower()
                w = int(vm.group(2))
                h = int(vm.group(3))
                break

        audio_match = re.search(
            r"Stream\s+#\d+:\d+[^:]*:\s*Audio:\s*([a-zA-Z0-9_.-]+)",
            output,
        )
        audio_codec = audio_match.group(1).lower() if audio_match else None
        has_audio = audio_match is not None

        rot_match = re.search(
            r"display\s*matrix:\s*rotation of\s*([-+]?\d+(?:\.\d+)?)\s*degrees",
            output,
            re.IGNORECASE,
        ) or re.search(
            r"\brotate\s*:\s*([-+]?\d+(?:\.\d+)?)",
            output,
            re.IGNORECASE,
        )
        if rot_match:
            try:
                if abs(round(float(rot_match.group(1)))) % 180 == 90:
                    w, h = h, w
            except (TypeError, ValueError):
                pass

        if w <= 0 or h <= 0 or not video_codec:
            raise ValueError(f"Could not probe video stream in file: {file_path}")

        return {
            "width": w,
            "height": h,
            "duration": duration,
            "aspect_ratio": round(w / h, 4),
            "video_codec": video_codec,
            "audio_codec": audio_codec,
            "has_audio": has_audio,
            "is_vertical_9_16": _is_vertical_9_16(w, h, duration),
        }

    def _collect_shorts_candidates(
        self,
        query: str,
        min_needed: int,
        target_count: int,
        deadline: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Collect raw Shorts candidate dicts from YouTube Shorts search + Innertube shelf + fallback."""
        candidates: List[Dict[str, Any]] = []
        seen_ids = set()

        def _add_candidate(entry: Dict[str, Any]) -> None:
            if not isinstance(entry, dict):
                return
            vid = entry.get("id")
            if not vid or not isinstance(vid, str) or vid in seen_ids:
                return
            dur = entry.get("duration")
            if dur is not None:
                try:
                    if float(dur) > SHORTS_MAX_DURATION:
                        return
                except (TypeError, ValueError):
                    pass
            seen_ids.add(vid)
            candidates.append(entry)

        sp_url = (
            f"https://www.youtube.com/results?"
            f"search_query={urllib.parse.quote_plus(query)}&sp={urllib.parse.quote(YT_SHORTS_SEARCH_SP)}"
        )
        flat_opts = {
            **self._base_ydl_opts(),
            "extract_flat": True,
            "skip_download": True,
            "ignoreerrors": True,
            "playlistend": max(target_count, 10),
            "socket_timeout": 8,
            "retries": 1,
            "extractor_retries": 1,
        }

        with yt_dlp.YoutubeDL(flat_opts) as ydl:
            try:
                sp_data = ydl.extract_info(sp_url, download=False)
                for entry in (sp_data or {}).get("entries") or []:
                    _add_candidate(entry)
            except Exception as exc:
                print(f"Shorts search (sp) warning: {exc}", file=sys.stderr)

            # Fallback 1: Direct Innertube search when YouTube wraps results in gridShelfViewModel
            if len(candidates) < min_needed and (deadline is None or time.monotonic() < deadline):
                try:
                    ie = ydl.get_info_extractor("YoutubeSearchURL")
                    if ie is not None and hasattr(ie, "_download_ytcfg") and hasattr(ie, "_extract_response"):
                        ytcfg = ie._download_ytcfg("web", sp_url)
                        resp = ie._extract_response(
                            item_id=query,
                            query={"query": query, "params": YT_SHORTS_SEARCH_SP},
                            ytcfg=ytcfg,
                            ep="search",
                        )
                        if isinstance(resp, dict):
                            extracted: List[Dict[str, Any]] = []
                            _collect_innertube_shorts_entries(resp, extracted)
                            for entry in extracted:
                                _add_candidate(entry)
                except Exception:
                    pass

            # Fallback 2: ytsearch with #shorts
            if len(candidates) < min_needed and (deadline is None or time.monotonic() < deadline):
                try:
                    fallback_query = f"ytsearch{max(target_count, 10)}:{query} #shorts"
                    fb_data = ydl.extract_info(fallback_query, download=False)
                    for entry in (fb_data or {}).get("entries") or []:
                        if not isinstance(entry, dict):
                            continue
                        entry_url = str(entry.get("url") or "")
                        entry_dur = entry.get("duration")
                        is_short_dur = False
                        if entry_dur is not None:
                            try:
                                is_short_dur = 0 < float(entry_dur) <= SHORTS_MAX_DURATION
                            except (TypeError, ValueError):
                                is_short_dur = False
                        if "/shorts/" in entry_url or is_short_dur or (
                            entry.get("width") and entry.get("height")
                        ):
                            _add_candidate(entry)
                except Exception:
                    pass

        return candidates

    def _resolve_short_metadata(self, candidate: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Resolve full metadata for a candidate video and verify strict 9:16 <= 60s Short criteria."""
        if self.is_cancelled:
            return None

        video_id = candidate.get("id")
        if not video_id:
            return None
        candidate_url = f"https://www.youtube.com/shorts/{video_id}"

        opts = {
            **self._base_ydl_opts(),
            "skip_download": True,
            "ignoreerrors": True,
            "socket_timeout": 8,
            "retries": 1,
            "extractor_retries": 1,
        }
        info: Optional[Dict[str, Any]] = None
        with yt_dlp.YoutubeDL(opts) as ydl:
            try:
                extracted = ydl.extract_info(candidate_url, download=False)
                if isinstance(extracted, dict):
                    info = extracted
            except Exception:
                info = None

        # Allow pre-populated candidate dicts (e.g. unit test mocks) only if dimensions are present
        if info is None and candidate.get("width") and candidate.get("height"):
            info = candidate
        if not info:
            return None

        width, height = _extract_dimensions_from_info(info)
        duration = info.get("duration")
        if not _is_vertical_9_16(width, height, duration):
            return None

        assert width is not None and height is not None
        dur_val = float(duration)
        raw_date = str(info.get("upload_date") or candidate.get("upload_date") or "").strip()
        thumbnails = info.get("thumbnails") or candidate.get("thumbnails") or []
        thumb_url = (
            thumbnails[-1]["url"]
            if thumbnails and isinstance(thumbnails[-1], dict) and thumbnails[-1].get("url")
            else f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        )
        views = info.get("view_count") or candidate.get("view_count") or 0
        uploader = (
            info.get("uploader")
            or info.get("channel")
            or candidate.get("uploader")
            or candidate.get("channel")
            or "Unknown Channel"
        )

        return {
            "id": video_id,
            "title": info.get("title") or candidate.get("title") or "Untitled Video",
            "url": candidate_url,
            "channel": uploader,
            "channel_url": info.get("uploader_url") or info.get("channel_url") or candidate.get("uploader_url") or "",
            "duration": dur_val,
            "duration_formatted": format_duration(dur_val),
            "view_count": views,
            "views_formatted": format_views(views),
            "upload_date": _format_upload_date(raw_date),
            "upload_date_raw": raw_date if len(raw_date) == 8 and raw_date.isdigit() else "",
            "thumbnail": thumb_url,
            "is_short": True,
            "subtitles_available": True,
            "width": int(width),
            "height": int(height),
            "aspect_ratio": round(width / height, 4),
            "youtube_language": _extract_youtube_language(info),
        }

    def search(
        self,
        query: str,
        limit: int = 20,
        video_type: str = "all",  # 'all', 'standard', 'shorts'
        sort_by: str = "relevance",  # 'relevance', 'views', 'date'
        soft_timeout: Optional[float] = 22.0,
    ) -> List[Dict[str, Any]]:
        """
        Search YouTube videos via yt-dlp without downloading.
        When video_type == 'shorts', strictly verifies vertical 9:16 and duration <= 60s
        using progressive batches and a soft deadline so partial valid results are returned cleanly.
        """
        self.is_cancelled = False
        query = (query or "").strip()
        if not query or limit <= 0:
            return []

        if video_type == "shorts":
            deadline = (
                time.monotonic() + float(soft_timeout)
                if soft_timeout is not None and float(soft_timeout) > 0
                else None
            )
            candidate_pool_limit = max(limit * 3, 15)
            candidates = self._collect_shorts_candidates(
                query, limit, candidate_pool_limit, deadline=deadline
            )
            results: List[Dict[str, Any]] = []
            batch_size = min(max(limit, 4), 8)
            offset = 0

            while offset < len(candidates) and len(results) < limit and not self.is_cancelled:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                batch = candidates[offset : offset + batch_size]
                offset += len(batch)
                pool = ThreadPoolExecutor(max_workers=min(8, len(batch)))
                batch_resolved: List[tuple[int, Dict[str, Any]]] = []
                pending = set()
                try:
                    fut_to_idx = {
                        pool.submit(self._resolve_short_metadata, cand): idx
                        for idx, cand in enumerate(batch)
                    }
                    pending = set(fut_to_idx.keys())
                    while pending and not self.is_cancelled:
                        if len(results) + len(batch_resolved) >= limit:
                            break
                        if deadline is not None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            step_timeout = min(1.0, remaining)
                        else:
                            step_timeout = 1.0
                        done, pending = wait(
                            pending, timeout=step_timeout, return_when=FIRST_COMPLETED
                        )
                        for fut in done:
                            try:
                                item = fut.result()
                            except Exception:
                                item = None
                            if item is not None:
                                batch_resolved.append((fut_to_idx[fut], item))
                                if len(results) + len(batch_resolved) >= limit:
                                    break
                finally:
                    for fut in pending:
                        fut.cancel()
                    pool.shutdown(wait=False, cancel_futures=True)

                batch_resolved.sort(key=lambda pair: pair[0])
                for _, item in batch_resolved:
                    results.append(item)
                    if len(results) >= limit:
                        break

            if sort_by == "views":
                results.sort(key=lambda x: x.get("view_count") or 0, reverse=True)
            elif sort_by == "date":
                results.sort(key=_parse_date_sort_key, reverse=True)
            return results[:limit]

        # Standard / all mode (fast extract_flat=True)
        fetch_limit = limit * 2 if video_type == "standard" else limit
        search_query = f"ytsearch{fetch_limit}:{query}"

        ydl_opts = {
            **self._base_ydl_opts(),
            "extract_flat": True,
            "skip_download": True,
            "ignoreerrors": True,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            try:
                search_data = ydl.extract_info(search_query, download=False)
            except Exception as e:
                print(f"Error during search: {e}", file=sys.stderr)
                return []

        entries = search_data.get("entries", []) if search_data else []
        results = []

        for entry in entries:
            if not entry:
                continue

            video_id = entry.get("id")
            title = entry.get("title") or "Untitled Video"
            url = entry.get("url") or f"https://www.youtube.com/watch?v={video_id}"
            duration = entry.get("duration") or 0
            is_short = (duration > 0 and duration <= 60) or ("/shorts/" in url)

            if video_type == "standard" and is_short:
                continue

            thumbnails = entry.get("thumbnails") or []
            thumbnail_url = (
                thumbnails[-1]["url"]
                if thumbnails and isinstance(thumbnails[-1], dict) and thumbnails[-1].get("url")
                else f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
            )

            views = entry.get("view_count") or 0
            uploader = entry.get("uploader") or entry.get("channel") or "Unknown Channel"
            raw_date = str(entry.get("upload_date") or "").strip()

            results.append({
                "id": video_id,
                "title": title,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "channel": uploader,
                "channel_url": entry.get("uploader_url") or "",
                "duration": duration,
                "duration_formatted": format_duration(duration),
                "view_count": views,
                "views_formatted": format_views(views),
                "upload_date": _format_upload_date(raw_date),
                "upload_date_raw": raw_date if len(raw_date) == 8 and raw_date.isdigit() else "",
                "thumbnail": thumbnail_url,
                "is_short": is_short,
                "subtitles_available": True,
            })

            if len(results) >= limit:
                break

        if sort_by == "views":
            results.sort(key=lambda x: x.get("view_count") or 0, reverse=True)
        elif sort_by == "date":
            results.sort(key=_parse_date_sort_key, reverse=True)

        return results

    def download_single_video(
        self,
        video_info: Union[Dict[str, Any], str, None] = None,
        options: Optional[Union[Dict[str, Any], str]] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        *,
        video_url: Optional[str] = None,
        quality: Optional[str] = None,
        download_subtitles: Optional[bool] = None,
        save_metadata: Optional[bool] = None,
        progress_hook: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """
        Download a single video with requested options.
        Supports both (video_info, options, progress_callback) and legacy app.py keyword args.
        """
        self.is_cancelled = False

        # Normalize legacy positional or keyword calling conventions
        opts: Dict[str, Any] = {}
        cb: Optional[Callable[[Dict[str, Any]], None]] = None
        if isinstance(options, str):
            # Legacy positional: download_single_video(url, quality, download_subtitles?, ...)
            if quality is None:
                quality = options
            if isinstance(progress_callback, bool) and download_subtitles is None:
                download_subtitles = progress_callback
            elif callable(progress_callback):
                cb = progress_callback
        elif isinstance(options, dict):
            opts = dict(options)
            if callable(progress_callback):
                cb = progress_callback
        elif callable(progress_callback):
            cb = progress_callback

        if cb is None and callable(progress_hook):
            cb = progress_hook

        resolved_url = video_url
        if not resolved_url:
            if isinstance(video_info, str):
                resolved_url = video_info
            elif isinstance(video_info, dict):
                resolved_url = video_info.get("url") or (
                    f"https://www.youtube.com/watch?v={video_info.get('id')}"
                    if video_info.get("id")
                    else None
                )
        if not resolved_url:
            raise ValueError("Missing video URL or video_info")

        resolved_quality = quality or opts.get("quality", "best")
        shorts_only = bool(opts.get("shorts_only") or opts.get("video_type") == "shorts")
        resolved_subtitles = bool(
            opts.get("download_subtitles", False) if download_subtitles is None else download_subtitles
        )
        resolved_metadata = bool(
            opts.get("save_metadata", False) if save_metadata is None else save_metadata
        )

        if shorts_only and resolved_quality == "audio_only":
            raise ValueError("shorts_only mode requires video output and cannot use audio_only quality")

        target_dir = opts.get("output_dir") or self.download_dir
        os.makedirs(target_dir, exist_ok=True)

        ydl_opts: Dict[str, Any] = {
            **self._base_ydl_opts(),
            "outtmpl": os.path.join(target_dir, "%(title).150B [%(id)s].%(ext)s"),
            "ffmpeg_location": self.ffmpeg_path,
            "ignoreerrors": not shorts_only,
            "concurrent_fragment_downloads": 8,
            "buffersize": 1024 * 1024,
            "http_chunk_size": 10485760,
            "retries": 10,
            "fragment_retries": 10,
            "nocheckcertificate": True,
        }

        if resolved_quality == "audio_only":
            ydl_opts.update({
                "format": "bestaudio/best",
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }],
            })
        elif shorts_only:
            width_caps = {
                "1080p": "[width<=1080]",
                "720p": "[width<=720]",
                "480p": "[width<=480]",
            }
            cap = width_caps.get(resolved_quality, "")
            ydl_opts["format"] = (
                f"bestvideo[vcodec^=avc1]{cap}[ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
                f"bestvideo[vcodec^=avc1]{cap}+bestaudio[acodec^=mp4a]/"
                f"bestvideo{cap}[ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo{cap}+bestaudio/best{cap}/best"
            )
            ydl_opts["merge_output_format"] = "mp4"
        else:
            height_caps = {
                "1080p": "[height<=1080]",
                "720p": "[height<=720]",
                "480p": "[height<=480]",
            }
            cap = height_caps.get(resolved_quality, "")
            ydl_opts["format"] = (
                f"bestvideo[vcodec^=avc1]{cap}[ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
                f"bestvideo{cap}[ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo{cap}+bestaudio/best{cap}/best"
            )
            ydl_opts["merge_output_format"] = "mp4"

        if resolved_subtitles:
            ydl_opts.update({
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": ["vi", "en"],
                "subtitlesformat": "srt/best",
            })

        if resolved_metadata:
            ydl_opts.update({
                "writeinfojson": True,
                "writedescription": True,
            })

        rejections: List[str] = []
        if shorts_only:
            def _shorts_match_filter(info_dict: Dict[str, Any], incomplete: bool = False) -> Optional[str]:
                if incomplete:
                    return None
                dur = info_dict.get("duration")
                w, h = _extract_dimensions_from_info(info_dict)
                if dur is not None:
                    try:
                        dur_val = float(dur)
                    except (TypeError, ValueError):
                        dur_val = 0.0
                    if dur_val <= 0 or dur_val > (SHORTS_MAX_DURATION + SHORTS_DURATION_TOLERANCE):
                        reason = (
                            f"Video rejected by Shorts filter: dimensions={w}x{h}, duration={dur}s"
                        )
                        rejections.append(reason)
                        return reason
                if w is not None or h is not None:
                    try:
                        wf = float(w or 0)
                        hf = float(h or 0)
                    except (TypeError, ValueError):
                        wf, hf = 0.0, 0.0
                    if (
                        wf <= 0
                        or hf <= 0
                        or hf <= wf
                        or abs((wf / hf) - SHORTS_TARGET_ASPECT) > SHORTS_ASPECT_TOLERANCE
                    ):
                        reason = (
                            f"Video rejected by Shorts filter: dimensions={w}x{h}, duration={dur}s"
                        )
                        rejections.append(reason)
                        return reason
                return None

            ydl_opts["match_filter"] = _shorts_match_filter

        def internal_hook(d: Dict[str, Any]) -> None:
            if self.is_cancelled:
                raise yt_dlp.utils.DownloadCancelled("Download cancelled by user")
            if cb:
                status = d.get("status")
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                speed = d.get("speed") or 0
                eta = d.get("eta") or 0
                percent = (downloaded / total * 100) if total > 0 else 0

                speed_str = (
                    f"{speed / 1024 / 1024:.1f} MB/s"
                    if speed > 1024 * 1024
                    else f"{speed / 1024:.0f} KB/s"
                )
                eta_str = f"{eta}s" if eta else "Calculating"

                cb({
                    "status": status,
                    "percent": round(percent, 1),
                    "downloaded_bytes": downloaded,
                    "total_bytes": total,
                    "speed": speed_str,
                    "eta": eta_str,
                    "filename": os.path.basename(d.get("filename", "")),
                })

        ydl_opts["progress_hooks"] = [internal_hook]

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            try:
                info = ydl.extract_info(resolved_url, download=True)
            except yt_dlp.utils.RejectedVideoReached as exc:
                raise ValueError(rejections[0] if rejections else str(exc)) from exc
            except yt_dlp.utils.DownloadCancelled as exc:
                raise RuntimeError("Download cancelled by user") from exc

            if self.is_cancelled:
                raise RuntimeError("Download cancelled by user")
            if rejections:
                raise ValueError(rejections[0])
            if not info:
                raise RuntimeError("Could not extract video information or download failed.")

            target_file = None
            for rd in info.get("requested_downloads") or []:
                fpath = rd.get("filepath")
                if fpath and os.path.exists(fpath):
                    target_file = fpath
                    break

            if not target_file:
                prepared_filename = ydl.prepare_filename(info)
                base, _ = os.path.splitext(prepared_filename)
                if resolved_quality == "audio_only":
                    target_file = base + ".mp3" if os.path.exists(base + ".mp3") else prepared_filename
                else:
                    target_file = base + ".mp4" if os.path.exists(base + ".mp4") else prepared_filename

        if not target_file or not os.path.exists(target_file):
            raise FileNotFoundError(f"Expected downloaded file not found: {target_file}")

        if resolved_quality != "audio_only":
            probe = self.probe_video_file(target_file)
            if shorts_only and not probe["is_vertical_9_16"]:
                try:
                    os.remove(target_file)
                except OSError:
                    pass
                raise ValueError(f"Downloaded file failed vertical 9:16 Shorts probe: {probe}")
        else:
            probe = {
                "width": 0,
                "height": 0,
                "duration": float(info.get("duration") or 0.0),
                "aspect_ratio": 0.0,
                "video_codec": None,
                "audio_codec": "mp3",
                "has_audio": True,
                "is_vertical_9_16": False,
            }

        youtube_language = _extract_youtube_language(info)
        if not youtube_language and isinstance(video_info, dict):
            lang_hint = video_info.get("youtube_language")
            if isinstance(lang_hint, str) and lang_hint.strip():
                youtube_language = lang_hint.strip()

        return {
            "id": info.get("id") or (video_info.get("id") if isinstance(video_info, dict) else None),
            "title": info.get("title") or (video_info.get("title") if isinstance(video_info, dict) else None),
            "channel": info.get("uploader") or info.get("channel"),
            "views": info.get("view_count"),
            "duration": probe["duration"] if probe["duration"] > 0 else info.get("duration"),
            "upload_date": info.get("upload_date"),
            "url": resolved_url,
            "file_path": target_file,
            "webpage_url": info.get("webpage_url") or resolved_url,
            "description": info.get("description"),
            "tags": info.get("tags") or [],
            "width": probe["width"],
            "height": probe["height"],
            "aspect_ratio": probe["aspect_ratio"],
            "has_audio": probe["has_audio"],
            "video_codec": probe["video_codec"],
            "audio_codec": probe["audio_codec"],
            "is_vertical_9_16": probe["is_vertical_9_16"],
            "youtube_language": youtube_language,
        }
