"""
====================================================================
  Hybrid Zero-Cost Video Pipeline v3.0
  File: core/free_llm_pool.py — Universal Free LLM Multi-Provider Pool
====================================================================

Tập hợp TẤT CẢ các nhà cung cấp Chatbot / LLM Miễn Phí (Free Tier):
  1. Groq Cloud (Llama 3.3 70B, DeepSeek R1 Distill)
  2. GitHub Models (GPT-4o, GPT-4o-mini, o3-mini, Llama 3.3 70B, Phi-4)
  3. OpenRouter Free (DeepSeek R1/V3, Llama 3.3, Qwen 2.5 72B)
  4. Cerebras Inference (Llama 3.3 70B siêu tốc 2000 tokens/s)
  5. SambaNova Cloud (DeepSeek R1, Qwen 2.5 72B, Llama 3.3 70B)
  6. Mistral AI (Mistral Small, Pixtral Vision, Codestral)
  7. Cloudflare Workers AI (Llama 3.3, DeepSeek R1 Distill)
  8. Ollama Local (Chạy 100% offline trên máy, không cần API key)

Tất cả đều hỗ trợ chuẩn OpenAI-compatible REST API (dùng requests thuần,
không bắt buộc cài thêm 10 thư viện riêng biệt).
Tự động luân phiên (Fallback Cascading): Khi một bên hết Quota (429) hoặc
bị lỗi mạng, hệ thống tự động nhảy sang bên tiếp theo ngay lập tức.
====================================================================
"""

import os
import json
import logging
import time
from typing import List, Dict, Optional, Any
import requests
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# Cache các key / provider bị 429 hoặc tạm thời cạn quota
_EXHAUSTED_PROVIDERS: set = set()
_LAST_RESET_TIME = time.time()
_COOLDOWN_SECONDS = 300  # 5 phút tự động giải phóng cache để thử lại


def _clean_key(key: Optional[str]) -> str:
    return (key or "").strip()


def _get_env_keys(base_name: str, max_count: int = 5) -> List[str]:
    """Lấy danh sách keys từ .env (hỗ trợ BASE, BASE_1, BASE_2...)"""
    keys = []
    primary = _clean_key(os.getenv(base_name))
    if primary:
        keys.append(primary)
    for i in range(1, max_count + 1):
        k = _clean_key(os.getenv(f"{base_name}_{i}"))
        if k and k not in keys:
            keys.append(k)
    return keys


# ──────────────────────────────────────────────────────────────────
# Cấu hình danh sách các Provider & Models miễn phí
# ──────────────────────────────────────────────────────────────────

PROVIDERS_CONFIG = {
    "groq": {
        "name": "Groq Cloud",
        "base_url": "https://api.groq.com/openai/v1/chat/completions",
        "env_keys": lambda: _get_env_keys("GROQ_API_KEY", 5),
        "models": [
            "openai/gpt-oss-120b",
            "qwen/qwen3.8-27b",
            "openai/gpt-oss-20b",
        ],
        "headers": lambda key: {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"
        }
    },
    "github_models": {
        "name": "GitHub Models (Azure AI)",
        "base_url": "https://models.inference.ai.azure.com/chat/completions",
        "env_keys": lambda: _get_env_keys("GITHUB_TOKEN", 3) or _get_env_keys("GITHUB_MODELS_KEY", 3),
        "models": [
            "gpt-4o-mini",
            "gpt-4o",
            "meta-llama-3.3-70b-instruct",
            "mistral-large-2411",
            "microsoft-phi-4",
        ],
        "headers": lambda key: {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"
        }
    },
    "openrouter_free": {
        "name": "OpenRouter (Free Tier)",
        "base_url": "https://openrouter.ai/api/v1/chat/completions",
        "env_keys": lambda: _get_env_keys("OPENROUTER_API_KEY", 3),
        "models": [
            "deepseek/deepseek-r1:free",
            "deepseek/deepseek-chat:free",
            "meta-llama/llama-3.3-70b-instruct:free",
            "qwen/qwen-2.5-72b-instruct:free",
            "google/gemini-2.0-flash-exp:free",
            "mistralai/mistral-7b-instruct:free",
        ],
        "headers": lambda key: {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/ADS/pipeline",
            "X-Title": "Hybrid Video Pipeline"
        }
    },
    "cerebras": {
        "name": "Cerebras Inference (Ultra Fast)",
        "base_url": "https://api.cerebras.ai/v1/chat/completions",
        "env_keys": lambda: _get_env_keys("CEREBRAS_API_KEY", 3),
        "models": [
            "gpt-oss-120b",
            "qwen-3.8-27b",
            "inkling-2-small",
        ],
        "headers": lambda key: {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"
        }
    },
    "sambanova": {
        "name": "SambaNova Systems",
        "base_url": "https://api.sambanova.ai/v1/chat/completions",
        "env_keys": lambda: _get_env_keys("SAMBANOVA_API_KEY", 3),
        "models": [
            "DeepSeek-R1",
            "DeepSeek-R1-Distill-Llama-70B",
            "Meta-Llama-3.3-70B-Instruct",
            "Qwen2.5-72B-Instruct",
        ],
        "headers": lambda key: {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"
        }
    },
    "mistral": {
        "name": "Mistral AI",
        "base_url": "https://api.mistral.ai/v1/chat/completions",
        "env_keys": lambda: _get_env_keys("MISTRAL_API_KEY", 3),
        "models": [
            "mistral-small-latest",
            "codestral-latest",
            "open-mistral-nemo",
        ],
        "headers": lambda key: {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"
        }
    },
    "cloudflare": {
        "name": "Cloudflare Workers AI",
        "env_keys": lambda: _get_env_keys("CLOUDFLARE_API_KEY", 2),
        "account_id": lambda: os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip(),
        "models": [
            "@cf/meta/llama-3.1-8b-instruct",
            "@cf/meta/llama-3.1-70b-instruct",
            "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
        ],

    },
    "ollama": {
        "name": "Ollama Local (Offline 100%)",
        "base_url": lambda: os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/") + "/v1/chat/completions",
        "models": [
            "qwen2.5:7b",
            "llama3.2:latest",
            "deepseek-r1:latest",
            "mistral:latest",
            "gemma2:latest",
        ],
    }
}


# ──────────────────────────────────────────────────────────────────
# Helper Classes & Functions
# ──────────────────────────────────────────────────────────────────

class LLMResponse:
    """Đối tượng phản hồi tương thích giao diện của Gemini SDK (.text)."""
    def __init__(self, text: str, provider: str, model: str):
        self.text = text
        self.provider = provider
        self.model = model

    def __str__(self):
        return self.text

    def __repr__(self):
        return f"<LLMResponse provider={self.provider} model={self.model} length={len(self.text)}>"


def _send_openai_compatible_request(
    endpoint_url: str,
    headers: dict,
    model: str,
    prompt: str,
    system_prompt: str,
    temperature: float = 0.7,
    max_tokens: int = 2048,
    timeout: int = 35
) -> Optional[str]:
    """Hàm gửi request chuẩn OpenAI chat completions bằng requests."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt}
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    resp = requests.post(endpoint_url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code == 200:
        data = resp.json()
        choices = data.get("choices", [])
        if choices and len(choices) > 0:
            content = choices[0].get("message", {}).get("content", "")
            # Reasoning is not the final response and may contain draft JSON.
            # Let the pool try another model when only reasoning was returned.
            return content.strip() if content else None
    else:
        err_msg = resp.text[:250]
        raise RuntimeError(f"HTTP {resp.status_code}: {err_msg}")


def _call_cloudflare_ai(
    api_key: str,
    account_id: str,
    model: str,
    prompt: str,
    system_prompt: str,
    temperature: float = 0.7,
    max_tokens: int = 2048,
    timeout: int = 35
) -> Optional[str]:
    """Gọi Cloudflare Workers AI REST API."""
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt}
        ],
        "temperature": temperature,
        "max_tokens": max_tokens
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code == 200:
        data = resp.json()
        if data.get("success"):
            res = data.get("result", {})
            if isinstance(res, dict):
                if res.get("response"):
                    content = res["response"]
                    return content.strip() if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                choices = res.get("choices", [])
                if choices:
                    content = choices[0].get("message", {}).get("content", "")
                    if content:
                        return content.strip()
            return str(res).strip()
    raise RuntimeError(f"Cloudflare HTTP {resp.status_code}: {resp.text[:250]}")



def _call_ollama_local(
    base_url: str,
    model: str,
    prompt: str,
    system_prompt: str,
    temperature: float = 0.7,
    max_tokens: int = 2048,
    timeout: int = 35
) -> Optional[str]:
    """Gọi Ollama Local qua endpoint OpenAI-compatible /v1/chat/completions."""
    headers = {"Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt}
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    resp = requests.post(base_url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code == 200:
        data = resp.json()
        choices = data.get("choices", [])
        if choices:
            return choices[0].get("message", {}).get("content", "").strip()
    raise RuntimeError(f"Ollama Local HTTP {resp.status_code}: {resp.text[:250]}")


# ──────────────────────────────────────────────────────────────────
# Main Universal Fallback Router
# ──────────────────────────────────────────────────────────────────

def generate_content_with_free_llms(
    prompt: str,
    system_prompt: str = "You are a professional advertising copywriter and video script creator.",
    temperature: float = 0.7,
    max_tokens: int = 2048,
    preferred_providers: Optional[List[str]] = None,
    request_timeout: int = 35,
) -> Optional[LLMResponse]:
    """
    Hàm gọi LLM miễn phí thông minh nhất:
    Quét qua tất cả các Provider đã được cấu hình trong .env theo thứ tự ưu tiên.
    Tự động fallback khi dính lỗi 429 Quota Exceeded hoặc lỗi mạng.
    """
    global _LAST_RESET_TIME
    request_timeout = max(5, min(120, int(request_timeout)))

    # Tự động reset bộ nhớ tạm nếu qua thời gian cooldown
    if time.time() - _LAST_RESET_TIME > _COOLDOWN_SECONDS:
        if _EXHAUSTED_PROVIDERS:
            logger.info("[Free LLM Pool] Đã hết thời gian cooldown. Reset danh sách provider tạm nghỉ...")
            _EXHAUSTED_PROVIDERS.clear()
        _LAST_RESET_TIME = time.time()

    # Thứ tự ưu tiên mặc định
    priority_order = preferred_providers or [
        "cloudflare",
        "groq",
        "cerebras",
        "openrouter_free",
        "sambanova",
        "mistral",
        "github_models",
        "ollama"
    ]

    for p_id in priority_order:
        cfg = PROVIDERS_CONFIG.get(p_id)
        if not cfg:
            continue

        p_name = cfg["name"]

        # ── 1. Trường hợp Ollama Local ──
        if p_id == "ollama":
            if f"ollama" in _EXHAUSTED_PROVIDERS:
                logger.info("[Free LLM Pool] Bỏ qua Ollama: đang tạm nghỉ sau lần không khả dụng.")
                continue
            ollama_url = cfg["base_url"]()
            for m in cfg["models"]:
                try:
                    logger.info(f"[Free LLM Pool] Thử {p_name} (Model: {m})...")
                    res = _call_ollama_local(ollama_url, m, prompt, system_prompt, temperature, max_tokens, timeout=15)
                    if res:
                        logger.info(f"[Free LLM Pool] ✓ {p_name} ({m}) thành công!")
                        return LLMResponse(res, p_id, m)
                except Exception as e:
                    logger.debug(f"[Free LLM Pool] Ollama {m} không phản hồi: {e}")
                    if isinstance(e, (requests.Timeout, requests.ConnectionError)):
                        break
            _EXHAUSTED_PROVIDERS.add("ollama")
            continue

        # ── 2. Trường hợp Cloudflare AI ──
        if p_id == "cloudflare":
            cf_keys = cfg["env_keys"]()
            account_id = cfg["account_id"]()
            if not cf_keys or not account_id:
                continue
            for key in cf_keys:
                cache_key = f"cloudflare_{key[:8]}"
                if cache_key in _EXHAUSTED_PROVIDERS:
                    logger.info("[Free LLM Pool] Bỏ qua %s: key đang tạm nghỉ vì quota.", p_name)
                    continue
                for m in cfg["models"]:
                    try:
                        logger.info(f"[Free LLM Pool] Thử {p_name} (Model: {m})...")
                        res = _call_cloudflare_ai(key, account_id, m, prompt, system_prompt, temperature, max_tokens, timeout=request_timeout)
                        if res:
                            logger.info(f"[Free LLM Pool] ✓ {p_name} ({m}) thành công!")
                            return LLMResponse(res, p_id, m)
                    except Exception as e:
                        if isinstance(e, (requests.Timeout, requests.ConnectionError)):
                            logger.warning("[Free LLM Pool] %s không phản hồi trong kết nối hiện tại; chuyển provider, không thử tiếp mọi model cùng endpoint.", p_name)
                            break
                        err_str = str(e)
                        if "429" in err_str or "quota" in err_str.lower():
                            logger.warning(f"[Free LLM Pool] {p_name} key {key[:8]}... hết quota (429).")
                            _EXHAUSTED_PROVIDERS.add(cache_key)
                            break
                        logger.warning(f"[Free LLM Pool] {p_name} {m} lỗi: {err_str[:120]}")
            continue

        # ── 3. Các nhà cung cấp chuẩn OpenAI REST ──
        keys = cfg["env_keys"]()
        if not keys:
            # Chưa cấu hình key cho provider này -> êm đẹp bỏ qua
            continue

        endpoint = cfg["base_url"]

        for key in keys:
            key_masked = f"{key[:6]}...{key[-4:]}" if len(key) > 10 else "***"
            cache_key = f"{p_id}_{key_masked}"
            if cache_key in _EXHAUSTED_PROVIDERS:
                logger.info("[Free LLM Pool] Bỏ qua %s: key đang tạm nghỉ vì quota.", p_name)
                continue

            headers = cfg["headers"](key)

            for m in cfg["models"]:
                try:
                    logger.info(f"[Free LLM Pool] Đang gọi {p_name} (Model: {m} | Key: {key_masked})...")
                    res = _send_openai_compatible_request(
                        endpoint_url=endpoint,
                        headers=headers,
                        model=m,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout=request_timeout,
                    )
                    if res:
                        logger.info(f"[Free LLM Pool] ✓ {p_name} ({m}) phản hồi thành công!")
                        return LLMResponse(res, p_id, m)
                except Exception as e:
                    if isinstance(e, (requests.Timeout, requests.ConnectionError)):
                        logger.warning(f"[Free LLM Pool] {p_name} lỗi kết nối/timeout; bỏ qua các model còn lại.")
                        break
                    err_str = str(e)
                    err_lower = err_str.lower()
                    if "429" in err_str or "rate limit" in err_lower or "quota" in err_lower:
                        logger.warning(f"[Free LLM Pool] {p_name} Key {key_masked} chạm giới hạn Quota (429). Chuyển sang key/nhà cung cấp khác!")
                        _EXHAUSTED_PROVIDERS.add(cache_key)
                        break  # Break vòng lặp model, nhảy key hoặc provider kế tiếp
                    elif any(tok in err_lower for tok in ("401", "403", "invalid_api_key", "unauthorized", "permission_denied")):
                        logger.warning(f"[Free LLM Pool] {p_name} Key {key_masked} lỗi xác thực ({err_str[:120]}). Chuyển key/nhà cung cấp khác!")
                        _EXHAUSTED_PROVIDERS.add(cache_key)
                        break
                    elif "model" in err_lower and ("not found" in err_lower or "invalid" in err_lower):
                        logger.debug(f"[Free LLM Pool] {p_name} Model {m} không khả dụng, thử model tiếp theo...")
                        continue
                    else:
                        logger.warning(f"[Free LLM Pool] {p_name} Model {m} lỗi: {err_str[:160]}")
                        continue

    logger.error("[Free LLM Pool] ❌ Tất cả các nhà cung cấp LLM miễn phí đều thất bại hoặc chưa có API Key khả dụng.")
    return None


def get_available_free_providers() -> List[str]:
    """Liệt kê danh sách các provider đang có sẵn API Key trong .env"""
    available = []
    for p_id, cfg in PROVIDERS_CONFIG.items():
        if p_id == "ollama":
            # Check Ollama server local
            try:
                r = requests.get(f"{os.getenv('OLLAMA_BASE_URL', 'http://localhost:11434')}/api/tags", timeout=1.5)
                if r.status_code == 200:
                    available.append("Ollama Local (Offline)")
            except Exception:
                pass
        elif p_id == "cloudflare":
            if cfg["env_keys"]() and cfg["account_id"]():
                available.append("Cloudflare Workers AI")
        else:
            keys = cfg["env_keys"]()
            if keys:
                available.append(f"{cfg['name']} ({len(keys)} keys)")
    return available
