"""Unified 100%-free LLM facade over `pipeline/core` (`gemini_pool`, `groq_client`, `free_llm_pool`)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from webapp.config import ensure_pipeline_sys_path

ensure_pipeline_sys_path()

from core import free_llm_pool, gemini_pool, groq_client  # noqa: E402

GEMINI_FALLBACK_MODELS: List[str] = [
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-2.0-flash",
]


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str


def _resolve_gemini_models() -> List[str]:
    env_model = (os.getenv("GEMINI_MODEL") or "").strip()
    if env_model:
        return [env_model] + [m for m in GEMINI_FALLBACK_MODELS if m != env_model]
    return list(GEMINI_FALLBACK_MODELS)


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return text


def _extract_json_value(raw: str) -> Any:
    cleaned = _strip_json_fences(raw)
    for candidate in (cleaned, raw.strip()):
        try:
            return json.loads(candidate)
        except Exception:
            pass

    # Locate outermost object or array
    obj_start = cleaned.find("{")
    arr_start = cleaned.find("[")
    starts = [i for i in (obj_start, arr_start) if i >= 0]
    if starts:
        start = min(starts)
        opener = cleaned[start]
        closer = "}" if opener == "{" else "]"
        end = cleaned.rfind(closer)
        if end > start:
            snippet = cleaned[start : end + 1]
            # Remove trailing commas before } or ]
            snippet_no_trailing = re.sub(r",\s*([}\]])", r"\1", snippet)
            for cand in (snippet, snippet_no_trailing):
                try:
                    return json.loads(cand)
                except Exception:
                    pass

    raise ValueError(f"Could not parse JSON from LLM output: {raw[:240]!r}")


def _call_groq(
    prompt: str,
    system_prompt: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
) -> Optional[LLMResult]:
    text = groq_client.generate_content_with_groq(
        prompt=prompt,
        system_prompt=system_prompt,
        max_tokens=max_tokens,
        temperature=temperature,
        json_mode=json_mode,
    )
    if text:
        return LLMResult(text=text, provider="groq", model=groq_client.GROQ_MODELS[0])
    return None


def _call_free_pool(
    prompt: str,
    system_prompt: str,
    temperature: float,
    max_tokens: int,
    timeout_s: int,
) -> Optional[LLMResult]:
    resp = free_llm_pool.generate_content_with_free_llms(
        prompt=prompt,
        system_prompt=system_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        request_timeout=timeout_s,
    )
    if resp and getattr(resp, "text", None):
        return LLMResult(
            text=str(resp.text),
            provider=str(getattr(resp, "provider", "free_llm_pool")),
            model=str(getattr(resp, "model", "unknown")),
        )
    return None


def _call_gemini(
    contents: List[Any],
    system_prompt: Optional[str],
    temperature: float,
    max_tokens: int,
    prefer_json: bool,
) -> LLMResult:
    from google.genai import types

    cfg_kwargs: Dict[str, Any] = {
        "temperature": temperature,
        "max_output_tokens": max_tokens,
    }
    if system_prompt:
        cfg_kwargs["system_instruction"] = system_prompt
    if prefer_json:
        cfg_kwargs["response_mime_type"] = "application/json"

    cfg = types.GenerateContentConfig(**cfg_kwargs)
    models = _resolve_gemini_models()
    resp = gemini_pool.generate_content_with_pool(
        prompt_contents=contents,
        config=cfg,
        fallback_models=models,
    )
    text = getattr(resp, "text", None) or str(resp)
    provider = str(getattr(resp, "provider", "gemini"))
    model = str(getattr(resp, "model", models[0]))
    return LLMResult(text=text.strip(), provider=provider, model=model)


def generate_text(
    prompt: str,
    system_prompt: Optional[str] = None,
    temperature: float = 0.4,
    max_tokens: int = 2048,
    prefer_json: bool = False,
    prefer_fast: bool = False,
    timeout_s: int = 35,
) -> LLMResult:
    """Generate text across free LLM providers (`gemini_pool`, `groq_client`, `free_llm_pool`)."""
    sys_msg = system_prompt or "You are a helpful AI assistant for short-video production."
    if prefer_json and "json" not in sys_msg.lower():
        sys_msg = f"{sys_msg} Output strictly valid JSON only."

    has_gemini_keys = bool(gemini_pool.get_usable_api_keys())

    if prefer_fast or not has_gemini_keys:
        res = _call_groq(prompt, sys_msg, temperature, max_tokens, json_mode=prefer_json)
        if res is not None:
            return res
        res = _call_free_pool(prompt, sys_msg, temperature, max_tokens, timeout_s)
        if res is not None:
            return res
        if has_gemini_keys:
            return _call_gemini([prompt], sys_msg, temperature, max_tokens, prefer_json)
        raise RuntimeError("No working free LLM provider available.")

    try:
        return _call_gemini([prompt], sys_msg, temperature, max_tokens, prefer_json)
    except Exception as exc:
        res = _call_groq(prompt, sys_msg, temperature, max_tokens, json_mode=prefer_json)
        if res is not None:
            return res
        res = _call_free_pool(prompt, sys_msg, temperature, max_tokens, timeout_s)
        if res is not None:
            return res
        raise RuntimeError(f"All free LLM providers failed: {exc}") from exc


def generate_json(
    prompt: str,
    system_prompt: Optional[str] = None,
    temperature: float = 0.2,
    max_tokens: int = 4096,
    prefer_fast: bool = False,
) -> Tuple[Dict[str, Any] | List[Any], Dict[str, str]]:
    """Generate and parse JSON output with one strict-JSON retry via Groq/free pool on parse error."""
    res = generate_text(
        prompt=prompt,
        system_prompt=system_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        prefer_json=True,
        prefer_fast=prefer_fast,
    )
    try:
        parsed = _extract_json_value(res.text)
        return parsed, {"provider": res.provider, "model": res.model}
    except ValueError:
        strict_sys = (
            (system_prompt or "You are a strict JSON generator.")
            + " Respond ONLY with valid JSON. Do not include markdown fences or commentary."
        )
        retry_res = _call_groq(prompt, strict_sys, 0.1, max_tokens, json_mode=True)
        if retry_res is None:
            retry_res = _call_free_pool(prompt, strict_sys, 0.1, max_tokens, timeout_s=35)
        if retry_res is not None:
            parsed = _extract_json_value(retry_res.text)
            return parsed, {"provider": retry_res.provider, "model": retry_res.model}
        raise


def generate_multimodal(
    contents: List[Any],
    system_prompt: Optional[str] = None,
    temperature: float = 0.3,
    max_tokens: int = 2048,
    prefer_json: bool = False,
) -> LLMResult:
    """Run multimodal generation (text + image/video parts) through Gemini key/model pool."""
    return _call_gemini(
        contents=contents,
        system_prompt=system_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        prefer_json=prefer_json,
    )


def _configured_free_providers_no_network() -> List[str]:
    """Inspect environment/config for free LLM providers without blocking network I/O."""
    available: List[str] = []
    for p_id, cfg in free_llm_pool.PROVIDERS_CONFIG.items():
        if p_id == "ollama":
            if (os.getenv("OLLAMA_BASE_URL") or "").strip():
                available.append("Ollama Local (Configured)")
        elif p_id == "cloudflare":
            if cfg["env_keys"]() and cfg["account_id"]():
                available.append("Cloudflare Workers AI")
        else:
            keys = cfg["env_keys"]()
            if keys:
                available.append(f"{cfg['name']} ({len(keys)} keys)")
    return available


def get_llm_status(probe_network: bool = False) -> Dict[str, Any]:
    """Return read-only provider availability counts (never exposes secret key values)."""
    free_providers = (
        free_llm_pool.get_available_free_providers()
        if probe_network
        else _configured_free_providers_no_network()
    )
    return {
        "gemini_keys": len(gemini_pool.get_all_api_keys()),
        "groq_keys": len(groq_client.get_groq_keys()),
        "free_providers": free_providers,
    }
