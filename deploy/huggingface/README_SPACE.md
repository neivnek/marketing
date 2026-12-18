---
title: Short Video 9:16 Studio
emoji: 🎬
colorFrom: pink
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# Short Video 9:16 Automation Studio (100% Free OSS)

Ứng dụng web 5 bước tự động hóa video ngắn dọc `9:16` chạy hoàn toàn miễn phí trên **Hugging Face Spaces (Docker — 16GB RAM, 2 vCPU)**:

1. **Stage 1**: Tìm video dọc `9:16` (`<= 60s`) từ YouTube Shorts / Bilibili / Facebook Ads Library, **hoặc tải trực tiếp video từ máy tính** (có chế độ 1-Click Auto Lồng tiếng & Che phụ đề).
2. **Stage 2**: Nhận diện ngôn ngữ, lời thoại (ASR `faster-whisper`), phân tách người nói nam/nữ, dịch đa ngôn ngữ (`deep-translator`) và lồng tiếng miễn phí (`edge-tts` đa sắc thái).
3. **Stage 3**: Quét OCR tự động tìm phụ đề cứng & logo kênh (`RapidOCR`) và che bằng FFmpeg để xuất `master.mp4`.
4. **Stage 4**: Xem trước thành phẩm & chuyển sang Stage 5 (hoặc kết nối OpenCut nếu chạy local).
5. **Stage 5**: Tải về `master.mp4` hoặc **Nhân bản thông minh (Smart Cloning)** thành N biến thể (`PySceneDetect` + LLM miễn phí) và tải gói `.zip`.

## Biến môi trường tùy chọn (Space Settings -> Variables and secrets)
- `GROQ_API_KEY`: (Khuyên dùng, miễn phí tại https://console.groq.com) giúp gợi ý từ khóa & viết lại kịch bản Smart Cloning siêu nhanh.
- `GEMINI_API_KEY`: (Tùy chọn, miễn phí tại https://aistudio.google.com) dự phòng cho LLM.
- `TRANSLATE_DUB_WHISPER_MODEL`: Mặc định `base` (có thể đổi `tiny` để nhanh hơn hoặc `small` để chính xác hơn).
