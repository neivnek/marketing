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


def calculate_retention_scores(plan: RetentionPlan, window_sec: float = 5.0) -> list[dict]:
    """Calculate an explainable retention score for each short timeline window."""
    beats = sorted(plan.beats, key=lambda beat: beat.start_sec)
    if not beats:
        return []
    scores = []
    cursor, end_time = 0.0, max(beat.end_sec for beat in beats)
    while cursor < end_time:
        window = [beat for beat in beats if beat.start_sec < cursor + window_sec and beat.end_sec > cursor]
        if not window:
            cursor += window_sec
            continue
        visual_change = min(1.0, len(window) / 3.0)
        meaningful_count = 0
        for beat in window:
            for event in beat.internal_events:
                absolute_time = beat.start_sec + float(event.get("time", 0))
                if cursor <= absolute_time < cursor + window_sec:
                    meaningful_count += 1
            if beat.retention_event and cursor <= beat.retention_event.at_sec < cursor + window_sec:
                meaningful_count += 1
        meaningful_visual_events = min(1.0, meaningful_count / 3.0)
        semantic_match = sum(beat.semantic_relevance for beat in window) / len(window)
        motion = sum(1 for beat in window if beat.motion != "none" or beat.visual_type in {"footage", "archival"}) / len(window)
        novelty = len({beat.visual_type for beat in window}) / len(window)
        information_density = sum(beat.visual_density for beat in window) / len(window)
        audio_energy = sum(beat.importance for beat in window) / len(window)
        pattern_interrupt = 1.0 if any(beat.retention_event for beat in window) else 0.35
        score = (
            meaningful_visual_events * .25 + semantic_match * .23 + motion * .10
            + novelty * .12 + information_density * .12
            + audio_energy * .08 + pattern_interrupt * .06 + visual_change * .04
        )
        rounded = round(max(0.0, min(1.0, score)), 3)
        for beat in window:
            beat.retention_score = max(beat.retention_score, rounded)
        scores.append({
            "segment": [round(cursor, 2), round(min(end_time, cursor + window_sec), 2)],
            "score": rounded,
            "meaningful_visual_events": meaningful_count,
            "meaningful_event_density": round(meaningful_visual_events, 3),
            "visual_change": round(visual_change, 3),
            "semantic_match": round(semantic_match, 3),
            "motion": round(motion, 3),
            "novelty": round(novelty, 3),
            "information_density": round(information_density, 3),
            "audio_energy": round(audio_energy, 3),
        })
        cursor += window_sec
    plan.metadata["retention_scores"] = scores
    plan.metadata["average_retention_score"] = round(
        sum(item["score"] for item in scores) / len(scores), 3,
    ) if scores else 0.0
    return scores


def validate_boring_risk(plan: RetentionPlan) -> list[RiskDiagnostic]:
    beats = sorted(plan.beats, key=lambda b: b.start_sec)
    diagnostics: list[RiskDiagnostic] = []
    if not beats:
        return [_diag([type("B", (), {"start_sec": 0, "end_sec": 0, "beat_id": "none"})()],
                      "LOW_VISUAL_VARIETY", 1.0, "Timeline contains no visual beats", "replan_visuals")]

    reference_story = plan.metadata.get("editing_style") == "documentary_explainer_reference"
    for beat in beats:
        progressive = len(beat.internal_events) >= 3
        limit = (14.0 if reference_story else 10.0) if progressive else (2.8 if beat.start_sec < 10 else 4.5)
        if beat.duration > limit:
            diagnostics.append(_diag([beat], "SAME_VISUAL_TOO_LONG", beat.duration / 10,
                                     f"Visual holds for {beat.duration:.1f}s", "split_visual_beat"))
        if beat.duration > 4.0 and len(beat.internal_events) < 3:
            diagnostics.append(_diag([beat], "LONG_SHOT_WITHOUT_INTERNAL_PROGRESSION", .86,
                                     "Long scene has fewer than three meaningful internal events",
                                     "rebuild_scene_with_reveal_camera_or_information_layers"))
        if beat.semantic_relevance < 0.45:
            diagnostics.append(_diag([beat], "LOW_SEMANTIC_RELEVANCE", 1-beat.semantic_relevance,
                                     "Selected visual is weakly related to narration", "replace_asset_with_exact_subject"))
        if beat.generic_match:
            diagnostics.append(_diag([beat], "GENERIC_VISUAL_MATCH", 0.72,
                                     "Asset was marked as a generic fallback", "search_exact_entity_event_or_document"))
        if beat.asset_id and beat.asset_score < .36:
            diagnostics.append(_diag([beat], "LOW_ASSET_SCORE", .8,
                                     f"Selected asset score is only {beat.asset_score:.2f}",
                                     "replace_with_higher_ranked_asset"))

    for index in range(1, len(beats)):
        previous, current = beats[index - 1], beats[index]
        if current.queries and previous.queries and current.queries[0].casefold() == previous.queries[0].casefold():
            diagnostics.append(_diag([previous, current], "REPEATED_SEARCH_INTENT", .68,
                                     "Consecutive beats use the same primary search intent",
                                     "regenerate_query_from_current_semantic_intent"))

    arcs = {}
    for beat in beats:
        if beat.arc_id:
            arcs.setdefault(beat.arc_id, []).append(beat)
    for arc_id, arc in arcs.items():
        span = arc[-1].end_sec - arc[0].start_sec
        if span >= 9 and len({beat.visual_role for beat in arc}) < 3:
            diagnostics.append(_diag(arc, "WEAK_VISUAL_ARGUMENT", .84,
                                     f"{arc_id} does not progress through claim/evidence/mechanism/result roles",
                                     "rebuild_storyboard_arc_not_just_assets"))
        if span >= 9 and len({beat.shot_scale for beat in arc}) < 2:
            diagnostics.append(_diag(arc, "NO_SCALE_PROGRESSION", .82,
                                     f"{arc_id} stays at one visual scale",
                                     "rebuild_arc_with_whole_detail_internal_or_comparison"))
        if len({beat.subject_world for beat in arc if beat.subject_world}) > 1:
            diagnostics.append(_diag(arc, "BROKEN_SUBJECT_CONTINUITY", .88,
                                     f"{arc_id} jumps between unrelated subject worlds",
                                     "bind_every_shot_to_one_subject_world"))

    for beat in beats:
        if beat.visual_role == "mechanism" and beat.representation == "real_footage":
            diagnostics.append(_diag([beat], "MECHANISM_NEEDS_EXPLANATORY_VISUAL", .9,
                                     "An internal mechanism is assigned to generic real footage",
                                     "use_licensed_cgi_cross_section_or_local_composite"))
        if beat.representation in {"local_composite", "comparison_composite", "data_animation"} \
                and len(beat.internal_events) < 3:
            diagnostics.append(_diag([beat], "STATIC_ABSTRACT_GRAPHIC", .82,
                                     "Explanatory graphic lacks progressive information reveals",
                                     "add_internal_events_or_replace_with_visual_evidence"))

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
        # One reappearance is a deliberate visual callback in this preset;
        # three uses is still genuine repetition.
        repeat_limit = 2 if reference_story else 1
        if count > repeat_limit:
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

    ultra_short = [beat for beat in beats if beat.duration < .7]
    if len(ultra_short) / len(beats) > .25:
        diagnostics.append(_diag(ultra_short, "OVEREDITING", .82,
                                 "Too many sub-0.7-second cuts reduce comprehension",
                                 "merge_low_information_neighboring_beats"))

    hook = [b for b in beats if b.start_sec < 10]
    hook_events = sum(
        1 for beat in hook for event in beat.internal_events
        if beat.start_sec + float(event.get("time", 0)) < 10
    )
    if hook and hook_events < 4:
        diagnostics.append(_diag(hook, "WEAK_OPENING_VISUAL_DENSITY", 0.8,
                                 "Opening has too few meaningful visual events",
                                 "add_scale_reveal_camera_move_or_evidence_not_arbitrary_cuts"))

    for item in calculate_retention_scores(plan):
        if item["score"] < .48:
            window = [b for b in beats if b.start_sec < item["segment"][1] and b.end_sec > item["segment"][0]]
            diagnostics.append(_diag(window, "LOW_RETENTION_SCORE", 1.0 - item["score"],
                                     f"Retention score {item['score']:.2f} in this 5-second window",
                                     "revise_only_this_timeline_window"))
    return sorted(diagnostics, key=lambda d: d.severity, reverse=True)


def repair_high_risk_sections(plan: RetentionPlan, threshold: float = 0.75) -> RetentionPlan:
    diagnostics = validate_boring_risk(plan)
    high = [d for d in diagnostics if d.severity >= threshold]
    affected = {beat_id for d in high for beat_id in d.beat_ids}
    alternatives = ["archival", "map", "document", "diagram", "photo", "footage"]
    for index, beat in enumerate(plan.beats):
        if beat.beat_id not in affected:
            continue
        if beat.duration > 8.0 and len(beat.internal_events) < 3:
            beat.duration = 4.5
        if beat.duration > 4.0 and len(beat.internal_events) < 3:
            beat.internal_events = [
                {"time": 0.0, "event": "subject_enters"},
                {"time": round(beat.duration * .35, 2), "event": "camera_repositions"},
                {"time": round(beat.duration * .68, 2), "event": "information_reveals"},
            ]
        if beat.visual_type == "stock" or beat.generic_match:
            beat.visual_type = alternatives[index % len(alternatives)]
            beat.preferred_asset = beat.visual_type
            beat.generic_match = False
        if not beat.retention_event and index % 3 == 0:
            beat.retention_event = RetentionEvent(
                RetentionEventType.DIAGRAM.value if beat.visual_type == "diagram" else RetentionEventType.BIG_TEXT.value,
                beat.start_sec, "Local boring-risk repair", 0.6,
            )
    plan.revision_count += 1 if high else 0
    plan.diagnostics = validate_boring_risk(plan)
    plan.metadata["repaired_beat_ids"] = sorted(affected)
    calculate_retention_scores(plan)
    return plan
