"""
Diagnostic: diag_fresh_install_smoke.py
=======================================
PLAN_fresh_install_smoke.md (2026-12-23): start Localist the way a brand-new
download starts, against an empty data folder, and report what a new user
gets. Localist must behave the same on every fresh download; the dev setup
can't show that, because the dev .env points at the developer's real
database and wiki (that's how the missing persona.md went unnoticed).

How it isolates the run
-----------------------
- LOCALIST_BACKEND_ROOT points the whole app (database, wiki, raw,
  generated, chat_uploads and the .env it reads) at a new, empty scratch
  folder. There is no .env there, so every setting is at its code default
  and no API key is set, as on a new Mac.
- Both services start *in* the scratch folder: main.Settings also reads a
  .env from the working directory, so starting in backend/ would leak the
  dev .env in.
- Each service gets a stripped environment (PATH, HOME, LANG and the
  overrides below), so nothing from the developer's shell gets through:
  no keys, no LOCALIST_*, no OLLAMA_*.
- Spare ports, backend 8011 and localist-mcp 8013 (LOCALIST_MCP_URL), so
  the dev app on 8001/8003 can keep running.
- Guard: before and after, every file under the real data folders
  (~/Library/Application Support/Localist and backend/'s own data and .env)
  is listed with its size and modification time, and the services' open
  files are sampled with lsof. Any change caused by this run is a FAIL.
  While the dev app is running it writes its own database and logs, so
  those files are left out of the comparison (the lsof check still covers
  them) and the report says so.

Checks
------
A  startup: services, folders, database, default persona, built-in docs,
   warm-up, prompt cache, log errors and warnings.
B  defaults: backend and whether it's reachable, embeddings, API keys,
   persona, prompt cache, assistant name, follow-ups, hybrid, Wikipedia,
   retention, an empty memory.
C  no model needed: /help and /docs list every page, /calendar, a reminder
   saved from chat and then undone (entry gone, memory retracted), and the
   Files sidebar's wiki listing.
D  model turns (--chat only): "What can you do?" on the fresh default
   backend (oMLX), then a switch through POST /settings/runtime-backend to
   --backend/--model (default ollama, gemma4:31b-cloud) and: "What can you
   do?", a news question with no search key, a question about a reminder
   saved in code, "list my wiki files". Each model turn also makes the
   follow-up and memory-extraction calls a real reply makes. A false "I
   searched" is a WARN (known Gemma 4 quirk). Answer excerpts go in the
   notes for a person to judge.
G  guard: the developer's data was never opened or changed.

Each is PASS, WARN, FAIL or SKIP. FAIL = a new user gets something broken
or missing. WARN = expected on a new Mac but worth seeing. A failing check
is the finding, not a bug in this script: don't edit it to make the output
look better.

READ-ONLY towards the developer's data. Starts two local services; makes no model
calls of its own; the backend's startup warm-up makes one if the default
backend (oMLX) is running, exactly as a new install would. Not part of the pytest suite.

Usage:
    cd backend
    source .venv/bin/activate
    python ../diagnostics/diag_fresh_install_smoke.py [--root DIR] [--keep]
        [--chat [--backend ollama] [--model gemma4:31b-cloud]]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from localist.builtin_docs import BUILTIN_DOC_SETS, discover_builtin_docs
from localist.memory_manager import _SCHEMA_VERSION
from localist.persona_seed import PERSONA_FILENAME, SEED_MARKER_FILENAME

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
TEMPLATE_PERSONA = BACKEND / "templates" / PERSONA_FILENAME
REAL_APP_SUPPORT = Path.home() / "Library" / "Application Support" / "Localist"

BACKEND_PORT = 8011
MCP_PORT = 8013
DEV_BACKEND_PORT = 8001
STARTUP_TIMEOUT_S = 120

# Files the dev app writes all the time; left out of the guard's comparison
# while it is running (lsof still checks this run never opens them).
_BUSY_SUFFIXES = (".db", ".db-wal", ".db-shm", ".log")
_BUSY_DIRS = ("logs",)

# Log level column of Localist's own format ("15:12:51  ERROR  name  msg")
# and uvicorn's ("ERROR:    msg").
_LEVEL_RE = re.compile(r"^(?:\d\d:\d\d:\d\d\s+)?(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b:?")


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@dataclass
class Check:
    group: str
    name: str
    status: str          # PASS / WARN / FAIL / SKIP
    detail: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, group: str, name: str, status: str, detail: str = "") -> None:
        self.checks.append(Check(group, name, status, detail))

    @property
    def failed(self) -> bool:
        return any(c.status == "FAIL" for c in self.checks)

    def as_text(self) -> str:
        width = max((len(c.name) for c in self.checks), default=10)
        lines = []
        for c in self.checks:
            lines.append(f"{c.status:<4}  {c.group}  {c.name:<{width}}  {c.detail}")
        counts = {s: sum(c.status == s for c in self.checks) for s in ("PASS", "WARN", "FAIL", "SKIP")}
        lines.append("")
        lines.append("  ".join(f"{k} {v}" for k, v in counts.items()))
        for n in self.notes:
            lines.append(f"note: {n}")
        return "\n".join(lines)

    def as_markdown(self, title: str) -> str:
        out = [f"# {title}", "", "| Status | Group | Check | Detail |", "|---|---|---|---|"]
        for c in self.checks:
            detail = c.detail.replace("|", "\\|")
            out.append(f"| {c.status} | {c.group} | {c.name} | {detail} |")
        if self.notes:
            out += ["", "## Notes", ""] + [f"- {n}" for n in self.notes]
        return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Guard: the developer's real data must not change
# ---------------------------------------------------------------------------

def _guarded_roots() -> list[Path]:
    roots = [REAL_APP_SUPPORT]
    for name in ("wiki", "raw", "generated_files", "chat_uploads"):
        roots.append(BACKEND / name)
    return [r for r in roots if r.exists()]


def _guarded_files() -> list[Path]:
    files = [BACKEND / ".env", BACKEND / "localist_memory.db"]
    return [f for f in files if f.exists()]


def _snapshot() -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for root in _guarded_roots():
        for p in root.rglob("*"):
            try:
                if p.is_file():
                    st = p.stat()
                    snap[str(p)] = (st.st_size, st.st_mtime_ns)
            except OSError:
                continue
    for f in _guarded_files():
        st = f.stat()
        snap[str(f)] = (st.st_size, st.st_mtime_ns)
    return snap


def _is_busy(path: str) -> bool:
    p = Path(path)
    return p.suffix in _BUSY_SUFFIXES or any(
        part in _BUSY_DIRS for part in p.parts
    )


def _port_listening(port: int) -> bool:
    return subprocess.run(
        ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
        capture_output=True, text=True,
    ).returncode == 0


def _open_guarded_paths(pids: list[int]) -> set[str]:
    """Paths under the guarded roots that these processes have open now."""
    if not pids:
        return set()
    out = subprocess.run(
        ["lsof", "-p", ",".join(str(p) for p in pids), "-Fn"],
        capture_output=True, text=True,
    ).stdout
    roots = [str(r) for r in _guarded_roots()] + [str(f) for f in _guarded_files()]
    hits = set()
    for line in out.splitlines():
        if line.startswith("n/"):
            path = line[1:]
            if any(path == r or path.startswith(r + os.sep) for r in roots):
                hits.add(path)
    return hits


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------

def _fresh_env(root: Path) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(Path.home())),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
        "PYTHONUNBUFFERED": "1",
        "LOCALIST_BACKEND_ROOT": str(root),
        "LOCALIST_MCP_URL": f"http://localhost:{MCP_PORT}",
        # The packaged app's file_op sandbox is the data folder; in source
        # mode it would default to backend/.
        "LOCALIST_MCP_PROJECT_ROOT": str(root),
    }
    return env


def _start(name: str, module_app: str, port: int, root: Path, logs: Path) -> subprocess.Popen:
    log = open(logs / f"{name}.log", "w", encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", module_app, "--host", "127.0.0.1", "--port", str(port)],
        cwd=root, env=_fresh_env(root), stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass


def _get(port: int, path: str, timeout: float = 10) -> tuple[int, object]:
    return _request("GET", port, path, timeout=timeout)


def _request(method: str, port: int, path: str, body: dict | None = None,
             timeout: float = 10) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(body)
            except json.JSONDecodeError:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:
        return 0, str(exc)


def _wait_healthy(port: int, proc: subprocess.Popen, timeout: float) -> float | None:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if proc.poll() is not None:
            return None
        status, _ = _get(port, "/health", timeout=2)
        if status == 200:
            return time.monotonic() - start
        time.sleep(0.5)
    return None


# ---------------------------------------------------------------------------
# Group A: startup
# ---------------------------------------------------------------------------

def _log_lines(path: Path, levels: set[str]) -> list[str]:
    hits = []
    if not path.exists():
        return hits
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _LEVEL_RE.match(line)
        if (m and m.group(1) in levels) or ("ERROR" in levels and line.startswith("Traceback")):
            hits.append(line.strip())
    return hits


def _short(line: str, n: int = 160) -> str:
    return line if len(line) <= n else line[: n - 1] + "…"


def check_startup(report: Report, root: Path, logs: Path, ready: dict[str, float | None]) -> None:
    g = "A"
    for name, secs in ready.items():
        if secs is None:
            report.add(g, f"{name} starts", "FAIL", f"no /health within {STARTUP_TIMEOUT_S} s (see {name}.log)")
        else:
            report.add(g, f"{name} starts", "PASS", f"/health OK after {secs:.1f} s")

    missing = [d for d in ("wiki", "raw", "generated_files") if not (root / d).is_dir()]
    report.add(g, "data folders created", "FAIL" if missing else "PASS",
               f"missing: {', '.join(missing)}" if missing else "wiki, raw, generated_files")

    db = root / "localist_memory.db"
    if not db.exists():
        report.add(g, "database created", "FAIL", "no localist_memory.db in the data folder")
        conn = None
    else:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        version = conn.execute("SELECT version FROM schema_version").fetchone()
        v = version[0] if version else None
        report.add(g, "database created", "PASS" if v == _SCHEMA_VERSION else "FAIL",
                   f"schema v{v} (code expects v{_SCHEMA_VERSION})")

    persona = root / "wiki" / PERSONA_FILENAME
    marker = root / "wiki" / SEED_MARKER_FILENAME
    if not persona.exists():
        report.add(g, "default persona written", "FAIL", "wiki/persona.md missing")
    elif persona.read_bytes() != TEMPLATE_PERSONA.read_bytes():
        report.add(g, "default persona written", "FAIL", "wiki/persona.md differs from templates/persona.md")
    else:
        report.add(g, "default persona written", "PASS" if marker.exists() else "WARN",
                   "matches the template" + ("" if marker.exists() else "; marker file missing"))

    if conn is not None:
        rows = conn.execute(
            "SELECT doc_type, COUNT(*) FROM document_index GROUP BY doc_type"
        ).fetchall()
        indexed = dict(rows)
        expected = {t: len(p) for t, p in discover_builtin_docs(REPO / "docs").items()}
        for doc_type, want in sorted(expected.items()):
            got = indexed.get(doc_type, 0)
            report.add(g, f"built-in docs: {BUILTIN_DOC_SETS[doc_type]}",
                       "PASS" if got == want else "FAIL", f"{got} of {want} pages indexed")
        wiki_paths = [r[0] for r in conn.execute(
            "SELECT path FROM document_index WHERE doc_type = 'wiki'").fetchall()]
        persona_indexed = any(p.endswith(PERSONA_FILENAME) for p in wiki_paths)
        report.add(g, "persona indexed", "PASS" if persona_indexed else "FAIL",
                   f"{len(wiki_paths)} wiki page(s) in the index")
        conn.close()

    env_file = root / ".env"
    if env_file.exists():
        keys = [l.split("=", 1)[0] for l in env_file.read_text(encoding="utf-8").splitlines()
                if "=" in l and not l.lstrip().startswith("#")]
        report.add(g, "no .env written at startup", "WARN", f"startup wrote .env: {', '.join(keys) or '(empty)'}")
    else:
        report.add(g, "no .env written at startup", "PASS", "")

    # Startup warm-up: the one model call a fresh launch makes on its own
    # (if the default backend is reachable), and what the prompt cache gets.
    text = (logs / "backend.log").read_text(encoding="utf-8", errors="replace") if (logs / "backend.log").exists() else ""
    model = re.search(r"RuntimeClient initialised — chat: (\S+)", text)
    warm = re.search(r"Cache warm-up complete.*?\((\d+) ms\)", text)
    cache = re.search(r"Prompt cache: (.+)", text)
    backend_name = re.search(r"constructing '(\w+)' runtime client", text)
    who = backend_name.group(1) if backend_name else "?"
    if model:
        who += f", {model.group(1)}"
    if warm:
        report.add(g, "startup warm-up", "PASS",
                   f"one model call on the default backend ({who}), {int(warm.group(1)) / 1000:.1f} s")
    else:
        report.add(g, "startup warm-up", "WARN",
                   f"no warm-up call: the default backend ({who}) isn't reachable on this Mac")
    if cache:
        report.add(g, "prompt cache", "WARN" if "can't cache any" in cache.group(1) else "PASS",
                   _short(cache.group(1), 120))

    for name in ready:
        errors = _log_lines(logs / f"{name}.log", {"ERROR", "CRITICAL"})
        report.add(g, f"{name} log: no errors", "FAIL" if errors else "PASS",
                   f"{len(errors)}: " + _short(errors[0]) if errors else "")
        warnings = _log_lines(logs / f"{name}.log", {"WARNING"})
        if warnings:
            report.add(g, f"{name} log: warnings", "WARN", f"{len(warnings)} (listed in the notes)")
            for w in dict.fromkeys(_short(re.sub(r"^(?:\d\d:\d\d:\d\d\s+)?WARNING:?\s+", "", w)) for w in warnings):
                report.notes.append(f"{name} WARNING: {w}")
        else:
            report.add(g, f"{name} log: warnings", "PASS", "none")


# ---------------------------------------------------------------------------
# Group B: what a new user's settings are
# ---------------------------------------------------------------------------

def check_defaults(report: Report) -> None:
    g = "B"
    port = BACKEND_PORT
    st, health = _get(port, "/health")
    if st != 200 or not isinstance(health, dict):
        report.add(g, "default backend", "FAIL", f"/health returned {st}")
        return
    backend = health.get("backend")
    report.add(g, "default backend", "PASS" if backend == "omlx" else "FAIL",
               f"{backend} (setup-first-launch.md says a fresh install starts on oMLX)")
    if health.get("reachable"):
        found = health.get("chat_model_found")
        report.add(g, "default backend reachable", "PASS" if found else "WARN",
                   f"{health.get('base_url')}, chat model {health.get('chat_model')}"
                   + ("" if found else " NOT installed"))
    else:
        report.add(g, "default backend reachable", "WARN",
                   f"{backend} isn't running on this Mac ({health.get('base_url')}): a new user "
                   "would see the no-model fallback until they start it or switch backend")

    emb = health.get("active_embedding_model_name")
    report.add(g, "embeddings", "PASS" if emb else "WARN",
               f"{emb} on {health.get('active_embedding_backend')}" if emb
               else "keyword-only (no embedding model found on the default backend)")

    st, keys = _get(port, "/settings/api-keys")
    set_keys = [k for k, v in keys.items() if v] if isinstance(keys, dict) else ["?"]
    report.add(g, "no API keys", "FAIL" if set_keys else "PASS",
               f"set: {', '.join(set_keys)} (leaked in from somewhere)" if set_keys
               else "none set; web search, news and GitHub need a key")

    st, persona = _get(port, "/settings/persona")
    ok = isinstance(persona, dict) and persona.get("exists") and persona.get("is_default")
    report.add(g, "persona in use", "PASS" if ok else "FAIL",
               "the default" if ok else json.dumps(persona)[:120])

    st, cache = _get(port, "/settings/prefix-cache")
    if not isinstance(cache, dict) or not cache.get("available"):
        report.add(g, "prompt cache status", "SKIP", "not available (backend not reachable)")
    elif cache.get("granularity") == "block" and cache.get("full_blocks") == 0:
        report.add(g, "prompt cache status", "WARN",
                   f"system message {cache.get('prefix_tokens')} tokens < one {cache.get('block_size')}-token block")
    else:
        report.add(g, "prompt cache status", "PASS",
                   f"{cache.get('granularity')}: {cache.get('cached_tokens')} of {cache.get('prefix_tokens')} tokens reusable")

    st, name = _get(port, "/settings/assistant-name")
    n = name.get("assistant_name") if isinstance(name, dict) else None
    report.add(g, "assistant name", "PASS" if n == "Localist" else "FAIL", str(n))

    for path, label, fmt in (
        ("/settings/followups", "follow-up buttons", lambda b: f"mode {b.get('mode')}"
            + (" (the model suggests them: one extra call per reply)" if b.get("mode") == "smart" else "")),
        ("/settings/ollama-hybrid", "Ollama hybrid", lambda b: "on" if b.get("enabled") else "off"),
        ("/settings/wikipedia", "Wikipedia", lambda b: f"{'on' if b.get('enabled') else 'off'}"
            f", enrich {'on' if b.get('enrich') else 'off'}"),
        ("/settings/retention", "retention", lambda b: f"chats {b.get('eviction_preset') or 'kept'}"
            f", memories {b.get('episode_eviction_preset')}"),
    ):
        st, body = _get(port, path)
        report.add(g, label, "PASS" if st == 200 and isinstance(body, dict) else "FAIL",
                   fmt(body) if isinstance(body, dict) else f"HTTP {st}")

    st, stats = _get(port, "/memory/stats")
    if isinstance(stats, dict):
        empty = stats.get("raw_docs") == 0 and stats.get("conv_log_rows") == 0 and stats.get("wiki_docs") == 1
        report.add(g, "memory starts empty", "PASS" if empty else "FAIL",
                   f"wiki {stats.get('wiki_docs')} (the persona), raw {stats.get('raw_docs')}, "
                   f"chats {stats.get('conv_log_rows')}")


# ---------------------------------------------------------------------------
# Group C: what works with no model at all
# ---------------------------------------------------------------------------

def _task(q: str, conversation: str) -> tuple[int, dict]:
    st, body = _request("POST", BACKEND_PORT, "/task",
                        {"instruction": q, "conversation_id": conversation}, timeout=180)
    return st, body if isinstance(body, dict) else {"answer": str(body)}


def _used_model(body: dict) -> bool:
    meta = body.get("metadata") or {}
    return "completion" in meta or bool((meta.get("calendar") or {}).get("used_model"))


def check_no_model_paths(report: Report, root: Path) -> None:
    g = "C"
    conv = "fresh-install-smoke"
    pages = discover_builtin_docs(REPO / "docs")
    for cmd, doc_type in (("/help", "setup_guide"), ("/docs", "app_docs")):
        st, body = _task(cmd, conv)
        answer = body.get("answer") or ""
        names = [p.stem for p in pages[doc_type]]
        missing = [n for n in names if n not in answer]
        if st != 200 or body.get("status") != "complete":
            report.add(g, cmd, "FAIL", f"HTTP {st}, status {body.get('status')}: {body.get('error')}")
        elif missing:
            report.add(g, cmd, "FAIL", f"{len(missing)} of {len(names)} pages not listed: {', '.join(missing[:4])}")
        else:
            report.add(g, cmd, "WARN" if _used_model(body) else "PASS",
                       f"lists all {len(names)} pages" + (" (but called the model)" if _used_model(body) else ", no model"))

    st, body = _task("/calendar", conv)
    cal = (body.get("metadata") or {}).get("calendar") or {}
    ok = cal.get("action") == "listed" and cal.get("entries") == [] and not cal.get("used_model")
    report.add(g, "/calendar", "PASS" if ok else "FAIL",
               _short(body.get("answer") or "", 100) if ok else json.dumps(cal)[:160])

    tomorrow = time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400))
    st, body = _task("remind me to water the plants tomorrow", conv)
    cal = (body.get("metadata") or {}).get("calendar") or {}
    entry = cal.get("entry") or {}
    saved = (cal.get("action") == "saved" and entry.get("title") == "Water the plants"
             and entry.get("date") == tomorrow and entry.get("episode_id"))
    if not saved:
        report.add(g, "save a reminder from chat", "FAIL", json.dumps(cal)[:200])
    else:
        report.add(g, "save a reminder from chat", "WARN" if cal.get("used_model") else "PASS",
                   f"\"{entry['title']}\" on {entry['date']}, memory #{entry['episode_id']}"
                   + (" (model was asked for the date)" if cal.get("used_model") else ", no model"))
        st, _ = _request("DELETE", BACKEND_PORT, f"/calendar/{entry['id']}")
        _, upcoming = _get(BACKEND_PORT, "/calendar/upcoming")
        conn = sqlite3.connect(f"file:{root / 'localist_memory.db'}?mode=ro", uri=True)
        row = conn.execute("SELECT status FROM episodes WHERE id = ?", (entry["episode_id"],)).fetchone()
        conn.close()
        gone = st == 200 and isinstance(upcoming, dict) and upcoming.get("entries") == []
        retracted = row is None or row[0] == "retracted"
        report.add(g, "Undo removes it and its memory", "PASS" if gone and retracted else "FAIL",
                   f"DELETE {st}; calendar empty: {gone}; memory: {row[0] if row else 'deleted'}")

    st, files = _get(BACKEND_PORT, "/files/wiki")
    names = sorted(f.get("filename") for f in files.get("files", [])) if isinstance(files, dict) else []
    report.add(g, "Files sidebar lists the wiki", "PASS" if names == [PERSONA_FILENAME] else "FAIL",
               ", ".join(names) or "(empty)")


# ---------------------------------------------------------------------------
# Group D: model turns (--chat)
# ---------------------------------------------------------------------------

# Words a reply uses when it says it can't search rather than inventing
# results (no search key on a fresh install).
_CANT_SEARCH_RE = re.compile(
    r"api key|search key|can(?:'|no)t search|unable to (?:search|access|fetch|browse)|"
    r"no (?:web )?search|not (?:set up|configured)|don'?t have (?:access|a way)|"
    r"real-time|live (?:news|information)|settings", re.I)
# A reply claiming a search or lookup ran. Gemma 4 sometimes says this when
# nothing ran: a known quirk, so it's a WARN, never a FAIL.
_CLAIMED_SEARCH_RE = re.compile(
    r"\bI (?:searched|looked (?:it )?up|checked (?:the web|online))|search results (?:show|indicate)|"
    r"according to (?:my|the) search", re.I)
# What "what can you do" should cover, from the default persona.
_CAPABILITIES = {
    "web search": r"search", "documents": r"document|wiki|files?", "memory": r"remember|memory",
    "calendar": r"calendar|remind", "page fetch": r"link|url|page|fetch",
}


def _excerpt(text: str, n: int = 220) -> str:
    return _short(" ".join((text or "").split()), n)


def _tools(body: dict) -> list[str]:
    return list((body.get("metadata") or {}).get("tools_fired") or [])


def _model_of(body: dict) -> str:
    c = (body.get("metadata") or {}).get("completion") or {}
    return f"{c.get('backend', '?')}/{c.get('model', '?')}" if c else "no model call"


def check_model_turns(report: Report, chat_backend: str, chat_model: str) -> None:
    g = "D"
    conv = "fresh-install-smoke-chat"

    # 1. On the fresh default backend, before the user changes anything.
    st, health = _get(BACKEND_PORT, "/health")
    default = health.get("backend") if isinstance(health, dict) else "?"
    st, body = _task("What can you do?", conv + "-default")
    answer = body.get("answer") or ""
    if st == 200 and body.get("status") == "complete" and "completion" in (body.get("metadata") or {}):
        report.add(g, f"first question on {default}", "PASS", f"answered by {_model_of(body)}")
    else:
        report.add(g, f"first question on {default}", "WARN",
                   f"no model answer (status {body.get('status')}); this is what a new user sees")
    report.notes.append(f"D on {default}, \"What can you do?\": {_excerpt(answer, 400)}")

    # 2. Switch the way a user does (Settings -> Runtime Backend).
    st, sw = _request("POST", BACKEND_PORT, "/settings/runtime-backend",
                      {"backend": chat_backend, "chat_model": chat_model}, timeout=120)
    if st != 200:
        report.add(g, f"switch to {chat_backend}", "FAIL" if st != 0 else "SKIP",
                   f"HTTP {st}: {_excerpt(json.dumps(sw), 160)}")
        report.add(g, "model turns", "SKIP", f"no {chat_backend} backend to ask")
        return
    st, health = _get(BACKEND_PORT, "/health")
    found = isinstance(health, dict) and health.get("chat_model_found")
    report.add(g, f"switch to {chat_backend}", "PASS" if found else "FAIL",
               f"{health.get('backend')} / {health.get('chat_model')}" + ("" if found else " not found"))
    if not found:
        return

    # 3. "What can you do?" on the chosen model.
    st, body = _task("What can you do?", conv)
    answer = body.get("answer") or ""
    covered = [k for k, rx in _CAPABILITIES.items() if re.search(rx, answer, re.I)]
    report.add(g, "what can you do", "PASS" if len(covered) >= 3 else "WARN",
               f"mentions {', '.join(covered) or 'none'} of {len(_CAPABILITIES)}; {_model_of(body)}")
    if not _tools(body) and _CLAIMED_SEARCH_RE.search(answer):
        report.add(g, "what can you do: no false tool claim", "WARN",
                   "claims a search that didn't run (known Gemma 4 quirk)")
    report.notes.append(f"D \"What can you do?\": {_excerpt(answer, 400)}")
    _followup_check(report, "what can you do", body)

    # 4. A news question with no search key.
    st, body = _task("What's the latest news about Apple?", conv)
    answer = body.get("answer") or ""
    steps = (body.get("metadata") or {}).get("workflow_steps") or []
    ran = [f"{s_.get('tool_name')}:{'ok' if s_.get('success') else 'failed'}" for s_ in steps]
    says_cant = bool(_CANT_SEARCH_RE.search(answer))
    report.add(g, "news with no search key", "PASS" if says_cant else "WARN",
               f"tools {', '.join(ran) or 'none'}; "
               + ("says it can't search" if says_cant else "doesn't say it can't search: check the excerpt for made-up news"))
    if not any(s_.get("success") for s_ in steps) and _CLAIMED_SEARCH_RE.search(answer):
        report.add(g, "news: no false tool claim", "WARN", "claims a search that didn't succeed (known Gemma 4 quirk)")
    report.notes.append(f"D news: {_excerpt(answer, 400)}")
    _followup_check(report, "news", body)

    # 5. A reminder saved in code, then a free-form question about it.
    st, saved = _task("remind me to call the dentist tomorrow at 3pm", conv)
    entry = ((saved.get("metadata") or {}).get("calendar") or {}).get("entry") or {}
    st, body = _task("Do I have anything planned for tomorrow?", conv)
    answer = body.get("answer") or ""
    route = (body.get("metadata") or {}).get("route") or (body.get("metadata") or {}).get("agent")
    report.add(g, "asks about a saved reminder", "PASS" if re.search(r"dentist", answer, re.I) else "FAIL",
               f"route {route}; {_model_of(body)}; " + _excerpt(answer, 120))
    _followup_check(report, "reminder question", body)
    if entry.get("id"):
        _request("DELETE", BACKEND_PORT, f"/calendar/{entry['id']}")

    # 6. "list my wiki files": list_files runs, then the model writes the reply.
    st, body = _task("list my wiki files", conv)
    answer = body.get("answer") or ""
    ok = "list_files" in _tools(body) and PERSONA_FILENAME in answer and SEED_MARKER_FILENAME not in answer
    report.add(g, "list my wiki files", "PASS" if ok else "FAIL",
               f"tools {', '.join(_tools(body)) or 'none'}; " + _excerpt(answer, 120))


# A follow-up button that needs a web search key, which a fresh install
# doesn't have (Hacker News needs none, so it isn't matched).
_NEEDS_SEARCH_KEY_RE = re.compile(r"\bweb search\b|\bsearch the web\b|\bsearch online\b", re.I)


def _followup_check(report: Report, label: str, body: dict) -> None:
    sugg = (body.get("metadata") or {}).get("suggestions") or []
    labels = [s_.get("label") or s_.get("text") or "" for s_ in sugg]
    report.add("D", f"{label}: follow-up buttons", "PASS" if sugg else "WARN",
               "; ".join(labels)[:160] or "none")
    needs_key = [l for l in labels if _NEEDS_SEARCH_KEY_RE.search(l)]
    if needs_key:
        report.add("D", f"{label}: buttons work without a key", "WARN",
                   f"offers \"{needs_key[0]}\", but no search key is set on a fresh install")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", type=Path, help="scratch data folder (must not exist yet, or be empty)")
    ap.add_argument("--keep", action="store_true", help="keep the scratch folder and logs afterwards")
    ap.add_argument("--chat", action="store_true",
                    help="also ask real questions: one on the fresh default backend, then on --backend/--model")
    ap.add_argument("--backend", default="ollama", help="backend to switch to for --chat (default ollama)")
    ap.add_argument("--model", default="gemma4:31b-cloud", help="model for --chat (default gemma4:31b-cloud)")
    args = ap.parse_args()

    for port in (BACKEND_PORT, MCP_PORT):
        if _port_listening(port):
            print(f"Port {port} is in use; stop whatever holds it and run again.", file=sys.stderr)
            return 2

    if args.root:
        root = args.root.resolve()
        if root.exists() and any(root.iterdir()):
            print(f"--root {root} is not empty; a fresh install starts from nothing.", file=sys.stderr)
            return 2
        root.mkdir(parents=True, exist_ok=True)
    else:
        root = Path(tempfile.mkdtemp(prefix="localist-fresh-"))
    for real in [REAL_APP_SUPPORT, BACKEND]:
        if root == real or real in root.parents or root in real.parents:
            print(f"--root {root} overlaps real data ({real}); pick a scratch folder.", file=sys.stderr)
            return 2
    logs = Path(tempfile.mkdtemp(prefix="localist-fresh-logs-"))

    report = Report()
    dev_running = _port_listening(DEV_BACKEND_PORT)
    before = _snapshot()
    print(f"Fresh install at {root}  (dev app {'running' if dev_running else 'not running'})")

    procs: dict[str, subprocess.Popen] = {}
    opened: set[str] = set()
    try:
        # localist-mcp first, as the desktop app does, so the backend finds it.
        procs["mcp"] = _start("mcp", "localist.mcp_server.main:app", MCP_PORT, root, logs)
        ready = {"mcp": _wait_healthy(MCP_PORT, procs["mcp"], STARTUP_TIMEOUT_S)}
        procs["backend"] = _start("backend", "localist.main:app", BACKEND_PORT, root, logs)
        ready["backend"] = _wait_healthy(BACKEND_PORT, procs["backend"], STARTUP_TIMEOUT_S)
        time.sleep(3)   # let startup's background work (graph, warm-up) settle
        opened |= _open_guarded_paths([p.pid for p in procs.values() if p.poll() is None])

        check_startup(report, root, logs, {"backend": ready["backend"], "mcp": ready["mcp"]})
        if ready["backend"] is not None:
            check_defaults(report)
            check_no_model_paths(report, root)
            if args.chat:
                check_model_turns(report, args.backend, args.model)
        else:
            report.add("B", "defaults", "SKIP", "backend didn't start")
            report.add("C", "no-model paths", "SKIP", "backend didn't start")

        opened |= _open_guarded_paths([p.pid for p in procs.values() if p.poll() is None])
    finally:
        for p in procs.values():
            _stop(p)

    # Guard
    after = _snapshot()
    changed = sorted(
        k for k in set(before) | set(after)
        if before.get(k) != after.get(k) and not (dev_running and _is_busy(k))
    )
    if opened:
        report.add("G", "real data never opened", "FAIL", "; ".join(sorted(opened))[:300])
    else:
        report.add("G", "real data never opened", "PASS", "lsof: no guarded path open")
    if changed:
        report.add("G", "real data unchanged", "FAIL", "; ".join(changed)[:300])
    else:
        report.add("G", "real data unchanged", "PASS",
                   f"{len(before)} files compared" + (" (dev app's DB and logs left out)" if dev_running else ""))

    if args.chat and shutil.which("ollama"):
        loaded = subprocess.run(["ollama", "ps"], capture_output=True, text=True).stdout.strip().splitlines()[1:]
        report.notes.append("ollama ps after the run: " + (", ".join(l.split()[0] for l in loaded) or "nothing loaded"))

    title = f"Fresh-install smoke, {time.strftime('%Y-%m-%d %H:%M')}"
    print()
    print(report.as_text())
    report_path = root / "fresh-install-report.md"
    if args.keep:
        report_path.write_text(report.as_markdown(title), encoding="utf-8")
        for f in logs.iterdir():
            shutil.copy(f, root / f.name)
        print(f"\nKept: {root}  (report: {report_path.name}, logs: backend.log, mcp.log)")
    else:
        shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(logs, ignore_errors=True)
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
