"""Free local semantic graphics for beats that should explain, not decorate."""

from __future__ import annotations

import math
import re
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .models import VisualBeat


PALETTES = [
    ("#071827", "#0E3650", "#22D3EE", "#FACC15"),
    ("#15102B", "#39225C", "#A78BFA", "#FDE047"),
    ("#101B16", "#1F4935", "#34D399", "#FBBF24"),
]


def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def _wrapped(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:4]


def _arrow(draw: ImageDraw.ImageDraw, start: tuple[int, int], end: tuple[int, int], color: str, width: int = 7) -> None:
    draw.line([start, end], fill=color, width=width)
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    head = 18
    for offset in (2.55, -2.55):
        point = (end[0] + int(head * math.cos(angle + offset)), end[1] + int(head * math.sin(angle + offset)))
        draw.line([end, point], fill=color, width=width)


def _header(draw, beat: VisualBeat, width: int, font_file: str, accent: str, yellow: str) -> None:
    label_font = _font(font_file, max(18, width // 62))
    title_font = _font(font_file, max(30, width // 29))
    role = (beat.visual_role or beat.visual_function).upper()
    draw.rounded_rectangle((width * .055, width * .035, width * .20, width * .078), 12, fill=yellow)
    draw.text((width * .07, width * .043), role, font=label_font, fill="#111827")
    title = beat.semantic_intent or beat.semantic_subject
    y = width * .105
    for line in _wrapped(draw, title, title_font, int(width * .72))[:2]:
        draw.text((width * .06, y), line, font=title_font, fill="white")
        y += title_font.size * 1.15
    draw.rectangle((width * .06, y + 8, width * .20, y + 14), fill=accent)


def _circulation(draw, width, height, accent, yellow, progress: float):
    """Progressive body→heart→vessels explanation for circulation narration."""
    cy = int(height * .70)
    left, right = int(width * .12), int(width * .88)
    body_top, body_bottom = int(height * .53), int(height * .86)
    # Whale/body context first.
    draw.ellipse((left, body_top, right-int(width*.08), body_bottom), outline="#4B7890", width=7)
    draw.polygon([
        (right-int(width*.09), cy), (right, cy-int(height*.09)),
        (right-int(width*.03), cy), (right, cy+int(height*.09)),
    ], outline="#4B7890", fill="#123E58")
    hx, hy = int(width*.47), cy
    if progress > .18:
        r = max(18, int(min(width, height)*.035))
        draw.ellipse((hx-r, hy-r, hx, hy), fill="#F43F5E")
        draw.ellipse((hx, hy-r, hx+r, hy), fill="#F43F5E")
        draw.polygon([(hx-r, hy-r//3), (hx+r, hy-r//3), (hx, hy+r*2)], fill="#F43F5E")
    branches = [
        ((hx, hy), (int(width*.20), int(height*.62))),
        ((hx, hy), (int(width*.22), int(height*.79))),
        ((hx, hy), (int(width*.72), int(height*.59))),
        ((hx, hy), (int(width*.76), int(height*.80))),
    ]
    visible = max(0, math.ceil(len(branches) * max(0, progress-.30) / .70))
    for index, (start, end) in enumerate(branches[:visible]):
        color = "#FB4B5C" if index % 2 == 0 else "#38BDF8"
        _arrow(draw, start, end, color, 8)
        draw.ellipse((end[0]-8, end[1]-8, end[0]+8, end[1]+8), fill=yellow)
    if progress > .76:
        # Repeated pulses make the transport direction readable even when muted.
        for offset in (-38, 38):
            draw.ellipse((hx+offset-8, hy-8, hx+offset+8, hy+8), fill=yellow)


def _diagram(draw, width, height, accent, yellow, progress: float, semantic_text: str = ""):
    if re.search(r"\b(?:heart|blood|circulation|pump|flow|trái tim|máu|tuần hoàn|co bóp|oxy)\b", semantic_text, re.I):
        _circulation(draw, width, height, accent, yellow, progress)
        return
    cy = int(height * .68)
    xs = [int(width * .18), int(width * .50), int(width * .82)]
    visible = max(1, math.ceil(len(xs) * progress))
    for i, x in enumerate(xs[:visible]):
        radius = int(min(width, height) * (.075 if i != 1 else .10))
        draw.ellipse((x-radius, cy-radius, x+radius, cy+radius), fill=accent if i == 1 else "#123E58", outline=yellow, width=5)
        if i < visible - 1:
            _arrow(draw, (x+radius+12, cy), (xs[i+1]-radius-16, cy), yellow)


def _map(draw, width, height, accent, yellow, progress: float):
    cx, cy, radius = int(width*.5), int(height*.68), int(height*.20)
    draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), outline=accent, width=8)
    for scale in (.42, .72):
        draw.ellipse((cx-int(radius*scale), cy-radius, cx+int(radius*scale), cy+radius), outline="#5BA8C4", width=3)
    for offset in (-.5, 0, .5):
        y = cy + int(radius*offset)
        span = int(radius * math.sqrt(max(.05, 1-offset*offset)))
        draw.arc((cx-span, y-int(radius*.18), cx+span, y+int(radius*.18)), 0, 180, fill="#5BA8C4", width=3)
    angles = (-2.7, -1.2, -.15, .75)
    for angle in angles[:max(1, math.ceil(len(angles) * progress))]:
        ex, ey = cx + int(radius*1.65*math.cos(angle)), cy + int(radius*1.25*math.sin(angle))
        _arrow(draw, (cx+int(radius*.72*math.cos(angle)), cy+int(radius*.72*math.sin(angle))), (ex, ey), yellow, 5)
        draw.ellipse((ex-9, ey-9, ex+9, ey+9), fill=yellow)


def _chart(draw, width, height, accent, yellow, emphasis: str, progress: float):
    left, bottom = int(width*.23), int(height*.86)
    chart_w, chart_h = int(width*.58), int(height*.28)
    draw.line((left, bottom-chart_h, left, bottom, left+chart_w, bottom), fill="#94A3B8", width=4)
    values = (.22, .38, .55, .73, .96)
    bar_w = chart_w // 8
    visible = max(1, math.ceil(len(values) * progress))
    for i, value in enumerate(values[:visible]):
        x = left + chart_w*(i+1)//6
        top = bottom - int(chart_h*value)
        draw.rounded_rectangle((x-bar_w//2, top, x+bar_w//2, bottom), 8, fill=yellow if i == len(values)-1 else accent)
    if emphasis and progress > .72:
        big = _font("arial.ttf", max(36, width//20))
        draw.text((int(width*.72), int(height*.49)), emphasis, font=big, fill=yellow, anchor="mm")


def _timeline(draw, width, height, accent, yellow, progress: float):
    y, left, right = int(height*.70), int(width*.13), int(width*.87)
    draw.line((left, y, right, y), fill=accent, width=9)
    visible = max(1, math.ceil(4 * progress))
    for i in range(visible):
        x = left + (right-left)*i//3
        draw.ellipse((x-18, y-18, x+18, y+18), fill=yellow if i == 3 else accent, outline="white", width=3)
        draw.line((x, y-20, x, y-80 if i%2 else y+80), fill="#64748B", width=3)


def _comparison(draw, width, height, accent, yellow, progress: float, analogy: str = "", subject_world: str = ""):
    top, bottom, gap = int(height*.53), int(height*.89), int(width*.025)
    mid = width//2
    draw.rounded_rectangle((int(width*.08), top, mid-gap, bottom), 28, fill="#123E58", outline=accent, width=5)
    # Human silhouette gives every comparison an immediate familiar scale.
    hx, hy = int(width*.24), int(height*.78)
    draw.ellipse((hx-15, hy-105, hx+15, hy-75), fill="white")
    draw.line((hx, hy-75, hx, hy-15), fill="white", width=10)
    draw.line((hx, hy-55, hx-30, hy-25), fill="white", width=8)
    draw.line((hx, hy-55, hx+30, hy-25), fill="white", width=8)
    draw.line((hx, hy-15, hx-24, hy+28), fill="white", width=9)
    draw.line((hx, hy-15, hx+24, hy+28), fill="white", width=9)
    if progress > .38:
        draw.rounded_rectangle((mid+gap, top, int(width*.92), bottom), 28, fill="#2F2A16", outline=yellow, width=5)
        ox, oy = int(width*.72), int(height*.76)
        lower = f"{analogy} {subject_world}".casefold()
        if "world" in lower or "map" in lower:
            r = int(height*.10)
            draw.ellipse((ox-r, oy-r, ox+r, oy+r), outline=yellow, width=7)
            draw.ellipse((ox-r//2, oy-r, ox+r//2, oy+r), outline=yellow, width=3)
            draw.line((ox-r, oy, ox+r, oy), fill=yellow, width=3)
        elif "whale" in lower or "cá voi" in lower:
            # A recognizable whale silhouette keeps the comparison bound to
            # the same documentary subject instead of a generic icon card.
            draw.ellipse((ox-155, oy-58, ox+85, oy+48), fill=accent, outline=yellow, width=5)
            draw.polygon([(ox+70, oy), (ox+145, oy-70), (ox+120, oy),
                          (ox+145, oy+70)], fill=accent, outline=yellow)
            draw.polygon([(ox-10, oy+25), (ox+55, oy+88), (ox+25, oy+20)], fill=accent)
            draw.ellipse((ox-112, oy-18, ox-102, oy-8), fill="white")
        elif "elephant" in lower:
            draw.ellipse((ox-100, oy-70, ox+70, oy+35), fill=yellow)
            draw.ellipse((ox+45, oy-55, ox+105, oy+5), fill=yellow)
            for leg_x in (ox-65, ox+20, ox+70):
                draw.rectangle((leg_x, oy, leg_x+18, oy+75), fill=yellow)
        else:
            # Familiar car/bus silhouette.
            draw.rounded_rectangle((ox-120, oy-42, ox+120, oy+38), 18, fill=yellow)
            draw.polygon([(ox-70, oy-42), (ox-35, oy-85), (ox+55, oy-85), (ox+95, oy-42)], fill=yellow)
            draw.ellipse((ox-75, oy+20, ox-35, oy+60), fill="#111827")
            draw.ellipse((ox+45, oy+20, ox+85, oy+60), fill="#111827")
    if progress > .68:
        arrow_y = (top+bottom)//2
        _arrow(draw, (mid-int(width*.12), arrow_y), (mid+int(width*.12), arrow_y), yellow, 8)


def render_semantic_graphic(
    beat: VisualBeat,
    output_path: str,
    width: int,
    height: int,
    font_file: str,
    variant: int = 0,
    progress: float = 1.0,
) -> str:
    """Render a distinct, reusable local graphic that matches the beat's role."""
    bg, panel, accent, yellow = PALETTES[variant % len(PALETTES)]
    image = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(image)
    # Layered background makes the card feel like a designed scene, not a blank slide.
    draw.ellipse((-width*.2, -height*.6, width*.55, height*.7), fill=panel)
    for x in range(0, width, max(50, width//18)):
        draw.line((x, 0, x, height), fill="#173047", width=1)
    for y in range(0, height, max(50, height//12)):
        draw.line((0, y, width, y), fill="#173047", width=1)
    _header(draw, beat, width, font_file, accent, yellow)

    emphasis_match = re.search(r"\b\d[\d,.:%+-]*\b", beat.text_emphasis or beat.narration_span)
    emphasis = emphasis_match.group(0) if emphasis_match else ""
    kind = beat.visual_type
    if kind == "map":
        _map(draw, width, height, accent, yellow, progress)
    elif kind == "timeline":
        _timeline(draw, width, height, accent, yellow, progress)
    elif kind == "chart":
        _chart(draw, width, height, accent, yellow, emphasis, progress)
    elif kind == "comparison":
        _comparison(draw, width, height, accent, yellow, progress, beat.comparison, beat.subject_world)
    else:
        semantic_text = " ".join([beat.semantic_subject, beat.semantic_intent,
                                  beat.narration_span, beat.subject_world])
        _diagram(draw, width, height, accent, yellow, progress, semantic_text)

    footer_font = _font(font_file, max(17, width//68))
    if progress > .82:
        footer = " • ".join(textwrap.shorten(q, width=34, placeholder="…") for q in beat.queries[:2])
        draw.text((int(width*.06), int(height*.94)), footer, font=footer_font, fill="#94A3B8", anchor="lm")
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path, quality=94)
    return output_path
