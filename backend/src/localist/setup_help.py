"""
Setup help without a model (2026-12-09, PLAN_self_docs_wiki.md Phase 5).

Answers from the built-in setup guide (docs/user-setup-guide/, shipped in the
app bundle; see builtin_docs.py) with no inference and no embeddings, so it
works for a first-time user who has no model running yet. Two callers:

  - "/help" (planner Priority 0): "/help" lists the pages; "/help <words>"
    or "/help <page-name>" shows the best page in full plus two alternatives.
  - The controller's no-model fallback: when every agent failed because no
    model is reachable (base_runtime_client.is_runtime_unavailable), the
    reply says what's wrong, then shows the page that best matches the
    question, instead of "All sub-agents failed: Inference error: …".

Pages are ranked with BM25 (bm25.py) over the whole file, which includes each
page's `asks:` front matter: 3–6 example questions in a user's words. Measured
2026-12-09: keywords alone rarely pick *the* right page for free wording (7/12
held-out questions) but usually have it in the top 3 (10/12), hence the two
alternatives under every answer.

Pages are read from the bundle on each call (15 small files; this path only
runs on /help or when no model is reachable), independent of the corpus index
and of LOCALIST_BUILTIN_DOCS_ENABLED.

"/docs" (2026-12-10, PLAN_clickable_help_links.md Phase 2) does the same for
the architecture pages (docs/wiki-seed/): "/docs" lists them, "/docs <words>"
or "/docs <page-name>" shows the best one. [[page]] links in either set
render as the command that opens the page (/help for setup pages, /docs for
architecture pages), which the chat shows as a clickable link.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import bm25
from .builtin_docs import BUILTIN_DOC_SETS, builtin_key, discover_builtin_docs
from .paths import get_builtin_docs_root
from .wiki_doc import parse_wiki_doc

logger = logging.getLogger(__name__)

SETUP_DOC_TYPE: str = "setup_guide"
APP_DOC_TYPE:   str = "app_docs"
HELP_COMMAND:   str = "/help"
DOCS_COMMAND:   str = "/docs"

# How many pages an answer names: the one shown in full plus alternatives.
_ALTERNATIVES: int = 2
_SUGGESTIONS: int = 3     # "did you mean" pages for a /help topic below MATCH_FLOOR

# A /help query whose best BM25 score is below this matched no setup page.
# Calibrated 2026-12-09: every one of 27 setup questions scored >= 3.0 and no
# short off-topic message did ("hi", "write a poem about the sea" …); long
# ordinary messages can score higher, which is why the no-model reply also
# requires SETUP_CUE_RE.
MATCH_FLOOR: float = 3.0

# The page shown when a no-model reply's question matched nothing, per reason.
_DEFAULT_PAGE_BY_REASON: dict[str, str] = {
    "unreachable":   "troubleshoot-runtime-unreachable",
    "model_missing": "troubleshoot-runtime-unreachable",
    "no_key":        "setup-api-keys",
    "auth":          "setup-api-keys",
    "transport":     "troubleshoot-runtime-unreachable",
}
_MEMORY_PAGE: str = "troubleshoot-slow-or-memory"
_FALLBACK_DEFAULT_PAGE: str = "setup-choose-backend"
# Alternatives offered under the default page, in order (the shown page is skipped).
_DEFAULT_ALTERNATIVES: tuple[str, ...] = (
    "setup-choose-backend", "troubleshoot-ollama-cloud", "setup-api-keys",
)

_LINK_RE = re.compile(r"\[\[([a-z0-9][a-z0-9-]*)\]\]")

# Wording that marks a setup or troubleshooting question. Shared with the
# planner's "questions about Localist" rule (which also needs the word
# "Localist"), and used here to tell a setup question from any other question
# when no model can answer: BM25 alone can't, since long ordinary messages
# score as high as setup questions (2026-12-09: 111 of 123 chat-history
# messages cleared MATCH_FLOOR). Product names (Ollama, oMLX, model) are left
# out: they matched release-notes and model-comparison chat.
SETUP_CUE_RE: re.Pattern[str] = re.compile(
    r"\b(?:set\s*up|setup|install(?:ing|ed)?|configur\w*|settings?|api\s+keys?|token|"
    r"(?:not|isn'?t|aren'?t)\s+working|(?:doesn'?t|don'?t|won'?t)\s+(?:work|open|start|load|use)|"
    r"why\s+(?:doesn'?t|won'?t|isn'?t|can'?t|aren'?t)|can'?t|cannot|fails?|failing|broken|blocked|"
    r"error|fix|troubleshoot\w*|update|upgrade|back\s*up|reset|start\s+over|logs?|"
    r"where\s+(?:do|does|is|are)|how\s+do\s+i|get\s+started|turn\s+on|enable|slow|"
    r"report|ocr|embeddings?)\b",
    re.IGNORECASE,
)


def is_setup_question(text: str, pages: list["SetupPage"]) -> bool:
    """A setup or troubleshooting question: setup wording, and a setup page
    that matches it at least MATCH_FLOOR."""
    if not SETUP_CUE_RE.search(text):
        return False
    ranked = rank_pages(text, pages)
    return bool(ranked) and ranked[0][0] >= MATCH_FLOOR


@dataclass(frozen=True)
class SetupPage:
    """A built-in doc page: a setup-guide page, or (doc_type APP_DOC_TYPE) an
    architecture page."""
    name:        str                      # file stem, e.g. "setup-api-keys"
    title:       str
    description: str
    body:        str
    content:     str                      # the whole file, for ranking
    asks:        tuple[str, ...] = field(default_factory=tuple)
    doc_type:    str = SETUP_DOC_TYPE

    @property
    def key(self) -> str:
        """The page's corpus key, as source chips show it."""
        return builtin_key(BUILTIN_DOC_SETS[self.doc_type], f"{self.name}.md")

    @property
    def command(self) -> str:
        """The slash command that opens this page."""
        return HELP_COMMAND if self.doc_type == SETUP_DOC_TYPE else DOCS_COMMAND

    @property
    def is_troubleshooting(self) -> bool:
        return self.name.startswith("troubleshoot-")


@dataclass
class HelpAnswer:
    answer: str
    pages:  list[SetupPage]               # shown page first, then alternatives
    matched: bool                         # False: nothing cleared MATCH_FLOOR


def load_setup_pages(root: Path | None = None) -> list[SetupPage]:
    """Every setup-guide page in the bundle, sorted by name. [] when missing."""
    return _load_pages(SETUP_DOC_TYPE, root)


def load_app_pages(root: Path | None = None) -> list[SetupPage]:
    """Every architecture page (docs/wiki-seed) in the bundle, sorted by name."""
    return _load_pages(APP_DOC_TYPE, root)


def _load_pages(doc_type: str, root: Path | None) -> list[SetupPage]:
    root = root if root is not None else get_builtin_docs_root()
    pages: list[SetupPage] = []
    for path in discover_builtin_docs(root).get(doc_type, []):
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("setup_help: could not read %s (%s) — skipped.", path, exc)
            continue
        doc  = parse_wiki_doc(content, lenient=True)
        meta = doc.frontmatter or {}
        asks = meta.get("asks") or []
        pages.append(SetupPage(
            name        = path.stem,
            title       = str(meta.get("title") or path.stem),
            description = str(meta.get("description") or ""),
            body        = doc.body.strip(),
            content     = content,
            asks        = tuple(str(a) for a in asks if isinstance(a, str)),
            doc_type    = doc_type,
        ))
    return pages


def rank_pages(query: str, pages: list[SetupPage]) -> list[tuple[float, SetupPage]]:
    """Pages by BM25 relevance to ``query``, best first. A query naming a page
    exactly ("setup-api-keys") puts that page first."""
    if not pages:
        return []
    wanted = query.strip().lower()
    scores = bm25.score_documents(query, [(p.name, p.content) for p in pages])
    by_name = {p.name: p for p in pages}
    ranked = sorted(
        ((scores.get(p.name, 0.0), p) for p in pages),
        key=lambda item: (-item[0], item[1].name),
    )
    if wanted in by_name:
        exact = by_name[wanted]
        ranked = [(float("inf"), exact)] + [r for r in ranked if r[1] is not exact]
    return ranked


def _command_query(instruction: str, command: str) -> str | None:
    stripped = instruction.strip()
    lowered  = stripped.lower()
    if lowered == command:
        return ""
    if lowered.startswith(command + " "):
        return stripped[len(command):].strip()
    return None


def help_query(instruction: str) -> str | None:
    """The text after a leading "/help", or None if the instruction isn't
    a /help command. "" means a bare "/help"."""
    return _command_query(instruction, HELP_COMMAND)


def docs_query(instruction: str) -> str | None:
    """The text after a leading "/docs", or None; "" means a bare "/docs"."""
    return _command_query(instruction, DOCS_COMMAND)


def is_doc_command(instruction: str) -> bool:
    """A /help or /docs command (planner Priority 0, answered with no model)."""
    return help_query(instruction) is not None or docs_query(instruction) is not None


def answer_command(instruction: str) -> HelpAnswer | None:
    """The reply to a /help or /docs command; None for anything else."""
    query = help_query(instruction)
    if query is not None:
        return answer_help(query)
    query = docs_query(instruction)
    if query is not None:
        return answer_docs(query)
    return None


def _command(page: SetupPage) -> str:
    return f"`{page.command} {page.name}`"


def _render_links(body: str, pages: list[SetupPage]) -> str:
    """[[page]] → the command that opens it (/help for a setup page, /docs for
    an architecture page); a link to any other page → its name as plain text."""
    by_name = {p.name: p for p in pages}

    def repl(m: re.Match[str]) -> str:
        page = by_name.get(m.group(1))
        return _command(page) if page else m.group(1)

    return _LINK_RE.sub(repl, body)


def _linkable(pages: list[SetupPage]) -> list[SetupPage]:
    """``pages`` plus the other doc set, so links across the sets work."""
    doc_types = {p.doc_type for p in pages}
    other = load_app_pages() if SETUP_DOC_TYPE in doc_types else load_setup_pages()
    return pages + [p for p in other if p.doc_type not in doc_types]


def _page_list(pages: list[SetupPage]) -> str:
    setup   = [p for p in pages if not p.is_troubleshooting]
    trouble = [p for p in pages if p.is_troubleshooting]
    parts: list[str] = []
    for heading, group in (("Setting up", setup), ("Fixing problems", trouble)):
        if group:
            parts.append(f"**{heading}**\n" + "\n".join(
                f"- {p.title}: {_command(p)}" for p in group
            ))
    return "\n\n".join(parts)


_HEADING_RE = re.compile(r"^(#{1,5}) ", re.MULTILINE)


def _show_page(page: SetupPage, alternatives: list[SetupPage], pages: list[SetupPage]) -> str:
    # The page title is the reply's "##" heading, so the page's own headings
    # move down one level.
    body = _HEADING_RE.sub(
        lambda m: "#" + m.group(1) + " ", _render_links(page.body, _linkable(pages)),
    )
    text = f"## {page.title}\n\n{body}"
    if alternatives:
        text += "\n\n---\n\n**Other pages that may help:**\n" + "\n".join(
            f"- {p.title}: {_command(p)}" for p in alternatives
        )
    return text


def answer_help(query: str, pages: list[SetupPage] | None = None) -> HelpAnswer:
    """The reply to "/help" (query "") or "/help <query>"."""
    pages = pages if pages is not None else load_setup_pages()
    if not pages:
        return HelpAnswer(
            answer  = "Localist's setup guide isn't available in this installation.",
            pages   = [],
            matched = False,
        )
    if not query:
        return HelpAnswer(
            answer = (
                "**Localist setup guide.** These pages answer setup and troubleshooting "
                "questions, and work even when no AI model is running. Click a page's "
                f"command to open it, or type `{HELP_COMMAND}` followed by a question or a "
                f"page name, for example `{HELP_COMMAND} where do I put my API key`. For how "
                f"Localist works, type `{DOCS_COMMAND}`.\n\n" + _page_list(pages)
            ),
            pages   = [],
            matched = True,
        )
    ranked = rank_pages(query, pages)
    best_score, best = ranked[0]
    if best_score < MATCH_FLOOR:
        # A short topic ("/help ollama") can't reach MATCH_FLOOR under BM25,
        # but it usually names the right few pages: offer those.
        suggestions = [p for score, p in ranked if score > 0][:_SUGGESTIONS]
        if suggestions:
            return HelpAnswer(
                answer = (
                    "I couldn't pick one page for that. Did you mean one of these?\n\n"
                    + "\n".join(f"- {p.title}: {_command(p)}" for p in suggestions)
                    + f"\n\nType `{HELP_COMMAND}` on its own to see every page."
                ),
                pages   = suggestions,
                matched = False,
            )
        return HelpAnswer(
            answer = (
                "I couldn't match that to a setup page. These are all the pages; type "
                f"`{HELP_COMMAND}` and a page name to open one.\n\n" + _page_list(pages)
            ),
            pages   = [],
            matched = False,
        )
    alternatives = [p for _, p in ranked[1:1 + _ALTERNATIVES]]
    return HelpAnswer(
        answer  = _show_page(best, alternatives, pages),
        pages   = [best] + alternatives,
        matched = True,
    )


def _rank_app_pages(query: str, pages: list[SetupPage]) -> list[tuple[float, SetupPage]]:
    """rank_pages, plus MATCH_FLOOR for each query word in a page's file name.
    Architecture pages have no `asks:` examples and are long, so BM25 alone
    sends a short topic to the wrong page (2026-12-10: "planner" →
    request-flow, "how does routing work" → graph-retrieval)."""
    words = {w for w in re.findall(r"[a-z]+", query.lower()) if len(w) >= 3} - {"localist", "and", "the"}
    boosted = [
        (score + MATCH_FLOOR * len(words & set(p.name.split("-"))), p)
        for score, p in rank_pages(query, pages)
    ]
    exact = query.strip().lower()
    return sorted(
        boosted,
        key=lambda item: (item[1].name != exact, -item[0], item[1].name),
    )


def answer_docs(
    query: str,
    pages:       list[SetupPage] | None = None,
    setup_pages: list[SetupPage] | None = None,
) -> HelpAnswer:
    """The reply to "/docs" (query "") or "/docs <query>": the architecture
    pages, the same way answer_help shows the setup guide. A setup page's
    exact name ("/docs setup-api-keys") shows that page too."""
    pages = pages if pages is not None else load_app_pages()
    if not pages:
        return HelpAnswer(
            answer  = "Localist's built-in docs aren't available in this installation.",
            pages   = [],
            matched = False,
        )
    listing = "**How Localist works**\n" + "\n".join(
        f"- {p.title}: {_command(p)}" for p in pages
    )
    if not query:
        return HelpAnswer(
            answer = (
                "**Localist's built-in docs.** These pages explain how Localist works, and "
                "open even when no AI model is running. Click a page's command to open it, "
                f"or type `{DOCS_COMMAND}` followed by a question or a page name, for example "
                f"`{DOCS_COMMAND} how does routing work`. For setup and troubleshooting, "
                f"type `{HELP_COMMAND}`.\n\n" + listing
            ),
            pages   = [],
            matched = True,
        )
    wanted = query.strip().lower()
    if wanted not in {p.name for p in pages}:
        setup_pages = setup_pages if setup_pages is not None else load_setup_pages()
        if wanted in {p.name for p in setup_pages}:
            return answer_help(wanted, setup_pages)
    ranked = _rank_app_pages(query, pages)
    best_score, best = ranked[0]
    if best_score < MATCH_FLOOR:
        suggestions = [p for score, p in ranked if score > 0][:_SUGGESTIONS]
        if suggestions:
            return HelpAnswer(
                answer = (
                    "I couldn't pick one page for that. Did you mean one of these?\n\n"
                    + "\n".join(f"- {p.title}: {_command(p)}" for p in suggestions)
                    + f"\n\nType `{DOCS_COMMAND}` on its own to see every page."
                ),
                pages   = suggestions,
                matched = False,
            )
        return HelpAnswer(
            answer = (
                "I couldn't match that to a page. These are all the pages; type "
                f"`{DOCS_COMMAND}` and a page name to open one.\n\n" + listing
            ),
            pages   = [],
            matched = False,
        )
    alternatives = [p for _, p in ranked[1:1 + _ALTERNATIVES]]
    return HelpAnswer(
        answer  = _show_page(best, alternatives, pages),
        pages   = [best] + alternatives,
        matched = True,
    )


def _status_line(info: dict[str, str | None]) -> str:
    """Why no model can answer, and the fix, in one paragraph."""
    reason   = info.get("reason") or ""
    backend  = info.get("backend") or "the AI backend"
    base_url = info.get("base_url") or ""
    where    = f" at `{base_url}`" if base_url else ""
    if reason == "model_missing":
        head = f"{backend} is running, but it doesn't have the chat model Localist is set to use"
        fix  = (
            f"Download or load the model in {backend}, or pick another one in "
            "**Settings → General → Chat Model**."
        )
    elif reason in ("no_key", "auth"):
        head = "OpenRouter needs a valid API key"
        fix  = "Add or check it in **Settings → Advanced → API Keys**."
    else:
        head = f"Localist can't reach {backend}{where}"
        fix  = (
            f"Start {backend}, or choose another backend in "
            "**Settings → General → Runtime Backend**."
        )
    return (
        f"> **{head}, so no AI model can answer right now.** {fix} This reply comes "
        f"straight from Localist's setup guide. Type `{HELP_COMMAND}` any time for "
        "setup help."
    )


def answer_out_of_memory(
    info: dict[str, str | None], pages: list[SetupPage] | None = None,
) -> HelpAnswer:
    """The reply when the backend refused or stopped a request for lack of
    free memory (info: the out_of_memory diagnostics). Points at the memory
    page instead of showing it: the steps that matter are here."""
    pages = pages if pages is not None else load_setup_pages()
    page  = next((p for p in pages if p.name == _MEMORY_PAGE), None)
    answer = (
        "**Your Mac is short of free memory, so this didn't finish.** "
        f"{info.get('backend') or 'The model server'} stopped the model to keep your Mac stable. "
        "Your message is fine; rewording it won't help.\n\n"
        "- Wait a minute, then send it again.\n"
        "- Close apps you aren't using, including any other app that has a model loaded.\n"
        "- If it keeps happening, start a new conversation (long ones need more memory) or pick a "
        "smaller model in **Settings → General → Chat Model**."
    )
    if page is not None:
        answer += f"\n\nMore help: {_command(page)}"
    return HelpAnswer(answer=answer, pages=[page] if page else [], matched=page is not None)


def answer_without_model(
    question: str,
    info:     dict[str, str | None],
    pages:    list[SetupPage] | None = None,
) -> HelpAnswer:
    """The reply when no model can answer ``question`` (info: the
    runtime_unavailable diagnostics: reason, backend, base_url)."""
    pages  = pages if pages is not None else load_setup_pages()
    status = _status_line(info)
    if not pages:
        return HelpAnswer(answer=status, pages=[], matched=False)

    ranked = rank_pages(question, pages)
    best = ranked[0][1]
    matched = is_setup_question(question, pages)
    if not matched:
        default = _DEFAULT_PAGE_BY_REASON.get(info.get("reason") or "", _FALLBACK_DEFAULT_PAGE)
        by_name = {p.name: p for p in pages}
        best = by_name.get(default) or by_name.get(_FALLBACK_DEFAULT_PAGE) or ranked[0][1]
        alternatives = [
            by_name[n] for n in _DEFAULT_ALTERNATIVES if n in by_name and by_name[n] is not best
        ][:_ALTERNATIVES]
    else:
        alternatives = [p for _, p in ranked[1:1 + _ALTERNATIVES]]
    intro = "" if matched else (
        "\n\nYour question needs a model to answer, so here's how to get one working."
    )
    return HelpAnswer(
        answer  = status + intro + "\n\n" + _show_page(best, alternatives, pages),
        pages   = [best] + alternatives,
        matched = matched,
    )
