"""Explainable hook scoring and safe, fact-neutral repair."""

from __future__ import annotations

import re


def score_hook(script: str) -> dict[str, float]:
    opening = " ".join(script.strip().split()[:55])
    lower = opening.casefold()
    question = 1.0 if "?" in opening else 0.25
    curiosity = 1.0 if re.search(
        r"\b(?:why|how|what if|secret|truth|mystery|vì sao|tại sao|điều gì|bí mật|sự thật)\b",
        lower,
    ) else question * .65
    novelty = 1.0 if re.search(
        r"\b(?:unexpected|surprising|never|impossible|strange|bất ngờ|không ngờ|chưa từng|kỳ lạ)\b",
        lower,
    ) else .42
    clarity = max(.25, 1.0 - max(0, len(opening.split()) - 38) / 45)
    visual_strength = 1.0 if re.search(r"\b\d[\d,.:%-]*\b", opening) else .58
    emotional = 1.0 if re.search(
        r"\b(?:danger|fear|saved|lost|disaster|nguy hiểm|sợ|cứu|mất|thảm họa)\b", lower,
    ) else .42
    greeting_penalty = .5 if re.match(
        r"^(?:hello|hi|welcome|xin chào|chào các bạn|សួស្តី)\b", lower,
    ) else 0.0
    score = (
        curiosity * .24 + clarity * .20 + novelty * .16 + visual_strength * .18
        + question * .14 + emotional * .08 - greeting_penalty
    )
    return {
        "score": round(max(0.0, min(1.0, score)), 3),
        "curiosity": round(curiosity, 3), "clarity": round(clarity, 3),
        "novelty": round(novelty, 3), "visual_strength": round(visual_strength, 3),
        "question_gap": round(question, 3), "emotional_value": round(emotional, 3),
    }


def strengthen_hook(script: str, topic: str, language: str) -> str:
    """Prepend a neutral open question; never invent a statistic or claim."""
    cleaned = re.sub(
        r"^(?:hello|hi|welcome|xin chào|chào các bạn|សួស្តី)[^.!?…]*[.!?…]?\s*",
        "", script.strip(), flags=re.I,
    ).strip()
    questions = {
        "vietnamese": f"Điều gì thực sự đang xảy ra với {topic}?",
        "english": f"What is really happening with {topic}?",
        "khmer": f"តើមានអ្វីកំពុងកើតឡើងជាមួយ {topic}?",
    }
    question = questions.get(language.strip().lower(), questions["english"])
    if cleaned.casefold().startswith(question.casefold()):
        return cleaned
    return f"{question} {cleaned}".strip()

