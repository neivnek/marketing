"""Reference-inspired science documentary visual grammar."""

from __future__ import annotations

import copy
import re

from modes.ai_content.models import RetentionEvent, RetentionEventType, RetentionPlan


DOMAIN_QUERIES = {
    "daily_life": ["everyday science", "macro slow motion", "physics experiment"],
    "animals": ["wildlife documentary", "animal anatomy", "size comparison"],
    "human_body": ["human anatomy animation", "medical diagram", "microscope cells"],
    "space": ["space telescope", "astronomy animation", "planet scale comparison"],
    "earth": ["earth science", "geology cross section", "satellite view"],
    "technology": ["technology close up", "engineering diagram", "how it works animation"],
    "food": ["food science", "macro cooking", "molecule animation"],
    "general_science": ["science documentary", "scientific diagram", "laboratory footage"],
}

REFERENCE_STYLE_SIGNATURE = {
    "name": "science_scale_documentary",
    "default_canvas": "16:9",
    "opening": "measurable curiosity or scale shock",
    "visual_rhythm": ["real_or_CGI_footage", "mechanism_diagram", "number_reveal", "scale_comparison"],
    "caption": "lower yellow box with black bold text",
    "default_transition": "hard_cut",
}


def story_map(duration: float, structure: str) -> list[dict]:
    labels_by_structure = {
        "mystery_to_mechanism": ["curiosity_hook", "what_we_observe", "hidden_mechanism", "evidence", "comparison", "takeaway"],
        "scale_and_comparison": ["scale_hook", "baseline", "first_comparison", "mechanism", "extreme_case", "takeaway"],
        "cause_and_effect": ["effect_hook", "conditions", "cause_chain", "evidence", "edge_case", "takeaway"],
        "myth_vs_evidence": ["myth_hook", "why_it_seems_true", "test", "evidence", "correct_model", "takeaway"],
        "journey_of_discovery": ["discovery_hook", "early_clue", "experiment", "mechanism", "new_question", "takeaway"],
    }
    labels = labels_by_structure.get(structure, labels_by_structure["mystery_to_mechanism"])
    edges = [0.0, 0.08, 0.22, 0.56, 0.76, 0.91, 1.0]
    return [
        {"name": label, "start_sec": round(duration * edges[i], 2), "end_sec": round(duration * edges[i + 1], 2)}
        for i, label in enumerate(labels)
    ]


def condense_science_beats(
    plan: RetentionPlan,
    target_duration: float,
    reference_profile=None,
) -> RetentionPlan:
    """Merge micro-beats into a bounded, reference-paced shot list."""
    if not plan.beats:
        return plan
    measured = float(getattr(reference_profile, "average_shot_duration", 0.0) or 0.0)
    desired_average = min(8.0, max(4.2, measured)) if measured > 0 else 5.5
    target_count = min(48, max(10, round(float(target_duration) / desired_average)))
    original_count = len(plan.beats)
    if original_count <= target_count:
        plan.metadata["beat_condensing"] = {
            "original_count": original_count,
            "final_count": original_count,
            "target_average_shot_sec": round(desired_average, 2),
        }
        return plan

    merged = []
    for group_index in range(target_count):
        start_index = round(group_index * original_count / target_count)
        end_index = round((group_index + 1) * original_count / target_count)
        group = plan.beats[start_index:max(start_index + 1, end_index)]
        beat = copy.deepcopy(group[0])
        spans = []
        for item in group:
            if item.narration_span not in spans:
                spans.append(item.narration_span)
        beat.beat_id = f"s{group_index + 1:03d}"
        beat.narration_span = " ".join(spans)
        beat.duration = sum(max(0.05, item.duration) for item in group)
        beat.importance = max(item.importance for item in group)
        beat.semantic_relevance = max(item.semantic_relevance for item in group)
        beat.retention_event = next((item.retention_event for item in group if item.retention_event), None)
        beat.text_emphasis = next((item.text_emphasis for item in group if item.text_emphasis), "")
        merged.append(beat)

    total_weight = sum(beat.duration for beat in merged)
    cursor = 0.0
    for beat in merged:
        beat.duration = round(float(target_duration) * beat.duration / max(total_weight, 0.001), 3)
        beat.start_sec = round(cursor, 3)
        cursor += beat.duration
    merged[-1].duration = round(merged[-1].duration + float(target_duration) - cursor, 3)
    plan.beats = merged
    plan.metadata["beat_condensing"] = {
        "original_count": original_count,
        "final_count": len(merged),
        "target_average_shot_sec": round(desired_average, 2),
    }
    plan.metadata["planned_duration_sec"] = round(float(target_duration), 2)
    return plan


def apply_science_visual_grammar(
    plan: RetentionPlan,
    domain: str,
    structure: str,
    search_anchor: str = "",
) -> RetentionPlan:
    """Tune generic semantic beats into footage/diagram/number/comparison rhythm."""
    if not plan.beats:
        return plan
    total = max(beat.end_sec for beat in plan.beats)
    domain_terms = DOMAIN_QUERIES.get(domain, DOMAIN_QUERIES["general_science"])
    anchor = (search_anchor or plan.topic).strip()
    sections = story_map(total, structure)
    section_visuals = {
        0: ["text", "footage", "photo"],
        1: ["footage", "photo", "diagram"],
        2: ["diagram", "footage", "diagram", "photo"],
        3: ["document", "diagram", "text", "footage"],
        4: ["diagram", "text", "footage", "photo"],
        5: ["footage", "text", "photo"],
    }
    for index, beat in enumerate(plan.beats):
        section_index = next(
            (i for i, section in enumerate(sections) if section["start_sec"] <= beat.start_sec < section["end_sec"]),
            len(sections) - 1,
        )
        visual_sequence = section_visuals[section_index]
        beat.visual_type = visual_sequence[index % len(visual_sequence)]
        qualifier = {
            "diagram": "scientific diagram mechanism animation",
            "document": "research evidence museum specimen",
            "text": "number scale comparison infographic",
            "photo": "macro close up scientific photograph",
            "footage": "documentary real world footage",
        }[beat.visual_type]
        narration = beat.narration_span.casefold()
        concept_rules = [
            (("co2", "carbon", "điôxit", "dioxide"), "carbon dioxide sensing"),
            (("nhiệt", "heat", "temperature"), "heat sensing thermal"),
            (("mùi", "odor", "odour", "scent", "smell"), "odor sensing host detection"),
            (("máu", "blood"), "blood feeding macro"),
            (("da", "skin", "màu"), "human skin close up"),
            (("thí nghiệm", "nghiên cứu", "study", "research", "experiment"), "laboratory experiment"),
            (("xương", "bone", "cơ thể", "body", "anatomy"), "anatomy cross section"),
            (("phổi", "lung", "hô hấp", "breath"), "respiratory system anatomy"),
        ]
        intent = next(
            (label for terms, label in concept_rules if any(term in narration for term in terms)),
            qualifier,
        )
        beat.queries = [
            f"{anchor} {intent}",
            f"{anchor} {qualifier}",
            f"{anchor} {domain_terms[index % len(domain_terms)]}",
        ]
        beat.motion = "slow_zoom" if beat.visual_type in {"photo", "document", "diagram"} else "none"
        transition_profile = getattr(plan.reference_profile, "transition_distribution", {}) or {}
        known_transitions = {name: weight for name, weight in transition_profile.items() if name in {"hard_cut", "dissolve", "fade"}}
        if not known_transitions:
            beat.transition = "hard_cut"

        number = re.search(r"\b\d[\d.,:%-]*\b", beat.narration_span)
        if number:
            beat.text_emphasis = number.group(0)
            beat.retention_event = RetentionEvent(
                RetentionEventType.NUMBER_REVEAL.value,
                beat.start_sec,
                "Measured quantity or scale comparison",
                0.82,
            )
        elif index == 0:
            beat.retention_event = RetentionEvent(
                RetentionEventType.QUESTION.value,
                beat.start_sec,
                "Immediate curiosity gap",
                0.9,
            )
        elif beat.visual_type == "diagram" and (not beat.retention_event or index % 3 == 0):
            beat.retention_event = RetentionEvent(
                RetentionEventType.DIAGRAM.value,
                beat.start_sec,
                "Reveal the hidden mechanism visually",
                0.68,
            )
    plan.metadata["science_story_map"] = sections
    plan.metadata["science_visual_grammar"] = "reference_inspired_v1"
    plan.metadata["reference_style_signature"] = REFERENCE_STYLE_SIGNATURE
    plan.metadata["science_domain"] = domain
    plan.metadata["visual_search_anchor"] = anchor
    return plan


def science_editorial_directives(inputs) -> str:
    audience_rules = {
        "easy": "Explain as if to a curious 12-year-old; define every technical term immediately.",
        "general": "Use plain language for adults; allow one technical term only when it improves accuracy.",
        "advanced": "Keep the language accessible but include the actual mechanism, assumptions and limits.",
    }
    structure_rules = {
        "mystery_to_mechanism": "Begin with a puzzling observation, then progressively reveal the hidden mechanism.",
        "scale_and_comparison": "Anchor every large or tiny quantity to a familiar visual comparison.",
        "cause_and_effect": "Build a visible causal chain; distinguish correlation from causation.",
        "myth_vs_evidence": "State the popular intuition fairly, test it, then replace it with the evidence-backed model.",
        "journey_of_discovery": "Follow clue, experiment, result and revised explanation as a discovery story.",
    }
    return "\n".join([
        audience_rules.get(inputs.audience_level, audience_rules["general"]),
        structure_rules.get(inputs.story_structure, structure_rules["mystery_to_mechanism"]),
        "Treat the selected structure as a creative constraint, not a fixed six-part outline. Follow the question wherever the evidence leads.",
        "Open with a concrete puzzling observation, image or defensible paradox. Never open with 'Hôm nay', 'Bạn có biết', 'Trong video này', or their translations.",
        "Each paragraph advances the question. Use short speakable clauses, deliberate pauses through punctuation, and a payoff that resolves the opening. No generic bridges or textbook lists.",
        "Leave room for visual evidence: do not narrate every label. Preserve units, uncertainty and the distinction between estimates, hypotheses and established facts.",
        "Never invent a measurement, study, quotation or consensus. Express uncertainty explicitly when the sources do.",
        "Prefer concrete verbs and visualizable nouns. Avoid empty hype and encyclopaedia-style lists.",
        "Do not mention source IDs aloud; citations are stored in the companion JSON plan.",
    ])
