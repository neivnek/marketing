"""Free source collection and transparent claim auditing for science videos."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

import requests

from modes.ai_content.content_engine import _fetch_url_text, _urls

logger = logging.getLogger(__name__)


@dataclass
class ScienceSource:
    source_id: str
    title: str
    url: str
    text: str
    provider: str
    search_title: str = ""

    def public_dict(self) -> dict:
        data = asdict(self)
        data.pop("text", None)
        return data


LANGUAGE_WIKIPEDIA = {
    "vietnamese": "vi",
    "english": "en",
    "khmer": "km",
}

_STOPWORDS = {
    "the", "and", "that", "this", "with", "from", "into", "have", "has", "was", "were",
    "are", "for", "but", "not", "you", "your", "they", "their", "what", "when", "where",
    "một", "những", "các", "của", "và", "là", "được", "trong", "với", "cho", "này", "đó",
    "khi", "nhưng", "từ", "vào", "đến", "thì", "có", "không", "chúng", "người", "thể",
    "vì", "sao", "cùng", "ngồi", "chỗ", "bị", "liên", "tục", "khác", "lại", "nào",
    "tại", "điều", "gì", "như", "thế", "nào", "phải", "hay", "thực", "sự",
}


def _wikipedia_search_query(topic: str, max_terms: int = 6) -> str:
    """Reduce a natural-language question to Wikipedia-friendly subject terms."""
    terms = re.findall(r"[^\W\d_]{3,}|\d+(?:[.,]\d+)?", topic.casefold(), flags=re.UNICODE)
    compact = []
    for term in terms:
        if term in _STOPWORDS or term in compact:
            continue
        compact.append(term)
        if len(compact) >= max_terms:
            break
    return " ".join(compact) or topic.strip()


def _source_relevance(source: ScienceSource, query: str) -> float:
    query_tokens = _tokens(query)
    if not query_tokens:
        return 0.0
    # The title and lead are much stronger relevance signals than overlap
    # somewhere in an entire long article.
    source_tokens = _tokens(f"{source.title} {source.text[:4000]}")
    return len(query_tokens & source_tokens) / max(1, len(query_tokens))


def _relevant_sources(sources: list[ScienceSource], query: str) -> list[ScienceSource]:
    return [source for source in sources if _source_relevance(source, query) >= 0.34]


def _cache_file(temp_dir: str, language: str, topic: str) -> Path:
    digest = hashlib.sha256(f"{language}:{topic.casefold()}".encode("utf-8")).hexdigest()[:16]
    return Path(temp_dir) / "science_research_cache" / f"wikipedia_{digest}.json"


def _read_cache(path: Path, max_age_sec: int = 7 * 24 * 3600) -> list[ScienceSource]:
    if not path.is_file() or time.time() - path.stat().st_mtime > max_age_sec:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [ScienceSource(**item) for item in data]
    except (OSError, ValueError, TypeError):
        return []


def _write_cache(path: Path, sources: list[ScienceSource]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([asdict(source) for source in sources], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def fetch_wikipedia_sources(
    topic: str,
    language: str,
    temp_dir: str,
    limit: int = 3,
) -> list[ScienceSource]:
    """Fetch full-text Wikipedia articles without an API key or paid service."""
    cache = _cache_file(temp_dir, language, topic)
    search_query = _wikipedia_search_query(topic)
    cached = _relevant_sources(_read_cache(cache), search_query)
    if cached:
        return cached

    requested_lang = LANGUAGE_WIKIPEDIA.get(language, "en")
    languages = [requested_lang]
    if requested_lang != "en":
        languages.append("en")

    query_terms = search_query.split()
    search_attempts = [search_query] + [term for term in query_terms[:3] if term != search_query]
    for wiki_lang in languages:
        endpoint = f"https://{wiki_lang}.wikipedia.org/w/api.php"
        for attempt in search_attempts:
            params = {
                "action": "query",
                "generator": "search",
                "gsrsearch": attempt,
                "gsrnamespace": 0,
                "gsrlimit": limit,
                "prop": "extracts|info|langlinks",
                "explaintext": 1,
                "exsectionformat": "plain",
                "inprop": "url",
                "lllang": "en",
                "lllimit": 1,
                "format": "json",
                "formatversion": 2,
            }
            try:
                response = requests.get(
                    endpoint,
                    params=params,
                    timeout=20,
                    headers={"User-Agent": "HybridScienceVideo/1.0 (local educational tool)"},
                )
                response.raise_for_status()
                pages = response.json().get("query", {}).get("pages", [])
                candidates = []
                for page in pages:
                    text = " ".join(str(page.get("extract", "")).split())[:24000]
                    if len(text) < 200:
                        continue
                    langlinks = page.get("langlinks", []) or []
                    english_title = next(
                        (str(link.get("title", "")).strip() for link in langlinks if link.get("lang") == "en"),
                        "",
                    )
                    candidates.append(ScienceSource(
                        source_id=f"S{len(candidates) + 1}",
                        title=str(page.get("title", topic)),
                        url=str(page.get("fullurl") or f"https://{wiki_lang}.wikipedia.org/wiki/{quote(str(page.get('title', topic)).replace(' ', '_'))}"),
                        text=text,
                        provider=f"Wikipedia ({wiki_lang})",
                        search_title=english_title or str(page.get("title", topic)),
                    ))
                sources = _relevant_sources(candidates, search_query)
                if sources:
                    for index, source in enumerate(sources, start=1):
                        source.source_id = f"S{index}"
                    _write_cache(cache, sources)
                    logger.info("[Science] Wikipedia query '%s' selected %d relevant source(s).", attempt, len(sources))
                    return sources
            except Exception as exc:
                logger.warning("[Science] Wikipedia %s lookup failed: %s", wiki_lang, exc)
    return []


def collect_science_sources(inputs, temp_dir: str) -> list[ScienceSource]:
    """Normalize AI research, URL and pasted-material inputs into source records."""
    if inputs.source_mode == "ai_research":
        return fetch_wikipedia_sources(inputs.topic, inputs.target_language, temp_dir)
    if inputs.source_mode in {"url", "multiple_urls"}:
        urls = _urls(inputs.source_content)
        if inputs.source_mode == "url":
            urls = urls[:1]
        sources = []
        for url in urls[:8]:
            try:
                text = _fetch_url_text(url, limit=20000)
            except Exception as exc:
                logger.warning("[Science] Could not read %s: %s", url, exc)
                continue
            sources.append(ScienceSource(
                source_id=f"S{len(sources) + 1}", title=url, url=url,
                text=text, provider="user_url",
            ))
        return sources
    if inputs.source_mode == "pasted_material" and inputs.source_content.strip():
        return [ScienceSource(
            source_id="S1", title="User-provided material", url="",
            text=inputs.source_content.strip()[:50000], provider="user_material",
        )]
    return []


def source_pack(sources: list[ScienceSource], max_chars: int = 50000) -> str:
    chunks = []
    remaining = max_chars
    for source in sources:
        header = f"[{source.source_id}] {source.title}\nURL: {source.url or '(user material)'}\n"
        body = source.text[:max(0, remaining - len(header))]
        if not body:
            break
        chunks.append(header + body)
        remaining -= len(header) + len(body)
        if remaining <= 0:
            break
    return "\n\n".join(chunks)


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[^\W\d_]{3,}|\d+(?:[.,]\d+)?", text.casefold(), flags=re.UNICODE)
    return {word for word in words if word not in _STOPWORDS}


def audit_science_claims(script: str, sources: list[ScienceSource]) -> dict:
    """Create an honest lexical support ledger; it is a flagger, not proof of truth."""
    sentences = [
        part.strip() for part in re.split(r"(?<=[.!?…])\s+|\n+", script)
        if len(part.strip().split()) >= 5
    ]
    source_tokens = [(source, _tokens(source.text)) for source in sources]
    ledger = []
    for sentence in sentences[:120]:
        claim_tokens = _tokens(sentence)
        scored = []
        for source, tokens in source_tokens:
            score = len(claim_tokens & tokens) / max(1, len(claim_tokens))
            scored.append((score, source.source_id))
        scored.sort(reverse=True)
        best_score = scored[0][0] if scored else 0.0
        cited = [source_id for score, source_id in scored[:2] if score >= max(0.18, best_score * 0.72)]
        ledger.append({
            "sentence": sentence,
            "source_ids": cited,
            "support_score": round(best_score, 3),
            "status": "source_overlap" if best_score >= 0.22 else "needs_human_review",
        })
    needs_review = sum(item["status"] == "needs_human_review" for item in ledger)
    return {
        "method": "lexical_overlap_flagger_not_semantic_fact_proof",
        "checked_sentences": len(ledger),
        "needs_human_review": needs_review,
        "review_ratio": round(needs_review / max(1, len(ledger)), 3),
        "claims": ledger,
    }
