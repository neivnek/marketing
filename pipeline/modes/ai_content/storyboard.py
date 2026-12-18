"""Visual-argument storyboard planning before any asset search occurs."""

from __future__ import annotations

import re
from dataclasses import replace

from .models import (EditingStyle, Representation, RetentionPlan, ShotScale,
                     VisualRole)


ARC_PATTERNS = {
    "mechanism": re.compile(
        r"\b(?:how|why|mechanism|inside|internal|flow|circulation|structure|process|"
        r"bằng cách nào|vì sao|cơ chế|bên trong|dòng|tuần hoàn|cấu trúc|quá trình)\b", re.I,
    ),
    "scale": re.compile(
        r"\b(?:size|weight|height|length|distance|speed|pressure|tons?|meters?|percent|"
        r"kích thước|trọng lượng|chiều cao|chiều dài|khoảng cách|tốc độ|áp suất|tấn|mét|phần trăm|quốc gia)\b|\d",
        re.I,
    ),
    "discovery": re.compile(
        r"\b(?:discover|evidence|research|fossil|experiment|found|"
        r"khám phá|bằng chứng|nghiên cứu|hóa thạch|thí nghiệm|phát hiện)\b", re.I,
    ),
}

ARC_SEQUENCES = {
    "mechanism": [
        (VisualRole.ESTABLISH.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
        (VisualRole.EVIDENCE.value, ShotScale.CLOSE.value, Representation.ARCHIVE_EVIDENCE.value, "photo"),
        (VisualRole.MECHANISM.value, ShotScale.INTERNAL.value, Representation.LICENSED_CGI.value, "diagram"),
        (VisualRole.MECHANISM.value, ShotScale.MICRO.value, Representation.LOCAL_COMPOSITE.value, "infographic"),
        (VisualRole.ANALOGY.value, ShotScale.MEDIUM.value, Representation.COMPARISON_COMPOSITE.value, "comparison"),
        (VisualRole.CONSEQUENCE.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
    ],
    "scale": [
        (VisualRole.ESTABLISH.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
        (VisualRole.SCALE.value, ShotScale.MEDIUM.value, Representation.COMPARISON_COMPOSITE.value, "comparison"),
        (VisualRole.EVIDENCE.value, ShotScale.CLOSE.value, Representation.ARCHIVE_EVIDENCE.value, "photo"),
        (VisualRole.COMPARISON.value, ShotScale.WIDE.value, Representation.COMPARISON_COMPOSITE.value, "comparison"),
        (VisualRole.DATA.value, ShotScale.MEDIUM.value, Representation.DATA_ANIMATION.value, "chart"),
        (VisualRole.CONSEQUENCE.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
    ],
    "discovery": [
        (VisualRole.ESTABLISH.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
        (VisualRole.EVIDENCE.value, ShotScale.CLOSE.value, Representation.ARCHIVE_EVIDENCE.value, "archival"),
        (VisualRole.EVIDENCE.value, ShotScale.MACRO.value, Representation.ARCHIVE_EVIDENCE.value, "photo"),
        (VisualRole.RECONSTRUCTION.value, ShotScale.INTERNAL.value, Representation.LICENSED_CGI.value, "diagram"),
        (VisualRole.REVEAL.value, ShotScale.MEDIUM.value, Representation.LOCAL_COMPOSITE.value, "infographic"),
        (VisualRole.CONSEQUENCE.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
    ],
    "argument": [
        (VisualRole.ESTABLISH.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
        (VisualRole.EVIDENCE.value, ShotScale.MEDIUM.value, Representation.ARCHIVE_EVIDENCE.value, "photo"),
        (VisualRole.CAUSE.value, ShotScale.CLOSE.value, Representation.LOCAL_COMPOSITE.value, "diagram"),
        (VisualRole.EFFECT.value, ShotScale.INTERNAL.value, Representation.LICENSED_CGI.value, "diagram"),
        (VisualRole.COMPARISON.value, ShotScale.MEDIUM.value, Representation.COMPARISON_COMPOSITE.value, "comparison"),
        (VisualRole.CONSEQUENCE.value, ShotScale.WIDE.value, Representation.REAL_FOOTAGE.value, "footage"),
    ],
}

_NON_SUBJECT_TERMS = {
    "heart", "circulation", "blood", "mechanism", "process", "system",
    "science", "documentary", "explainer", "inside", "internal", "anatomy",
    "cơ", "chế", "quá", "trình", "hệ", "thống", "bên", "trong", "tuần", "hoàn",
}


def strict_subject_terms(subject_world: str) -> list[str]:
    """Return distinctive entity terms suitable for rejecting unrelated stock."""
    words = re.findall(r"[\w'-]+", subject_world.casefold(), re.UNICODE)
    useful = [word for word in words if len(word) >= 4 and word not in _NON_SUBJECT_TERMS]
    # The final entity token is usually the strongest discriminator:
    # "blue whale" -> whale, while keeping valid clips whose slug omits "blue".
    return useful[-1:] if useful else []


def stock_subject_query(subject_world: str, role: str, scale: str) -> str:
    """Keep stock search entity-led; narration fragments make stock APIs drift."""
    words = re.findall(r"[\w'-]+", subject_world.casefold(), re.UNICODE)
    entity = [word for word in words if word not in _NON_SUBJECT_TERMS]
    subject = " ".join(entity[:4]) or subject_world
    if role == VisualRole.CONSEQUENCE.value:
        suffix = "aerial ocean wide documentary"
    elif role == VisualRole.ESTABLISH.value:
        suffix = "swimming underwater ocean documentary"
    elif scale in {ShotScale.CLOSE.value, ShotScale.EXTREME_CLOSE.value, ShotScale.MACRO.value}:
        suffix = "close up documentary"
    else:
        suffix = "natural habitat documentary"
    return " ".join(f"{subject} {suffix}".split()[:8])


_COMPARISON_BEAT = re.compile(r"\b(?:compared|versus|vs|relative to|so với|đặt cạnh|tương đương)\b", re.I)
_MECHANISM_BEAT = re.compile(
    r"\b(?:heart|blood|circulation|pump|flow|inside|internal|network|"
    r"trái tim|máu|tuần hoàn|co bóp|bên trong|mạng lưới|đẩy|oxy)\b", re.I,
)
_CONSEQUENCE_BEAT = re.compile(
    r"\b(?:finally|therefore|as a result|return to|survive|"
    r"cuối cùng|vì vậy|kết quả|quay trở lại|tồn tại)\b", re.I,
)


def _arc_kind(text: str) -> str:
    scores = {name: len(pattern.findall(text)) for name, pattern in ARC_PATTERNS.items()}
    name, score = max(scores.items(), key=lambda item: item[1])
    return name if score else "argument"


def _analogy(text: str) -> str:
    lower = text.casefold()
    if re.search(r"\b(?:tons?|tấn|weight|trọng lượng)\b", lower):
        return "elephant and car silhouettes for familiar weight scale"
    if re.search(r"\b(?:meters?|kilometers?|mét|km|length|height|chiều dài|chiều cao)\b", lower):
        return "human and bus silhouettes on a shared length scale"
    if re.search(r"\b(?:speed|km/h|mph|tốc độ)\b", lower):
        return "car and aircraft on a shared speed scale"
    if re.search(r"\b(?:pressure|áp suất)\b", lower):
        return "water column and familiar machine pressure gauge"
    if re.search(r"%|\b(?:percent|phần trăm)\b", lower):
        return "100-person silhouette grid with the stated share highlighted"
    if re.search(r"\b(?:countries|country|quốc gia|world|thế giới)\b", lower):
        return "human-scale origin point expanding across a world map"
    if re.search(r"\b(?:time|years?|seconds?|năm|giây|thời gian)\b", lower):
        return "familiar calendar or human-life timeline"
    return ""


def _internal_events(duration: float, role: str, representation: str) -> list[dict]:
    if representation == Representation.DATA_ANIMATION.value:
        names = ["axis_appears", "subject_marker_appears", "curve_grows", "number_updates", "result_reveals"]
    elif representation == Representation.COMPARISON_COMPOSITE.value:
        names = ["subject_enters", "familiar_reference_enters", "shared_scale_appears", "difference_highlights", "result_reveals"]
    elif representation in {Representation.LICENSED_CGI.value, Representation.LOCAL_COMPOSITE.value}:
        names = ["subject_context", "camera_push", "structure_highlights", "internal_layer_reveals", "mechanism_animates", "result_reveals"]
    else:
        names = ["subject_enters", "camera_repositions", "detail_reveals", "evidence_highlights"]
    event_count = min(len(names), max(2, round(duration / 1.25)))
    if duration >= 4:
        event_count = max(4, event_count)
    return [
        {"time": round(duration * index / max(1, event_count), 2), "event": name}
        for index, name in enumerate(names[:event_count])
    ]


def _relation(current_scale: str, next_scale: str) -> str:
    inward = [ShotScale.WIDE.value, ShotScale.MEDIUM.value, ShotScale.CLOSE.value,
              ShotScale.EXTREME_CLOSE.value, ShotScale.MACRO.value,
              ShotScale.INTERNAL.value, ShotScale.MICRO.value]
    current_index = inward.index(current_scale)
    next_index = inward.index(next_scale)
    if next_index > current_index:
        return "push_into_subject"
    if next_index < current_index:
        return "zoom_out_to_context"
    return "match_subject_or_action"


def _shot_query(beat, subject_world: str) -> list[str]:
    representation_phrase = {
        Representation.REAL_FOOTAGE.value: "cinematic real footage",
        Representation.ARCHIVE_EVIDENCE.value: "documentary evidence archive",
        Representation.LICENSED_CGI.value: "3D visualization cross section animation",
        Representation.LOCAL_COMPOSITE.value: "mechanism cutaway visual explanation",
        Representation.COMPARISON_COMPOSITE.value: "scale comparison familiar object",
        Representation.DATA_ANIMATION.value: "progressive animated data visualization",
    }[beat.representation]
    camera = {
        ShotScale.WIDE.value: "wide establishing shot",
        ShotScale.MEDIUM.value: "medium shot",
        ShotScale.CLOSE.value: "close up",
        ShotScale.EXTREME_CLOSE.value: "extreme close up",
        ShotScale.MACRO.value: "macro detail",
        ShotScale.INTERNAL.value: "internal cutaway",
        ShotScale.MICRO.value: "microscopic view",
    }[beat.shot_scale]
    subject = " ".join(beat.semantic_subject.split()[:6])
    purpose = beat.visual_role.replace("_", " ")
    options = [
        f"{subject_world} {subject} {camera} {representation_phrase} {purpose}",
        f"{subject_world} {camera} {purpose} {representation_phrase}",
        f"{subject_world} {subject} {representation_phrase}",
    ]
    return [" ".join(query.split()[:14]) for query in options]


def _consolidate_for_documentary(plan: RetentionPlan) -> None:
    consolidated = []
    for beat in plan.beats:
        if consolidated and consolidated[-1].narration_span == beat.narration_span:
            consolidated[-1].duration = round(consolidated[-1].duration + beat.duration, 3)
        else:
            consolidated.append(replace(beat))
    cursor = 0.0
    for beat in consolidated:
        beat.start_sec = round(cursor, 3)
        cursor += beat.duration
    plan.beats = consolidated


def _sequence_positions(beat_count: int, sequence_length: int, kind: str) -> list[int]:
    """Keep establish→mechanism→comparison→result even in a short arc."""
    if kind == "scale":
        scale_presets = {
            1: [0], 2: [0, 5], 3: [0, 1, 5],
            4: [0, 1, 3, 5], 5: [0, 1, 2, 3, 5],
        }
        if beat_count in scale_presets:
            return scale_presets[beat_count]
    if kind == "mechanism":
        mechanism_presets = {
            1: [0], 2: [0, 5], 3: [0, 2, 5],
            4: [0, 1, 2, 5], 5: [0, 1, 2, 4, 5],
        }
        if beat_count in mechanism_presets:
            return mechanism_presets[beat_count]
    presets = {
        1: [0], 2: [0, sequence_length - 1],
        3: [0, 2, sequence_length - 1],
        4: [0, 2, sequence_length - 2, sequence_length - 1],
        5: [0, 1, 2, sequence_length - 2, sequence_length - 1],
    }
    if beat_count in presets:
        return presets[beat_count]
    return [index % sequence_length for index in range(beat_count)]


def build_visual_storyboard(
    plan: RetentionPlan,
    topic: str,
    editing_style: str,
    subject_world: str = "",
) -> RetentionPlan:
    """Build connected visual arcs and shot logic before asset retrieval."""
    if editing_style == EditingStyle.DOCUMENTARY_EXPLAINER_REFERENCE.value:
        _consolidate_for_documentary(plan)
    subject_world = " ".join((subject_world or topic).split()[:8])
    arc_target = 18.0 if editing_style == EditingStyle.DOCUMENTARY_EXPLAINER_REFERENCE.value else 12.0
    if editing_style == EditingStyle.DOCUMENTARY_EXPLAINER_REFERENCE.value:
        total_duration = sum(beat.duration for beat in plan.beats)
        desired_arcs = max(1, round(total_duration / arc_target))
        arc_count = min(desired_arcs, max(1, len(plan.beats) // 3))
        arcs = []
        for arc_index in range(arc_count):
            start = round(arc_index * len(plan.beats) / arc_count)
            end = round((arc_index + 1) * len(plan.beats) / arc_count)
            arcs.append(plan.beats[start:max(start + 1, end)])
    else:
        arcs, current, current_duration = [], [], 0.0
        for beat in plan.beats:
            if current and current_duration >= arc_target:
                arcs.append(current)
                current, current_duration = [], 0.0
            current.append(beat)
            current_duration += beat.duration
        if current:
            arcs.append(current)

    arc_records = []
    for arc_index, arc in enumerate(arcs):
        arc_text = " ".join(beat.narration_span for beat in arc)
        kind = _arc_kind(arc_text)
        sequence = ARC_SEQUENCES[kind]
        positions = _sequence_positions(len(arc), len(sequence), kind)
        analogy = _analogy(arc_text)
        for index, beat in enumerate(arc):
            role, scale, representation, visual_type = sequence[positions[index]]
            # A quantitative beat earns an explicit visual analogy even when it
            # appears between the fixed arc milestones.
            beat_analogy = _analogy(beat.narration_span) or analogy
            narration = beat.narration_span
            # Fixed arc milestones provide structure; the sentence itself gets
            # the final say so a comparison line never receives a mechanism shot.
            if _CONSEQUENCE_BEAT.search(narration):
                role, scale = VisualRole.CONSEQUENCE.value, ShotScale.WIDE.value
                representation, visual_type = Representation.REAL_FOOTAGE.value, "footage"
            elif _COMPARISON_BEAT.search(narration):
                role, scale = VisualRole.COMPARISON.value, ShotScale.MEDIUM.value
                representation, visual_type = Representation.COMPARISON_COMPOSITE.value, "comparison"
                beat_analogy = f"human and {subject_world} silhouettes on one shared scale"
            elif _MECHANISM_BEAT.search(narration):
                role, scale = VisualRole.MECHANISM.value, ShotScale.INTERNAL.value
                representation, visual_type = Representation.LOCAL_COMPOSITE.value, "diagram"
            if beat_analogy and role in {VisualRole.SCALE.value, VisualRole.COMPARISON.value,
                                        VisualRole.ANALOGY.value, VisualRole.DATA.value}:
                representation, visual_type = Representation.COMPARISON_COMPOSITE.value, "comparison"
            beat.arc_id = f"arc_{arc_index + 1:02d}_{kind}"
            beat.visual_role = role
            beat.shot_scale = scale
            beat.representation = representation
            beat.visual_type = visual_type
            beat.preferred_asset = visual_type
            beat.comparison = beat_analogy
            beat.subject_world = subject_world
            beat.visual_question = (
                f"What must the viewer see to understand and believe the {role} of "
                f"{beat.semantic_subject}?"
            )
            beat.visual_answer = (
                f"Show {beat.semantic_subject} at {scale} scale "
                f"using {representation}, then reveal {role}."
            )
            beat.internal_events = _internal_events(beat.duration, role, representation)
            beat.queries = _shot_query(beat, subject_world)
        for index, beat in enumerate(arc):
            next_beat = arc[index + 1] if index + 1 < len(arc) else None
            beat.next_visual_relation = (
                _relation(beat.shot_scale, next_beat.shot_scale)
                if next_beat else "return_to_subject_world"
            )
        arc_records.append({
            "arc_id": arc[0].arc_id, "kind": kind,
            "start_sec": round(arc[0].start_sec, 2), "end_sec": round(arc[-1].end_sec, 2),
            "progression": [beat.visual_role for beat in arc],
            "scales": [beat.shot_scale for beat in arc],
            "subject_world": subject_world, "analogy": analogy,
        })
    plan.metadata["visual_arcs"] = arc_records
    plan.metadata["editing_style"] = editing_style
    plan.metadata["storyboard_before_asset_search"] = True
    plan.metadata["retention_metric"] = "meaningful_visual_events"
    return plan
