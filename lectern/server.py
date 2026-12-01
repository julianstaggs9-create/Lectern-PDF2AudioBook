"""FastAPI app: JSON API + static single-page UI.

Lectern is designed to run on loopback for a single user. Because any web page the user
visits can *try* to talk to localhost, the API defends itself anyway:
  * Host-header allow-list        -> blocks DNS-rebinding attacks
  * Custom header + Origin check  -> blocks cross-site request forgery on state-changing calls
  * Strict CSP & security headers -> limits XSS blast radius; UI never uses innerHTML for data
  * Size / page / type limits     -> bounded resource use on hostile uploads
  * Opaque ids + regex-validated filenames -> no path traversal into or out of the library
"""
from __future__ import annotations

import os
import shutil
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, audio, config, library, textprep
from .jobs import Job, JobQueue

STATIC = Path(__file__).parent / "static"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
CSRF_HEADER = "x-lectern"


class JobIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    text: str = Field(..., min_length=1, max_length=config.MAX_TEXT_CHARS)
    voice: str = config.DEFAULT_VOICE
    speed: float = Field(config.DEFAULT_SPEED, ge=0.5, le=2.0)

    @field_validator("voice")
    @classmethod
    def known_voice(cls, v: str) -> str:
        if v not in audio.VOICES:
            raise ValueError("unknown voice")
        return v

    @field_validator("title")
    @classmethod
    def clean_title(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("title is empty")
        return v


def allowed_hosts() -> list[str]:
    extra = [h.strip() for h in os.environ.get("LECTERN_ALLOWED_HOSTS", "").split(",") if h.strip()]
    return ["127.0.0.1", "localhost", "[::1]", *extra]


def create_app(start_worker: bool = True) -> FastAPI:
    config.ensure_dirs()
    for stale in config.LIBRARY_DIR.glob(".building-*"):  # leftovers from a crash
        shutil.rmtree(stale, ignore_errors=True)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        def warm():  # load the ~300 MB model in the background so the UI is instant
            try:
                audio.engine.load()
            except Exception as e:  # reported via /api/status
                audio.engine.error = audio.engine.error or str(e)

        if start_worker:
            threading.Thread(target=warm, daemon=True).start()
        yield

    app = FastAPI(title="Lectern", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    jobs = JobQueue() if start_worker else None
    hosts = allowed_hosts()

    # ------------------------------------------------------------ security middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method in UNSAFE_METHODS:
            if request.headers.get(CSRF_HEADER) != "1":
                return JSONResponse({"detail": "Missing anti-CSRF header."}, status_code=403)
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1].rsplit(":", 1)[0] not in hosts:
                return JSONResponse({"detail": "Cross-origin request refused."}, status_code=403)
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > config.MAX_UPLOAD_BYTES + 1_000_000:
                return JSONResponse({"detail": "Upload too large."}, status_code=413)
        response = await call_next(request)
        h = response.headers
        h["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "media-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'none'"
        )
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        h["Referrer-Policy"] = "no-referrer"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        h["Cross-Origin-Resource-Policy"] = "same-origin"
        h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return response

    # Added last so it runs first: reject unexpected Host headers before anything else.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    # ------------------------------------------------------------ status & voices
    @app.get("/api/status")
    def status():
        return {
            "version": __version__,
            "engine_ready": audio.engine.ready,
            "engine_error": audio.engine.error,
            "export_enabled": config.EXPORT_DIR is not None,
            "defaults": {"voice": config.DEFAULT_VOICE, "speed": config.DEFAULT_SPEED},
            "limits": {"upload_mb": config.MAX_UPLOAD_BYTES // 2**20, "text_chars": config.MAX_TEXT_CHARS},
        }

    @app.get("/api/voices")
    def voices():
        return [audio.voice_info(v) for v in audio.VOICES]

    sample_lock = threading.Lock()

    @app.get("/api/voices/{voice}/sample")
    def voice_sample(voice: str):
        if voice not in audio.VOICES:  # allow-list: the id is also used in a cache filename
            raise HTTPException(404, "Unknown voice")
        out = config.CACHE_DIR / f"sample-{voice}.m4a"
        with sample_lock:
            if not out.exists():
                import tempfile

                import soundfile as sf
                pcm = audio.engine.speak(list(textprep.chunks(audio.SAMPLE_TEXT)), voice, 1.0)
                with tempfile.TemporaryDirectory() as td:
                    wav = Path(td) / "s.wav"
                    sf.write(wav, audio.to_int16(pcm), config.SAMPLE_RATE, subtype="PCM_16")
                    audio.encode_m4a(wav, Path(td) / "s.m4a")
                    shutil.move(str(Path(td) / "s.m4a"), out)
        return FileResponse(out, media_type="audio/mp4", headers={"Cache-Control": "max-age=86400"})

    # ------------------------------------------------------------ extraction
    @app.post("/api/extract")
    def extract(file: UploadFile = File(...)):
        name = Path(file.filename or "document").name
        data = file.file.read(config.MAX_UPLOAD_BYTES + 1)
        if len(data) > config.MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"File is larger than {config.MAX_UPLOAD_BYTES // 2**20} MB.")
        if not data:
            raise HTTPException(400, "The file is empty.")
        stem = Path(name).stem[:200] or "Untitled"
        try:
            if b"%PDF-" in data[:1024]:  # trust the bytes, not the extension or MIME type
                text = textprep.pdf_to_text(data)
            elif name.lower().endswith((".txt", ".md")):
                text = textprep.txt_to_text(data)
            else:
                raise textprep.ExtractionError("Upload a PDF or a UTF-8 .txt file.")
        except textprep.ExtractionError as e:
            raise HTTPException(422, str(e)) from None
        if not text.strip():
            raise HTTPException(422, "No selectable text found. Scanned PDFs need OCR first.")
        text = text[: config.MAX_TEXT_CHARS]
        return {"title": stem, "text": text, "stats": textprep.stats(text, stem)}

    # ------------------------------------------------------------ jobs
    def _jobs() -> JobQueue:
        if jobs is None:
            raise HTTPException(503, "Worker disabled")
        return jobs

    @app.post("/api/jobs", status_code=201)
    def create_job(body: JobIn):
        if not textprep.split_chapters(body.text, body.title):
            raise HTTPException(422, "There is no text to narrate.")
        try:
            job = _jobs().submit(Job(body.title, body.text, body.voice, body.speed))
        except OverflowError as e:
            raise HTTPException(429, str(e)) from None
        return job.public()

    @app.get("/api/jobs")
    def list_jobs():
        return _jobs().list()

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        if not _jobs().cancel(job_id):
            raise HTTPException(404, "No active job with that id")
        return {"ok": True}

    @app.delete("/api/jobs/{job_id}")
    def dismiss_job(job_id: str):
        if not _jobs().dismiss(job_id):
            raise HTTPException(404, "No finished job with that id")
        return {"ok": True}

    # ------------------------------------------------------------ library
    @app.get("/api/books")
    def books():
        return library.list_books()

    @app.get("/api/books/{book_id}/audio/{filename}")
    def book_audio(book_id: str, filename: str, download: bool = False):
        try:
            path = library.track_path(book_id, filename)
            meta = library.load_meta(book_id)
        except KeyError:
            raise HTTPException(404, "Not found") from None
        nice = None
        if download:
            title = meta["title"]
            if filename != "full.m4a":
                ch = next((c for c in meta["chapters"] if c["file"] == filename), None)
                title = f"{meta['title']} - {filename[:-4]} - {ch['title'] if ch else ''}"
            nice = library.display_filename(title) + ".m4a"
        return FileResponse(path, media_type="audio/mp4", filename=nice)

    @app.delete("/api/books/{book_id}")
    def delete_book(book_id: str):
        try:
            library.delete_book(book_id)
        except KeyError:
            raise HTTPException(404, "Not found") from None
        return {"ok": True}

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="ui")
    return app
