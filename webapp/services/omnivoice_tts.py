"""OmniVoice (`k2-fsa/OmniVoice`) & Edge-TTS Prosody Variants provider for Stage 2."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_OMNIVOICE_MODEL = None
_OMNIVOICE_LOCK = threading.Lock()

# OmniVoice presets supporting 600+ languages via Voice Design & Zero-Shot Voice Cloning
OMNIVOICE_PRESETS: List[Dict[str, Any]] = [
    {
        "short_name": "omnivoice:female-warm",
        "label": "OmniVoice · Nữ ấm áp, truyền cảm (600+ ngôn ngữ)",
        "gender": "Female",
        "provider": "omnivoice",
        "instruct": "warm, natural, gentle female voice, clear studio recording",
    },
    {
        "short_name": "omnivoice:female-energetic",
        "label": "OmniVoice · Nữ trẻ trung, review năng lượng",
        "gender": "Female",
        "provider": "omnivoice",
        "instruct": "young, energetic, cheerful female voice for product review",
    },
    {
        "short_name": "omnivoice:female-news",
        "label": "OmniVoice · Nữ phát thanh viên chuyên nghiệp",
        "gender": "Female",
        "provider": "omnivoice",
        "instruct": "confident, articulate female news anchor voice, crisp delivery",
    },
    {
        "short_name": "omnivoice:male-deep",
        "label": "OmniVoice · Nam trầm ấm, kể chuyện",
        "gender": "Male",
        "provider": "omnivoice",
        "instruct": "deep, calm, warm male storytelling voice, clear studio audio",
    },
    {
        "short_name": "omnivoice:male-energetic",
        "label": "OmniVoice · Nam trẻ, bán hàng / review sôi động",
        "gender": "Male",
        "provider": "omnivoice",
        "instruct": "energetic, persuasive young male voice for short video ads",
    },
    {
        "short_name": "omnivoice:male-news",
        "label": "OmniVoice · Nam MC tin tức chuẩn mực",
        "gender": "Male",
        "provider": "omnivoice",
        "instruct": "professional, authoritative male broadcaster voice",
    },
    {
        "short_name": "omnivoice:clone-source",
        "label": "OmniVoice · Nhân bản giọng gốc từ video (Voice Clone)",
        "gender": "Female",
        "provider": "omnivoice",
        "clone_source": True,
    },
]

# Instant free Edge-TTS prosody presets (zero model download, works immediately)
EDGE_STYLE_PRESETS_VI: List[Dict[str, Any]] = [
    {
        "short_name": "edge-style:vi-VN-HoaiMyNeural:energetic",
        "base_voice": "vi-VN-HoaiMyNeural",
        "label": "Hoài My · Review sôi động (+12% tốc độ)",
        "gender": "Female",
        "locale": "vi-VN",
        "rate": "+12%",
        "pitch": "+6Hz",
    },
    {
        "short_name": "edge-style:vi-VN-HoaiMyNeural:warm",
        "base_voice": "vi-VN-HoaiMyNeural",
        "label": "Hoài My · Kể chuyện trầm ấm",
        "gender": "Female",
        "locale": "vi-VN",
        "rate": "-4%",
        "pitch": "-6Hz",
    },
    {
        "short_name": "edge-style:vi-VN-HoaiMyNeural:cute",
        "base_voice": "vi-VN-HoaiMyNeural",
        "label": "Hoài My · Trẻ trung, giọng sáng",
        "gender": "Female",
        "locale": "vi-VN",
        "rate": "+8%",
        "pitch": "+14Hz",
    },
    {
        "short_name": "edge-style:vi-VN-NamMinhNeural:energetic",
        "base_voice": "vi-VN-NamMinhNeural",
        "label": "Nam Minh · Review / Bán hàng năng lượng",
        "gender": "Male",
        "locale": "vi-VN",
        "rate": "+12%",
        "pitch": "+6Hz",
    },
    {
        "short_name": "edge-style:vi-VN-NamMinhNeural:deep",
        "base_voice": "vi-VN-NamMinhNeural",
        "label": "Nam Minh · Trầm ấm kể chuyện",
        "gender": "Male",
        "locale": "vi-VN",
        "rate": "-5%",
        "pitch": "-10Hz",
    },
    {
        "short_name": "edge-style:vi-VN-NamMinhNeural:news",
        "base_voice": "vi-VN-NamMinhNeural",
        "label": "Nam Minh · Phát thanh tin tức rõ ràng",
        "gender": "Male",
        "locale": "vi-VN",
        "rate": "+4%",
        "pitch": "-2Hz",
    },
]

_OMNI_BY_NAME = {p["short_name"]: p for p in OMNIVOICE_PRESETS}
_EDGE_STYLE_BY_NAME = {p["short_name"]: p for p in EDGE_STYLE_PRESETS_VI}


def is_omnivoice_installed() -> bool:
    return importlib.util.find_spec("omnivoice") is not None


def is_extended_voice_name(voice: str) -> bool:
    v = str(voice or "").strip()
    return v in _OMNI_BY_NAME or v in _EDGE_STYLE_BY_NAME or v.startswith(("omnivoice:", "edge-style:"))


def get_extended_voices_for_language(lang_code: str) -> List[Dict[str, Any]]:
    """Return additional Edge-TTS prosody variants + OmniVoice presets for a language."""
    norm = str(lang_code or "").strip().lower()
    extras: List[Dict[str, Any]] = []
    if norm in ("vi", "vi-vn"):
        for item in EDGE_STYLE_PRESETS_VI:
            extras.append({
                "short_name": item["short_name"],
                "display_name": item["label"],
                "gender": item["gender"],
                "locale": item["locale"],
                "provider": "edge-style",
            })

    omni_ready = is_omnivoice_installed()
    suffix = "" if omni_ready else " [Auto-fallback nếu chưa tải model]"
    for item in OMNIVOICE_PRESETS:
        extras.append({
            "short_name": item["short_name"],
            "display_name": f"{item['label']}{suffix}",
            "gender": item["gender"],
            "locale": norm or "multilingual",
            "provider": "omnivoice",
        })
    return extras


def _get_omnivoice_model():
    global _OMNIVOICE_MODEL
    if _OMNIVOICE_MODEL is not None:
        return _OMNIVOICE_MODEL
    with _OMNIVOICE_LOCK:
        if _OMNIVOICE_MODEL is not None:
            return _OMNIVOICE_MODEL
        import torch
        from omnivoice import OmniVoice

        use_cuda = torch.cuda.is_available() and os.getenv("OMNIVOICE_DEVICE", "auto") != "cpu"
        device_map = "cuda:0" if use_cuda else "cpu"
        dtype = torch.float16 if use_cuda else torch.float32
        logger.info("[OmniVoice] Loading k2-fsa/OmniVoice on %s (%s)...", device_map, dtype)
        _OMNIVOICE_MODEL = OmniVoice.from_pretrained(
            "k2-fsa/OmniVoice",
            device_map=device_map,
            dtype=dtype,
            load_asr=False,
        )
        return _OMNIVOICE_MODEL


def _synthesize_edge_styled(text: str, out_mp3: Path, base_voice: str, rate: str, pitch: str) -> bool:
    import edge_tts

    async def _run() -> None:
        comm = edge_tts.Communicate(text=text, voice=base_voice, rate=rate, pitch=pitch)
        await comm.save(str(out_mp3))

    try:
        asyncio.run(_run())
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_run())
        finally:
            loop.close()
    return out_mp3.is_file() and out_mp3.stat().st_size > 0


def synthesize_extended_voice(
    voice_id: str,
    text: str,
    target_code: str,
    out_path: Path,
    *,
    ref_audio_path: Optional[Path] = None,
    fallback_edge_voice: Optional[str] = None,
) -> Optional[Path]:
    """
    Synthesize either an `edge-style:*` prosody preset or an `omnivoice:*` voice.
    Returns path to the generated `.wav` or `.mp3` file, or None to fall back to standard Edge-TTS.
    """
    v = str(voice_id or "").strip()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if v in _EDGE_STYLE_BY_NAME:
        preset = _EDGE_STYLE_BY_NAME[v]
        mp3_out = out_path.with_suffix(".mp3")
        if _synthesize_edge_styled(text, mp3_out, preset["base_voice"], preset["rate"], preset["pitch"]):
            return mp3_out
        return None

    if v.startswith("omnivoice:"):
        preset = _OMNI_BY_NAME.get(v, OMNIVOICE_PRESETS[0])
        if is_omnivoice_installed():
            try:
                import soundfile as sf

                model = _get_omnivoice_model()
                gen_kwargs: Dict[str, Any] = {
                    "text": text,
                    "language": str(target_code or "vi").split("-")[0].lower(),
                }
                if preset.get("clone_source") and ref_audio_path and ref_audio_path.is_file():
                    gen_kwargs["ref_audio"] = str(ref_audio_path)
                elif preset.get("instruct"):
                    gen_kwargs["instruct"] = preset["instruct"]

                result = model.generate(**gen_kwargs)
                if isinstance(result, tuple) and len(result) >= 2:
                    audio_tensor, sample_rate = result[0], int(result[1])
                else:
                    audio_tensor, sample_rate = result, 24000

                audio_np = audio_tensor.detach().cpu().numpy() if hasattr(audio_tensor, "detach") else audio_tensor
                if getattr(audio_np, "ndim", 1) > 1:
                    audio_np = audio_np.squeeze()
                wav_out = out_path.with_suffix(".wav")
                sf.write(str(wav_out), audio_np, sample_rate)
                if wav_out.is_file() and wav_out.stat().st_size > 0:
                    return wav_out
            except Exception as exc:
                logger.warning("[OmniVoice] Inference failed (%s); falling back to styled Edge-TTS.", exc)

        # Graceful zero-cost styled fallback matching the requested OmniVoice persona
        if fallback_edge_voice:
            rate = "+10%" if "energetic" in v else ("-5%" if "deep" in v or "warm" in v else "+0%")
            pitch = "-8Hz" if "deep" in v else ("+6Hz" if "energetic" in v else "+0Hz")
            mp3_out = out_path.with_suffix(".mp3")
            try:
                if _synthesize_edge_styled(text, mp3_out, fallback_edge_voice, rate, pitch):
                    return mp3_out
            except Exception:
                pass
    return None
