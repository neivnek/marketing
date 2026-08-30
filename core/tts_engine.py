"""
====================================================================
  Hybrid Zero-Cost Video Pipeline
  File: core/tts_engine.py — Edge TTS + Google AI Studio Gemini TTS

  Operators can choose the zero-cost Edge voice path or Gemini TTS through
  their own Google AI Studio API key. Gemini TTS is a preview service; users
  remain responsible for checking the current Google terms and billing for
  their intended publishing workflow.
  
  WARNING / LEGAL DISCLAIMER: `edge-tts` is a community-developed reverse
  engineered tool that accesses Microsoft Edge's Read Aloud service. It is NOT
  an officially licensed commercial API. While it provides a zero-cost option,
  operators must be aware that using this for commercial advertising carries a
  non-zero legal risk and operates in a grey area. Proceed with caution.
====================================================================
"""

import asyncio
import base64
import logging
import os
import time
import unicodedata
import wave
from pathlib import Path

import edge_tts
from mutagen.mp3 import MP3

logger = logging.getLogger(__name__)

# Default Khmer voices (Microsoft Edge TTS, free, no API key)
VOICE_FEMALE = "km-KH-SreymomNeural"
VOICE_MALE   = "km-KH-PisethNeural"

_VOICE_FALLBACKS = {
    "vi-VN-NamMinhNeural": "vi-VN-HoaiMyNeural",
    "vi-VN-HoaiMyNeural": "vi-VN-NamMinhNeural",
    "km-KH-PisethNeural": "km-KH-SreymomNeural",
    "km-KH-SreymomNeural": "km-KH-PisethNeural",
    "th-TH-NiwatNeural": "th-TH-PremwadeeNeural",
    "th-TH-PremwadeeNeural": "th-TH-NiwatNeural",
    "zh-CN-YunxiNeural": "zh-CN-XiaoxiaoNeural",
    "zh-CN-XiaoxiaoNeural": "zh-CN-YunxiNeural",
    "en-US-GuyNeural": "en-US-JennyNeural",
    "en-US-JennyNeural": "en-US-GuyNeural",
}

GEMINI_TTS_VOICES = (
    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede",
    "Callirrhoe", "Autonoe", "Enceladus", "Iapetus", "Umbriel", "Algieba",
    "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar",
    "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi",
    "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
)

_GEMINI_STYLE_DIRECTIONS = {
    "natural": (
        "Natural conversational narration. Use relaxed pacing, varied prosody, subtle emotion, "
        "and short human pauses. Avoid a newsreader, robotic, or exaggerated advertising tone."
    ),
    "documentary": (
        "Immersive documentary storytelling. Sound calm, curious, credible, and cinematic, with "
        "natural emphasis and breathing space between ideas."
    ),
    "warm": (
        "Warm and intimate narration. Sound friendly, sincere, reassuring, and unhurried."
    ),
    "energetic": (
        "Energetic social-video narration. Sound lively and confident but still conversational; "
        "never shout and do not rush through punctuation."
    ),
}


def _clean_tts_text(text: str) -> str:
    """Remove invisible/control characters that can make Edge return no audio."""
    text = unicodedata.normalize("NFC", str(text))
    text = "".join(
        char for char in text
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )
    return " ".join(text.split()).strip()


def _run_synthesis(text: str, voice: str, rate: str, output_path: str) -> None:
    """Run the coroutine both in normal Python and an existing UI event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_synthesize_async(text, voice, rate, output_path))
    else:
        import nest_asyncio  # type: ignore
        nest_asyncio.apply()
        loop = asyncio.get_event_loop()
        loop.run_until_complete(_synthesize_async(text, voice, rate, output_path))


async def _synthesize_async(text: str, voice: str, rate: str, output_path: str) -> None:
    """Internal async synthesis call via edge-tts."""
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    sub = edge_tts.SubMaker()
    word_events = []

    with open(output_path, "wb") as f_audio:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f_audio.write(chunk["data"])
            elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                try:
                    sub.feed(chunk)
                except ValueError:
                    pass
                word_events.append({
                    "type": chunk["type"],
                    "text": chunk.get("text", ""),
                    "start": chunk.get("offset", 0) / 10000000.0,
                    "duration": chunk.get("duration", 0) / 10000000.0,
                    "end": (chunk.get("offset", 0) + chunk.get("duration", 0)) / 10000000.0,
                })

    # Save timestamp metadata
    words_json_path = str(Path(output_path).with_suffix(".words.json"))
    try:
        import json
        with open(words_json_path, "w", encoding="utf-8") as f_json:
            json.dump(word_events, f_json, ensure_ascii=False, indent=2)
    except Exception as exc:
        logger.debug(f"[TTS] Could not save words json: {exc}")


def synthesize_khmer(
    script_text: str,
    output_path: str,
    voice: str = VOICE_FEMALE,
    rate: str = "+0%"
) -> str:
    """
    Synthesize Khmer text to speech using edge-tts.
    
    Parameters
    ----------
    script_text : str
        Khmer-language script to synthesize.
    output_path : str
        Destination path for the output .mp3 file.
    voice : str
        Edge TTS voice name. Defaults to km-KH-SreymomNeural (female).
    rate : str
        Speech rate adjustment (e.g. "+25%", "-10%"). Defaults to "+0%".
        
    Returns
    -------
    str
        Absolute path to the synthesized .mp3 file.
    """
    output_path = str(Path(output_path).resolve())
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    script_text = _clean_tts_text(script_text)
    if not script_text:
        logger.warning("[TTS] Bỏ qua tạo TTS do đoạn text rỗng hoặc chỉ có khoảng trắng.")
        # Create an empty silent MP3 file or just a minimal valid MP3 so FFmpeg doesn't crash
        # For simplicity, if we have no text, we just raise an error that it's empty, or create a dummy file.
        # But usually it's better to just skip. We will create a 0.1s silence.
        _create_silent_mp3(output_path)
        return output_path

    logger.info(f"[TTS]  TTS synthesis -> voice={voice}, rate={rate}")
    logger.info(f"    Script length: {len(script_text)} chars")

    # Write attempts to a temporary file so an interrupted request never leaves
    # a zero-byte MP3 that could be mistaken for a valid cache entry.
    temp_output = f"{output_path}.part"
    last_error: Exception | None = None
    voices = [voice]
    fallback = _VOICE_FALLBACKS.get(voice)
    if fallback:
        voices.append(fallback)

    for voice_index, candidate_voice in enumerate(voices):
        if voice_index:
            logger.warning(
                "[TTS] Giọng %s không phản hồi; chuyển sang giọng dự phòng %s.",
                voice, candidate_voice,
            )
        for attempt in range(1, 4):
            for stale in (temp_output, str(Path(temp_output).with_suffix(".words.json"))):
                try:
                    os.remove(stale)
                except FileNotFoundError:
                    pass
            try:
                _run_synthesis(script_text, candidate_voice, rate, temp_output)
                if not os.path.isfile(temp_output) or os.path.getsize(temp_output) == 0:
                    raise RuntimeError("Edge TTS returned an empty audio file")
                os.replace(temp_output, output_path)
                temp_words = Path(temp_output).with_suffix(".words.json")
                final_words = Path(output_path).with_suffix(".words.json")
                if temp_words.is_file():
                    os.replace(temp_words, final_words)
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "[TTS] Lần %d/3 với %s không nhận được audio: %s",
                    attempt, candidate_voice, exc,
                )
                if attempt < 3:
                    time.sleep(0.8 * attempt)
        if last_error is None:
            break

    if last_error is not None:
        for stale in (temp_output, str(Path(temp_output).with_suffix(".words.json"))):
            try:
                os.remove(stale)
            except FileNotFoundError:
                pass
        raise RuntimeError(
            f"Edge TTS không trả audio sau khi thử lại giọng {voice}"
            + (f" và {fallback}" if fallback else "")
            + ". Hãy kiểm tra Internet hoặc thử chạy lại sau."
        ) from last_error

    duration = get_audio_duration(output_path)
    if duration <= 0:
        try:
            os.remove(output_path)
        except FileNotFoundError:
            pass
        raise RuntimeError(f"TTS tạo file âm thanh không hợp lệ: {output_path}")
    logger.info(f"    ✓ Voiceover saved: {output_path}  ({duration:.1f}s)")
    return output_path


def get_audio_duration(mp3_path: str) -> float:
    """
    Return the duration of an MP3 file in seconds.

    Parameters
    ----------
    mp3_path : str
        Path to the MP3 file.

    Returns
    -------
    float
        Duration in seconds.
    """
    try:
        if Path(mp3_path).suffix.casefold() == ".wav":
            with wave.open(mp3_path, "rb") as wav_file:
                return wav_file.getnframes() / max(1, wav_file.getframerate())
        audio = MP3(mp3_path)
        return audio.info.length
    except Exception as e:
        logger.warning(f"[TTS] Không thể đọc thời lượng audio {mp3_path}: {e}")
        return 0.0

def _create_silent_mp3(output_path: str, duration: float = 0.5) -> None:
    """
    Tạo một file MP3 im lặng khi text bị rỗng để tránh lỗi FFmpeg.

    Nếu không tạo được thì RAISE — tuyệt đối không ghi file 0 byte, vì file rỗng
    sẽ đi tiếp xuống pipeline và chết ở một bước ffmpeg xa hơn với lỗi khó hiểu.
    """
    import subprocess
    try:
        subprocess.run([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", str(duration), "-q:a", "9", "-acodec", "libmp3lame", output_path
        ], capture_output=True, check=True)
    except subprocess.CalledProcessError as e:
        stderr = (e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        raise RuntimeError(f"[TTS] Không tạo được file MP3 im lặng: {stderr[-500:]}") from e
    except FileNotFoundError as e:
        raise RuntimeError("[TTS] Không tìm thấy ffmpeg trong PATH khi tạo MP3 im lặng.") from e

    if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        raise RuntimeError(f"[TTS] File MP3 im lặng rỗng hoặc không tồn tại: {output_path}")

async def list_khmer_voices() -> list[dict]:
    """
    Query all available Khmer voices from edge-tts.

    Returns
    -------
    list[dict]
        List of voice descriptor dicts for locale 'km-KH'.
    """
    voices = await edge_tts.list_voices()
    return [v for v in voices if v.get("Locale", "").startswith("km")]


def generate_gemini_tts(
    text: str,
    output_path: str,
    voice: str = "Sulafat",
    model: str = "gemini-3.1-flash-tts-preview",
    style: str = "natural",
    api_key: str = "",
) -> str:
    """Generate a mono 24 kHz WAV with Google AI Studio Gemini TTS."""
    from google import genai
    from google.genai import types

    cleaned = _clean_tts_text(text)
    if not cleaned:
        raise ValueError("Gemini TTS không thể đọc nội dung rỗng.")
    if voice not in GEMINI_TTS_VOICES:
        raise ValueError(f"Giọng Google AI Studio không hợp lệ: {voice}")
    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not key:
        raise RuntimeError("Thiếu GEMINI_API_KEY để dùng Google AI Studio TTS.")
    if Path(output_path).suffix.casefold() != ".wav":
        raise ValueError("Google AI Studio TTS cần đường dẫn đầu ra .wav.")

    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_output = Path(f"{output}.part.wav")
    direction = _GEMINI_STYLE_DIRECTIONS.get(style, _GEMINI_STYLE_DIRECTIONS["natural"])
    prompt = (
        "Performance direction: " + direction + "\n"
        "Read the transcript exactly as written. Do not add, omit, translate, or explain any words.\n"
        "Transcript:\n" + cleaned
    )
    last_error: Exception | None = None
    max_attempts = 5
    for attempt in range(1, max_attempts + 1):
        temp_output.unlink(missing_ok=True)
        try:
            client = genai.Client(api_key=key)
            if model.startswith("gemini-3.1-"):
                interaction = client.interactions.create(
                    model=model,
                    input=prompt,
                    response_format={"type": "audio"},
                    generation_config={"speech_config": [{"voice": voice}]},
                )
                pcm = base64.b64decode(interaction.output_audio.data)
            else:
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_modalities=["AUDIO"],
                        speech_config=types.SpeechConfig(
                            voice_config=types.VoiceConfig(
                                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                    voice_name=voice,
                                )
                            )
                        ),
                    ),
                )
                parts = response.candidates[0].content.parts if response.candidates else []
                pcm = next(
                    (
                        part.inline_data.data
                        for part in parts
                        if getattr(part, "inline_data", None)
                        and getattr(part.inline_data, "data", None)
                    ),
                    b"",
                )
            if not pcm:
                raise RuntimeError("Google AI Studio không trả dữ liệu âm thanh.")
            with wave.open(str(temp_output), "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(24000)
                wav_file.writeframes(pcm)
            if get_audio_duration(str(temp_output)) <= 0:
                raise RuntimeError("Google AI Studio trả file âm thanh không hợp lệ.")
            os.replace(temp_output, output)
            logger.info(
                "[TTS] Google AI Studio -> model=%s, voice=%s, style=%s",
                model, voice, style,
            )
            return str(output)
        except Exception as exc:
            last_error = exc
            logger.warning(
                "[TTS] Google AI Studio lần %d/%d thất bại: %s",
                attempt, max_attempts, exc,
            )
            if attempt < max_attempts:
                time.sleep(min(12.0, 1.8 * (2 ** (attempt - 1))))
    temp_output.unlink(missing_ok=True)
    raise RuntimeError(
        f"Google AI Studio TTS không tạo được giọng {voice} sau {max_attempts} lần thử. "
        f"Lỗi cuối: {last_error}"
    ) from last_error


def generate_tts(
    text: str,
    output_path: str,
    voice: str = "vi-VN-HoaiMyNeural",
    rate: str = "+0%",
    provider: str = "edge",
    model: str = "gemini-3.1-flash-tts-preview",
    style: str = "natural",
    api_key: str = "",
) -> str:
    """
    Alias đa ngôn ngữ cho synthesize_khmer — hỗ trợ giọng Việt, Khmer,
    và bất kỳ voice edge-tts nào khác.

    Parameters
    ----------
    text : str
        Văn bản cần đọc.
    output_path : str
        Đường dẫn file MP3 đầu ra.
    voice : str
        Tên giọng edge-tts. Mặc định: vi-VN-HoaiMyNeural (Tiếng Việt nữ).
        Các giọng phổ biến:
          - Tiếng Việt nữ : vi-VN-HoaiMyNeural
          - Tiếng Việt nam : vi-VN-NamMinhNeural
          - Khmer nữ       : km-KH-SreymomNeural
          - Khmer nam      : km-KH-PisethNeural
    rate : str
        Tốc độ đọc (+25%, -10% ...). Mặc định "+0%".

    Returns
    -------
    str
        Đường dẫn file MP3 đã tạo.
    """
    if provider == "gemini":
        return generate_gemini_tts(
            text=text,
            output_path=output_path,
            voice=voice,
            model=model,
            style=style,
            api_key=api_key,
        )
    return synthesize_khmer(script_text=text, output_path=output_path, voice=voice, rate=rate)
