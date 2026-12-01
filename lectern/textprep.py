"""PDF -> clean, speakable text, and text -> chapters -> TTS-sized chunks."""
from __future__ import annotations

import collections
import re
from dataclasses import dataclass
from pathlib import Path

from . import config

CHAPTER_PREFIX = "## "
CHARS_PER_MINUTE = 900  # rough speaking rate of Kokoro at speed 1.0


class ExtractionError(ValueError):
    """Raised for input we refuse to process (bad/oversized/encrypted files)."""


# ---------------------------------------------------------------- PDF
def _norm(s: str) -> str:
    return re.sub(r"\d+", "#", s.strip().lower())


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _is_heading(line: str, title: str) -> bool:
    k, t = _key(line), _key(title)
    if not k or not t:
        return False
    return (t.startswith(k) and len(k) >= min(8, len(t))) or k.startswith(t[:40])


def _toc_entries(doc) -> dict[int, list[str]]:
    """Chapter titles per 0-based page, from the PDF's bookmarks (if it has any)."""
    toc = [(lvl, title.strip(), page) for lvl, title, page in doc.get_toc(simple=True) if title.strip() and page >= 1]
    if not toc:
        return {}
    # Use the shallowest level that actually splits the document into 2+ parts.
    for level in sorted({lvl for lvl, _, _ in toc}):
        picked = [(t, p) for lvl, t, p in toc if lvl == level]
        if len(picked) >= 2:
            break
    else:
        return {}
    by_page: dict[int, list[str]] = collections.defaultdict(list)
    for title, page in picked:
        by_page[page - 1].append(title)
    return by_page


def pdf_to_text(source: Path | bytes) -> str:
    """Extract readable prose from a PDF, dropping headers/footers/page numbers/citations.

    Chapter breaks are taken from the PDF outline when present and emitted as '## Title' lines.
    """
    import pymupdf

    try:
        doc = pymupdf.open(stream=source, filetype="pdf") if isinstance(source, bytes) else pymupdf.open(source)
    except Exception:  # malformed file; don't echo parser internals back to the client
        raise ExtractionError("Could not read this PDF. It may be damaged.") from None
    with doc:
        if doc.needs_pass:
            raise ExtractionError("This PDF is password-protected.")
        if doc.page_count > config.MAX_PDF_PAGES:
            raise ExtractionError(f"PDF has {doc.page_count} pages (limit {config.MAX_PDF_PAGES}).")
        pages = [p.get_text("text").splitlines() for p in doc]
        chapters = _toc_entries(doc)

    # Lines that repeat on many pages (running headers/footers) get dropped.
    counts: collections.Counter[str] = collections.Counter()
    for lines in pages:
        for line in {_norm(x) for x in lines[:3] + lines[-3:] if x.strip()}:
            counts[line] += 1
    repeat = {l for l, c in counts.items() if len(pages) >= 4 and c >= max(3, len(pages) * 0.3)}

    kept: list[str] = []
    for i, lines in enumerate(pages):
        pending = list(chapters.get(i, []))
        for raw in lines:
            s = raw.strip()
            if pending and _is_heading(s, pending[0]):
                kept += ["", CHAPTER_PREFIX + pending.pop(0), ""]
                continue  # the heading itself is spoken as the track title
            if not s:
                kept.append("")
                continue
            if _norm(s) in repeat or re.fullmatch(r"(page\s*)?\d{1,4}(\s*of\s*\d+)?", s, re.I):
                continue
            kept.append(s)
        for title in pending:  # heading text not found on the page: break at end of page
            kept += ["", CHAPTER_PREFIX + title, ""]
    return clean_text("\n".join(kept))


def clean_text(t: str) -> str:
    # Stop at a trailing references / bibliography section.
    m = re.search(r"\n\s*(references|bibliography|works cited|notes)\s*\n", t, re.I)
    if m and m.start() > len(t) * 0.5:
        t = t[: m.start()]
    t = re.sub(r"-\n(\w)", r"\1", t)  # re-join hyphenated words
    t = re.sub(r"\[\d+(?:[,–\-]\s*\d+)*\]", "", t)  # [12], [3-5]
    t = re.sub(
        r"\((?:[A-Z][A-Za-z\-']+(?: et al\.)?(?:,| and| &)?\s*)+,?\s*\d{4}[a-z]?"
        r"(?:[;,]\s*[^()]*?\d{4}[a-z]?)*(?:,\s*p+\.\s*\d+(?:[\-–]\d+)?)?\)",
        "",
        t,
    )  # (Smith, 2019)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[ \t]+([.,;:!?])", r"\1", t)
    # Merge wrapped lines into paragraphs; a blank line is a paragraph break.
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", t)]
    return "\n\n".join(p for p in paras if p)


def txt_to_text(data: bytes) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ExtractionError("Text file must be UTF-8.") from None
    if "\x00" in text:
        raise ExtractionError("That doesn't look like a text file.")
    return text.replace("\r\n", "\n").strip()


# ---------------------------------------------------------------- chapters / chunks
@dataclass
class Chapter:
    title: str
    body: str

    @property
    def spoken(self) -> str:
        return f"{self.title}.\n{self.body}"


def split_chapters(text: str, title: str) -> list[Chapter]:
    """Lines starting with '## ' start a new chapter/track."""
    parts: list[Chapter] = []
    cur_title, cur = title, []
    for line in text.splitlines():
        if line.startswith(CHAPTER_PREFIX):
            if "".join(cur).strip():
                parts.append(Chapter(cur_title, "\n".join(cur).strip()))
            cur_title, cur = line[len(CHAPTER_PREFIX):].strip() or title, []
        else:
            cur.append(line)
    if "".join(cur).strip():
        parts.append(Chapter(cur_title, "\n".join(cur).strip()))
    return parts


def chunks(text: str, limit: int = 350):
    """Yield sentence-aligned pieces small enough for the TTS model."""
    sents = re.split(r"(?<=[.!?;:])\s+", re.sub(r"\s+", " ", text).strip())
    buf = ""
    for s in sents:
        while len(s) > limit:  # very long sentence: split on commas/spaces
            cut = s.rfind(",", 0, limit)
            cut = cut if cut > 50 else s.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if buf:
                yield buf
                buf = ""
            yield s[: cut + 1].strip()
            s = s[cut + 1:].strip()
        if len(buf) + len(s) + 1 > limit and buf:
            yield buf
            buf = s
        else:
            buf = (buf + " " + s).strip()
    if buf:
        yield buf


def stats(text: str, title: str = "Untitled") -> dict:
    chs = split_chapters(text, title)
    chars = sum(len(c.spoken) for c in chs)
    return {
        "chars": chars,
        "words": len(text.split()),
        "minutes": round(chars / CHARS_PER_MINUTE, 1),
        "chapters": [{"title": c.title, "chars": len(c.spoken)} for c in chs],
    }
