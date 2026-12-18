import unittest
from unittest.mock import patch

import requests
from core import free_llm_pool as pool


class FreePoolTimeoutTests(unittest.TestCase):
    def test_cloudflare_timeout_moves_to_next_provider_without_marking_quota(self):
        config = {
            "cloudflare": {"name": "CF", "env_keys": lambda: ["test-key"],
                           "account_id": lambda: "test", "models": ["one", "two", "three"]},
            "groq": {"name": "Groq", "env_keys": lambda: ["test-key"], "base_url": "unused",
                     "headers": lambda key: {}, "models": ["test"]},
        }
        with patch.object(pool, "PROVIDERS_CONFIG", config), \
             patch.object(pool, "_EXHAUSTED_PROVIDERS", set()) as exhausted, \
             patch.object(pool, "_call_cloudflare_ai", side_effect=requests.ReadTimeout("timeout")) as cf, \
             patch.object(pool, "_send_openai_compatible_request", return_value='{"ok":true}') as other:
            result = pool.generate_content_with_free_llms("test", preferred_providers=["cloudflare", "groq"], request_timeout=90)
            self.assertEqual(result.provider, "groq")
            self.assertEqual(cf.call_count, 1)
            self.assertEqual(cf.call_args.kwargs["timeout"], 90)
            self.assertEqual(other.call_args.kwargs["timeout"], 90)
            self.assertFalse(exhausted)

    def test_timeout_is_bounded_and_existing_default_is_preserved(self):
        config = {"cloudflare": {"name": "CF", "env_keys": lambda: ["test-key"],
                                "account_id": lambda: "test", "models": ["one"]}}
        with patch.object(pool, "PROVIDERS_CONFIG", config), \
             patch.object(pool, "_EXHAUSTED_PROVIDERS", set()), \
             patch.object(pool, "_call_cloudflare_ai", return_value="ok") as cf:
            pool.generate_content_with_free_llms("test", preferred_providers=["cloudflare"])
            self.assertEqual(cf.call_args.kwargs["timeout"], 35)
            pool.generate_content_with_free_llms("test", preferred_providers=["cloudflare"], request_timeout=9999)
            self.assertEqual(cf.call_args.kwargs["timeout"], 120)
