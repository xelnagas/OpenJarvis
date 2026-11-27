"""Edge TTS backend — natural neural voices via Microsoft Edge TTS (no API key required)."""

from __future__ import annotations

import asyncio
import io
import logging
import wave
from typing import List

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

logger = logging.getLogger(__name__)

_DEFAULT_VOICE = "fr-FR-HenriNeural"


def _format_rate(speed: float) -> str:
    pct = round((speed - 1.0) * 100)
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def _mp3_to_wav(mp3_bytes: bytes) -> tuple[bytes, int, float]:
    """Decode MP3 bytes to 16-bit PCM WAV using PyAV."""
    import av

    in_buf = io.BytesIO(mp3_bytes)
    pcm_chunks: list[bytes] = []
    sample_rate = 24000
    channels = 1

    with av.open(in_buf, format="mp3") as container:
        stream = container.streams.audio[0]
        sample_rate = stream.rate or 24000
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)
        for frame in container.decode(stream):
            for resampled in resampler.resample(frame):
                pcm_chunks.append(bytes(resampled.planes[0]))
        for resampled in resampler.resample(None):
            pcm_chunks.append(bytes(resampled.planes[0]))

    pcm_data = b"".join(pcm_chunks)
    out_buf = io.BytesIO()
    with wave.open(out_buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)

    duration = len(pcm_data) / (sample_rate * channels * 2) if sample_rate else 0.0
    return out_buf.getvalue(), sample_rate, duration


async def _synthesize_mp3(text: str, voice_id: str, rate: str) -> bytes:
    import edge_tts

    communicate = edge_tts.Communicate(text=text, voice=voice_id, rate=rate)
    chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio":
            data = chunk.get("data")
            if data:
                chunks.append(data)
    return b"".join(chunks)


@TTSRegistry.register("edge_tts")
class EdgeTTSBackend(TTSBackend):
    """Edge TTS backend — free neural voices with natural French male support."""

    backend_id = "edge_tts"

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = _DEFAULT_VOICE,
        speed: float = 1.0,
        output_format: str = "wav",
    ) -> TTSResult:
        chosen_voice = voice_id or _DEFAULT_VOICE
        rate = _format_rate(speed)
        mp3_bytes = asyncio.run(_synthesize_mp3(text, chosen_voice, rate))
        if not mp3_bytes:
            return TTSResult(
                audio=b"",
                format=output_format,
                voice_id=chosen_voice,
                metadata={"backend": "edge_tts"},
            )

        if output_format.lower() == "wav":
            wav_bytes, sample_rate, duration = _mp3_to_wav(mp3_bytes)
            return TTSResult(
                audio=wav_bytes,
                format="wav",
                voice_id=chosen_voice,
                sample_rate=sample_rate,
                duration_seconds=duration,
                metadata={"backend": "edge_tts"},
            )

        return TTSResult(
            audio=mp3_bytes,
            format="mp3",
            voice_id=chosen_voice,
            sample_rate=24000,
            metadata={"backend": "edge_tts"},
        )

    def available_voices(self) -> List[str]:
        return [
            "fr-FR-HenriNeural",
            "fr-FR-RemyMultilingualNeural",
            "fr-FR-DeniseNeural",
            "fr-CA-AntoineNeural",
            "en-US-AndrewMultilingualNeural",
            "en-GB-RyanNeural",
        ]

    def health(self) -> bool:
        try:
            import av  # noqa: F401
            import edge_tts  # noqa: F401
            return True
        except ImportError:
            return False
