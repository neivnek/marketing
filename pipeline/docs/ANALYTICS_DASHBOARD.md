# Business & Product Metrics Dashboard

## Mục tiêu

Tab **Hiệu quả** nối vòng đời của một video quảng cáo với kết quả kinh doanh:

```text
Tạo video → Đăng lên nền tảng → Đồng bộ campaign/creative
→ Ghép đơn hàng và người dùng → Tính KPI → Tạo biến thể tiếp theo
```

Phiên bản đầu dùng dữ liệu demo để duyệt giao diện. Logic hiển thị nằm trong
`core/analytics_dashboard.py`; giao diện Gradio nằm trong `app2.py`.

## Nền tảng có trong tài liệu dự án

| Nền tảng | Vai trò | Dữ liệu dự kiến |
|---|---|---|
| Meta Ads / Reels | Phân phối quảng cáo và Ad Spy | spend, impressions, views, conversions, campaign/creative ID |
| TikTok | Phân phối video và Ad Spy | spend, views, conversions, campaign/creative ID |
| YouTube Shorts | Phân phối video ngắn | views, engagement, traffic |
| Google Labs / NTD-LABS | Tạo ảnh và video | task, project, asset đầu ra; không phải nguồn doanh thu |
| Pipeline cục bộ | Tạo/render biến thể | tên file, mode, hook, thời gian hoàn tất, trạng thái |

Pexels, Pixabay và `yt-dlp` là nguồn B-roll, không phải nguồn KPI kinh doanh.

## Khóa nối nguồn dữ liệu

```ini
META_AD_ACCESS_TOKEN=
TIKTOK_AD_ACCESS_TOKEN=
YOUTUBE_API_KEY=
```

Không ghi khóa vào database, log hoặc HTML. Màn hình trạng thái chỉ kiểm tra biến môi trường
có tồn tại hay không.

## Khóa ghép dữ liệu

Mỗi lần xuất bản cần lưu tối thiểu:

```text
asset_id, output_filename, platform, campaign_id, ad_id, creative_id,
published_at, product_id, variant_name
```

Nguồn đơn hàng cần có:

```text
order_id, user_id, product_id, campaign_id, revenue, cost, ordered_at, refunded_at
```

Sự kiện sản phẩm cần có:

```text
user_registered, core_action_completed, purchase_completed,
subscription_cancelled, nps_submitted
```

## Công thức

- `Profit = Revenue - Spend`
- `ROI = Profit / Spend`
- `CAC = Spend / New customers`
- `LTV = ARPU × gross margin × average lifetime`
- `Conversion = Customers / Qualified video viewers`
- `Retention M1 = Customers active in next month / New customers in cohort`
- `NPS = % Promoters - % Detractors`

Các con số trong chế độ demo không phải dữ liệu thật và không dùng để ra quyết định ngân sách.

