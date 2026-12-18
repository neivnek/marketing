import os
import logging
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

# Cache các key đã bị lỗi 429 trong session hiện tại để không thử lại vô ích
_EXHAUSTED_KEYS = set()
_INVALID_KEYS = set()

DEFAULT_MODELS: List[str] = [
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-flash-latest",
]


def get_all_api_keys(preferred_key: Optional[str] = None) -> List[str]:
    keys = []

    # Key do caller truyền vào (nếu có) luôn được thử trước
    if preferred_key and preferred_key.strip():
        keys.append(preferred_key.strip())

    # Key chính
    primary = os.getenv("GEMINI_API_KEY")
    if primary and primary.strip() and primary.strip() not in keys:
        keys.append(primary.strip())

    # Các key phụ (GEMINI_API_KEY_1, GEMINI_API_KEY_2, ...)
    for i in range(1, 20):
        val = os.getenv(f"GEMINI_API_KEY_{i}")
        if val and val.strip() and val.strip() not in keys:
            keys.append(val.strip())

    return keys


def get_usable_api_keys(preferred_key: Optional[str] = None) -> List[str]:
    """Return configured Gemini API keys excluding permanently invalidated keys (401/403)."""
    return [k for k in get_all_api_keys(preferred_key) if k not in _INVALID_KEYS]


# ──────────────────────────────────────────────
# Đọc thuộc tính config (GenerateContentConfig hoặc dict)
# ──────────────────────────────────────────────

def _cfg_get(config: Any, name: str, default=None):
    if config is None:
        return default
    if isinstance(config, dict):
        return config.get(name, default)
    return getattr(config, name, default)


def _is_permanent_key_error(exc: Exception) -> bool:
    """Detect permanent auth/project/tier errors (403/401/invalid key) where retrying models is pointless."""
    msg = str(exc).lower()
    return any(
        k in msg
        for k in (
            "403",
            "permission_denied",
            "401",
            "unauthenticated",
            "api_key_invalid",
            "api key not valid",
            "free tier is not available",
        )
    )


def _is_quota_error(exc: Exception) -> bool:
    """
    Nhận diện lỗi hết quota. Kiểm tra theo nội dung lỗi chứ không theo class,
    vì SDK có thể bọc 429 trong nhiều loại exception khác nhau.
    """
    msg = str(exc)
    return any(k in msg for k in ("429", "Quota", "quota", "RESOURCE_EXHAUSTED", "rate limit"))


def _is_text_part(part: Any) -> bool:
    """Phần prompt có phải text thuần không."""
    if isinstance(part, str):
        return True
    if isinstance(part, dict):
        return set(part.keys()) <= {"text"} and isinstance(part.get("text"), str)
    return False


def generate_content_with_pool(
    prompt_contents: list,
    config=None,
    fallback_models: Optional[List[str]] = None,
    preferred_key: Optional[str] = None,
):
    """
    Hàm gọi Gemini thông minh: Tự động lặp qua các API Key và lặp qua các Model.
    Nếu dính lỗi 429 Quota Exceeded ở model này, tự động thử model tiếp theo (2.0-flash, 1.5-flash...)
    hoặc API Key tiếp theo, và cuối cùng chuyển sang Universal Free LLM Pool (Groq, GitHub Models, OpenRouter...).
    """
    from google import genai
    from google.genai.errors import APIError, ClientError

    keys = get_all_api_keys(preferred_key)
    if not keys:
        raise ValueError("❌ Chưa cấu hình GEMINI_API_KEY nào trong file .env!")

    active_keys = [k for k in keys if k not in _INVALID_KEYS]
    if not active_keys:
        logger.warning("[API Pool] Tất cả GEMINI_API_KEY đều bị từ chối (401/403) -> Chuyển ngay sang Universal Free LLM Pool...")
        free_llm_result = _try_free_llm_fallback(prompt_contents, config)
        if free_llm_result:
            return free_llm_result
        raise RuntimeError(
            "❌ Tất cả GEMINI_API_KEY đều bị từ chối quyền/free tier (401/403) VÀ Universal Free LLM Pool không dùng được."
        )

    models_to_try = fallback_models or DEFAULT_MODELS

    # Reset cache nếu tất cả key đều từng bị 429 trong session
    if all(k in _EXHAUSTED_KEYS for k in active_keys):
        logger.warning("[API Pool] Tất cả Key đều từng bị 429. Xóa bộ nhớ tạm để thử lại...")
        _EXHAUSTED_KEYS.clear()

    last_exception = None
    saw_quota_error = False

    for key in active_keys:
        if key in _EXHAUSTED_KEYS:
            saw_quota_error = True
            continue

        client = genai.Client(api_key=key)
        key_masked = key[:6] + "..." + key[-4:] if len(key) > 10 else "UNK"

        first_model_exception = None
        key_has_working_model = False

        for m in models_to_try:
            try:
                response = client.models.generate_content(
                    model=m,
                    contents=prompt_contents,
                    config=config
                )
                if response and response.text:
                    return response
                logger.warning(f"[API Pool] Model {m} trả về phản hồi rỗng, thử model tiếp theo.")
            except (APIError, ClientError) as e:
                if _is_permanent_key_error(e):
                    logger.warning(f"[API Pool] Key {key_masked} lỗi quyền/key vĩnh viễn ({e}). Bỏ qua các model còn lại của key này.")
                    _INVALID_KEYS.add(key)
                    last_exception = e
                    saw_quota_error = True
                    first_model_exception = e
                    break
                if _is_quota_error(e):
                    logger.warning(f"[API Pool] Key {key_masked} model '{m}' cạn Quota (429). Thử model Gemini khác...")
                    last_exception = e
                    saw_quota_error = True
                    continue  # Thử model Gemini tiếp theo (2.0-flash, 1.5-flash...) trên cùng key!
                logger.warning(f"[API Pool] Model {m} failed with error: {e}")
                if first_model_exception is None:
                    first_model_exception = e
                continue
            except Exception as e:
                if _is_permanent_key_error(e):
                    logger.warning(f"[API Pool] Key {key_masked} lỗi quyền/key vĩnh viễn ({e}). Bỏ qua các model còn lại của key này.")
                    _INVALID_KEYS.add(key)
                    last_exception = e
                    saw_quota_error = True
                    first_model_exception = e
                    break
                if _is_quota_error(e):
                    logger.warning(f"[API Pool] Key {key_masked} model '{m}' cạn Quota (429). Thử model Gemini khác...")
                    last_exception = e
                    saw_quota_error = True
                    continue
                logger.warning(f"[API Pool] Model {m} unexpected error: {e}")
                if first_model_exception is None:
                    first_model_exception = e
                continue

        # Nếu tất cả các model của key này đều bị 429 -> đánh dấu key này cạn quota
        if saw_quota_error and first_model_exception is None and key not in _INVALID_KEYS:
            _EXHAUSTED_KEYS.add(key)

        if first_model_exception and not last_exception:
            last_exception = first_model_exception

    # Hết quota ở Gemini -> Thử Universal Free LLM Pool (Groq, GitHub Models, OpenRouter, Cerebras...)
    if saw_quota_error or last_exception:
        logger.warning("[API Pool] Gemini cạn quota -> Chuyển sang Universal Free LLM Pool...")
        free_llm_result = _try_free_llm_fallback(prompt_contents, config)
        if free_llm_result:
            return free_llm_result
        if last_exception:
            last_text = str(last_exception)
            if "503" in last_text or "UNAVAILABLE" in last_text or "high demand" in last_text:
                raise RuntimeError(
                    "❌ Google Gemini đang quá tải tạm thời (503) khi phân tích video. "
                    "Các model dự phòng hiện cũng không phản hồi; hãy chạy lại sau ít phút. "
                    f"(Lỗi cuối: {last_exception})"
                )
            raise RuntimeError(
                "❌ Gemini cạn quota VÀ Universal Free LLM Pool không dùng được. "
                "Vui lòng thêm GEMINI_API_KEY_2 hoặc GITHUB_TOKEN / GROQ_API_KEY vào file .env! "
                f"(Lỗi: {last_exception})"
            )

    if last_exception:
        raise last_exception

    raise RuntimeError("❌ Không có phản hồi từ bất kỳ API Key nào!")


def _try_free_llm_fallback(prompt_contents: list, config=None) -> object:
    """
    Thử dùng Universal Free LLM Multi-Provider Pool (Groq, GitHub Models, OpenRouter, Cerebras...)
    khi Gemini cạn quota.
    """
    try:
        from core.free_llm_pool import generate_content_with_free_llms
        parts = prompt_contents if isinstance(prompt_contents, list) else [prompt_contents]

        non_text = [p for p in parts if not _is_text_part(p)]
        if non_text:
            kinds = ", ".join(sorted({type(p).__name__ for p in non_text}))
            logger.warning(
                f"[API Pool] Bỏ qua Free LLM fallback: prompt có {len(non_text)} phần "
                f"không phải text ({kinds}). LLM Pool chỉ nhận text."
            )
            return None

        combined = " ".join(p if isinstance(p, str) else p.get("text", "") for p in parts)
        if not combined.strip():
            return None

        want_json = _cfg_get(config, "response_mime_type") == "application/json"
        system_prompt = "You are a professional advertising copywriter and video script writer."
        if want_json:
            system_prompt += " You MUST output strictly valid JSON matching the requested schema."

        sys_instruction = _cfg_get(config, "system_instruction")
        if sys_instruction:
            if isinstance(sys_instruction, (list, tuple)):
                sys_instruction = " ".join(str(s) for s in sys_instruction)
            system_prompt = str(sys_instruction)

        kwargs = {}
        temperature = _cfg_get(config, "temperature")
        if temperature is not None:
            kwargs["temperature"] = float(temperature)
        max_tokens = _cfg_get(config, "max_output_tokens")
        if max_tokens:
            kwargs["max_tokens"] = int(max_tokens)

        resp_llm = generate_content_with_free_llms(
            prompt=combined,
            system_prompt=system_prompt,
            **kwargs,
        )
        if not resp_llm or not resp_llm.text:
            return None

        class _FakeResponse:
            def __init__(self, t: str):
                self.text = t
                self.provider = resp_llm.provider
                self.model = resp_llm.model
        logger.info(f"[API Pool] ✓ Free LLM Fallback ({resp_llm.provider}/{resp_llm.model}) thành công!")
        return _FakeResponse(resp_llm.text)

    except Exception as e:
        logger.warning(f"[API Pool] Free LLM Fallback thất bại: {e}")
        return None


# ──────────────────────────────────────────────
# Drop-in thay cho genai.Client
# ──────────────────────────────────────────────

class PooledClient:
    """
    Thay thế `genai.Client` để mọi lời gọi đều đi qua pool:
    xoay vòng nhiều GEMINI_API_KEY -> fallback nhiều model -> fallback Groq.

    Dùng y hệt client gốc:
        client = get_pooled_client(api_key)
        resp   = client.models.generate_content(model="...", contents=[...], config=cfg)
    """

    class _Models:
        def __init__(self, api_key: Optional[str]):
            self._api_key = api_key

        def generate_content(self, model: Optional[str] = None, contents=None, config=None, **_ignored):
            models = None
            if model:
                # Model caller yêu cầu được ưu tiên, phần còn lại làm dự phòng
                models = [model] + [m for m in DEFAULT_MODELS if m != model]
            return generate_content_with_pool(
                prompt_contents=contents,
                config=config,
                fallback_models=models,
                preferred_key=self._api_key,
            )

    def __init__(self, api_key: Optional[str] = None):
        self.models = PooledClient._Models(api_key)


def get_pooled_client(api_key: Optional[str] = None) -> PooledClient:
    """Tạo client dùng chung pool key/model + Groq fallback."""
    return PooledClient(api_key)
