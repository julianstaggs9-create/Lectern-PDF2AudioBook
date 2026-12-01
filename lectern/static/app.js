/* Lectern UI. Vanilla JS, no build step.
 * Security note: user/derived strings are only ever inserted with textContent or
 * attribute setters, never innerHTML, so file contents and titles can't inject markup. */
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  voice: "af_heart", speed: 1, voices: [], books: [], booksSig: "",
  jobs: new Map(), knownDone: new Set(), firstJobsLoad: true, openBooks: new Set(),
};

// ------------------------------------------------------------------ helpers
async function api(path, opts = {}) {
  const init = { ...opts, headers: { ...(opts.headers || {}) } };
  if (init.method && init.method !== "GET") init.headers["X-Lectern"] = "1"; // anti-CSRF header
  if (init.json !== undefined) {
    init.body = JSON.stringify(init.json);
    init.headers["Content-Type"] = "application/json";
    delete init.json;
  }
  const res = await fetch(path, init);
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) {
    let msg = body?.detail ?? `Request failed (${res.status})`;
    if (Array.isArray(msg)) msg = msg.map((d) => `${d.loc?.at(-1)}: ${d.msg}`).join("; ");
    throw new Error(msg);
  }
  return body;
}

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid);
  return el;
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

function fmtTime(s) {
  if (!isFinite(s) || s < 0) s = 0;
  s = Math.round(s);
  const hr = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return hr ? `${hr}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
}
function fmtLong(s) {
  if (!s) return "";
  const m = Math.round(s / 60);
  return m < 60 ? `${Math.max(1, m)} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), isErr ? 6000 : 3500);
}

function hue(str) {
  let x = 0;
  for (const c of str) x = (x * 31 + c.charCodeAt(0)) >>> 0;
  return [18, 32, 200, 260, 340, 150, 45, 220][x % 8];
}
function cover(title, small = false, el = h("div")) {
  el.className = "cover" + (small ? " cover-sm" : "");
  el.style.setProperty("--h", hue(title));
  el.textContent = title.split(/\s+/).filter((w) => /^[\p{L}\p{N}]/u.test(w)).slice(0, 2).map((w) => w[0].toUpperCase()).join("");
  return el;
}

// ------------------------------------------------------------------ engine status
async function pollStatus() {
  try {
    const s = await api("/api/status");
    const pill = $("engine");
    if (s.engine_ready) {
      pill.className = "pill pill-ok";
      $("engine-text").textContent = "Voice model ready";
      return;
    }
    if (s.engine_error) {
      pill.className = "pill pill-bad";
      $("engine-text").textContent = "Model missing: run scripts/setup.sh";
      pill.title = s.engine_error;
      return;
    }
  } catch { /* server restarting */ }
  setTimeout(pollStatus, 1500);
}

// ------------------------------------------------------------------ create: source step
function setStep(n) {
  [1, 2, 3].forEach((i) => {
    const li = $(`step-${i}`);
    li.classList.toggle("active", i === n);
    li.classList.toggle("done", i < n);
  });
}

function showEditor(title, text) {
  $("pane-source").hidden = true;
  $("pane-edit").hidden = false;
  $("title").value = title;
  $("text").value = text;
  $("text").scrollTop = 0;
  setMsg("");
  refreshStats();
  setStep(2);
  (text ? $("title") : $("text")).focus();
}

function resetCreate() {
  $("pane-edit").hidden = true;
  $("pane-source").hidden = false;
  $("drop").hidden = false;
  $("drop-busy").hidden = true;
  $("file-input").value = "";
  setStep(1);
}

async function handleFile(file) {
  if (!file) return;
  $("drop").hidden = true;
  $("drop-busy").hidden = false;
  try {
    const fd = new FormData();
    fd.append("file", file);
    const r = await api("/api/extract", { method: "POST", body: fd });
    showEditor(r.title, r.text);
    toast(`Extracted ${r.stats.words.toLocaleString()} words from ${file.name}`);
  } catch (e) {
    toast(e.message, true);
    resetCreate();
  }
}

function initSource() {
  const drop = $("drop");
  $("file-input").addEventListener("change", (e) => handleFile(e.target.files[0]));
  drop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("file-input").click(); }
  });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => handleFile(e.dataTransfer.files[0]));
  // Dropping anywhere on the page shouldn't navigate away from the app.
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());
  $("paste-btn").addEventListener("click", () => showEditor("", ""));
  $("reset-btn").addEventListener("click", () => {
    if ($("text").value.trim() && !confirm("Discard this text and start over?")) return;
    resetCreate();
  });
}

// ------------------------------------------------------------------ create: review step
function parseChapters(text, title) {
  const out = [];
  let cur = { title: title || "Untitled", chars: 0, pos: 0 };
  let pos = 0;
  for (const line of text.split("\n")) {
    if (line.startsWith("## ")) {
      if (cur.chars) out.push(cur);
      cur = { title: line.slice(3).trim() || title, chars: 0, pos };
    } else cur.chars += line.trim().length;
    pos += line.length + 1;
  }
  if (cur.chars) out.push(cur);
  return out;
}

let statsTimer;
function refreshStats() {
  const text = $("text").value, title = $("title").value.trim();
  const chapters = parseChapters(text, title);
  const words = (text.match(/\S+/g) || []).length;
  const chars = chapters.reduce((a, c) => a + c.chars + c.title.length, 0);
  const minutes = chars / 900 / state.speed;
  const chips = $("stats");
  chips.replaceChildren(
    h("span", { class: "chip" }, h("b", { text: words.toLocaleString() }), " words"),
    h("span", { class: "chip" }, "≈ ", h("b", { text: fmtLong(minutes * 60) || "0 min" }), " of audio"),
    h("span", { class: "chip" }, h("b", { text: String(chapters.length) }), chapters.length === 1 ? " track" : " tracks"),
  );
  $("outline").replaceChildren(
    ...chapters.map((c) =>
      h("li", {}, h("button", { type: "button", title: c.title, onclick: () => jumpTo(c.pos) }, h("span", { text: c.title }))),
    ),
  );
}

function jumpTo(pos) {
  const ta = $("text");
  ta.focus();
  ta.setSelectionRange(pos, pos);
  ta.scrollTop = Math.max(0, (pos / Math.max(1, ta.value.length)) * ta.scrollHeight - 40);
}

function insertChapterBreak() {
  const ta = $("text");
  const v = ta.value;
  let at = ta.selectionStart;
  at = v.lastIndexOf("\n", at - 1) + 1; // start of the current line
  const label = "New chapter";
  const ins = `## ${label}\n`;
  ta.value = v.slice(0, at) + (at > 0 && v[at - 2] !== "\n" ? "\n" : "") + ins + v.slice(at);
  const start = ta.value.indexOf(ins, at) + 3;
  ta.focus();
  ta.setSelectionRange(start, start + label.length);
  refreshStats();
}

// ------------------------------------------------------------------ create: narrate step
const preview = new Audio();
let previewBtn = null;
function playPreview(voice, btn) {
  if (previewBtn === btn && !preview.paused) { preview.pause(); return; }
  if (previewBtn) previewBtn.classList.remove("playing");
  previewBtn = btn;
  btn.classList.add("playing");
  btn.setAttribute("aria-busy", "true");
  preview.src = `/api/voices/${encodeURIComponent(voice)}/sample`;
  preview.play().catch(() => toast("Couldn't play the sample yet. Is the model loaded?", true));
}
preview.addEventListener("playing", () => previewBtn?.removeAttribute("aria-busy"));
["pause", "ended", "error"].forEach((ev) => preview.addEventListener(ev, () => previewBtn?.classList.remove("playing")));

function selectVoice(v) {
  state.voice = v;
  document.querySelectorAll(".voice").forEach((el) => el.setAttribute("aria-checked", String(el.dataset.voice === v)));
  $("voice-select").value = v;
  localStorage.setItem("lectern:voice", v);
}

async function initVoices() {
  state.voices = await api("/api/voices");
  const featured = state.voices.filter((v) => v.featured);
  $("voices").replaceChildren(
    ...featured.map((v) => {
      const play = h("span", { class: "icon-btn", role: "button", tabindex: "0", "aria-label": `Preview ${v.name}` }, icon("play"));
      const go = (e) => { e.stopPropagation(); playPreview(v.id, play); };
      play.addEventListener("click", go);
      play.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") go(e); });
      return h("div", { class: "voice", role: "radio", tabindex: "0", "aria-checked": "false", "data-voice": v.id,
        onclick: () => selectVoice(v.id),
        onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectVoice(v.id); } } },
        h("span", { class: "v-text" }, h("span", { class: "v-name", text: v.name }), h("span", { class: "v-sub", text: `${v.accent} · ${v.gender}` })),
        play);
    }),
  );
  const groups = {};
  for (const v of state.voices) (groups[`${v.accent} ${v.gender.toLowerCase()}`] ||= []).push(v);
  $("voice-select").replaceChildren(
    ...Object.entries(groups).map(([g, vs]) => h("optgroup", { label: g }, vs.map((v) => h("option", { value: v.id, text: v.name })))),
  );
  $("voice-select").addEventListener("change", (e) => {
    selectVoice(e.target.value);
    playPreview(e.target.value, h("span"));
  });
  const saved = localStorage.getItem("lectern:voice");
  selectVoice(state.voices.some((v) => v.id === saved) ? saved : state.voice);
}

function setMsg(m, err = false) {
  $("form-msg").textContent = m;
  $("form-msg").className = "muted small" + (err ? " err" : "");
}

async function submitJob() {
  const title = $("title").value.trim(), text = $("text").value;
  if (!title) { setMsg("Give your audiobook a title.", true); $("title").focus(); return; }
  if (!text.trim()) { setMsg("There's no text to narrate.", true); $("text").focus(); return; }
  const btn = $("go");
  btn.disabled = true;
  try {
    await api("/api/jobs", { method: "POST", json: { title, text, voice: state.voice, speed: state.speed } });
    toast(`Queued “${title}”`);
    resetCreate();
    pollJobs();
  } catch (e) {
    setMsg(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

function initEditor() {
  $("text").addEventListener("input", () => { clearTimeout(statsTimer); statsTimer = setTimeout(refreshStats, 150); });
  $("title").addEventListener("input", () => { clearTimeout(statsTimer); statsTimer = setTimeout(refreshStats, 150); });
  $("chapter-btn").addEventListener("click", insertChapterBreak);
  $("speed").addEventListener("input", (e) => {
    state.speed = Number(e.target.value);
    $("speed-out").textContent = `${state.speed.toFixed(2)}×`;
    refreshStats();
  });
  document.querySelector(".narrate").addEventListener("focusin", () => setStep(3));
  document.querySelector(".narrate").addEventListener("pointerdown", () => setStep(3));
  $("text").addEventListener("focus", () => setStep(2));
  $("go").addEventListener("click", submitJob);
}

// ------------------------------------------------------------------ queue
function renderJob(j) {
  let el = state.jobs.get(j.id);
  if (!el) {
    el = h("li", { class: "job" },
      h("div", { class: "job-top" },
        h("div", { class: "job-title" }),
        h("span", { class: "badge" }),
        h("button", { class: "icon-btn", type: "button" }, icon("x"))),
      h("div", { class: "job-sub" }, h("span", { class: "detail" }), h("span", { class: "eta mono" })),
      h("div", { class: "bar" }, h("i")));
    el.querySelector(".icon-btn").addEventListener("click", async () => {
      const cur = el._job;
      try {
        if (cur.status === "queued" || cur.status === "running") {
          if (!confirm(`Stop narrating “${cur.title}”?`)) return;
          await api(`/api/jobs/${cur.id}/cancel`, { method: "POST" });
        } else {
          await api(`/api/jobs/${cur.id}`, { method: "DELETE" });
          el.remove();
          state.jobs.delete(cur.id);
        }
        pollJobs();
      } catch (e) { toast(e.message, true); }
    });
    state.jobs.set(j.id, el);
  }
  el._job = j;
  el.className = `job ${j.status}`;
  el.querySelector(".job-title").textContent = j.title;
  el.querySelector(".job-title").title = j.title;
  const badge = el.querySelector(".badge");
  badge.className = `badge ${j.status}`;
  badge.textContent = j.status === "running" ? `${Math.floor(j.fraction * 100)}%` : j.status;
  const btn = el.querySelector(".icon-btn");
  btn.setAttribute("aria-label", j.status === "queued" || j.status === "running" ? "Cancel" : "Dismiss");
  btn.title = btn.getAttribute("aria-label");
  const voice = state.voices.find((v) => v.id === j.voice)?.name ?? j.voice;
  let detail = `${voice} · ${j.speed}×`, eta = "";
  if (j.status === "running" && j.chapters) {
    detail = `Track ${j.chapter} of ${j.chapters} · ${j.chapter_title}`;
    eta = j.eta_seconds != null ? `${fmtTime(j.eta_seconds)} left` : "warming up…";
  } else if (j.status === "failed") detail = j.error || "Failed";
  else if (j.status === "done") detail = "Added to your library";
  el.querySelector(".detail").textContent = detail;
  el.querySelector(".detail").title = detail;
  el.querySelector(".eta").textContent = eta;
  el.querySelector(".bar > i").style.width = `${(j.status === "done" ? 1 : j.fraction) * 100}%`;
  el.querySelector(".bar").hidden = j.status === "failed" || j.status === "cancelled";
  return el;
}

let jobsTimer;
async function pollJobs() {
  clearTimeout(jobsTimer);
  let jobs = [];
  try {
    jobs = await api("/api/jobs");
    const ids = new Set(jobs.map((j) => j.id));
    for (const [id, el] of state.jobs) if (!ids.has(id)) { el.remove(); state.jobs.delete(id); }
    $("jobs").replaceChildren(...jobs.map(renderJob));
    $("jobs-empty").hidden = jobs.length > 0;
    let newBook = null;
    for (const j of jobs) {
      if (j.status === "done" && !state.knownDone.has(j.id)) {
        state.knownDone.add(j.id);
        if (!state.firstJobsLoad) { newBook = j.book_id; toast(`“${j.title}” is ready`); }
      }
    }
    state.firstJobsLoad = false;
    if (newBook) loadBooks(newBook);
  } catch { /* server down; keep trying */ }
  const active = jobs.some((j) => j.status === "running" || j.status === "queued");
  jobsTimer = setTimeout(pollJobs, active ? 1000 : 5000);
}

// ------------------------------------------------------------------ library
async function loadBooks(highlight) {
  try {
    const books = await api("/api/books");
    const sig = JSON.stringify(books.map((b) => b.id));
    state.books = books;
    if (sig !== state.booksSig || highlight) renderBooks(highlight);
    state.booksSig = sig;
  } catch (e) { toast(e.message, true); }
}

const audioUrl = (book, file, dl = false) =>
  `/api/books/${encodeURIComponent(book.id)}/audio/${encodeURIComponent(file)}${dl ? "?download=1" : ""}`;

function renderBooks(highlight) {
  const list = state.books.map((b) => {
    const voice = state.voices.find((v) => v.id === b.voice)?.name;
    const meta = [fmtLong(b.seconds), `${b.chapters.length} ${b.chapters.length === 1 ? "track" : "tracks"}`, voice].filter(Boolean).join(" · ");
    const tracks = h("ul", { class: "tracks" },
      b.chapters.map((c, i) =>
        h("li", {}, h("div", { class: "track", role: "button", tabindex: "0", "data-book": b.id, "data-i": String(i),
          onclick: () => player.play(b, i, 0),
          onkeydown: (e) => { if (e.key === "Enter") player.play(b, i, 0); } },
          h("span", { class: "n", text: String(i + 1).padStart(2, "0") }),
          h("span", { class: "t", text: c.title, title: c.title }),
          h("span", { class: "d", text: c.seconds ? fmtTime(c.seconds) : "" }),
          h("a", { class: "track-dl", href: audioUrl(b, c.file, true), "aria-label": `Download ${c.title}`, title: "Download track",
            onclick: (e) => e.stopPropagation() }, icon("download"))))));
    tracks.hidden = !state.openBooks.has(b.id);
    const li = h("li", { class: "book" + (state.openBooks.has(b.id) ? " open" : "") + (b.id === highlight ? " new" : "") },
      h("div", { class: "book-row" },
        cover(b.title),
        h("div", { class: "book-text" }, h("div", { class: "book-title", text: b.title, title: b.title }), h("div", { class: "book-meta", text: meta })),
        h("div", { class: "book-actions" },
          h("button", { class: "icon-btn play", type: "button", "data-book": b.id, "aria-label": `Play ${b.title}`, title: "Play", onclick: () => player.resume(b) }, icon("play")),
          h("a", { class: "icon-btn", href: audioUrl(b, "full.m4a", true), "aria-label": "Download whole book", title: "Download whole book (.m4a)" }, icon("download")),
          h("button", { class: "icon-btn danger", type: "button", "aria-label": `Delete ${b.title}`, title: "Delete", onclick: () => deleteBook(b) }, icon("trash")),
          h("button", { class: "icon-btn expander", type: "button", "aria-label": "Show tracks", "aria-expanded": String(state.openBooks.has(b.id)),
            onclick: (e) => {
              const open = tracks.hidden;
              tracks.hidden = !open;
              li.classList.toggle("open", open);
              e.currentTarget.setAttribute("aria-expanded", String(open));
              open ? state.openBooks.add(b.id) : state.openBooks.delete(b.id);
            } }, icon("chev")))),
      tracks);
    return li;
  });
  $("books").replaceChildren(...list);
  $("books-empty").hidden = list.length > 0;
  $("lib-count").textContent = list.length ? `${list.length} ${list.length === 1 ? "book" : "books"}` : "";
  player.markCurrent();
}

async function deleteBook(b) {
  if (!confirm(`Delete “${b.title}” from your library? This removes its audio files.`)) return;
  try {
    await api(`/api/books/${encodeURIComponent(b.id)}`, { method: "DELETE" });
    if (player.book?.id === b.id) player.close();
    localStorage.removeItem(`lectern:pos:${b.id}`);
    toast(`Deleted “${b.title}”`);
    loadBooks();
  } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ player
const player = {
  book: null, i: 0, el: $("audio"), rates: [1, 1.25, 1.5, 1.75, 2, 0.75], rate: 0, seeking: false, saveAt: 0,

  init() {
    const a = this.el;
    $("p-play").addEventListener("click", () => this.toggle());
    $("p-prev").addEventListener("click", () => (a.currentTime > 3 ? (a.currentTime = 0) : this.go(this.i - 1)));
    $("p-next").addEventListener("click", () => this.go(this.i + 1));
    $("p-close").addEventListener("click", () => this.close());
    $("p-rate").addEventListener("click", () => {
      this.rate = (this.rate + 1) % this.rates.length;
      a.playbackRate = this.rates[this.rate];
      $("p-rate").textContent = `${this.rates[this.rate]}×`;
    });
    const range = $("p-range");
    range.addEventListener("input", () => { this.seeking = true; $("p-cur").textContent = fmtTime((range.value / 1000) * a.duration); });
    range.addEventListener("change", () => { a.currentTime = (range.value / 1000) * a.duration; this.seeking = false; });
    a.addEventListener("timeupdate", () => {
      if (!this.seeking && a.duration) range.value = String((a.currentTime / a.duration) * 1000);
      if (!this.seeking) $("p-cur").textContent = fmtTime(a.currentTime);
      if (this.book && Date.now() - this.saveAt > 3000) {
        this.saveAt = Date.now();
        localStorage.setItem(`lectern:pos:${this.book.id}`, JSON.stringify({ i: this.i, t: a.currentTime }));
      }
    });
    a.addEventListener("loadedmetadata", () => ($("p-dur").textContent = fmtTime(a.duration)));
    a.addEventListener("play", () => this.icon("pause"));
    a.addEventListener("pause", () => this.icon("play"));
    a.addEventListener("ended", () => {
      if (this.i < this.book.chapters.length - 1) this.go(this.i + 1);
      else localStorage.removeItem(`lectern:pos:${this.book.id}`);
    });
    a.addEventListener("error", () => toast("Couldn't load that track.", true));
    document.addEventListener("keydown", (e) => {
      if (e.code !== "Space" || !this.book || e.target.closest("input, textarea, select, button, [role=button], [role=radio], a")) return;
      e.preventDefault();
      this.toggle();
    });
  },
  icon(n) {
    $("p-play-icon").setAttribute("href", `#i-${n}`);
    $("p-play").setAttribute("aria-label", n === "play" ? "Play" : "Pause");
    this.markCurrent();
  },
  resume(book) {
    if (this.book?.id === book.id) return this.toggle();
    let pos = { i: 0, t: 0 };
    try { pos = { ...pos, ...JSON.parse(localStorage.getItem(`lectern:pos:${book.id}`) || "{}") }; } catch {}
    this.play(book, Math.min(pos.i, book.chapters.length - 1), pos.t);
  },
  play(book, i, t = 0) {
    this.book = book;
    this.i = i;
    const ch = book.chapters[i];
    this.el.src = audioUrl(book, ch.file);
    this.el.playbackRate = this.rates[this.rate];
    if (t) this.el.addEventListener("loadedmetadata", () => (this.el.currentTime = t), { once: true });
    this.el.play().catch(() => {});
    $("player").hidden = false;
    cover(book.title, true, $("p-cover"));
    $("p-title").textContent = book.title;
    $("p-chapter").textContent = book.chapters.length > 1 ? `${i + 1}/${book.chapters.length} · ${ch.title}` : ch.title;
    $("p-prev").disabled = false;
    this.markCurrent();
  },
  go(i) { if (this.book && i >= 0 && i < this.book.chapters.length) this.play(this.book, i); },
  toggle() { if (!this.book) return; this.el.paused ? this.el.play() : this.el.pause(); },
  close() { this.el.pause(); this.el.removeAttribute("src"); this.book = null; $("player").hidden = true; this.markCurrent(); },
  markCurrent() {
    const id = this.book?.id;
    document.querySelectorAll(".track").forEach((t) =>
      t.classList.toggle("current", t.dataset.book === id && Number(t.dataset.i) === this.i));
    document.querySelectorAll(".book-actions .play").forEach((b) =>
      b.querySelector("use").setAttribute("href", b.dataset.book === id && !this.el.paused ? "#i-pause" : "#i-play"));
  },
};

// ------------------------------------------------------------------ boot
(async function boot() {
  initSource();
  initEditor();
  player.init();
  pollStatus();
  try { await initVoices(); } catch (e) { toast(e.message, true); }
  await loadBooks();
  pollJobs();
})();
