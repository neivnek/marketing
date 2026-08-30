"""Structured boring-risk audit and local section repair."""

from __future__ import annotations

import statistics
from collections import Counter

from .models import RetentionEvent, RetentionEventType, RetentionPlan, RiskDiagnostic


def _diag(beats, risk, severity, reason, action):
    return RiskDiagnostic(
        segment=[round(beats[0].start_sec, 2), round(beats[-1].end_sec, 2)], risk=risk,
        severity=round(min(1.0, severity), 2), reason=reason,
        recommended_action=action, beat_ids=[b.beat_id for b in beats],
    )


def validate_boring_risk(plan: RetentionPlan) -> list[RiskDiagnostic]:
    beats = sorted(plan.beats, key=lambda b: b.start_sec)
    diagnostics: list[RiskDiagnostic] = []
    if not beats:
        return [_diag([type("B", (), {"start_sec": 0, "end_sec": 0, "beat_id": "none"})()],
                      "LOW_VISUAL_VARIETY", 1.0, "Timeline contains no visual beats", "replan_visuals")]

    for beat in beats:
        limit = 2.4 if beat.start_sec < 15 else 6.0
        if beat.duration > limit:
            diagnostics.append(_diag([beat], "SAME_VISUAL_TOO_LONG", beat.duration / 10,
                                     f"Visual holds for {beat.duration:.1f}s", "split_visual_beat"))
        if beat.semantic_relevance < 0.45:
            diagnostics.append(_diag([beat], "LOW_SEMANTIC_RELEVANCE", 1-beat.semantic_relevance,
                                     "Selected visual is weakly related to narration", "replace_asset_with_exact_subject"))
        if beat.generic_match:
            diagnostics.append(_diag([beat], "GENERIC_VISUAL_MATCH", 0.72,
                                     "Asset was marked as a generic fallback", "search_exact_entity_event_or_document"))

    # Sliding 30-second windows catch local monotony instead of regenerating all.
    start = 0.0
    end_time = max(b.end_sec for b in beats)
    while start < end_time:
        window = [b for b in beats if b.start_sec < start + 30 and b.end_sec > start]
        if window:
            cats = [b.visual_type for b in window]
            variety = len(set(cats)) / len(cats)
            if len(window) >= 4 and variety < 0.34:
                diagnostics.append(_diag(window, "LOW_VISUAL_VARIETY", 1-variety,
                                         f"Only {len(set(cats))} visual categories across {len(cats)} beats",
                                         "replace_selected_beats_with_map_document_photo_or_diagram"))
            for i in range(len(window)-2):
                run = window[i:i+3]
                if all(b.visual_type == "stock" for b in run):
                    diagnostics.append(_diag(run, "TOO_MANY_CONSECUTIVE_STOCK_CLIPS", 0.78,
                                             "Three consecutive stock clips", "replace_middle_stock_clip"))
            if not any(b.retention_event for b in window) and window[-1].end_sec-window[0].start_sec >= 22:
                diagnostics.append(_diag(window, "LONG_MONOLOGUE_WITHOUT_RETENTION_EVENT", 0.76,
                                         "Long section has no meaningful visual reset", "insert_semantic_retention_event"))
        start += 15.0

    asset_counts = Counter(b.asset_id for b in beats if b.asset_id)
    for asset_id, count in asset_counts.items():
        if count > 1:
            dupes = [b for b in beats if b.asset_id == asset_id]
            diagnostics.append(_diag(dupes, "REPEATED_ASSET", min(.95, .55 + .12*count),
                                     f"Asset '{asset_id}' appears {count} times", "replace_repeated_asset"))

    if len(beats) >= 5:
        durations = [round(b.duration, 1) for b in beats]
        if statistics.pstdev(durations) < 0.22:
            diagnostics.append(_diag(beats, "IDENTICAL_SHOT_DURATION_PATTERN", 0.82,
                                     "Shot durations have near-zero rhythmic variation", "vary_shot_durations_by_narrative_role"))
    static = [b for b in beats if b.visual_type in {"photo", "document", "map", "screenshot"}]
    if len(static) / len(beats) > .72:
        diagnostics.append(_diag(beats, "EXCESSIVE_STATIC_IMAGES", len(static)/len(beats),
                                 f"{len(static)}/{len(beats)} beats use static sources", "add_relevant_motion_footage_or_diagram"))

    hook = [b for b in beats if b.start_sec < 15]
    if hook and (len(hook) < 5 or sum(b.duration for b in hook)/len(hook) > 2.5):
        diagnostics.append(_diag(hook, "WEAK_OPENING_VISUAL_DENSITY", 0.8,
                                 "Opening does not refresh visuals densely enough", "split_hook_into_0_8_to_2_2_second_beats"))
    return sorted(diagnostics, key=lambda d: d.severity, reverse=True)


def repair_high_risk_sections(plan: RetentionPlan, threshold: float = 0.75) -> RetentionPlan:
    diagnostics = validate_boring_risk(plan)
    high = [d for d in diagnostics if d.severity >= threshold]
    affected = {beat_id for d in high for beat_id in d.beat_ids}
    alternatives = ["archival", "map", "document", "diagram", "photo", "footage"]
    for index, beat in enumerate(plan.beats):
        if beat.beat_id not in affected:
            continue
        if beat.duration > 6.0:
            beat.duration = 4.5
        if beat.visual_type == "stock" or beat.generic_match:
            beat.visual_type = alternatives[index % len(alternatives)]
            beat.generic_match = False
        if not beat.retention_event and index % 3 == 0:
            beat.retention_event = RetentionEvent(
                RetentionEventType.DIAGRAM.value if beat.visual_type == "diagram" else RetentionEventType.BIG_TEXT.value,
                beat.start_sec, "Local boring-risk repair", 0.6,
            )
    plan.revision_count += 1 if high else 0
    plan.diagnostics = validate_boring_risk(plan)
    plan.metadata["repaired_beat_ids"] = sorted(affected)
    return plan
