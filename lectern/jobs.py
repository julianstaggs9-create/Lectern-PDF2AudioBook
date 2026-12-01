"""A tiny in-process job queue. TTS is CPU-bound, so books are narrated one at a time."""
from __future__ import annotations

import queue
import secrets
import threading
import time
import traceback
from dataclasses import dataclass, field

from . import audio, config, library


@dataclass
class Job:
    title: str
    text: str
    voice: str
    speed: float
    id: str = field(default_factory=lambda: secrets.token_urlsafe(8))
    status: str = "queued"  # queued | running | done | failed | cancelled
    created: float = field(default_factory=time.time)
    progress: dict = field(default_factory=dict)
    error: str | None = None
    book_id: str | None = None
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def public(self) -> dict:
        p = self.progress
        frac = (p.get("done", 0) / p["total"]) if p.get("total") else (1.0 if self.status == "done" else 0.0)
        eta = None
        if self.status == "running" and frac > 0.02:
            eta = round(p["elapsed"] / frac - p["elapsed"])
        return {
            "id": self.id, "title": self.title, "voice": self.voice, "speed": self.speed,
            "status": self.status, "created": self.created, "error": self.error, "book_id": self.book_id,
            "fraction": round(frac, 4), "eta_seconds": eta,
            "chapter": p.get("chapter"), "chapters": p.get("chapters"), "chapter_title": p.get("chapter_title"),
        }


class JobQueue:
    def __init__(self) -> None:
        self._q: queue.Queue[Job] = queue.Queue()
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._run, name="lectern-worker", daemon=True)
        self._worker.start()

    def submit(self, job: Job) -> Job:
        with self._lock:
            active = sum(j.status in ("queued", "running") for j in self._jobs.values())
            if active >= config.MAX_QUEUED_JOBS:
                raise OverflowError("Too many jobs in the queue.")
            self._jobs[job.id] = job
        self._q.put(job)
        return job

    def list(self) -> list[dict]:
        with self._lock:
            return [j.public() for j in sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)]

    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job or job.status not in ("queued", "running"):
            return False
        job._cancel.set()
        if job.status == "queued":
            job.status = "cancelled"
        return True

    def dismiss(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status in ("queued", "running"):
                return False
            del self._jobs[job_id]
            return True

    def _run(self) -> None:
        while True:
            job = self._q.get()
            if job._cancel.is_set():
                continue
            job.status = "running"
            try:
                meta = library.build_book(
                    job.title, job.text, job.voice, job.speed,
                    progress=lambda p, j=job: setattr(j, "progress", p),
                    cancelled=job._cancel.is_set,
                )
                job.book_id, job.status = meta["id"], "done"
            except audio.Cancelled:
                job.status = "cancelled"
            except Exception as e:  # surface a short message to the UI, full trace to the console
                traceback.print_exc()
                job.status, job.error = "failed", str(e)[:300]
            finally:
                job.text = ""  # don't hold large texts in memory after the job ends
