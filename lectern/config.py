"""Runtime settings. Everything can be overridden with LECTERN_* environment variables."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _path(name: str, default: Path) -> Path:
    v = os.environ.get(name, "").strip()
    return Path(v).expanduser().resolve() if v else default


DATA_DIR = _path("LECTERN_DATA_DIR", ROOT / "data")
LIBRARY_DIR = DATA_DIR / "library"
CACHE_DIR = DATA_DIR / "cache"
MODELS_DIR = _path("LECTERN_MODELS_DIR", ROOT / "models")
MODEL_FILE = MODELS_DIR / "kokoro-v1.0.onnx"
VOICES_FILE = MODELS_DIR / "voices-v1.0.bin"

# Optional: copy each finished whole-book file here (e.g. a Google Drive / iCloud folder).
EXPORT_DIR = _path("LECTERN_EXPORT_DIR", Path("")) if os.environ.get("LECTERN_EXPORT_DIR") else None

DEFAULT_VOICE = os.environ.get("LECTERN_VOICE", "af_heart")
DEFAULT_SPEED = float(os.environ.get("LECTERN_SPEED", "1.0"))

# --- Hardening limits ---
MAX_UPLOAD_BYTES = int(os.environ.get("LECTERN_MAX_UPLOAD_MB", "100")) * 1024 * 1024
MAX_PDF_PAGES = int(os.environ.get("LECTERN_MAX_PDF_PAGES", "2000"))
MAX_TEXT_CHARS = int(os.environ.get("LECTERN_MAX_TEXT_CHARS", str(3_000_000)))  # ~55h of audio
MAX_QUEUED_JOBS = 20

SAMPLE_RATE = 24000
AAC_BITRATE = 64000


def ensure_dirs() -> None:
    for d in (LIBRARY_DIR, CACHE_DIR):
        d.mkdir(parents=True, exist_ok=True)
