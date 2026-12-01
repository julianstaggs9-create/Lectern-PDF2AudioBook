"""On-disk audiobook library.

Layout (user-supplied strings never become path components):
    data/library/<book-id>/book.json
    data/library/<book-id>/01.m4a, 02.m4a, ...   chapter tracks
    data/library/<book-id>/full.m4a              whole book, one file
"""
from __future__ import annotations

import json
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable

import numpy as np

from . import audio, config
from .textprep import chunks, split_chapters

BOOK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TRACK_FILE = re.compile(r"^(\d{2,3}|full)\.m4a$")
CHAPTER_GAP_S = 1.5

ProgressFn = Callable[[dict], None]


def slugify(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48].strip("-")
    return f"{s or 'book'}-{secrets.token_hex(3)}"


def display_filename(name: str) -> str:
    """A safe download name derived from a title (used only in Content-Disposition)."""
    return (re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", name).strip(" .-") or "audiobook")[:100]


def book_dir(book_id: str) -> Path:
    """Resolve a book id to its folder, refusing anything that could escape the library."""
    if not BOOK_ID.fullmatch(book_id or ""):
        raise KeyError(book_id)
    p = (config.LIBRARY_DIR / book_id).resolve()
    if p.parent != config.LIBRARY_DIR.resolve() or not (p / "book.json").is_file():
        raise KeyError(book_id)
    return p


def track_path(book_id: str, filename: str) -> Path:
    if not TRACK_FILE.fullmatch(filename or ""):
        raise KeyError(filename)
    p = book_dir(book_id) / filename
    if not p.is_file():
        raise KeyError(filename)
    return p


def load_meta(book_id: str) -> dict:
    return json.loads((book_dir(book_id) / "book.json").read_text(encoding="utf-8"))


def list_books() -> list[dict]:
    books = []
    if config.LIBRARY_DIR.exists():
        for d in config.LIBRARY_DIR.iterdir():
            try:
                books.append(load_meta(d.name))
            except (KeyError, OSError, ValueError):
                continue
    return sorted(books, key=lambda b: b.get("created", 0), reverse=True)


def delete_book(book_id: str) -> None:
    shutil.rmtree(book_dir(book_id))


# ---------------------------------------------------------------- building
def _write_book(
    title: str,
    produce: Callable[[int, Callable[[np.ndarray], None]], None],
    chapter_titles: list[str],
    extra_meta: dict,
) -> dict:
    """Shared writer: `produce(i, emit)` must call emit(int16 audio) for chapter i."""
    import soundfile as sf

    config.ensure_dirs()
    book_id = slugify(title)
    final = config.LIBRARY_DIR / book_id
    work = Path(tempfile.mkdtemp(prefix=".building-", dir=config.LIBRARY_DIR))
    sr = config.SAMPLE_RATE
    try:
        chapters = []
        full_wav = work / "full.wav"
        with sf.SoundFile(full_wav, "w", samplerate=sr, channels=1, subtype="PCM_16") as full:
            for i, ch_title in enumerate(chapter_titles):
                pcm: list[np.ndarray] = []
                produce(i, pcm.append)
                data = np.concatenate(pcm)
                wav = work / "chapter.wav"
                sf.write(wav, data, sr, subtype="PCM_16")
                name = f"{i + 1:02d}.m4a"
                audio.encode_m4a(wav, work / name)
                chapters.append({"title": ch_title, "file": name, "seconds": round(len(data) / sr, 1)})
                full.write(data)
                if i < len(chapter_titles) - 1:
                    full.write(np.zeros(int(sr * CHAPTER_GAP_S), dtype=np.int16))
        audio.encode_m4a(full_wav, work / "full.m4a")
        for f in work.glob("*.wav"):
            f.unlink()
        meta = {
            "id": book_id,
            "title": title,
            "created": time.time(),
            "seconds": round(sum(c["seconds"] for c in chapters) + CHAPTER_GAP_S * (len(chapters) - 1), 1),
            "chapters": chapters,
            **extra_meta,
        }
        (work / "book.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        work.rename(final)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    _export(meta)
    return meta


def build_book(
    title: str,
    text: str,
    voice: str,
    speed: float,
    progress: ProgressFn | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    """Narrate `text` into a new library book. Raises audio.Cancelled if cancelled."""
    chs = split_chapters(text, title)
    if not chs:
        raise ValueError("There is no text to narrate.")
    plan = [list(chunks(c.spoken)) for c in chs]
    total = sum(len(p) for pieces in plan for p in pieces)
    done = 0
    started = time.time()

    def produce(i: int, emit) -> None:
        nonlocal done

        def on_piece(n: int) -> None:
            nonlocal done
            done += n
            if progress:
                progress({"chapter": i + 1, "chapters": len(chs), "chapter_title": chs[i].title,
                          "done": done, "total": total, "elapsed": time.time() - started})

        if progress:
            on_piece(0)
        emit(audio.to_int16(audio.engine.speak(plan[i], voice, speed, on_piece, cancelled)))

    return _write_book(
        title, produce, [c.title for c in chs],
        {"voice": voice, "speed": speed, "words": len(text.split())},
    )


def import_tracks(title: str, tracks: list[Path]) -> dict:
    """Adopt existing audio tracks (e.g. from the legacy folder workflow) as a library book."""
    tracks = sorted(tracks)
    with tempfile.TemporaryDirectory() as td:
        def produce(i: int, emit) -> None:
            emit(audio.decode_to_int16(tracks[i], Path(td) / "t.wav"))

        titles = [re.sub(r"^\d+\s*-\s*", "", t.stem) for t in tracks]
        return _write_book(title, produce, titles, {"voice": None, "speed": None, "imported": True})


def _export(meta: dict) -> None:
    if not config.EXPORT_DIR:
        return
    try:
        config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config.LIBRARY_DIR / meta["id"] / "full.m4a",
                     config.EXPORT_DIR / f"{display_filename(meta['title'])}.m4a")
    except OSError as e:
        print(f"[lectern] export copy failed: {e}")
