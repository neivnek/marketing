import os
import re
import glob
import subprocess
import sys
import shutil
import json
import threading
import webview
from typing import List, Dict, Any, Optional

from core.youtube_engine import YouTubeEngine
from core.reporter import update_excel_summary
from core import pipeline_bridge
from core import opencut_bridge


class TubeCrawlerApi:
    def __init__(self, download_dir: Optional[str] = None):
        if download_dir:
            default_path = os.path.abspath(download_dir)
        elif os.path.exists("D:\\"):
            default_path = r"D:\YouTubeDownloads"
        else:
            default_path = os.path.join(os.path.expanduser("~"), "Downloads", "YouTubeDownloads")

        os.makedirs(default_path, exist_ok=True)
        self._engine = YouTubeEngine(download_dir=default_path)
        self._window = None
        self.latest_video_path: Optional[str] = None
        self.last_results: List[Dict[str, Any]] = []

    def _find_cached_video_by_id(self, video_id: Optional[str]) -> Optional[str]:
        """Look for an already downloaded/dubbed video file in download_dir matching `[video_id]`."""
        if not video_id or not isinstance(video_id, str):
            return None
        folder = self._engine.download_dir
        if not folder or not os.path.isdir(folder):
            return None
        escaped_id = re.escape(video_id)
        pattern = re.compile(rf"\[{escaped_id}\](?:_(?:auto_)?dubbed(?:_\d+)?)?\.(?:mp4|mkv|webm|mov)$", re.IGNORECASE)
        matches: List[str] = []
        try:
            for fname in os.listdir(folder):
                if pattern.search(fname):
                    full_p = os.path.join(folder, fname)
                    if os.path.isfile(full_p) and os.path.getsize(full_p) > 0:
                        matches.append(full_p)
        except OSError:
            return None
        if not matches:
            return None
        # Prefer dubbed version if available, otherwise newest mtime
        dubbed_pattern = re.compile(rf"\[{escaped_id}\]_(?:auto_)?dubbed(?:_\d+)?\.", re.IGNORECASE)
        dubbed = [
            m for m in matches
            if dubbed_pattern.search(os.path.basename(m))
        ]
        if dubbed:
            dubbed.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            return dubbed[0]
        matches.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return matches[0]

    def _find_cached_original_by_id(self, video_id: Optional[str]) -> Optional[str]:
        """Look for an already downloaded ORIGINAL source video file in download_dir matching `[video_id]`."""
        if not video_id or not isinstance(video_id, str):
            return None
        folder = self._engine.download_dir
        if not folder or not os.path.isdir(folder):
            return None
        escaped_id = re.escape(video_id)
        pattern = re.compile(rf"\[{escaped_id}\]\.(?:mp4|mkv|webm|mov)$", re.IGNORECASE)
        excluded_markers = ("_dubbed", "_auto_dubbed", "_opencut_h264")
        matches: List[str] = []
        try:
            for fname in os.listdir(folder):
                lower_name = fname.lower()
                if lower_name.startswith("translated_vietnamese_"):
                    continue
                if any(marker in lower_name for marker in excluded_markers):
                    continue
                if pattern.search(fname):
                    full_p = os.path.join(folder, fname)
                    if os.path.isfile(full_p) and os.path.getsize(full_p) > 0:
                        matches.append(full_p)
        except OSError:
            return None
        if not matches:
            return None
        matches.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return matches[0]

    def set_window(self, window):
        self._window = window

    def _emit_progress(self, payload_dict: Dict[str, Any]) -> None:
        if self._window:
            try:
                payload = json.dumps(payload_dict)
                self._window.evaluate_js(f"window.updateProgress({payload})")
            except Exception as e:
                print(f"Error evaluating JS progress: {e}", file=sys.stderr)

    def _get_free_space(self, path: str) -> str:
        try:
            drive = os.path.splitdrive(os.path.abspath(path))[0]
            usage = shutil.disk_usage(path)
            free_gb = usage.free / (1024 ** 3)
            return f"{free_gb:.1f} GB free on {drive}"
        except Exception:
            return "Unknown free space"

    def get_initial_state(self) -> Dict[str, Any]:
        return {
            "download_dir": self._engine.download_dir,
            "free_space_str": self._get_free_space(self._engine.download_dir),
            "latest_video_path": self.latest_video_path,
        }

    def browse_folder(self) -> Dict[str, Any]:
        if not self._window:
            return self.get_initial_state()

        selected = self._window.create_file_dialog(
            webview.FOLDER_DIALOG,
            directory=self._engine.download_dir
        )
        if selected and len(selected) > 0:
            new_dir = selected[0]
            if os.path.exists(new_dir):
                self._engine.download_dir = new_dir

        return self.get_initial_state()

    def open_output_folder(self):
        try:
            folder = os.path.abspath(self._engine.download_dir)
            if not os.path.exists(folder):
                os.makedirs(folder, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(folder)
            else:
                import subprocess
                subprocess.run(["open", folder])
        except Exception as e:
            print(f"Error opening folder: {e}", file=sys.stderr)

    def open_excel_report(self):
        try:
            excel_path = os.path.join(self._engine.download_dir, "Summary_Report.xlsx")
            if os.path.exists(excel_path):
                if sys.platform == "win32":
                    os.startfile(excel_path)
            else:
                self.open_output_folder()
        except Exception as e:
            print(f"Error opening excel report: {e}", file=sys.stderr)

    def search(self, query: str, limit: int = 20, video_type: str = "shorts", sort_by: str = "relevance") -> List[Dict[str, Any]]:
        # R1: Enforce YouTube Shorts 9:16 only
        return self._engine.search(
            query=query,
            limit=limit,
            video_type="shorts",
            sort_by=sort_by
        )

    def cancel_download(self):
        self._engine.cancel_download()

    def start_download(self, videos: List[Dict[str, Any]], options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        opts = dict(options or {})
        quality = str(opts.get("quality") or "best").strip() or "best"
        if quality == "audio_only":
            quality = "best"
        download_subtitles = bool(opts.get("download_subtitles", False))
        save_metadata = bool(opts.get("save_metadata", False))
        export_excel = bool(opts.get("export_excel", False))
        # R1: Enforce YouTube Shorts 9:16 only
        shorts_only = True
        opts["video_type"] = "shorts"
        enable_pipeline = bool(opts.get("enable_pipeline", False))

        downloaded_items: List[Dict[str, Any]] = []
        total = len(videos)

        for index, video in enumerate(videos):
            if self._engine.is_cancelled:
                break

            video_id = video.get("id")
            title = video.get("title", "")
            url = video.get("url") or f"https://www.youtube.com/watch?v={video_id}"

            self._emit_progress({
                "type": "item_start",
                "current": index + 1,
                "total": total,
                "id": video_id,
                "title": title,
            })

            def progress_hook(d, idx=index, vid=video_id, vtitle=title):
                self._emit_progress({
                    "type": "progress",
                    "current": idx + 1,
                    "total": total,
                    "id": vid,
                    "title": vtitle,
                    "percent": d.get("percent", 0),
                    "speed": d.get("speed", ""),
                    "eta": d.get("eta", ""),
                })

            try:
                dl_opts = {
                    "quality": quality,
                    "download_subtitles": download_subtitles,
                    "save_metadata": save_metadata,
                    "shorts_only": shorts_only,
                    "output_dir": self._engine.download_dir,
                }
                info = self._engine.download_single_video(
                    video_info=video,
                    options=dl_opts,
                    progress_callback=progress_hook,
                    video_url=url,
                    quality=quality,
                    download_subtitles=download_subtitles,
                    save_metadata=save_metadata,
                    progress_hook=progress_hook,
                )

                file_path = info.get("file_path")
                if file_path and os.path.isfile(file_path) and quality != "audio_only":
                    def _pipe_cb(ev: Dict[str, Any], idx=index, vid=video_id, vtitle=title):
                        self._emit_progress({
                            "type": "pipeline_progress",
                            "current": idx + 1,
                            "total": total,
                            "id": vid,
                            "title": vtitle,
                            "stage": ev.get("stage", ""),
                            "message": ev.get("message", ""),
                            "detected_language": ev.get("detected_language"),
                            "action": (ev.get("result") or {}).get("action"),
                        })

                    pipe_res = pipeline_bridge.process_crawled_video(
                        video_path=file_path,
                        enable_pipeline=enable_pipeline,
                        output_dir=self._engine.download_dir,
                        progress_callback=_pipe_cb,
                    )
                    info["detected_language"] = pipe_res.get("detected_language")
                    info["is_vietnamese"] = bool(pipe_res.get("is_vietnamese", False))
                    info["has_speech"] = bool(pipe_res.get("has_speech", False))
                    info["pipeline_triggered"] = bool(pipe_res.get("pipeline_triggered", False))
                    info["action"] = pipe_res.get("action", "kept_foreign_toggle_off")
                    info["final_video_path"] = pipe_res.get("final_video_path") or file_path
                else:
                    info["detected_language"] = info.get("youtube_language") or "unknown"
                    info["is_vietnamese"] = str(info["detected_language"]).lower().startswith("vi")
                    info["has_speech"] = False
                    info["pipeline_triggered"] = False
                    info["action"] = "kept_audio_only" if quality == "audio_only" else "kept_no_speech"
                    info["final_video_path"] = file_path

                self.latest_video_path = info.get("final_video_path") or info.get("file_path")
                downloaded_items.append(info)

                self._emit_progress({
                    "type": "item_complete",
                    "current": index + 1,
                    "total": total,
                    "id": info.get("id") or video_id,
                    "title": info.get("title") or title,
                    "file_path": info.get("file_path"),
                    "final_video_path": info.get("final_video_path"),
                    "detected_language": info.get("detected_language"),
                    "is_vietnamese": info.get("is_vietnamese"),
                    "pipeline_triggered": info.get("pipeline_triggered"),
                    "action": info.get("action"),
                })
            except Exception as e:
                print(f"Error downloading/processing {url}: {e}", file=sys.stderr)
                self._emit_progress({
                    "type": "item_error",
                    "current": index + 1,
                    "total": total,
                    "id": video_id,
                    "title": title,
                    "error": str(e),
                })

        self.last_results = list(downloaded_items)

        # Generate / Update Excel Summary Report if selected
        if export_excel and downloaded_items:
            try:
                update_excel_summary(downloaded_items, self._engine.download_dir)
            except Exception as e:
                print(f"Error writing Excel summary: {e}", file=sys.stderr)

        self._emit_progress({
            "type": "all_complete",
            "total": len(downloaded_items),
            "latest_video_path": self.latest_video_path,
            "results": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "file_path": item.get("file_path"),
                    "final_video_path": item.get("final_video_path"),
                    "detected_language": item.get("detected_language"),
                    "is_vietnamese": item.get("is_vietnamese"),
                    "pipeline_triggered": item.get("pipeline_triggered"),
                    "action": item.get("action"),
                }
                for item in downloaded_items
            ],
        })

        return {
            "success": True,
            "total_downloaded": len(downloaded_items),
            "latest_video_path": self.latest_video_path,
            "results": downloaded_items,
        }

    def auto_dub_and_export(self, video: Any, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Auto Dub & Mask (R2 + R3):
        1. Normalize `video` (dict or 1-item list).
        2. Check `_find_cached_original_by_id(video_id)`; if missing locally,
           auto-download the YouTube Shorts 9:16 source video first.
        3. Run `pipeline_bridge.run_auto_dub_mask(...)` with chosen voice & mask_style.
        4. Save output MP4 in `self._engine.download_dir` and return structured payload.
        """
        if isinstance(video, list):
            if not video:
                return {"success": False, "error": "Chưa chọn video nào để lồng tiếng."}
            video_dict = dict(video[0]) if isinstance(video[0], dict) else {}
        elif isinstance(video, dict):
            video_dict = dict(video)
        else:
            return {"success": False, "error": "Thông tin video không hợp lệ."}

        video_id = str(video_dict.get("id") or "").strip()
        title = str(video_dict.get("title") or "Untitled Short").strip() or "Untitled Short"
        url = video_dict.get("url") or (f"https://www.youtube.com/shorts/{video_id}" if video_id else "")

        if not video_id and not url:
            return {"success": False, "error": "Thiếu ID hoặc URL video để xử lý."}

        opts = dict(options or {})
        voice = str(opts.get("voice") or "vi-VN-HoaiMyNeural").strip() or "vi-VN-HoaiMyNeural"
        mask_style = str(opts.get("mask_style") or opts.get("mask_mode") or "blur").strip() or "blur"
        quality = str(opts.get("quality") or "best").strip() or "best"
        if quality == "audio_only":
            quality = "best"

        self._engine.is_cancelled = False

        try:
            self._emit_progress({
                "type": "auto_dub_progress",
                "stage": "checking_cache",
                "id": video_id,
                "title": title,
                "percent": 5,
                "message": "Đang kiểm tra video gốc trên máy...",
            })

            source_path = self._find_cached_original_by_id(video_id)
            if not source_path:
                self._emit_progress({
                    "type": "auto_dub_progress",
                    "stage": "downloading",
                    "id": video_id,
                    "title": title,
                    "percent": 10,
                    "message": "Chưa có trên máy — đang tự động tải YouTube Shorts 9:16...",
                })

                def _dl_hook(d: Dict[str, Any]) -> None:
                    raw_pct = float(d.get("percent", 0) or 0)
                    mapped_pct = min(34, max(10, 10 + int(raw_pct * 0.24)))
                    self._emit_progress({
                        "type": "auto_dub_progress",
                        "stage": "downloading",
                        "id": video_id,
                        "title": title,
                        "percent": mapped_pct,
                        "speed": d.get("speed", ""),
                        "eta": d.get("eta", ""),
                        "message": f"Đang tải video gốc ({raw_pct:.0f}%)...",
                    })

                dl_opts = {
                    "quality": quality,
                    "download_subtitles": False,
                    "save_metadata": False,
                    "shorts_only": True,
                    "output_dir": self._engine.download_dir,
                }
                dl_info = self._engine.download_single_video(
                    video_info=video_dict,
                    options=dl_opts,
                    progress_callback=_dl_hook,
                    video_url=url,
                    quality=quality,
                    download_subtitles=False,
                    save_metadata=False,
                    progress_hook=_dl_hook,
                )
                source_path = dl_info.get("file_path")
                if not source_path or not os.path.isfile(source_path):
                    raise RuntimeError("Không tải được file video gốc từ YouTube.")
            else:
                self._emit_progress({
                    "type": "auto_dub_progress",
                    "stage": "cached_source",
                    "id": video_id,
                    "title": title,
                    "percent": 32,
                    "message": "Đã có video gốc trên máy — chuyển sang bước xử lý...",
                })

            def _pipe_cb(ev: Dict[str, Any]) -> None:
                raw_pct = float(ev.get("percent", 0) or 0)
                mapped_pct = min(99, max(35, 35 + int(raw_pct * 0.64)))
                self._emit_progress({
                    "type": "auto_dub_progress",
                    "id": video_id,
                    "title": title,
                    "stage": ev.get("stage", "processing"),
                    "message": ev.get("message", "Đang chạy Auto Dub & Mask..."),
                    "percent": mapped_pct,
                    "detected_language": ev.get("detected_language"),
                })

            pipe_res = pipeline_bridge.run_auto_dub_mask(
                video_path=source_path,
                video_id=video_id or None,
                voice=voice,
                mask_style=mask_style,
                output_dir=self._engine.download_dir,
                progress_callback=_pipe_cb,
            )

            final_video_path = pipe_res.get("final_video_path")
            if not final_video_path or not os.path.isfile(final_video_path):
                raise RuntimeError("Không tìm thấy file video đầu ra sau khi lồng tiếng.")

            self.latest_video_path = final_video_path
            self._emit_progress({
                "type": "auto_dub_progress",
                "stage": "complete",
                "id": video_id,
                "title": title,
                "percent": 100,
                "final_video_path": final_video_path,
                "detected_language": pipe_res.get("detected_language"),
                "transcript_source": pipe_res.get("transcript_source"),
                "message": "Hoàn tất Auto Dub & Mask!",
            })

            return {
                "success": True,
                "id": video_id,
                "title": title,
                "source_video_path": source_path,
                "final_video_path": final_video_path,
                "output_dir": self._engine.download_dir,
                "voice": pipe_res.get("voice") or voice,
                "mask_style": pipe_res.get("mask_style") or mask_style,
                "transcript_source": pipe_res.get("transcript_source") or "unknown",
                "detected_language": pipe_res.get("detected_language"),
            }
        except Exception as e:
            print(f"Error in auto_dub_and_export for {url}: {e}", file=sys.stderr)
            self._emit_progress({
                "type": "auto_dub_progress",
                "stage": "error",
                "id": video_id,
                "title": title,
                "percent": 0,
                "error": str(e),
                "message": f"Lỗi: {str(e)}",
            })
            return {
                "success": False,
                "id": video_id,
                "title": title,
                "error": str(e),
            }

    def save_dubbed_video(self, video_path: Optional[str] = None) -> Dict[str, Any]:
        """Confirm dubbed video in default output/Downloads directory and reveal it in Explorer."""
        target_path = video_path or self.latest_video_path
        if not target_path or not os.path.isfile(str(target_path)):
            return {
                "success": False,
                "error": "Không tìm thấy file video đã lồng tiếng để lưu.",
            }

        abs_source = os.path.abspath(str(target_path))
        output_dir = os.path.abspath(self._engine.download_dir)
        os.makedirs(output_dir, exist_ok=True)

        if os.path.normcase(os.path.dirname(abs_source)) != os.path.normcase(output_dir):
            dest_path = os.path.join(output_dir, os.path.basename(abs_source))
            if os.path.normcase(dest_path) != os.path.normcase(abs_source):
                shutil.copy2(abs_source, dest_path)
            abs_path = os.path.abspath(dest_path)
        else:
            abs_path = abs_source

        self.latest_video_path = abs_path
        try:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", abs_path])
            else:
                self.open_output_folder()
        except Exception:
            self.open_output_folder()

        return {
            "success": True,
            "file_path": abs_path,
            "output_dir": os.path.dirname(abs_path),
        }

    def open_in_opencut(self, video_path: Optional[str] = None) -> Dict[str, Any]:
        target_path = video_path or self.latest_video_path
        if target_path and not os.path.isfile(str(target_path)):
            # Allow passing a video_id if a file in download_dir already matches [video_id]
            cached = self._find_cached_video_by_id(str(target_path))
            if cached:
                target_path = cached
        if not target_path:
            return {
                "success": False,
                "error": "Chưa có video nào được tải hoặc xử lý để mở trong OpenCut.",
            }
        try:
            res = opencut_bridge.open_video_in_opencut(target_path)
            self.latest_video_path = res.get("file_path") or target_path
            return res
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "file_path": target_path,
            }

    def browse_and_open_in_opencut(self) -> Dict[str, Any]:
        """Let the user pick an existing local video file from disk and open it in OpenCut."""
        if not self._window:
            return {
                "success": False,
                "error": "Chưa có video nào được tải hoặc xử lý để mở trong OpenCut.",
            }
        selected = self._window.create_file_dialog(
            webview.OPEN_DIALOG,
            directory=self._engine.download_dir,
            file_types=("Video Files (*.mp4;*.mkv;*.webm;*.mov)", "All files (*.*)"),
        )
        if selected and len(selected) > 0:
            chosen = selected[0]
            if chosen and os.path.isfile(chosen):
                self.latest_video_path = chosen
                return self.open_in_opencut(chosen)
        return {
            "success": False,
            "cancelled": True,
        }


def get_resource_path(relative_path: str) -> str:
    """Get absolute path to resource, compatible with PyInstaller and development."""
    if getattr(sys, 'frozen', False):
        base_candidates = [
            getattr(sys, '_MEIPASS', ''),
            os.path.dirname(sys.executable),
        ]
    else:
        base_candidates = [
            os.path.dirname(os.path.abspath(__file__)),
        ]

    for base in base_candidates:
        if base:
            cand = os.path.join(base, relative_path)
            if os.path.exists(cand):
                return cand
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)


def main():
    try:
        api = TubeCrawlerApi()
        html_file = get_resource_path(os.path.join("ui", "index.html"))

        window = webview.create_window(
            title="TubeCrawler Pro - YouTube Video & Metadata Scraper",
            url=html_file,
            js_api=api,
            width=1320,
            height=880,
            min_size=(1024, 640),
            background_color="#131316",
            text_select=True,
        )
        api.set_window(window)
        webview.start(debug=False)
    except Exception as e:
        import traceback
        if getattr(sys, 'frozen', False):
            log_dir = os.path.dirname(sys.executable)
        else:
            log_dir = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(log_dir, "crash.log"), "w", encoding="utf-8") as f:
            traceback.print_exc(file=f)


if __name__ == "__main__":
    main()
