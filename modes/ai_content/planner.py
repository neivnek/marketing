"""Deterministic retention planner operating on a completed script."""

from __future__ import annotations

import re
from itertools import cycle

from .models import (ContentFormat, ReferenceEditingProfile, RetentionEvent,
                     RetentionEventType, RetentionPlan, VisualBeat)


FORMAT_VISUALS = {
    ContentFormat.HISTORY.value: ["archival", "text", "document", "map", "photo", "diagram"],
    ContentFormat.MYSTERY.value: ["document", "map", "photo", "footage", "text", "archival"],
    ContentFormat.BIOGRAPHY.value: ["photo", "archival", "map", "document", "footage"],
    ContentFormat.EXPLAINER.value: ["footage", "diagram", "text", "stock", "photo"],
    ContentFormat.NEWS_EXPLAINER.value: ["footage", "map", "document", "diagram", "archival"],
    ContentFormat.LIST.value: ["text", "footage", "photo", "diagram", "stock"],
    ContentFormat.STORY.value: ["footage", "photo", "map", "document", "archival"],
}

EVENT_BY_VISUAL = {
    "map": RetentionEventType.MAP.value, "document": RetentionEventType.DOCUMENT.value,
    "diagram": RetentionEventType.DIAGRAM.value, "archival": RetentionEventType.ARCHIVAL.value,
    "photo": RetentionEventType.PHOTO.value, "text": RetentionEventType.BIG_TEXT.value,
}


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


def _duration_sequence(profile: ReferenceEditingProfile | None, hook: bool):
    if profile and profile.average_shot_duration:
        avg = profile.hook_average_shot_duration if hook and profile.hook_average_shot_duration else profile.average_shot_duration
        scale = min(1.35, max(0.7, avg / 2.7))
    else:
        scale = 1.0
    base = [1.3, 2.1, 3.4, 1.7, 2.8, 4.2, 1.4] if not hook else [1.1, 1.7, 2.2, 1.3, 2.0]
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
                   reference_profile: ReferenceEditingProfile | None = None) -> RetentionPlan:
    # Sanitize script: strip stray JSON-bracket scaffolding small LLMs may inject
    import re as _re
    script = _re.sub(r'^\s*\{\s*', '', script).strip()
    script = _re.sub(r'\s*\}\s*$', '', script).strip()

    chunks = _semantic_chunks(script)
    if not chunks:
        raise ValueError("Cannot create visual beats from an empty script.")

    categories = FORMAT_VISUALS.get(content_format, FORMAT_VISUALS[ContentFormat.EXPLAINER.value])
    category_cycle = cycle(categories)
    hook_durations = _duration_sequence(reference_profile, True)
    body_durations = _duration_sequence(reference_profile, False)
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
        remaining = narration_time
        sub_index = 0
        while remaining > 0.25:
            if len(beats) >= max_beats:
                break
            duration = next(hook_durations if cursor < 15.0 else body_durations)
            duration = round(min(duration, remaining), 2)
            if duration < 0.65 and beats:
                beats[-1].duration = round(beats[-1].duration + duration, 2)
                cursor += duration
                break
            visual = next(category_cycle)
            subject = _subject(chunk)
            event = None
            due = cursor - last_interrupt >= 20.0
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

            queries = []
            clean_sub = " ".join([w for w in subject.split() if w.lower() not in META_STOP_WORDS])
            if clean_sub and len(clean_sub.strip()) > 2:
                queries = [clean_sub, f"{clean_sub} {visual}", f"{topic} {clean_sub}"]
            else:
                queries = [f"{topic} {visual}", topic, f"{topic} footage"]

            beats.append(VisualBeat(
                beat_id=f"b{chunk_index+1:03d}_{sub_index+1}", narration_span=chunk,
                semantic_subject=subject or topic, visual_type=visual,
                queries=queries,
                start_sec=round(cursor, 2), duration=duration,
                importance=0.9 if cursor < 15 else 0.65,
                semantic_relevance=0.82, motion="slow_zoom" if visual in {"photo", "document", "map"} else "none",
                transition=reference_transition, text_emphasis=emphasis, retention_event=event,
            ))
            cursor += duration
            remaining -= duration
            sub_index += 1

    return RetentionPlan(topic=topic, angle=angle, content_format=content_format,
                         source_mode=source_mode, script=script, beats=beats,
                         reference_profile=reference_profile,
                         metadata={"planned_duration_sec": round(cursor, 2), "target_duration_sec": target_duration,
                                   "planning_unit": "semantic_visual_beat"})
