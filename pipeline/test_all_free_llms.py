"""
====================================================================
  Test Suite: Kiểm Tra Toàn Bộ Chatbot & LLM Miễn Phí
  File: test_all_free_llms.py
====================================================================
Chạy script này để quét và kiểm tra tất cả các API Key LLM có trong .env:
  1. Google Gemini Pool
  2. Groq Cloud
  3. GitHub Models
  4. OpenRouter Free
  5. Cerebras Inference
  6. SambaNova Cloud
  7. Mistral AI
  8. Cloudflare Workers AI
  9. Ollama Local
====================================================================
"""

import os
import time
from dotenv import load_dotenv

load_dotenv()

from core.free_llm_pool import (
    PROVIDERS_CONFIG,
    generate_content_with_free_llms,
    get_available_free_providers,
    _send_openai_compatible_request,
    _call_cloudflare_ai,
    _call_ollama_local
)

TEST_PROMPT = "Hãy viết 1 câu slogan ngắn gọn quảng cáo nước hoa mùa hè."

def test_gemini_keys():
    print("\n" + "="*60)
    print("🤖 1. KIỂM TRA GOOGLE GEMINI POOL")
    print("="*60)
    from core.gemini_pool import get_all_api_keys, generate_content_with_pool
    keys = get_all_api_keys()
    if not keys:
        print("  ⚠️ Không tìm thấy GEMINI_API_KEY nào trong .env")
        return

    print(f"  🔍 Tìm thấy {len(keys)} Gemini API Key(s). Đang kiểm tra...")
    try:
        t0 = time.time()
        resp = generate_content_with_pool(prompt_contents=[TEST_PROMPT])
        dur = round((time.time() - t0) * 1000)
        print(f"  ✅ [GEMINI] Hoạt động tốt ({dur}ms)!")
        print(f"  📝 Phản hồi: {resp.text.strip()[:100]}...\n")
    except Exception as e:
        print(f"  ❌ [GEMINI] Lỗi: {e}\n")


def test_provider_individually(p_id: str, cfg: dict):
    p_name = cfg["name"]
    print(f"\n--- 🌐 Kiểm tra: {p_name} ---")

    if p_id == "ollama":
        url = cfg["base_url"]()
        model = cfg["models"][0]
        try:
            t0 = time.time()
            res = _call_ollama_local(url, model, TEST_PROMPT, "You are a copywriter.", timeout=30)
            dur = round((time.time() - t0) * 1000)
            print(f"  ✅ [Ollama] Thành công với model {model} ({dur}ms)!")
            print(f"  📝 Phản hồi: {res[:100]}...")
        except Exception as e:
            print(f"  ⚠️ [Ollama] Không kết nối được (Ollama chưa bật hoặc model chưa tải): {e}")
        return

    if p_id == "cloudflare":
        keys = cfg["env_keys"]()
        acc = cfg["account_id"]()
        if not keys or not acc:
            print(f"  ⚪ Chưa cấu hình CLOUDFLARE_API_KEY hoặc CLOUDFLARE_ACCOUNT_ID (bỏ qua).")
            return
        model = cfg["models"][0]
        try:
            t0 = time.time()
            res = _call_cloudflare_ai(keys[0], acc, model, TEST_PROMPT, "You are a copywriter.", timeout=20)
            dur = round((time.time() - t0) * 1000)
            print(f"  ✅ [Cloudflare AI] Thành công với model {model} ({dur}ms)!")
            print(f"  📝 Phản hồi: {res[:100]}...")
        except Exception as e:
            print(f"  ❌ [Cloudflare AI] Lỗi: {e}")
        return

    keys = cfg["env_keys"]()
    if not keys:
        print(f"  ⚪ Chưa cấu hình key cho {p_name} trong .env (bỏ qua).")
        return

    print(f"  🔍 Tìm thấy {len(keys)} key(s). Đang test model: {cfg['models'][0]}...")
    endpoint = cfg["base_url"]
    headers = cfg["headers"](keys[0])
    model = cfg["models"][0]

    try:
        t0 = time.time()
        res = _send_openai_compatible_request(
            endpoint_url=endpoint,
            headers=headers,
            model=model,
            prompt=TEST_PROMPT,
            system_prompt="You are a copywriter.",
            timeout=25
        )
        dur = round((time.time() - t0) * 1000)
        print(f"  ✅ [{p_name}] Thành công ({dur}ms)!")
        print(f"  📝 Phản hồi: {res[:100]}...")
    except Exception as e:
        print(f"  ❌ [{p_name}] Lỗi: {e}")


def main():
    print("\n" + "="*60)
    print("🚀 BẮT ĐẦU KIỂM TRA TOÀN BỘ LLM MIỄN PHÍ TRONG HỆ THỐNG")
    print("="*60)

    # 1. Test Gemini
    test_gemini_keys()

    # 2. Test các Free Provider khác
    print("="*60)
    print("🌐 2. KIỂM TRA CÁC NHÀ CUNG CẤP LLM MIỄN PHÍ KHÁC")
    print("="*60)
    for p_id, cfg in PROVIDERS_CONFIG.items():
        test_provider_individually(p_id, cfg)

    # 3. Test Universal Router Fallback
    print("\n" + "="*60)
    print("🔀 3. KIỂM TRA HỆ THỐNG TỰ ĐỘNG CHUYỂN ĐỔI (ROUTER FALLBACK)")
    print("="*60)
    res = generate_content_with_free_llms(prompt=TEST_PROMPT)
    if res:
        print(f"  ✅ Universal Router hoạt động hoàn hảo!")
        print(f"  🎯 Được xử lý bởi: Provider = [{res.provider}] | Model = [{res.model}]")
        print(f"  📝 Nội dung: {res.text[:120]}...\n")
    else:
        print("  ⚠️ Universal Router không tìm thấy provider nào hoạt động.\n")

if __name__ == "__main__":
    main()
