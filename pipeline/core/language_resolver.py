"""
====================================================================
  Hybrid Zero-Cost Video Pipeline
  File: core/language_resolver.py — Language → TTS Voice Resolver
====================================================================

Maps user-friendly language names (e.g. "vietnamese", "khmer") to
edge-tts neural voice codes and Gemini translation instructions.

Supports zero-cost compliance: all voices are Microsoft Edge TTS
neural voices available via the edge-tts library at no cost.

Supported languages (extensible — add any edge-tts locale):
  khmer, vietnamese, english, thai, indonesian, chinese,
  malay, tagalog, hindi, korean, japanese
====================================================================
"""

import asyncio
import concurrent.futures
import json
import logging
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── Voice Map ─────────────────────────────────────────────────────
# Format: language_key → (female_voice, male_voice)
# All voices are edge-tts Neural voices (Microsoft TTS, free tier)

LANGUAGE_VOICE_MAP: dict[str, tuple[str, str]] = {
    "khmer":        ("km-KH-SreymomNeural",   "km-KH-PisethNeural"),
    "vietnamese":   ("vi-VN-HoaiMyNeural",     "vi-VN-NamMinhNeural"),
    "english":      ("en-US-JennyNeural",      "en-US-GuyNeural"),
    "thai":         ("th-TH-PremwadeeNeural",  "th-TH-NiwatNeural"),
    "indonesian":   ("id-ID-GadisNeural",      "id-ID-ArdiNeural"),
    "chinese":      ("zh-CN-XiaoxiaoNeural",   "zh-CN-YunxiNeural"),
    "malay":        ("ms-MY-YasminNeural",     "ms-MY-OsmanNeural"),
    "tagalog":      ("fil-PH-BlessicaNeural",  "fil-PH-AngeloNeural"),
    "hindi":        ("hi-IN-SwaraNeural",      "hi-IN-MadhurNeural"),
    "korean":       ("ko-KR-SunHiNeural",      "ko-KR-InJoonNeural"),
    "japanese":     ("ja-JP-NanamiNeural",     "ja-JP-KeitaNeural"),
    "burmese":      ("my-MM-NilarNeural",      "my-MM-ThihaNeural"),
}

# Display names for UI dropdowns
LANGUAGE_DISPLAY_NAMES: dict[str, str] = {
    "khmer":        "🇰🇭 ភាសាខ្មែរ (Khmer)",
    "vietnamese":   "🇻🇳 Tiếng Việt (Vietnamese)",
    "english":      "🇺🇸 English",
    "thai":         "🇹🇭 ภาษาไทย (Thai)",
    "indonesian":   "🇮🇩 Bahasa Indonesia",
    "chinese":      "🇨🇳 中文 (Chinese)",
    "malay":        "🇲🇾 Bahasa Melayu (Malay)",
    "tagalog":      "🇵🇭 Filipino (Tagalog)",
    "hindi":        "🇮🇳 हिंदी (Hindi)",
    "korean":       "🇰🇷 한국어 (Korean)",
    "japanese":     "🇯🇵 日本語 (Japanese)",
    "burmese":      "🇲🇲 မြန်မာဘာသာ (Burmese)",
}

# Font recommendations per language (for subtitle rendering)
LANGUAGE_FONT_MAP: dict[str, str] = {
    "khmer":        "Noto Sans Khmer",
    "vietnamese":   "Noto Sans",
    "english":      "Noto Sans",
    "thai":         "Noto Sans",      # TH Sarabun New is ideal but falls back to Noto Sans
    "indonesian":   "Noto Sans",
    "chinese":      "Noto Sans",
    "malay":        "Noto Sans",
    "tagalog":      "Noto Sans",
    "hindi":        "Noto Sans",
    "korean":       "Noto Sans",
    "japanese":     "Noto Sans",
    "burmese":      "Noto Sans",
}

# Gemini translation instruction per language
_TRANSLATE_PROMPTS: dict[str, str] = {
    "khmer":        "Translate and rewrite as a natural Khmer-language advertising voiceover. Use Khmer Unicode only.",
    "vietnamese":   "Dịch và viết lại thành lời thuyết minh quảng cáo tiếng Việt tự nhiên, hấp dẫn.",
    "english":      "Translate and rewrite as a natural, persuasive English advertising voiceover.",
    "thai":         "แปลและเขียนใหม่เป็นสคริปต์โฆษณาภาษาไทยที่เป็นธรรมชาติ",
    "indonesian":   "Terjemahkan dan tulis ulang sebagai skrip iklan Bahasa Indonesia yang alami dan persuasif.",
    "chinese":      "翻译并改写为自然、有说服力的中文广告旁白脚本。",
    "malay":        "Terjemahkan dan tulis semula sebagai skrip iklan Bahasa Melayu yang semula jadi.",
    "tagalog":      "Isalin at isulat muli bilang natural na script ng advertisement sa Filipino.",
    "hindi":        "अनुवाद करें और एक स्वाभाविक हिंदी विज्ञापन वॉयसओवर स्क्रिप्ट के रूप में फिर से लिखें।",
    "korean":       "자연스러운 한국어 광고 보이스오버 스크립트로 번역하고 다시 작성하세요.",
    "japanese":     "自然な日本語の広告ナレーションスクリプトに翻訳して書き直してください。",
    "burmese":      "သဘာဝကျသော မြန်မာဘာသာ ကြော်ငြာ script အဖြစ် ဘာသာပြန်ပြီး ပြန်ရေးပါ။",
}


# ── Dynamic Edge-TTS & GoogleTranslator Catalog ───────────────────

_CACHE_LOCK = threading.Lock()
_CACHED_VOICES: Optional[list[dict[str, str]]] = None
_CACHED_GOOGLE_LANGS: Optional[dict[str, str]] = None

EDGE_VOICES_CACHE_PATH = (
    Path(__file__).resolve().parents[2] / "output" / "models" / "edge_voices_cache.json"
)

# Offline seed voices covering major Edge-TTS locales (both Male & Female)
_STATIC_EDGE_VOICE_SEEDS: list[dict[str, str]] = [
    {"short_name": "vi-VN-HoaiMyNeural", "gender": "Female", "locale": "vi-VN", "locale_name": "Vietnamese (Vietnam)"},
    {"short_name": "vi-VN-NamMinhNeural", "gender": "Male", "locale": "vi-VN", "locale_name": "Vietnamese (Vietnam)"},
    {"short_name": "en-US-JennyNeural", "gender": "Female", "locale": "en-US", "locale_name": "English (United States)"},
    {"short_name": "en-US-GuyNeural", "gender": "Male", "locale": "en-US", "locale_name": "English (United States)"},
    {"short_name": "en-GB-SoniaNeural", "gender": "Female", "locale": "en-GB", "locale_name": "English (United Kingdom)"},
    {"short_name": "en-GB-RyanNeural", "gender": "Male", "locale": "en-GB", "locale_name": "English (United Kingdom)"},
    {"short_name": "km-KH-SreymomNeural", "gender": "Female", "locale": "km-KH", "locale_name": "Khmer (Cambodia)"},
    {"short_name": "km-KH-PisethNeural", "gender": "Male", "locale": "km-KH", "locale_name": "Khmer (Cambodia)"},
    {"short_name": "th-TH-PremwadeeNeural", "gender": "Female", "locale": "th-TH", "locale_name": "Thai (Thailand)"},
    {"short_name": "th-TH-NiwatNeural", "gender": "Male", "locale": "th-TH", "locale_name": "Thai (Thailand)"},
    {"short_name": "id-ID-GadisNeural", "gender": "Female", "locale": "id-ID", "locale_name": "Indonesian (Indonesia)"},
    {"short_name": "id-ID-ArdiNeural", "gender": "Male", "locale": "id-ID", "locale_name": "Indonesian (Indonesia)"},
    {"short_name": "zh-CN-XiaoxiaoNeural", "gender": "Female", "locale": "zh-CN", "locale_name": "Chinese (Mainland)"},
    {"short_name": "zh-CN-YunxiNeural", "gender": "Male", "locale": "zh-CN", "locale_name": "Chinese (Mainland)"},
    {"short_name": "zh-TW-HsiaoChenNeural", "gender": "Female", "locale": "zh-TW", "locale_name": "Chinese (Taiwan)"},
    {"short_name": "zh-TW-YunJheNeural", "gender": "Male", "locale": "zh-TW", "locale_name": "Chinese (Taiwan)"},
    {"short_name": "ms-MY-YasminNeural", "gender": "Female", "locale": "ms-MY", "locale_name": "Malay (Malaysia)"},
    {"short_name": "ms-MY-OsmanNeural", "gender": "Male", "locale": "ms-MY", "locale_name": "Malay (Malaysia)"},
    {"short_name": "fil-PH-BlessicaNeural", "gender": "Female", "locale": "fil-PH", "locale_name": "Filipino (Philippines)"},
    {"short_name": "fil-PH-AngeloNeural", "gender": "Male", "locale": "fil-PH", "locale_name": "Filipino (Philippines)"},
    {"short_name": "hi-IN-SwaraNeural", "gender": "Female", "locale": "hi-IN", "locale_name": "Hindi (India)"},
    {"short_name": "hi-IN-MadhurNeural", "gender": "Male", "locale": "hi-IN", "locale_name": "Hindi (India)"},
    {"short_name": "ko-KR-SunHiNeural", "gender": "Female", "locale": "ko-KR", "locale_name": "Korean (South Korea)"},
    {"short_name": "ko-KR-InJoonNeural", "gender": "Male", "locale": "ko-KR", "locale_name": "Korean (South Korea)"},
    {"short_name": "ja-JP-NanamiNeural", "gender": "Female", "locale": "ja-JP", "locale_name": "Japanese (Japan)"},
    {"short_name": "ja-JP-KeitaNeural", "gender": "Male", "locale": "ja-JP", "locale_name": "Japanese (Japan)"},
    {"short_name": "my-MM-NilarNeural", "gender": "Female", "locale": "my-MM", "locale_name": "Burmese (Myanmar)"},
    {"short_name": "my-MM-ThihaNeural", "gender": "Male", "locale": "my-MM", "locale_name": "Burmese (Myanmar)"},
    {"short_name": "es-ES-ElviraNeural", "gender": "Female", "locale": "es-ES", "locale_name": "Spanish (Spain)"},
    {"short_name": "es-ES-AlvaroNeural", "gender": "Male", "locale": "es-ES", "locale_name": "Spanish (Spain)"},
    {"short_name": "es-MX-DaliaNeural", "gender": "Female", "locale": "es-MX", "locale_name": "Spanish (Mexico)"},
    {"short_name": "es-MX-JorgeNeural", "gender": "Male", "locale": "es-MX", "locale_name": "Spanish (Mexico)"},
    {"short_name": "fr-FR-DeniseNeural", "gender": "Female", "locale": "fr-FR", "locale_name": "French (France)"},
    {"short_name": "fr-FR-HenriNeural", "gender": "Male", "locale": "fr-FR", "locale_name": "French (France)"},
    {"short_name": "de-DE-KatjaNeural", "gender": "Female", "locale": "de-DE", "locale_name": "German (Germany)"},
    {"short_name": "de-DE-ConradNeural", "gender": "Male", "locale": "de-DE", "locale_name": "German (Germany)"},
    {"short_name": "pt-BR-FranciscaNeural", "gender": "Female", "locale": "pt-BR", "locale_name": "Portuguese (Brazil)"},
    {"short_name": "pt-BR-AntonioNeural", "gender": "Male", "locale": "pt-BR", "locale_name": "Portuguese (Brazil)"},
    {"short_name": "ru-RU-SvetlanaNeural", "gender": "Female", "locale": "ru-RU", "locale_name": "Russian (Russia)"},
    {"short_name": "ru-RU-DmitryNeural", "gender": "Male", "locale": "ru-RU", "locale_name": "Russian (Russia)"},
    {"short_name": "ar-SA-ZariyahNeural", "gender": "Female", "locale": "ar-SA", "locale_name": "Arabic (Saudi Arabia)"},
    {"short_name": "ar-SA-HamedNeural", "gender": "Male", "locale": "ar-SA", "locale_name": "Arabic (Saudi Arabia)"},
    {"short_name": "it-IT-ElsaNeural", "gender": "Female", "locale": "it-IT", "locale_name": "Italian (Italy)"},
    {"short_name": "it-IT-DiegoNeural", "gender": "Male", "locale": "it-IT", "locale_name": "Italian (Italy)"},
    {"short_name": "tr-TR-EmelNeural", "gender": "Female", "locale": "tr-TR", "locale_name": "Turkish (Turkey)"},
    {"short_name": "tr-TR-AhmetNeural", "gender": "Male", "locale": "tr-TR", "locale_name": "Turkish (Turkey)"},
    {"short_name": "pl-PL-ZofiaNeural", "gender": "Female", "locale": "pl-PL", "locale_name": "Polish (Poland)"},
    {"short_name": "pl-PL-MarekNeural", "gender": "Male", "locale": "pl-PL", "locale_name": "Polish (Poland)"},
    {"short_name": "nl-NL-ColetteNeural", "gender": "Female", "locale": "nl-NL", "locale_name": "Dutch (Netherlands)"},
    {"short_name": "nl-NL-MaartenNeural", "gender": "Male", "locale": "nl-NL", "locale_name": "Dutch (Netherlands)"},
    {"short_name": "uk-UA-PolinaNeural", "gender": "Female", "locale": "uk-UA", "locale_name": "Ukrainian (Ukraine)"},
    {"short_name": "uk-UA-OstapNeural", "gender": "Male", "locale": "uk-UA", "locale_name": "Ukrainian (Ukraine)"},
    {"short_name": "lo-LA-KeomanyNeural", "gender": "Female", "locale": "lo-LA", "locale_name": "Lao (Laos)"},
    {"short_name": "lo-LA-ChanthavongNeural", "gender": "Male", "locale": "lo-LA", "locale_name": "Lao (Laos)"},
]

_LEGACY_TO_CODE: dict[str, str] = {
    "khmer": "km",
    "vietnamese": "vi",
    "english": "en",
    "thai": "th",
    "indonesian": "id",
    "chinese": "zh-CN",
    "malay": "ms",
    "tagalog": "tl",
    "filipino": "tl",
    "hindi": "hi",
    "korean": "ko",
    "japanese": "ja",
    "burmese": "my",
    "myanmar": "my",
}

_CODE_TO_LEGACY: dict[str, str] = {
    "km": "khmer",
    "vi": "vietnamese",
    "en": "english",
    "th": "thai",
    "id": "indonesian",
    "zh-CN": "chinese",
    "zh": "chinese",
    "ms": "malay",
    "tl": "tagalog",
    "fil": "tagalog",
    "hi": "hindi",
    "ko": "korean",
    "ja": "japanese",
    "my": "burmese",
}

_LOCALE_CODE_ALIASES: dict[str, str] = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-hans": "zh-CN",
    "zh-sg": "zh-CN",
    "zh-tw": "zh-TW",
    "zh-hant": "zh-TW",
    "zh-hk": "zh-TW",
    "fil": "tl",
    "fil-ph": "tl",
    "he": "iw",
    "he-il": "iw",
    "jv": "jw",
    "jv-id": "jw",
    "nb": "no",
    "nn": "no",
    "pt-br": "pt",
    "pt-pt": "pt",
}

_CODE_VOICE_LOCALE_PREFIXES: dict[str, tuple[str, ...]] = {
    "zh-CN": ("zh-cn", "zh-hk"),
    "zh-TW": ("zh-tw", "zh-hk", "zh-cn"),
    "tl": ("fil-", "tl-"),
    "iw": ("he-", "iw-"),
    "jw": ("jv-", "jw-"),
    "no": ("nb-", "nn-", "no-"),
}

_PRIORITY_CODES: tuple[str, ...] = (
    "vi", "en", "zh-CN", "zh-TW", "ja", "ko", "th", "km", "id", "ms", "tl", "my",
    "es", "fr", "de", "pt", "ru", "ar", "hi", "it", "tr", "pl", "nl", "uk",
)

_FALLBACK_GOOGLE_LANGS: dict[str, str] = {
    "arabic": "ar",
    "burmese": "my",
    "chinese (simplified)": "zh-CN",
    "chinese (traditional)": "zh-TW",
    "dutch": "nl",
    "english": "en",
    "filipino": "tl",
    "french": "fr",
    "german": "de",
    "hindi": "hi",
    "indonesian": "id",
    "italian": "it",
    "japanese": "ja",
    "khmer": "km",
    "korean": "ko",
    "lao": "lo",
    "malay": "ms",
    "myanmar": "my",
    "polish": "pl",
    "portuguese": "pt",
    "russian": "ru",
    "spanish": "es",
    "thai": "th",
    "turkish": "tr",
    "ukrainian": "uk",
    "vietnamese": "vi",
}


def _normalize_voice_entry(raw: dict[str, Any]) -> Optional[dict[str, str]]:
    short_name = str(raw.get("ShortName") or raw.get("short_name") or "").strip()
    locale = str(raw.get("Locale") or raw.get("locale") or "").strip()
    gender_raw = str(raw.get("Gender") or raw.get("gender") or "Female").strip().lower()
    gender = "Male" if gender_raw == "male" else "Female"
    locale_name = str(raw.get("LocaleName") or raw.get("locale_name") or locale).strip()
    if not short_name or not locale:
        return None
    return {
        "short_name": short_name,
        "gender": gender,
        "locale": locale,
        "locale_name": locale_name,
    }


def _fetch_edge_voices_sync() -> list[dict[str, str]]:
    import edge_tts

    async def _get() -> list[dict[str, Any]]:
        return await edge_tts.list_voices()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        raw_list = asyncio.run(_get())
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            raw_list = pool.submit(asyncio.run, _get()).result(timeout=20)

    normalized: list[dict[str, str]] = []
    for item in raw_list or []:
        if isinstance(item, dict):
            entry = _normalize_voice_entry(item)
            if entry is not None:
                normalized.append(entry)
    return normalized


def list_edge_voices(force_refresh: bool = False) -> list[dict[str, str]]:
    """
    Return all available Edge-TTS neural voices, cached to disk at
    `d:\\ADS\\output\\models\\edge_voices_cache.json` with offline seed fallback.
    """
    global _CACHED_VOICES
    with _CACHE_LOCK:
        if not force_refresh and _CACHED_VOICES is not None:
            return [dict(v) for v in _CACHED_VOICES]

        if not force_refresh and EDGE_VOICES_CACHE_PATH.is_file():
            try:
                disk_data = json.loads(EDGE_VOICES_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(disk_data, list) and len(disk_data) > 0:
                    cleaned = [
                        e for item in disk_data if isinstance(item, dict)
                        and (e := _normalize_voice_entry(item)) is not None
                    ]
                    if cleaned:
                        _CACHED_VOICES = cleaned
                        return [dict(v) for v in cleaned]
            except Exception as exc:
                logger.debug("[LangResolver] Failed reading cached voices: %s", exc)

        try:
            live = _fetch_edge_voices_sync()
            if live:
                try:
                    EDGE_VOICES_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path = EDGE_VOICES_CACHE_PATH.with_suffix(".json.tmp")
                    tmp_path.write_text(json.dumps(live, ensure_ascii=False, indent=2), encoding="utf-8")
                    tmp_path.replace(EDGE_VOICES_CACHE_PATH)
                except OSError as exc:
                    logger.debug("[LangResolver] Could not write voice cache: %s", exc)
                _CACHED_VOICES = live
                return [dict(v) for v in live]
        except Exception as exc:
            logger.warning("[LangResolver] Live edge-tts voice fetch failed (%s); using offline seeds.", exc)

        _CACHED_VOICES = [dict(v) for v in _STATIC_EDGE_VOICE_SEEDS]
        return [dict(v) for v in _CACHED_VOICES]


def _get_google_supported_languages() -> dict[str, str]:
    """Return lowercase language name -> canonical GoogleTranslator code."""
    global _CACHED_GOOGLE_LANGS
    with _CACHE_LOCK:
        if _CACHED_GOOGLE_LANGS is not None:
            return dict(_CACHED_GOOGLE_LANGS)
        try:
            from deep_translator import GoogleTranslator

            langs = GoogleTranslator().get_supported_languages(as_dict=True)
            if isinstance(langs, dict) and langs:
                _CACHED_GOOGLE_LANGS = {str(k).strip().lower(): str(v).strip() for k, v in langs.items()}
                return dict(_CACHED_GOOGLE_LANGS)
        except Exception as exc:
            logger.warning("[LangResolver] GoogleTranslator language list failed (%s); using fallback.", exc)
        _CACHED_GOOGLE_LANGS = dict(_FALLBACK_GOOGLE_LANGS)
        return dict(_CACHED_GOOGLE_LANGS)


def try_normalize_language_code(lang: str) -> Optional[str]:
    """
    Normalize a language key, full name, display label, or BCP-47 locale into a
    canonical target language code (e.g. 'vi', 'en', 'zh-CN', 'es').
    Returns None if `lang` is not recognized.
    """
    if not isinstance(lang, str):
        return None
    raw = lang.strip()
    if not raw:
        return None
    low = raw.lower()

    if low in _LEGACY_TO_CODE:
        return _LEGACY_TO_CODE[low]

    if low in _LOCALE_CODE_ALIASES:
        return _LOCALE_CODE_ALIASES[low]

    # Display name match (both full string and key)
    for key, disp in LANGUAGE_DISPLAY_NAMES.items():
        if raw == disp or low == disp.lower():
            return _LEGACY_TO_CODE.get(key, key)

    google_langs = _get_google_supported_languages()
    code_by_lower = {code.lower(): code for code in google_langs.values()}
    if low in google_langs:
        return google_langs[low]
    if low in code_by_lower:
        return code_by_lower[low]

    # Try base subtag of BCP-47 locale (e.g., "vi-VN" -> "vi", "es-MX" -> "es")
    if "-" in low or "_" in low:
        normalized_bcp = low.replace("_", "-")
        if normalized_bcp in _LOCALE_CODE_ALIASES:
            return _LOCALE_CODE_ALIASES[normalized_bcp]
        if normalized_bcp in code_by_lower:
            return code_by_lower[normalized_bcp]
        base = normalized_bcp.split("-", 1)[0]
        if base in _LOCALE_CODE_ALIASES:
            return _LOCALE_CODE_ALIASES[base]
        if base in code_by_lower:
            return code_by_lower[base]

    # Also match Edge-TTS locales directly if a language isn't in GoogleTranslator
    voices = list_edge_voices()
    for v in voices:
        v_loc = v["locale"].lower()
        if v_loc == low or v_loc.split("-", 1)[0] == low:
            return v_loc.split("-", 1)[0] if "-" not in low else v["locale"]

    return None


def normalize_language_code(lang: str) -> str:
    """Normalize `lang` into a canonical target language code or raise ValueError."""
    code = try_normalize_language_code(lang)
    if code is None:
        raise ValueError(f"Unsupported or unknown target language: {lang!r}")
    return code


def _voices_for_code(code: str, all_voices: list[dict[str, str]]) -> list[dict[str, str]]:
    low = code.lower()
    prefixes = _CODE_VOICE_LOCALE_PREFIXES.get(code)
    matched: list[dict[str, str]] = []
    for v in all_voices:
        v_loc = v["locale"].lower()
        if prefixes:
            if any(v_loc.startswith(p) for p in prefixes):
                matched.append(v)
        elif v_loc == low or v_loc.startswith(f"{low}-"):
            matched.append(v)
    return matched


def get_language_catalog(force_refresh: bool = False) -> list[dict[str, Any]]:
    """
    Return unified catalog combining all deep-translator languages (133+)
    and Edge-TTS neural voices (315+):
    `[{"code": str, "name": str, "voices": [{"short_name": str, "gender": "Male"|"Female", "locale": str}]}]`.
    """
    all_voices = list_edge_voices(force_refresh=force_refresh)
    google_langs = _get_google_supported_languages()

    code_to_name: dict[str, str] = {}
    for g_name, g_code in google_langs.items():
        if g_code not in code_to_name:
            legacy_key = _CODE_TO_LEGACY.get(g_code)
            if legacy_key and legacy_key in LANGUAGE_DISPLAY_NAMES:
                code_to_name[g_code] = LANGUAGE_DISPLAY_NAMES[legacy_key]
            else:
                code_to_name[g_code] = g_name.title()

    # Include any Edge-TTS base language codes not already in GoogleTranslator
    for v in all_voices:
        loc = v["locale"]
        norm = try_normalize_language_code(loc) or loc.split("-", 1)[0]
        if norm not in code_to_name:
            loc_name = v.get("locale_name") or loc
            code_to_name[norm] = loc_name.split("(", 1)[0].strip() or norm

    priority_rank = {code: idx for idx, code in enumerate(_PRIORITY_CODES)}
    sorted_codes = sorted(
        code_to_name.keys(),
        key=lambda c: (0, priority_rank[c], c) if c in priority_rank else (1, 0, code_to_name[c].lower()),
    )

    catalog: list[dict[str, Any]] = []
    for code in sorted_codes:
        matched_voices = _voices_for_code(code, all_voices)
        catalog.append({
            "code": code,
            "name": code_to_name[code],
            "voices": [
                {
                    "short_name": v["short_name"],
                    "gender": v["gender"],
                    "locale": v["locale"],
                }
                for v in matched_voices
            ],
        })
    return catalog


# ── Public API ────────────────────────────────────────────────────

def resolve_voice(target_language: str, gender: str = "female") -> str:
    """
    Return the edge-tts voice code for a language + gender.

    Supports both legacy 12 language keys (`"vietnamese"`, `"khmer"`, etc.)
    and any dynamic ISO/BCP-47 code or language name (`"vi"`, `"es"`, `"fr"`,
    `"zh-CN"`, `"pt-BR"`, `"spanish"`).
    """
    gender_norm = str(gender or "female").strip().lower()
    want_female = gender_norm == "female"
    key = str(target_language or "").lower().strip()

    # 1. Exact legacy fast-path (preserves 100% legacy behavior)
    voices = LANGUAGE_VOICE_MAP.get(key)
    if voices is not None:
        return voices[0] if want_female else voices[1]

    # 2. Dynamic code / BCP-47 / full language name resolution
    norm_code = try_normalize_language_code(target_language)
    if norm_code is not None:
        legacy_key = _CODE_TO_LEGACY.get(norm_code)
        if legacy_key and legacy_key in LANGUAGE_VOICE_MAP and "-" not in key.replace("zh-cn", ""):
            pair = LANGUAGE_VOICE_MAP[legacy_key]
            return pair[0] if want_female else pair[1]

        all_voices = list_edge_voices()
        want_gender = "Female" if want_female else "Male"

        # Prefer exact BCP-47 locale match first (e.g. "en-GB", "es-MX")
        raw_bcp = key.replace("_", "-")
        exact_locale = [v for v in all_voices if v["locale"].lower() == raw_bcp]
        candidates = exact_locale or _voices_for_code(norm_code, all_voices)
        if candidates:
            for v in candidates:
                if v["gender"] == want_gender:
                    return v["short_name"]
            return candidates[0]["short_name"]

        # Rare language in GoogleTranslator with no dedicated Edge-TTS voice -> fallback to English
        en_pair = LANGUAGE_VOICE_MAP["english"]
        return en_pair[0] if want_female else en_pair[1]

    logger.warning(
        f"[LangResolver] Unknown language '{target_language}'. "
        "Falling back to Khmer female voice."
    )
    fallback_pair = LANGUAGE_VOICE_MAP["khmer"]
    return fallback_pair[0] if want_female else fallback_pair[1]


def resolve_gemini_translate_prompt(target_language: str) -> str:
    """
    Return the Gemini instruction string for translating/rewriting
    a voiceover script into the target language.
    """
    key = str(target_language or "").lower().strip()
    prompt = _TRANSLATE_PROMPTS.get(key)
    if prompt is not None:
        return prompt

    norm_code = try_normalize_language_code(target_language)
    if norm_code is not None:
        legacy_key = _CODE_TO_LEGACY.get(norm_code)
        if legacy_key and legacy_key in _TRANSLATE_PROMPTS:
            return _TRANSLATE_PROMPTS[legacy_key]
        google_langs = _get_google_supported_languages()
        lang_name = next((name.title() for name, code in google_langs.items() if code == norm_code), norm_code)
        return (
            f"Translate and rewrite as a natural, persuasive {lang_name} ({norm_code}) "
            "advertising voiceover script."
        )

    logger.warning(
        f"[LangResolver] No translation prompt for '{target_language}'. "
        "Using generic English instruction."
    )
    return _TRANSLATE_PROMPTS["english"]


def resolve_font(target_language: str) -> str:
    """Return recommended font name for subtitle rendering."""
    key = str(target_language or "").lower().strip()
    if key in LANGUAGE_FONT_MAP:
        return LANGUAGE_FONT_MAP[key]
    norm_code = try_normalize_language_code(target_language)
    if norm_code and norm_code in _CODE_TO_LEGACY:
        return LANGUAGE_FONT_MAP.get(_CODE_TO_LEGACY[norm_code], "Noto Sans")
    return "Noto Sans"


def get_supported_languages() -> list[str]:
    """Return list of all supported language keys."""
    return list(LANGUAGE_VOICE_MAP.keys())


def get_language_display_options() -> list[str]:
    """Return display name list for Gradio dropdowns."""
    return list(LANGUAGE_DISPLAY_NAMES.values())


def display_name_to_key(display_name: str) -> str:
    """Convert UI display name back to language key."""
    for key, name in LANGUAGE_DISPLAY_NAMES.items():
        if display_name == name or display_name == key:
            return key
    low = display_name.lower().strip()
    if low in LANGUAGE_VOICE_MAP:
        return low
    logger.warning(f"[LangResolver] Could not resolve display name '{display_name}' — defaulting to 'khmer'")
    return "khmer"
