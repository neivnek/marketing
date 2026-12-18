# Khám Phá Khoa Học — Director v4

Research → story/scientific review → semantic groups → directed shots → measured TTS → asset/frame selection → edit → caption/music → QA.

Sửa lỗi nguồn/review ngày 06/09: AI research chuyển câu hỏi thành tên hiện tượng tiếng Anh, tìm bài cụ thể rồi kiểm tra ý nghĩa trước khi viết. Không tìm dự phòng bằng một từ; cache nguồn cũ không qua kiểm tra này được tách phiên bản. Review v3 dùng mã câu và mã đoạn nguồn; code tự lấy nguyên văn, không bắt model chép lại trích dẫn. Mọi câu đều phải có quyết định; thiếu bằng chứng được báo riêng, không coi là lỗi JSON hoặc tự bỏ qua.

UI giữ nguyên. Chủ đề, câu hỏi, lĩnh vực và cấu trúc là ràng buộc sáng tạo; không chọn chuỗi loại cảnh cố định. Reference chỉ định hướng chất lượng, không dùng làm nguồn fact.

- director.py: viết và rà soát lời kể; nhóm nguyên văn theo id; mỗi nhóm nhiều shot có subject/action/environment, camera, queries, generation brief, transition, evidence và certainty. Kế hoạch dài chia phần có context và cache riêng.
- research.py: Wikipedia, liên kết tổ chức/nghiên cứu phù hợp, URL và tài liệu người dùng. Cache nguồn. Quote được đối chiếu nguyên văn; LLM đánh giá ý nghĩa. Đây không phải chứng minh khoa học độc lập.
- assets.py: Pexels, Wikimedia và local manifest; shortlist theo chủ thể, ranking theo metadata, kiểm tra frame mẫu qua Gemini, loại asset trùng theo id/hash và ảnh nhỏ. Lưu attribution và lý do chọn.
- voice.py: TTS/cache từng nhóm ý, đặt shot trong thời lượng giọng thực. Không ép toàn video bằng một tỷ lệ thời gian. Phụ đề dùng boundary events; phrase timing vẫn nội suy nếu provider chỉ trả SentenceBoundary.
- visuals.py: footage chuyển động thật, không loop; still motion theo brief; schematic có đối tượng và đường/sóng chuyển động, nhãn tránh chồng, chú thích không đúng tỷ lệ.
- audio.py: nhạc local theo mức năng lượng, ducking giọng, fade đầu/cuối. Không spam SFX. Shared renderer chỉ bật nhánh mới khi có director_version.

## Cache và chi phí

Giữ temp đã cấu hình: nguồn, script, Director, TTS, asset query/ranking/frame-review có cache riêng. Plan lưu cả khi lỗi. Dùng API đã cấu hình, không thay billing; quota free vẫn áp dụng. Nếu không có asset phù hợp sau đổi truy vấn hoặc schematic có nghĩa, dừng và giữ brief thay vì chèn cảnh generic.

Nếu dịch vụ kiểm tra hình ảnh không khả dụng, dừng với `VisualReviewUnavailable` và giữ contact sheet để kiểm duyệt/tiếp tục. Không tự đánh dấu asset đạt bằng metadata khi chưa xem ảnh; lỗi provider cũng không kích hoạt tìm cảnh thay thế liên tục. Plan ghi `render_status` để phân biệt bản dựng thành công với lần thử thất bại.

## Asset riêng

assets/science_broll/manifest.json là mảng object gồm path tương đối, title/description tiếng Anh mô tả chính xác, media_kind (video/image), license, artist, width, height, duration. Không lấy clip local ngẫu nhiên. Generation prompt là brief tái sử dụng; chưa có dịch vụ tạo ảnh/video photoreal tự động. Asset AI tự cung cấp phải ghi rõ reconstruction/illustration.

## QA và giới hạn

Kiểm tra thiếu/lặp narration, trích dẫn bịa, cảnh dài, still/schematic liên tiếp, ảnh nhỏ và asset trùng. Chặn final khi sơ đồ lấn át hoặc trùng asset. Frame review là lấy mẫu; không chứng minh mọi frame hay mọi fact. Tính đúng đắn khoa học vẫn cần review của người có chuyên môn khi dùng cho nội dung nhạy cảm. Không cam kết CGI điện ảnh cho mọi chủ đề với stock miễn phí.

Unit tests: tests/test_science_director.py. Test live: tests/science_e2e_demo.py (dùng API đã cấu hình).
