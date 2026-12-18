"""Demo analytics view for the business/product metrics UI.

The module deliberately keeps provider access behind a small adapter boundary.  The
UI can be reviewed with deterministic demo data today; Meta/TikTok/YouTube adapters
can replace ``_demo_rows`` without changing the dashboard contract.
"""

from __future__ import annotations

import html
import os
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class CampaignMetric:
    platform: str
    campaign: str
    creative: str
    spend: float
    revenue: float
    impressions: int
    views: int
    signups: int
    customers: int
    retained: int
    promoters: int
    detractors: int


_DEMO_ROWS = (
    CampaignMetric("Meta", "Gel tóc — Hook A", "magic_hook_1.mp4", 3_200_000, 11_900_000, 248_000, 74_400, 3_180, 428, 241, 92, 21),
    CampaignMetric("Meta", "Spa địa phương", "local_store_2.mp4", 2_100_000, 5_850_000, 161_000, 41_900, 1_470, 188, 89, 38, 18),
    CampaignMetric("TikTok", "Gel tóc — Hook B", "magic_hook_2.mp4", 2_650_000, 8_720_000, 313_000, 112_600, 4_020, 306, 149, 54, 28),
    CampaignMetric("TikTok", "Video remix UGC", "remix_main.mp4", 1_450_000, 3_280_000, 176_000, 68_900, 1_530, 118, 52, 21, 13),
    CampaignMetric("YouTube", "Shorts giải thích", "science_short.mp4", 980_000, 2_410_000, 96_000, 51_800, 1_060, 82, 41, 18, 9),
)


def _money(value: float) -> str:
    return f"{value / 1_000_000:.2f} triệu ₫"


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _safe_div(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def _selected_rows(platform: str) -> list[CampaignMetric]:
    if not platform or platform == "Tất cả nền tảng":
        return list(_DEMO_ROWS)
    return [row for row in _DEMO_ROWS if row.platform == platform]


def _sum(rows: Iterable[CampaignMetric], field: str) -> float:
    return sum(getattr(row, field) for row in rows)


def connection_rows() -> list[list[str]]:
    """Return provider readiness without ever exposing secret values."""
    providers = (
        ("Meta Ads", "META_AD_ACCESS_TOKEN", "Chi phí, chiến dịch, chuyển đổi", "Marketing API / ads_read"),
        ("TikTok Ads", "TIKTOK_AD_ACCESS_TOKEN", "Chi phí, lượt xem, chuyển đổi", "Commercial Content / Business API"),
        ("YouTube", "YOUTUBE_API_KEY", "Lượt xem, tương tác Shorts", "YouTube Data API"),
        ("Sản phẩm nội bộ", None, "Render, biến thể video, task hoàn tất", "Sự kiện cục bộ"),
    )
    result = []
    for name, env_name, data, method in providers:
        connected = env_name is None or bool(os.getenv(env_name, "").strip())
        result.append([name, "Đã sẵn sàng" if connected else "Chưa kết nối", data, method])
    return result


def _card(label: str, value: str, delta: str, tone: str = "good") -> str:
    return (
        f'<article class="metric-card {tone}"><div class="metric-label">{html.escape(label)}</div>'
        f'<div class="metric-value">{html.escape(value)}</div>'
        f'<div class="metric-delta">{html.escape(delta)}</div></article>'
    )


def render_dashboard(platform: str, period: str) -> tuple[str, list[list[object]], list[list[object]], str]:
    """Build summary HTML and tables for the selected provider.

    ``period`` is part of the public adapter contract. Demo data is a fixed 30-day
    fixture, so other periods are clearly labelled as projections rather than facts.
    """
    rows = _selected_rows(platform)
    spend = _sum(rows, "spend")
    revenue = _sum(rows, "revenue")
    views = _sum(rows, "views")
    signups = _sum(rows, "signups")
    customers = _sum(rows, "customers")
    retained = _sum(rows, "retained")
    promoters = _sum(rows, "promoters")
    detractors = _sum(rows, "detractors")
    responses = promoters + detractors + max(int(customers * 0.22), 1)

    profit = revenue - spend
    roi = _safe_div(profit, spend)
    cac = _safe_div(spend, customers)
    # Demo LTV: observed revenue/customer adjusted by 58% gross margin and 4.2-month lifetime.
    ltv = _safe_div(revenue, customers) * 0.58 * 4.2
    conversion = _safe_div(customers, views)
    retention = _safe_div(retained, customers)
    nps = (_safe_div(promoters, responses) - _safe_div(detractors, responses)) * 100

    note = "Dữ liệu mẫu 30 ngày"
    if period != "30 ngày qua":
        note = f"Bản xem trước cho {period.lower()} (dữ liệu mẫu chưa được phân bổ lại)"

    summary = f"""
    <section class="analytics-shell">
      <div class="analytics-head">
        <div><span class="eyebrow">TRUNG TÂM HIỆU QUẢ</span><h2>Từ video đã tạo đến doanh thu</h2>
        <p>{html.escape(note)} · Cập nhật lần cuối: vừa xong</p></div>
        <span class="data-badge">● Chế độ demo</span>
      </div>
      <div class="metric-grid">
        {_card("Doanh thu", _money(revenue), "+18,4% so với kỳ trước")}
        {_card("Lợi nhuận", _money(profit), f"ROI {_pct(roi)}")}
        {_card("CAC", f"{cac:,.0f} ₫", "Mục tiêu < 18.000 ₫", "warn" if cac > 18_000 else "good")}
        {_card("LTV", f"{ltv:,.0f} ₫", f"LTV/CAC {_safe_div(ltv, cac):.1f}×")}
        {_card("Retention M1", _pct(retention), "+3,2 điểm %")}
        {_card("NPS", f"{nps:.0f}", "Từ khảo sát sau mua")}
      </div>
      <div class="funnel-card">
        <div><strong>Phễu người dùng</strong><span>Hiển thị → xem video → đăng ký → mua → quay lại</span></div>
        <div class="funnel-row">
          <span style="--w:100%"><b>{int(_sum(rows, 'impressions')):,}</b> Hiển thị</span>
          <span style="--w:82%"><b>{int(views):,}</b> Lượt xem</span>
          <span style="--w:64%"><b>{int(signups):,}</b> Đăng ký</span>
          <span style="--w:46%"><b>{int(customers):,}</b> Khách hàng</span>
          <span style="--w:32%"><b>{int(retained):,}</b> Quay lại</span>
        </div>
        <small>Conversion lượt xem → khách hàng: <b>{_pct(conversion)}</b></small>
      </div>
    </section>
    """

    campaigns = []
    for row in rows:
        row_roi = _safe_div(row.revenue - row.spend, row.spend)
        row_cac = _safe_div(row.spend, row.customers)
        status = "Tăng ngân sách" if row_roi >= 1.5 and row.retained / max(row.customers, 1) >= 0.45 else "Theo dõi"
        campaigns.append([
            row.platform, row.campaign, row.creative, _money(row.spend), _money(row.revenue),
            _pct(row_roi), f"{row_cac:,.0f} ₫", status,
        ])

    cohort = [
        ["01–07/09", 482, "100%", "61%", "48%", "42%"],
        ["08–14/09", 536, "100%", "64%", "51%", "—"],
        ["15–21/09", 611, "100%", "67%", "—", "—"],
        ["22–28/09", 294, "100%", "—", "—", "—"],
    ]

    winner = max(rows, key=lambda item: _safe_div(item.revenue - item.spend, item.spend)) if rows else None
    action = (
        f"<div class='action-box'><b>Việc nên làm tiếp theo</b><ol>"
        f"<li>Tăng ngân sách có kiểm soát cho <b>{html.escape(winner.campaign)}</b>; đây là mẫu có ROI tốt nhất.</li>"
        f"<li>Tạo biến thể mới từ <b>{html.escape(winner.creative)}</b> trong tab Magic/Polish và giữ nguyên cấu trúc hook.</li>"
        f"<li>Kết nối API thật ở tab Nguồn dữ liệu, sau đó thay dữ liệu demo bằng báo cáo theo campaign ID.</li>"
        f"</ol></div>" if winner else "<div class='action-box'>Chưa có dữ liệu cho bộ lọc này.</div>"
    )
    return summary, campaigns, cohort, action

