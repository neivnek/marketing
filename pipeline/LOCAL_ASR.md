# Nhận diện local để tiết kiệm quota

Dịch và lồng tiếng mặc định dùng faster-whisper trên CPU (INT8, model `small`). Cài dependencies bằng `python -m pip install -r requirements.txt`. Lần đầu cần mạng để tải model; những lần sau dùng model đã lưu.

Trên workspace này, `KHOI_DONG_LOCAL.bat` dùng Python dự phòng trong `../.tools/python310` và các thư viện hiện có, dành cho trường hợp Python gốc của `.venv` không còn tồn tại.

Whisper nhận diện tiếng nguồn, giữ timestamp và bỏ khoảng im lặng. Chỉ văn bản được gửi tới API dịch, tối đa 40 câu hoặc khoảng 6000 ký tự mỗi lô. Nếu nguồn cùng ngôn ngữ đích, không gọi API dịch. Gemini được dùng khi có key; pool text dự phòng hiện có vẫn hoạt động. Không có Gemini key thì gọi pool text trực tiếp.

Bản nhận diện và từng lô dịch thành công được lưu trong `translate_dub_cache/local_asr` thuộc thư mục temp đã cấu hình. Giữ thư mục này để chạy tiếp sau lỗi. Đổi nội dung audio, model, tiếng nguồn hoặc tiếng đích sẽ chọn cache tương ứng.

Các biến tùy chọn trong `.env`:

```dotenv
TRANSLATE_DUB_ASR_BACKEND=local
TRANSLATE_DUB_WHISPER_MODEL=small
```

Local chưa hỗ trợ phân biệt người nói, nên dùng một giọng kể cả khi chọn nhiều người nói. Đặt `TRANSLATE_DUB_ASR_BACKEND=gemini` để dùng lại luồng audio nhiều người nói cũ. Kiểm định logo/phụ đề và TTS giữ cấu hình riêng; vẫn có thể dùng API. Chất lượng nhận diện phụ thuộc ngôn ngữ và âm thanh.
