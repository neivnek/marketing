"""Deterministic retention planner operating on a completed script."""

from __future__ import annotations

import re
from itertools import cycle

from .models import (ContentFormat, EditingStyle, ReferenceEditingProfile,
                     RetentionEvent, RetentionEventType, RetentionPlan,
                     VisualBeat, VisualFunction)


FORMAT_VISUALS = {
    ContentFormat.HISTORY.value: ["archival", "text", "document", "map", "photo", "diagram"],
    ContentFormat.MYSTERY.value: ["document", "map", "photo", "footage", "text", "archival"],
    ContentFormat.BIOGRAPHY.value: ["photo", "archival", "map", "document", "footage"],
    ContentFormat.EXPLAINER.value: ["footage", "diagram", "text", "stock", "photo"],
    ContentFormat.NEWS_EXPLAINER.value: ["footage", "map", "document", "diagram", "archival"],
    ContentFormat.LIST.value: ["text", "footage", "photo", "diagram", "stock"],
    ContentFormat.STORY.value: ["footage", "photo", "map", "document", "archival"],
    ContentFormat.DOCUMENTARY.value: ["footage", "archival", "photo", "map", "document", "diagram"],
    ContentFormat.KNOWLEDGE.value: ["footage", "diagram", "infographic", "photo", "chart"],
    ContentFormat.TECHNOLOGY.value: ["screenshot", "footage", "diagram", "text", "comparison"],
    ContentFormat.BUSINESS.value: ["footage", "chart", "map", "document", "timeline"],
    ContentFormat.REVIEW.value: ["footage", "comparison", "screenshot", "text", "photo"],
    ContentFormat.LIFESTYLE.value: ["footage", "photo", "comparison", "infographic", "stock"],
}

EVENT_BY_VISUAL = {
    "map": RetentionEventType.MAP.value, "document": RetentionEventType.DOCUMENT.value,
    "diagram": RetentionEventType.DIAGRAM.value, "archival": RetentionEventType.ARCHIVAL.value,
    "photo": RetentionEventType.PHOTO.value, "text": RetentionEventType.BIG_TEXT.value,
    "chart": RetentionEventType.NUMBER_REVEAL.value,
    "timeline": RetentionEventType.TIMELINE.value,
    "comparison": RetentionEventType.BEFORE_AFTER.value,
    "infographic": RetentionEventType.DIAGRAM.value,
}

STYLE_DEFAULT_BY_FORMAT = {
    ContentFormat.MYSTERY.value: EditingStyle.CINEMATIC.value,
    ContentFormat.HISTORY.value: EditingStyle.DOCUMENTARY.value,
    ContentFormat.BIOGRAPHY.value: EditingStyle.DOCUMENTARY.value,
    ContentFormat.STORY.value: EditingStyle.STORY.value,
    ContentFormat.DOCUMENTARY.value: EditingStyle.DOCUMENTARY.value,
    ContentFormat.KNOWLEDGE.value: EditingStyle.EDUCATIONAL.value,
    ContentFormat.TECHNOLOGY.value: EditingStyle.FAST.value,
    ContentFormat.REVIEW.value: EditingStyle.FAST.value,
}

STYLE_PACING = {
    EditingStyle.DOCUMENTARY_EXPLAINER_REFERENCE.value: {
        "hook": [1.4, 2.2, 3.0, 1.8], "body": [4.2, 5.6, 7.2, 4.8], "interrupt": 14.0,
    },
    EditingStyle.FAST.value: {
        "hook": [0.8, 1.15, 1.7, 1.0, 2.1], "body": [1.4, 2.1, 2.8, 1.7, 3.2], "interrupt": 9.0,
    },
    EditingStyle.BALANCED.value: {
        "hook": [1.0, 1.5, 2.2, 1.3, 2.4], "body": [1.8, 2.7, 3.8, 2.2, 4.4], "interrupt": 12.0,
    },
    EditingStyle.CINEMATIC.value: {
        "hook": [1.4, 2.1, 2.8, 1.7], "body": [3.2, 4.8, 5.8, 3.8], "interrupt": 15.0,
    },
    EditingStyle.DOCUMENTARY.value: {
        "hook": [1.2, 1.9, 2.6, 1.5], "body": [2.8, 4.1, 5.2, 3.3], "interrupt": 14.0,
    },
    EditingStyle.EDUCATIONAL.value: {
        "hook": [1.0, 1.6, 2.3, 1.25], "body": [2.2, 3.2, 4.6, 2.6], "interrupt": 11.0,
    },
    EditingStyle.STORY.value: {
        "hook": [1.2, 1.8, 2.5, 1.5], "body": [2.7, 4.0, 5.4, 3.2], "interrupt": 14.0,
    },
}

FUNCTION_PROGRESSION = {
    VisualFunction.SHOW.value: ["footage", "photo", "infographic", "map"],
    VisualFunction.EXPLAIN.value: ["diagram", "footage", "infographic", "photo"],
    VisualFunction.COMPARE.value: ["comparison", "photo", "chart", "map"],
    VisualFunction.EMPHASIZE.value: ["text", "footage", "chart", "photo"],
    VisualFunction.SURPRISE.value: ["footage", "photo", "text", "archival"],
    VisualFunction.TRANSITION.value: ["footage", "map", "document", "photo"],
}


def resolve_editing_style(content_format: str, editing_style: str) -> str:
    """Resolve AUTO to a format-aware style while keeping the UI simple."""
    if editing_style and editing_style != EditingStyle.AUTO.value:
        return EditingStyle(editing_style).value
    return STYLE_DEFAULT_BY_FORMAT.get(content_format, EditingStyle.BALANCED.value)


def _visual_density(text: str) -> float:
    words = max(1, len(text.split()))
    fact_markers = len(re.findall(r"\b\d[\d,.:%-]*\b", text))
    relation_markers = len(re.findall(
        r"\b(?:because|therefore|while|versus|compared|causes?|means|because|"
        r"vì|do đó|trong khi|so với|khiến|nguyên nhân|kết quả)\b", text, re.I,
    ))
    return round(min(1.0, 0.28 + words / 38.0 + fact_markers * .13 + relation_markers * .11), 2)


def _visual_function(text: str, index: int) -> str:
    if re.search(r"\b(?:versus|compared|difference|before|after|so với|khác biệt|trước|sau)\b", text, re.I):
        return VisualFunction.COMPARE.value
    if re.search(r"\b(?:because|how|process|mechanism|cause|vì sao|như thế nào|cơ chế|quá trình|nguyên nhân)\b", text, re.I):
        return VisualFunction.EXPLAIN.value
    if re.search(r"\b(?:but|however|unexpected|truth|yet|nhưng|tuy nhiên|bất ngờ|sự thật)\b", text, re.I):
        return VisualFunction.SURPRISE.value
    if re.search(r"\b\d[\d,.:%-]*\b", text):
        return VisualFunction.EMPHASIZE.value
    if index > 0 and re.search(r"\b(?:then|next|meanwhile|later|tiếp theo|sau đó|trong khi đó)\b", text, re.I):
        return VisualFunction.TRANSITION.value
    return VisualFunction.SHOW.value


def _preferred_visual(function: str, text: str, fallback: str) -> str:
    if re.search(r"\b(?:country|city|location|route|world|quốc gia|thành phố|địa điểm|tuyến đường|thế giới)\b", text, re.I):
        return "map"
    if re.search(r"\b(?:year|century|decade|history|năm|thế kỷ|thập kỷ|lịch sử)\b", text, re.I):
        return "timeline" if re.search(r"\b\d{4}\b", text) else "archival"
    if function == VisualFunction.COMPARE.value:
        return "comparison"
    if function == VisualFunction.EXPLAIN.value:
        return "diagram"
    if function == VisualFunction.EMPHASIZE.value:
        return "chart" if re.search(r"[%:]", text) else "text"
    return fallback


def _search_queries(
    topic: str,
    subject: str,
    function: str,
    visual: str,
    progression_index: int = 0,
) -> list[str]:
    core = " ".join(subject.split()[:6]).strip() or topic
    intent = {
        VisualFunction.SHOW.value: "real footage",
        VisualFunction.EXPLAIN.value: "how it works diagram",
        VisualFunction.COMPARE.value: "visual comparison",
        VisualFunction.EMPHASIZE.value: "data visualization",
        VisualFunction.SURPRISE.value: "unexpected reveal",
        VisualFunction.TRANSITION.value: "context establishing shot",
    }[function]
    angle = ["wide context", "close up detail", "internal mechanism", "result outcome"][progression_index % 4]
    candidates = [
        f"{visual} {angle} {core} {intent}", f"{visual} {core} {topic}",
        f"{angle} {visual} {core}", f"{intent} {angle} {topic}",
    ]
    seen, queries = set(), []
    for candidate in candidates:
        query = " ".join(candidate.split()[:12])
        key = query.casefold()
        if query and key not in seen:
            seen.add(key)
            queries.append(query)
    return queries


def apply_visual_search_anchor(plan: RetentionPlan, anchor: str) -> RetentionPlan:
    """Bind every query to the inferred entity so generic footage cannot drift."""
    anchor = " ".join(str(anchor).split()[:8]).strip()
    if not anchor:
        return plan
    for beat in plan.beats:
        anchored = []
        for query in beat.queries:
            value = query if query.casefold().startswith(anchor.casefold()) else f"{anchor} {query}"
            value = " ".join(value.split()[:12])
            if value.casefold() not in {item.casefold() for item in anchored}:
                anchored.append(value)
        beat.queries = anchored[:4] or [anchor]
    plan.metadata["visual_search_anchor"] = anchor
    return plan


def _extract_script_from_plain_text(text: str, min_words: int = 30) -> str:
    """Try to recover a usable narration script from non-JSON LLM output.

    Strips markdown / JSON scaffolding and returns the longest prose block
    that looks like a narration (≥ min_words real words).
    """
    # Drop obvious JSON or code fence wrappers
    text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text.strip(), flags=re.I | re.M)
    # Strip leading/trailing JSON-bracket scaffolding that small models add
    text = re.sub(r"^\s*\{\s*", "", text)
    text = re.sub(r"\s*\}\s*$", "", text)
    # Remove key-value fragments like  "script": "..." or  script: ...
    text = re.sub(r'"(?:script|narration|content|text)"\s*:\s*"?', "", text)
    text = re.sub(r'\'(?:script|narration|content|text)\'\s*:\s*\'?', "", text)
    # Strip trailing JSON closing brackets that may appear inside blocks
    text = re.sub(r'[,"\}\{]+\s*$', "", text, flags=re.M)
    # Collapse repeated blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)

    # Pick the longest paragraph-like block (must look like prose, not JSON)
    blocks = []
    for b in re.split(r"\n{2,}", text):
        b = b.strip()
        if not b:
            continue
        # Skip blocks that are clearly JSON scaffolding
        if re.match(r'^[\[\]\{\},"\s:]+$', b):
            continue
        blocks.append(b)

    if not blocks:
        return ""
    best = max(blocks, key=lambda b: len(b.split()))
    if len(best.split()) >= min_words:
        # Clean up any remaining stray JSON chars from the start/end
        best = re.sub(r'^[\{"\s]+', "", best)
        best = re.sub(r'[\}"\s]+$', "", best)
        return best.strip()
    # Fall back to the whole thing if no single block is long enough
    combined = " ".join(blocks)
    combined = re.sub(r'^[\{"\s]+', "", combined)
    combined = re.sub(r'[\}"\s]+$', "", combined)
    return combined.strip() if len(combined.split()) >= min_words else ""


def _semantic_chunks(script: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?…])\s+|\n+", script.strip())
    chunks: list[str] = []
    for sentence in sentences:
        sentence = sentence.strip(" -\t")
        if not sentence:
            continue
        # A sentence can contain several visual concepts. Split at strong clauses,
        # but retain enough words to keep search queries meaningful.
        clauses = re.split(r"\s*(?:;|—|–|:\s+|,\s+(?:but|and|yet|however|nhưng|và|tuy nhiên)\s+)\s*", sentence, flags=re.I)
        for c in clauses:
            c = c.strip()
            # Require at least 4 words — single words / punctuation-only fragments
            # cause edge-tts NoAudioReceived and produce meaningless visual queries.
            if c and len(c.split()) >= 4:
                chunks.append(c)
            elif c and chunks:
                # Merge sub-threshold fragment with the previous chunk.
                chunks[-1] = chunks[-1] + " " + c
    return chunks if chunks else [script.strip()]


META_STOP_WORDS = {
    "complete", "narration", "document", "script", "text", "full", "span", "placeholder",
    "insert", "sample", "example", "prompt", "output", "json"
}


def _subject(text: str) -> str:
    cleaned = re.sub(r"[^\w\s'-]", " ", text, flags=re.UNICODE)
    words = [w for w in cleaned.split() if len(w) > 2 and w.lower() not in META_STOP_WORDS]
    return " ".join(words[:9]) or text[:60]


def _duration_sequence(
    profile: ReferenceEditingProfile | None,
    hook: bool,
    editing_style: str = EditingStyle.BALANCED.value,
):
    if profile and profile.average_shot_duration:
        avg = profile.hook_average_shot_duration if hook and profile.hook_average_shot_duration else profile.average_shot_duration
        scale = min(1.35, max(0.7, avg / 2.7))
    else:
        scale = 1.0
    pacing = STYLE_PACING.get(editing_style, STYLE_PACING[EditingStyle.BALANCED.value])
    base = pacing["hook" if hook else "body"]
    return cycle(round(v * scale, 2) for v in base)


def _reference_transition(profile: ReferenceEditingProfile | None) -> str:
    """Choose the dominant measured transition without inventing a style."""
    if not profile or not profile.transition_distribution:
        return "dissolve"
    supported = {
        "hard_cut": "hard_cut",
        "dissolve": "dissolve",
        "fade": "fade",
        "other": "fade",
    }
    name = max(profile.transition_distribution, key=profile.transition_distribution.get)
    return supported.get(name, "fade")


def plan_retention(script: str, topic: str, angle: str, content_format: str,
                   source_mode: str, target_duration: float = 90.0,
                   reference_profile: ReferenceEditingProfile | None = None,
                   editing_style: str = EditingStyle.AUTO.value) -> RetentionPlan:
    # Sanitize script: strip stray JSON-bracket scaffolding small LLMs may inject
    import re as _re
    script = _re.sub(r'^\s*\{\s*', '', script).strip()
    script = _re.sub(r'\s*\}\s*$', '', script).strip()

    chunks = _semantic_chunks(script)
    if not chunks:
        raise ValueError("Cannot create visual beats from an empty script.")

    categories = FORMAT_VISUALS.get(content_format, FORMAT_VISUALS[ContentFormat.EXPLAINER.value])
    category_cycle = cycle(categories)
    resolved_style = resolve_editing_style(content_format, editing_style)
    pacing = STYLE_PACING[resolved_style]
    hook_durations = _duration_sequence(reference_profile, True, resolved_style)
    body_durations = _duration_sequence(reference_profile, False, resolved_style)
    reference_transition = _reference_transition(reference_profile)
    beats: list[VisualBeat] = []
    cursor = 0.0
    last_interrupt = -99.0

    # Hard cap: never generate more beats than needed for target_duration at minimum
    # beat length (0.65s). Prevents hundreds of beats from a short script.
    max_beats = max(50, int(target_duration / 0.65) + 20)

    for chunk_index, chunk in enumerate(chunks):
        if len(beats) >= max_beats:
            break
        word_count = max(1, len(chunk.split()))
        narration_time = min(12.0, max(2.0, word_count / 2.6))
        density = _visual_density(chunk)
        function = _visual_function(chunk, chunk_index)
        remaining = narration_time
        sub_index = 0
        while remaining > 0.25:
            if len(beats) >= max_beats:
                break
            duration = next(hook_durations if cursor < 10.0 else body_durations)
            # Dense factual narration refreshes faster; emotional/story beats can breathe.
            duration *= 1.18 - density * .38
            duration = round(min(duration, remaining), 2)
            if duration < 0.65 and beats:
                beats[-1].duration = round(beats[-1].duration + duration, 2)
                cursor += duration
                break
            fallback_visual = next(category_cycle)
            preferred_visual = _preferred_visual(function, chunk, fallback_visual)
            if sub_index == 0:
                visual = preferred_visual
            else:
                progression = FUNCTION_PROGRESSION[function]
                visual = progression[(sub_index - 1) % len(progression)]
            subject = _subject(chunk)
            event = None
            due = cursor - last_interrupt >= float(pacing["interrupt"])
            is_reveal = bool(_re.search(
                r"\b(?:but|however|unexpected|one problem|the truth|nhưng|tuy nhiên|vấn đề|sự thật)\b",
                chunk, flags=_re.I,
            ))
            if is_reveal:
                event = RetentionEvent(
                    event_type=RetentionEventType.VISUAL_PAUSE.value,
                    at_sec=round(cursor, 2),
                    reason="Deliberate hold before a complication or reveal",
                    intensity=0.8,
                )
                duration = round(min(max(duration, 2.8), remaining), 2)
                last_interrupt = cursor
            if due and cursor > 8.0:
                if event is None:
                    event_type = EVENT_BY_VISUAL.get(visual, RetentionEventType.QUESTION.value)
                    event = RetentionEvent(event_type=event_type, at_sec=round(cursor, 2),
                                           reason=f"Semantic visual reset for: {subject}", intensity=0.65)
                    last_interrupt = cursor
            emphasis = ""
            if _re.search(r"\b\d[\d,.:%-]*\b", chunk):
                emphasis = _re.search(r"\b\d[\d,.:%-]*\b", chunk).group(0)
                if event is None:
                    event = RetentionEvent(RetentionEventType.NUMBER_REVEAL.value, round(cursor, 2),
                                           "Narration introduces a concrete number", 0.7)
                    last_interrupt = cursor

            clean_sub = " ".join([w for w in subject.split() if w.lower() not in META_STOP_WORDS])
            queries = _search_queries(topic, clean_sub or topic, function, visual, sub_index)

            motion = "none"
            if visual in {"photo", "archival"}:
                motion = "slow_push_in" if function != VisualFunction.TRANSITION.value else "slow_pull_out"
            elif visual in {"document", "map"}:
                motion = "guided_pan"

            beats.append(VisualBeat(
                beat_id=f"b{chunk_index+1:03d}_{sub_index+1}", narration_span=chunk,
                semantic_subject=subject or topic, visual_type=visual,
                queries=queries,
                start_sec=round(cursor, 2), duration=duration,
                semantic_intent=subject or topic, visual_function=function,
                preferred_asset=visual, visual_density=density,
                importance=0.9 if cursor < 10 else 0.65,
                semantic_relevance=0.82, motion=motion,
                transition=reference_transition, text_emphasis=emphasis, retention_event=event,
            ))
            cursor += duration
            remaining -= duration
            sub_index += 1

    return RetentionPlan(topic=topic, angle=angle, content_format=content_format,
                         source_mode=source_mode, script=script, beats=beats,
                         reference_profile=reference_profile,
                         metadata={"planned_duration_sec": round(cursor, 2), "target_duration_sec": target_duration,
                                   "planning_unit": "semantic_visual_beat",
                                   "editing_style": resolved_style,
                                   "pattern_interrupt_target_sec": pacing["interrupt"],
                                   "timeline_basis": "narration_semantics_then_audio_alignment"})
