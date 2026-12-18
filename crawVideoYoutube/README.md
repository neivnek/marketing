# 🎬 TubeCrawler Pro Desktop

**TubeCrawler Pro** là công cụ cào và tải video YouTube dạng Desktop App độc lập trên Windows. Ứng dụng được thiết kế UI/UX hiện đại bằng **Stitch MCP**, vận hành giao diện qua **PyWebView** và xử lý cào dữ liệu tốc độ cao bằng **yt-dlp** cùng trình ghép nối đa phương tiện **FFmpeg**.

---

## ✨ Tính Năng Nổi Bật

1. **Tìm kiếm video theo từ khóa (Keyword Search)**:
   - Tìm kiếm trực tiếp trên YouTube mà không cần nạp API Key hay nạp Cookie phức tạp.
   - Bộ lọc thông minh:
     - **Loại video**: Tất cả, Chỉ video dài, hoặc Chỉ YouTube Shorts.
     - **Sắp xếp**: Theo độ liên quan, Lượt xem cao nhất, hoặc Ngày đăng mới nhất.
     - **Số lượng kết quả**: 10, 20, 50, 100 video.
2. **Xem trước & Tích chọn linh hoạt (Preview & Batch Select)**:
   - Hiển thị danh sách kết quả trực quan với ảnh Thumbnail sắc nét, nhãn thời lượng, số lượt xem, ngày tải lên và kênh phát hành.
   - Cho phép click chọn từng video, "Chọn tất cả" hoặc "Bỏ chọn".
3. **Tùy chọn chất lượng & Định dạng linh hoạt**:
   - Tốt nhất có sẵn (Best MP4 + Audio).
   - 1080p Full HD, 720p HD, 480p SD.
   - Tách riêng âm thanh định dạng MP3 (192 kbps).
4. **Trích xuất trọn bộ dữ liệu & Phụ đề**:
   - **Phụ đề / Transcript**: Tải toàn bộ mọi ngôn ngữ phụ đề có sẵn (.srt / .vtt), bao gồm cả phụ đề gốc và phụ đề tự động (auto-generated).
   - **Metadata**: Lưu file thông tin `.info.json` và mô tả `.description.txt`.
   - **Báo cáo Excel tổng hợp**: Tự động tạo và cập nhật file `Summary_Report.xlsx` lưu toàn bộ danh sách video đã tải về thư mục.
5. **Chọn thư mục lưu trữ & Theo dõi dung lượng ổ cứng**:
   - Nút **Browse** cho phép đổi thư mục lưu file bất kỳ lúc nào.
   - Nút **Launch** mở nhanh thư mục lưu trữ trong Windows Explorer.
   - Hiển thị thời gian thực dung lượng trống còn lại của ổ cứng.

---

## 🛠️ Hướng Dẫn Cài Đặt & Sử Dụng (Dành Cho Người Dùng Mới)

### 1. Yêu cầu hệ thống
- Hệ điều hành: **Windows 10 / 11** (Hỗ trợ tốt nhất WebView2 mặc định của Windows).
- **Python 3.10** trở lên (Khuyến nghị Python 3.11). Khi cài Python hãy nhớ tích chọn **"Add Python to PATH"**.

### 2. Tải mã nguồn về máy
Mở Terminal / PowerShell và chạy lệnh:
```bash
git clone https://github.com/lvkhoinguyen/crawVideoYoutube.git
cd crawVideoYoutube
```

### 3. Cài đặt các thư viện phụ thuộc
*(Khuyến nghị) Tạo và kích hoạt môi trường ảo:*
```bash
python -m venv venv
venv\Scripts\activate
```

Cài đặt các gói cần thiết:
```bash
pip install -r requirements.txt
```

### 4. Khởi chạy ứng dụng
- **Cách 1 (Nhanh nhất)**: Nhấp đúp chuột vào file:
  ```
  run.bat
  ```
- **Cách 2**: Chạy trực tiếp qua terminal:
  ```bash
  python app.py
  ```

---

## 📦 Đóng Gói Thành File `.exe` Độc Lập (Tùy Chọn)
Nếu bạn muốn đóng gói toàn bộ công cụ thành một file `.exe` duy nhất để chia sẻ mà người nhận không cần cài đặt Python:

```bash
pip install pyinstaller
pyinstaller --noconsole --onefile --name "TubeCrawler" --add-data "ui;ui" --add-data "core;core" app.py
```
Sau khi hoàn tất, file chạy độc lập sẽ nằm trong thư mục `dist/TubeCrawler.exe`.

---

## 📁 Cấu Trúc Mã Nguồn

```
toolCrawVideoYoutube/
├── app.py                     # Entry point chính của Desktop App (PyWebView & API Bridge)
├── run.bat                    # Script nhấp đúp chạy nhanh trên Windows
├── requirements.txt           # Danh sách thư viện cần thiết
├── .gitignore                 # Cấu hình bỏ qua file rác / output khi đẩy lên GitHub
├── core/
│   ├── youtube_engine.py      # Module tìm kiếm & tải video qua yt-dlp + ffmpeg tích hợp
│   └── reporter.py            # Module xuất dữ liệu ra file Excel báo cáo
├── ui/
│   └── index.html             # Giao diện UI/UX được thiết kế bởi Stitch MCP
├── stitch_ui.html             # Bản thiết kế gốc từ Stitch MCP
└── screenshot.png             # Ảnh chụp giao diện thực tế
```
