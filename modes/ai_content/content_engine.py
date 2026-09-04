"""Source ingestion plus research/script generation for video-first narration."""

from __future__ import annotations

import json
import logging
import re
from html import unescape
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from core.free_llm_pool import generate_content_with_free_llms
from .models import AIContentInputs, ReferenceEditingProfile, SourceMode

logger = logging.getLogger(__name__)


def _urls(text: str) -> list[str]:
    return re.findall(r"https?://[^\s,]+", text or "")


def _fetch_url_text(url: str, limit: int = 14000) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported source URL: {url}")
    response = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 AIContentVideo/1.0"})
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    for node in soup(["script", "style", "nav", "footer", "form"]):
        node.decompose()
    return unescape(" ".join(soup.get_text(" ", strip=True).split()))[:limit]


def collect_source_material(inputs: AIContentInputs) -> tuple[str, list[str]]:
    mode = SourceMode(inputs.source_mode)
    if mode == SourceMode.EXISTING_SCRIPT:
        script = inputs.existing_script or inputs.source_content
        if not script.strip():
            raise ValueError("EXISTING_SCRIPT requires existing_script or source_content.")
        return script.strip(), []
    if mode == SourceMode.PASTED_MATERIAL:
        if not inputs.source_content.strip():
            raise ValueError("PASTED_MATERIAL requires source_content.")
        return inputs.source_content.strip(), []
    if mode in {SourceMode.URL, SourceMode.MULTIPLE_URLS}:
        urls = _urls(inputs.source_content)
        if not urls:
            raise ValueError(f"{mode.value} requires at least one http(s) URL in source_content.")
        if mode == SourceMode.URL:
            urls = urls[:1]
        excerpts = []
        for url in urls[:8]:
            excerpts.append(f"SOURCE: {url}\n{_fetch_url_text(url)}")
        return "\n\n".join(excerpts), urls[:8]
    return "", []


def _extract_json_object(text: str) -> dict:
    """Extract the first complete JSON object from LLM output.

    Uses bracket-counting instead of a greedy regex so that trailing content
    (e.g. a second JSON block or prose added by small models) is ignored.
    """
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I | re.M)

    # 1. Try direct parse first (cleanest path).
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # 2. Walk character-by-character to find the first balanced {…} object.
    start = cleaned.find("{")
    if start != -1:
        depth = 0
        in_str = False
        escape = False
        for i, ch in enumerate(cleaned[start:], start=start):
            if escape:
                escape = False
                continue
            if ch == "\\" and in_str:
                escape = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = cleaned[start:i + 1]
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        break  # Malformed; fall through to broad scan

    # 3. Last resort: try every {...} substring from largest to smallest.
    for m in sorted(re.finditer(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", cleaned, flags=re.S),
                    key=lambda x: len(x.group(0)), reverse=True):
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            continue

    raise ValueError("LLM did not return the required JSON object.")


def _is_placeholder(text: str) -> bool:
    """Return True if the text looks like a template stub rather than real content."""
    if not text or len(text.strip()) < 40:
        return True
    low = text.strip().lower()
    STUBS = [
        "full_detailed_spoken_narration",
        "full detailed spoken narration",
        "complete narration",
        "narration text in target",
        "your script here",
        "script goes here",
        "insert narration",
        "spoken narration text",
        "<full_",
        "<narration",
        "<script",
    ]
    return any(s in low for s in STUBS)


def _extract_script_from_plain_text(text: str, min_words: int = 30) -> str:
    """Try to recover a usable narration script from non-JSON LLM output.

    Strips markdown / JSON scaffolding and returns the longest prose block
    that looks like a narration (≥ min_words real words).
    """
    # Drop obvious JSON or code fence wrappers
    text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text.strip(), flags=re.I | re.M)
    # Remove key-value fragments like  "script": "…" or  script: …
    text = re.sub(r'"script"\s*:\s*"', "", text)
    text = re.sub(r"'script'\s*:\s*'", "", text)
    # Collapse repeated blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)

    # Pick the longest paragraph-like block
    blocks = [b.strip() for b in re.split(r"\n{2,}", text) if b.strip()]
    if not blocks:
        return ""
    best = max(blocks, key=lambda b: len(b.split()))
    if len(best.split()) >= min_words:
        return best
    # Fall back to the whole thing if no single block is long enough
    combined = " ".join(blocks)
    return combined if len(combined.split()) >= min_words else ""


def _clamp_narration_to_word_budget(text: str, max_words: int) -> tuple[str, bool]:
    """Bound runaway LLM output while retaining an explicit closing sentence."""
    words = text.split()
    if len(words) <= max_words:
        return text.strip(), False

    sentences = [part.strip() for part in re.split(r"(?<=[.!?…])\s+|\n+", text) if part.strip()]
    if len(sentences) < 2:
        clipped = " ".join(words[:max_words]).rstrip(" ,;:-")
        return clipped + ("." if clipped and clipped[-1] not in ".!?…" else ""), True

    tail_allowance = min(max(24, round(max_words * 0.16)), max_words // 3)
    tail_words = sentences[-1].split()
    if len(tail_words) > tail_allowance:
        tail_words = tail_words[-tail_allowance:]
    head_limit = max(1, max_words - len(tail_words) - 1)
    head_words = words[:head_limit]
    floor = round(head_limit * 0.78)
    punctuation_cut = next(
        (index + 1 for index in range(len(head_words) - 1, floor - 1, -1)
         if head_words[index].endswith((".", "!", "?", "…"))),
        len(head_words),
    )
    head = " ".join(head_words[:punctuation_cut]).rstrip(" ,;:-")
    tail = " ".join(tail_words).strip()
    return f"{head} … {tail}".strip(), True


def _deduplicate_narration_sentences(text: str) -> tuple[str, int]:
    """Remove exact and near-exact sentence loops from small free LLMs."""
    sentences = [part.strip() for part in re.split(r"(?<=[.!?…])\s+|\n+", text) if part.strip()]
    if len(sentences) < 2:
        return text.strip(), 0
    kept: list[str] = []
    fingerprints: list[set[str]] = []
    removed = 0
    for sentence in sentences:
        tokens = set(re.findall(r"[^\W_]+", sentence.casefold(), flags=re.UNICODE))
        duplicate = any(
            tokens == prior or len(tokens & prior) / max(1, len(tokens | prior)) >= 0.86
            for prior in fingerprints
        )
        if duplicate:
            removed += 1
            continue
        kept.append(sentence)
        fingerprints.append(tokens)
    return " ".join(kept), removed



def _reference_script_directives(profile: ReferenceEditingProfile | None) -> str:
    """Turn style-only reference observations into safe writing constraints."""
    if profile is None:
        return ""
    person_rules = {
        "first": "Use the same first-person point of view throughout.",
        "second": "Use the same second-person, directly-addressing-the-viewer point of view.",
        "third": "Use the same third-person documentary point of view throughout.",
        "mixed": "Mirror the reference's controlled mix of direct address and third-person narration.",
    }
    rules = []
    person_rule = person_rules.get(str(profile.narrative_person).strip().lower())
    if person_rule:
        rules.append(person_rule)
    tone = str(profile.narration_tone).strip()
    if tone and tone.lower() != "unknown":
        rules.append(f"Match this delivery tone in the writing: {tone[:180]}.")
    if profile.speech_rate_wpm > 0:
        rules.append(f"Write for approximately {profile.speech_rate_wpm:.0f} spoken words per minute.")
    if not rules:
        return ""
    return (
        "REFERENCE STYLE CONSTRAINTS (style only; never copy facts or wording):\n- "
        + "\n- ".join(rules)
    )


def build_video_script(
    inputs: AIContentInputs,
    reference_profile: ReferenceEditingProfile | None = None,
) -> tuple[str, dict]:
    material, source_urls = collect_source_material(inputs)
    if SourceMode(inputs.source_mode) == SourceMode.EXISTING_SCRIPT:
        return material, {
            "source_urls": [], "research_notes": [], "generation": "user_script",
            "reference_narrative_matched": False,
            "narrative_person": "user_supplied",
            "visual_search_anchor": inputs.topic,
        }

    source_rule = (
        "Use only the supplied source material. Do not add unsupported facts."
        if material else
        "Research from your reliable internal knowledge. Mark uncertain claims in research_notes."
    )
    reference_wpm = reference_profile.speech_rate_wpm if reference_profile else 0.0
    language_key = inputs.target_language.strip().lower()
    # Vietnamese whitespace units are closer to syllables than English words.
    default_wpm = {"vietnamese": 220.0, "english": 145.0, "khmer": 130.0}.get(language_key, 145.0)
    words_per_minute = min(240.0, max(95.0, reference_wpm)) if reference_wpm > 0 else default_wpm
    target_words = max(45, int(inputs.target_duration_sec * words_per_minute / 60.0))
    llm_token_budget = min(4096, max(768, round(target_words * 2.2)))
    reference_directives = (
        _reference_script_directives(reference_profile)
        if inputs.match_reference_narrative else ""
    )

    prompt = f"""Write a compelling video narration script.

TOPIC: {inputs.topic}
ANGLE: {inputs.angle or 'Choose the clearest compelling angle'}
FORMAT: {inputs.content_format}
LANGUAGE: {inputs.target_language}
TARGET DURATION: {inputs.target_duration_sec} seconds (~{target_words} spoken words)

{source_rule}

SOURCE MATERIAL:
{material[:50000] if material else '(use your internal knowledge)'}

{reference_directives}

ADDITIONAL EDITORIAL DIRECTIVES:
{inputs.editorial_directives.strip() or '(none)'}

Script requirements:
- Start with a curiosity hook, surprising fact, or compelling question.
- Write for spoken video — conversational tone, not encyclopaedic.
- Use progressive reveal; include 1-2 natural micro-hooks.
- No camera directions, no headers, no bullet points in the script.
- Write approximately {target_words} spoken words.

Return ONLY a JSON object with exactly these keys:
{{
  "script": "...complete spoken narration text here ({target_words}+ words)...",
  "research_notes": ["fact-check note 1", "fact-check note 2"],
  "suggested_angle": "the angle actually used",
  "visual_search_anchor_english": "a short English entity/topic phrase for stock and archive search"
}}"""

    system = "You are a rigorous researcher and retention-aware video scriptwriter for multiple content formats. Always respond with valid JSON."

    # ── Step 1: Try Gemini (preferred — reliably produces valid JSON) ────────
    result = None
    script = ""
    payload: dict = {}

    if not inputs.free_only_llm:
        try:
            from core.gemini_pool import generate_content_with_pool
            from google.genai import types
            config = types.GenerateContentConfig(
                temperature=0.45,
                max_output_tokens=llm_token_budget,
                system_instruction=system,
                response_mime_type="application/json",
            )
            gemini_result = generate_content_with_pool([prompt], config=config)
            if gemini_result and getattr(gemini_result, "text", None):
                raw = gemini_result.text
                try:
                    payload = _extract_json_object(raw)
                    script = str(payload.get("script", "")).strip()
                    # Create a lightweight result-like object for metadata
                    result = type("R", (), {"text": raw, "provider": "gemini", "model": getattr(gemini_result, "model", "gemini")})()
                    logger.info("[AIContent] Script generated via Gemini (%d chars).", len(script))
                except Exception as e:
                    logger.debug("[AIContent] Gemini JSON parse failed: %s", e)
        except Exception as e:
            logger.warning("[AIContent] Gemini unavailable for script gen: %s", e)

    # ── Step 2: Free LLM fallback (Groq/Cloudflare) ─────────────────────────
    if _is_placeholder(script):
        logger.info("[AIContent] Falling back to free LLM pool for script generation.")
        free_priority = [
            "ollama", "cloudflare", "groq", "cerebras", "openrouter_free",
            "sambanova", "mistral", "github_models",
        ] if inputs.free_only_llm else None
        free_result = generate_content_with_free_llms(
            prompt, system_prompt=system, temperature=0.45, max_tokens=llm_token_budget,
            preferred_providers=free_priority,
        )
        if free_result is None:
            raise RuntimeError("No configured LLM could generate the AI Content script.")
        result = free_result

        # Try JSON extraction
        try:
            payload = _extract_json_object(free_result.text)
            script = str(payload.get("script", "")).strip()
        except Exception as e:
            logger.debug("[AIContent] Free LLM JSON parse failed: %s", e)

        # Plain-text recovery (Cloudflare 8b often skips JSON wrapping)
        if _is_placeholder(script):
            recovered = _extract_script_from_plain_text(free_result.text, min_words=target_words // 3)
            if recovered and not _is_placeholder(recovered):
                logger.info("[AIContent] Recovered script from free LLM plain-text response.")
                script = recovered
                payload = {"research_notes": [], "suggested_angle": inputs.angle or ""}

    # ── Step 3: Plain-text retry (ask for raw narration, no JSON) ────────────
    if _is_placeholder(script):
        logger.warning("[AIContent] Both providers failed JSON. Sending plain-text retry…")
        plain_prompt = (
            f"Write a {target_words}-word spoken video narration about: {inputs.topic}.\n"
            f"Language: {inputs.target_language}. Format: {inputs.content_format}.\n"
            f"Angle: {inputs.angle or 'most compelling angle'}.\n"
            f"{reference_directives}\n"
            f"{inputs.editorial_directives.strip()}\n"
            f"Use only this source material when it is present:\n{material[:50000] or '(internal knowledge allowed)'}\n"
            f"Start with a hook. Write ONLY the narration — no JSON, no labels, no headers. "
            f"Hard limit: never exceed {round(target_words * 1.1)} words."
        )
        retry = generate_content_with_free_llms(
            plain_prompt,
            system_prompt="You are a professional video scriptwriter. Write the narration as plain text only.",
            temperature=0.65, max_tokens=llm_token_budget,
            preferred_providers=(
                ["ollama", "cloudflare", "groq", "cerebras", "openrouter_free", "sambanova", "mistral", "github_models"]
                if inputs.free_only_llm else None
            ),
        )
        if retry and retry.text:
            result = retry
            recovered = _extract_script_from_plain_text(retry.text, min_words=target_words // 4)
            if recovered and not _is_placeholder(recovered):
                script = recovered
                payload = {"research_notes": [], "suggested_angle": inputs.angle or ""}

    # ── Final guard ──────────────────────────────────────────────────────────
    if _is_placeholder(script) or result is None:
        raise ValueError(
            f"All LLMs returned a placeholder or empty script for topic '{inputs.topic}'. "
            "Check GEMINI_API_KEY, GROQ_API_KEY, or OPENROUTER_API_KEY in your .env file."
        )

    original_word_count = len(script.split())
    script, duplicate_sentences_removed = _deduplicate_narration_sentences(script)
    if duplicate_sentences_removed:
        logger.warning(
            "[AIContent] Removed %d repeated narration sentence(s) from the free LLM response.",
            duplicate_sentences_removed,
        )
    deduplicated_word_count = len(script.split())
    maximum_words = max(target_words + 24, round(target_words * 1.12))
    script, script_was_clamped = _clamp_narration_to_word_budget(script, maximum_words)
    if script_was_clamped:
        logger.warning(
            "[AIContent] LLM exceeded the duration budget (%d -> %d words); narration was safely clamped.",
            original_word_count, len(script.split()),
        )

    return script, {
        "source_urls": source_urls,
        "suggested_angle": payload.get("suggested_angle", inputs.angle),
        "visual_search_anchor": str(
            payload.get("visual_search_anchor_english", "") or inputs.topic
        ).strip(),
        "generation": {"provider": result.provider, "model": result.model},
        "reference_narrative_matched": bool(reference_directives),
        "narrative_person": (
            reference_profile.narrative_person if reference_profile else "unknown"
        ),
        "duration_word_budget": {
            "words_per_minute": words_per_minute,
            "llm_max_output_tokens": llm_token_budget,
            "target_words": target_words,
            "maximum_words": maximum_words,
            "original_words": original_word_count,
            "deduplicated_words": deduplicated_word_count,
            "duplicate_sentences_removed": duplicate_sentences_removed,
            "final_words": len(script.split()),
            "was_clamped": script_was_clamped,
        },
    }
