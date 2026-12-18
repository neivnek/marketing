# CẤU TRÚC HỆ THỐNG WORKSPACE `d:\ADS`

Tài liệu tổng hợp toàn bộ cấu trúc thư mục, chức năng từng phân hệ và luồng xử lý End-to-End (E2E) hiện tại trong workspace `d:\ADS`.

---

## 1. Sơ Đồ Cây Thư Mục Tổng Thể

```text
d:\ADS
├── crawVideoYoutube/          # [Module 1] TubeCrawler Pro Desktop (Shorts 9:16 + Auto Dub & Mask + OpenCut Coordinator)
├── pipeline/                  # [Module 2] Hybrid Zero-Cost Video Pipeline (17 modes: Auto Dub & Mask, Translate Dub, AI Video...)
├── OpenCut/                   # [Module 3] Trình chỉnh sửa video Timeline chạy local (Next.js + Bun + Rust/WASM)
├── fb-ad-video-studio/        # [Module 4] Content OS — Studio sản xuất video quảng cáo Facebook (FastAPI + Next.js + 16 AI Agents)
├── capcut_sync/               # [Module 5] Bộ script thao tác project CapCut (căn voice, che chữ, tạo tiêu đề, contact sheets)
├── ntd-labs/                  # [Module 6] Runtime Desktop PySide6/Qt6 & NTDLabsLauncher.exe
├── codex-antigravity-skills/  # [Module 7] AI Agent Skills (Orchestrator, Worker, Reviewer) & JSON Bridge
├── tests_e2e/                 # [Module 8] Bộ kiểm thử tự động 4 tầng (Features, Boundaries, Pairwise, Workflows)
├── output/                    # [Module 9] Dữ liệu đầu ra (SQLite DB Content OS, video review, tài liệu)
├── .tools/                    # Công cụ portable (FFmpeg/FFprobe, Python 3.10 embed, GH CLI, Render CLI)
├── .venv/                     # Python Virtual Environment cấp root
├── Start_TubeCrawlerPro.bat   # File chạy nhanh 1-click TubeCrawler Pro (ẩn console bằng pythonw.exe)
├── TubeCrawler Pro.lnk        # Shortcut khởi chạy 1-click (có bản sao trên Desktop)
├── WORKSPACE_ARCHITECTURE.md  # Tài liệu kiến trúc hệ thống này
├── .env                       # Biến môi trường & API keys dùng chung
├── .gitignore                 # Quy tắc bỏ qua file tạm, venv, node_modules, OpenCut/
├── ffmpeg-release-essentials.zip
└── python-3.10.11-embed-amd64.zip
```

---

## 2. Chi Tiết Từng Phân Hệ

### 2.1. `crawVideoYoutube/` — TubeCrawler Pro Desktop (E2E Coordinator)
Điểm điều phối trung tâm của luồng **Crawl YouTube Shorts 9:16 → Auto Lồng Tiếng & Che Phụ Đề → Chỉnh sửa trên OpenCut**.

```text
crawVideoYoutube/
├── app.py                     # PyWebView Backend (TubeCrawlerApi): search, start_download, auto_dub_and_export, save_dubbed_video, open_in_opencut
├── launch_gui.py              # Launcher import-safe dùng ctypes Win32 (không cần pywin32), tự tìm Python có pywebview
├── ui/
│   └── index.html             # Giao diện Desktop (TailwindCSS): khóa chế độ Shorts 9:16, chọn giọng Hoài My/Nam Minh, kiểu che phụ đề, Modal 2 nút kết quả
├── core/
│   ├── youtube_engine.py      # Tìm & tải Shorts 9:16 nghiêm ngặt (height > width, duration <= 60s + dung sai AAC), hậu kiểm ffprobe
│   ├── pipeline_bridge.py     # Subprocess bridge cô lập gọi pipeline (detect_video_language, process_crawled_video, run_auto_dub_mask)
│   ├── pipeline_worker.py     # Worker chạy bằng Python 3.11/3.12 của pipeline (3 chế độ: detect_language, translate_dub, auto_dub_mask)
│   ├── opencut_bridge.py      # Kiểm tra/khởi động server OpenCut local, chuyển mã sidecar H.264/AAC nếu cần, mở /editor/new?importPath=...
│   └── reporter.py            # Xuất/cập nhật báo cáo Excel Summary_Report.xlsx (kèm cột ngôn ngữ, trạng thái pipeline, đường dẫn kết quả)
├── tests/                     # Unit tests (test_shorts_engine.py, test_pipeline_bridge.py, test_launcher_and_spec.py)
├── TubeCrawlerPro.spec        # Cấu hình PyInstaller đóng gói kèm ui/, core/, ffmpeg/ffprobe, yt_dlp, xlsxwriter
├── build_dist.py & build.bat  # Script đóng gói executable
├── run.bat                    # Khởi chạy nhanh không hiện cửa sổ dòng lệnh
└── requirements.txt
```

---

### 2.2. `pipeline/` — Hybrid Zero-Cost Video Pipeline
Lõi xử lý video, dịch thuật, che phụ đề và tổng hợp giọng nói AI (ưu tiên các công cụ/thư viện miễn phí).

- **Entry Points**:
  - `app2.py`: Giao diện web Gradio (chạy qua `launch_local.py` / `KHOI_DONG.bat`).
  - `main.py`: Giao diện CLI chạy từng mode.
- **Thư viện lõi (`pipeline/core/`)**:
  - **AI & LLM**: `gemini_pool.py` (xoay vòng API key Gemini), `free_llm_pool.py`, `groq_client.py`, `router.py`, `config.py`.
  - **Âm thanh & Phụ đề**: `tts_engine.py` (Edge-TTS `vi-VN-HoaiMyNeural`, `vi-VN-NamMinhNeural`), `language_resolver.py`, `prosody_mapper.py`, `subtitle_gen.py`, `music_library.py`, `sfx_fetcher.py`.
  - **Video & FFmpeg**: `ffmpeg_utils.py`, `concat_helper.py`, `logo_remover.py`, `video_assembly_engine.py`, `overlay_renderer.py`, `social_proof_overlay.py`, `ugc_filters.py`, `pacing_enforcer.py`.
  - **B-Roll & Sản phẩm**: `broll_aggregator.py`, `pexels_client.py`, `unsplash_client.py`, `wikimedia_client.py`, `tiktok_scraper.py`, `stockpile_broll_curator.py`, `product_intelligence.py`, `visual_search_engine.py`.
- **17 Chế độ xử lý (`pipeline/modes/`)**:
  - `auto_dub_mask/` (**Chế độ Auto Lồng Tiếng & Xuất Video mới**):
    - Trích xuất phụ đề qua `youtube-transcript-api` → fallback `faster-whisper` (có retry `vad_filter=False`) → fallback thuyết minh từ tiêu đề nếu video chỉ có nhạc nền.
    - Dịch sang tiếng Việt miễn phí qua `deep-translator` (fallback LLM pool).
    - Tổng hợp giọng đọc Edge-TTS (Hoài My / Nam Minh) & đồng bộ thời lượng khớp video gốc.
    - Xuất FFmpeg **tắt hoàn toàn âm thanh gốc** (`-map [vout]` / `0:v:0` + `-map 1:a:0`, không ducking/mix nền) + che phụ đề đáy (`blur` bằng `crop+boxblur+overlay`, `black` bằng `drawbox`, hoặc `none`).
  - `translate_dub/`: Tự động nhận diện ngôn ngữ (`local_asr.py`), che phụ đề cũ, dịch và lồng tiếng cho luồng tải hàng loạt.
  - Các chế độ khác: `ai_broll`, `ai_content`, `auto`, `dub`, `dub_only`, `fb_shorts`, `full_remix`, `manual`, `news_ads`, `news_auto`, `news_pro`, `polish`, `pro_editor`, `science_explainer`, `ultimate_ad`.

---

### 2.3. `OpenCut/` — Trình Chỉnh Sửa Video Timeline Local
Trình dựng video web chạy cục bộ tại `http://localhost:3000`, được tích hợp trực tiếp làm bước hậu kỳ thủ công cuối cùng.

- `apps/web/`: Ứng dụng Next.js chạy trên Bun:
  - `src/app/api/health/route.ts`: Health check (`200 OK`) cho `opencut_bridge.py`.
  - `src/app/api/local-media/route.ts`: Stream file media local (hỗ trợ HTTP Range `206 Partial Content`, bảo mật chỉ cho phép loopback `localhost`/`127.0.0.1`).
  - `src/components/providers/editor-provider.tsx`: Tự động nhận query `/editor/new?importPath=<đường_dẫn_file>`, tải media vào OPFS/IndexedDB và đẩy thẳng lên **Main Track Timeline**.
- `apps/desktop/`: Cấu hình ứng dụng desktop.
- `rust/`: Module xử lý hiệu năng cao biên dịch sang WASM.
- `tests/verify_local_import.py`: Script kiểm chứng HTTP & Playwright nạp video vào timeline.

---

### 2.4. Các Phân Hệ Độc Lập & Hỗ Trợ Khác
- **`fb-ad-video-studio/` (Content OS)**: Hệ thống 16 AI Agents dựng video quảng cáo Facebook gồm `backend/` (FastAPI, REST `/api/content-os`, WebSocket `/ws`, SQLite store), `frontend/` (Next.js Dashboard), `templates/` (7 mẫu dựng sẵn), `scripts/` và `deploy/render/`.
- **`capcut_sync/`**: Các script Python (`align.py`, `apply_title_cover.py`, `clean_labels.py`, `clean_source.py`, `edit_project.py`, `make_title.py`, `render_timeline.py`, `make_contact_sheets.py`) can thiệp trực tiếp vào project CapCut (`original_project/`).
- **`ntd-labs/`**: Bộ bootstrap và launcher đóng gói runtime Python 3.12 + PySide6/Qt6.
- **`codex-antigravity-skills/`**: Bộ skill cho AI Agent (`antigravity-worker`, `codex-orchestrator`, `codex-reviewer`) kèm `bridge/bridge.py`.
- **`tests_e2e/`**: Bộ kiểm thử tự động 4 tầng (`test_tier1_features.py`, `test_tier2_boundaries.py`, `test_tier3_pairwise.py`, `test_tier4_workflows.py`) và thư viện hỗ trợ `helpers/` (`browser_utils.py`, `ffprobe_utils.py`, `media_factory.py`, `mock_yt_dlp.py`, `pipeline_spy.py`, `sut.py`).
- **`output/` & `.tools/`**: Thư mục lưu dữ liệu xuất (SQLite DB Content OS, video review) và bộ nhị phân portable (`ffmpeg`, `ffprobe`, `python310`, `cloud-cli`).

---

## 3. Luồng Hoạt Động End-to-End Hiện Tại

```mermaid
flowchart TD
    A[Mở TubeCrawler Pro bằng 1-click Desktop / Start_TubeCrawlerPro.bat] --> B[Tìm kiếm YouTube - Khóa chế độ Shorts 9:16]
    B --> C{Chọn thao tác}

    C -->|Tải hàng loạt| D[YouTubeEngine tải MP4 9:16 + ffprobe xác thực]
    D --> E[pipeline_bridge nhận diện ngôn ngữ]
    E -->|Tiếng Việt| F[Giữ nguyên âm thanh gốc]
    E -->|Tiếng nước ngoài + Bật Pipeline| G[Chạy translate_dub_pipeline]
    E -->|Tiếng nước ngoài + Tắt Pipeline| F

    C -->|Auto Lồng Tiếng & Xuất Video| H[Chọn Giọng Hoài My/Nam Minh + Kiểu che phụ đề]
    H --> I[Tự động tải Shorts 9:16 nếu chưa có trên máy]
    I --> J[Chạy auto_dub_mask_pipeline]
    J --> K[Transcript YouTube -> Fallback Whisper -> Fallback Tiêu đề]
    K --> L[Dịch tiếng Việt deep-translator -> Edge-TTS & đồng bộ thời lượng]
    L --> M[FFmpeg tắt 100% âm thanh gốc + Che phụ đề blur/black/none]
    M --> N{Popup kết quả 2 lựa chọn}

    N -->|1. Tải Video Về| O[Lưu & mở vị trí file trong thư mục đầu ra mặc định]
    N -->|2. Sửa lại bằng OpenCut| P[opencut_bridge tự bật localhost:3000 + chuẩn hóa H.264/AAC]
    F --> P
    G --> P
    P --> Q[Mở /editor/new?importPath=... -> Tự nạp video lên OpenCut Timeline]
```

---

## 4. Khởi Chạy Nhanh

| Phân hệ | Cách khởi chạy | Ghi chú |
| :--- | :--- | :--- |
| **TubeCrawler Pro (1-Click)** | Nháy đúp **`TubeCrawler Pro`** trên Desktop hoặc `d:\ADS\Start_TubeCrawlerPro.bat` | Chạy ngầm không hiện cửa sổ CMD, tự bật Pipeline & OpenCut khi cần |
| **TubeCrawler Pro (CLI)** | `d:\ADS\crawVideoYoutube\venv\Scripts\python.exe d:\ADS\crawVideoYoutube\launch_gui.py` | Khởi chạy từ terminal |
| **Video Pipeline (Gradio)** | `cd d:\ADS\pipeline && KHOI_DONG.bat` | Web UI tại `http://127.0.0.1:7860` |
| **OpenCut Editor (Local)** | `cd d:\ADS\OpenCut\apps\web && bun run start` (hoặc `bun run dev`) | Web Timeline tại `http://localhost:3000` |
| **Content OS (FB Studio)** | `cd d:\ADS\fb-ad-video-studio && ./START_CONTENT_OS.ps1` | Dashboard tại `http://127.0.0.1:3000/content-os` |
