"""Kokoro TTS engine wrapper and AAC encoding."""
from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable

import numpy as np

from . import config

# English voices that ship with Kokoro v1.0 (a* = American, b* = British; f/m = female/male).
VOICES: dict[str, str] = {
    "af_heart": "Heart", "af_bella": "Bella", "af_nicole": "Nicole", "af_sarah": "Sarah",
    "af_sky": "Sky", "af_nova": "Nova", "af_alloy": "Alloy", "af_aoede": "Aoede",
    "af_jessica": "Jessica", "af_kore": "Kore", "af_river": "River",
    "am_michael": "Michael", "am_adam": "Adam", "am_echo": "Echo", "am_eric": "Eric",
    "am_fenrir": "Fenrir", "am_liam": "Liam", "am_onyx": "Onyx", "am_puck": "Puck",
    "bf_emma": "Emma", "bf_alice": "Alice", "bf_isabella": "Isabella", "bf_lily": "Lily",
    "bm_george": "George", "bm_daniel": "Daniel", "bm_fable": "Fable", "bm_lewis": "Lewis",
}
FEATURED = ["af_heart", "af_bella", "am_michael", "bf_emma", "bm_george"]
SAMPLE_TEXT = (
    "Chapter one. The history of an idea rarely begins with a single theory. "
    "It begins with practical questions, and with the people who were curious enough to ask them."
)


def voice_info(v: str) -> dict:
    return {
        "id": v,
        "name": VOICES[v],
        "accent": "American" if v[0] == "a" else "British",
        "gender": "Female" if v[1] == "f" else "Male",
        "featured": v in FEATURED,
    }


class Cancelled(Exception):
    pass


class Engine:
    """Lazily-loaded, thread-safe Kokoro instance (ONNX inference is not re-entrant)."""

    def __init__(self) -> None:
        self._kokoro = None
        self._lock = threading.Lock()
        self.error: str | None = None

    @property
    def ready(self) -> bool:
        return self._kokoro is not None

    def load(self) -> None:
        with self._lock:
            if self._kokoro is not None:
                return
            if not (config.MODEL_FILE.exists() and config.VOICES_FILE.exists()):
                self.error = f"Model files missing in {config.MODELS_DIR}. Run scripts/setup.sh."
                raise RuntimeError(self.error)
            from kokoro_onnx import Kokoro

            self._kokoro = Kokoro(str(config.MODEL_FILE), str(config.VOICES_FILE))
            self.error = None

    def speak(
        self,
        pieces: list[str],
        voice: str,
        speed: float,
        on_piece: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> np.ndarray:
        """Synthesize text pieces into one float32 mono array at config.SAMPLE_RATE."""
        if voice not in VOICES:
            raise ValueError(f"Unknown voice: {voice}")
        self.load()
        lang = "en-gb" if voice.startswith("b") else "en-us"
        gap = np.zeros(int(config.SAMPLE_RATE * 0.25), dtype=np.float32)
        out: list[np.ndarray] = []
        for p in pieces:
            if cancelled and cancelled():
                raise Cancelled()
            with self._lock:
                audio, _sr = self._kokoro.create(p, voice=voice, speed=speed, lang=lang)
            out += [audio.astype(np.float32), gap]
            if on_piece:
                on_piece(len(p))
        return np.concatenate(out) if out else gap


engine = Engine()


def to_int16(a: np.ndarray) -> np.ndarray:
    return (np.clip(a, -1.0, 1.0) * 32767).astype(np.int16)


def encode_m4a(wav: Path, out: Path) -> None:
    """WAV -> AAC (.m4a). Uses macOS afconvert, or ffmpeg elsewhere. Never invokes a shell."""
    if shutil.which("afconvert"):
        cmd = ["afconvert", "-f", "m4af", "-d", "aac", "-b", str(config.AAC_BITRATE), str(wav), str(out)]
    elif shutil.which("ffmpeg"):
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(wav),
               "-c:a", "aac", "-b:a", str(config.AAC_BITRATE), str(out)]
    else:
        raise RuntimeError("Need 'afconvert' (macOS) or 'ffmpeg' to encode audio.")
    subprocess.run(cmd, check=True, capture_output=True)


def decode_to_int16(src: Path, tmp_wav: Path) -> np.ndarray:
    """Any audio file -> int16 mono @ SAMPLE_RATE (used when importing existing tracks)."""
    import soundfile as sf

    sr = config.SAMPLE_RATE
    if shutil.which("afconvert"):
        cmd = ["afconvert", "-f", "WAVE", "-d", f"LEI16@{sr}", "-c", "1", str(src), str(tmp_wav)]
    else:
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-ac", "1", "-ar", str(sr), str(tmp_wav)]
    subprocess.run(cmd, check=True, capture_output=True)
    data, _ = sf.read(tmp_wav, dtype="int16")
    return data
