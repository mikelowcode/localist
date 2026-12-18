"""
README markup cleanup in github_read (PLAN_tool_fetch_targeting.md, Phase B,
2026-12-18): HTML, images and badges are removed before the 4000-char cut;
fenced code and tables are left alone.
"""

from __future__ import annotations

from localist.mcp_server.github import _clean_markdown

_OLLAMA_STYLE = """<div align="center">
  <a href="https://ollama.com">
    <img alt="ollama" width="240" src="https://github.com/ollama/ollama/assets/logo.png">
  </a>
</div>
<!-- badges -->
[![Build](https://img.shields.io/badge/build-passing.svg)](https://ci.example.com) | [![License](https://img.shields.io/badge/license-MIT.svg)](LICENSE)

# Ollama

Get up and running with large language models.&nbsp;Fast.

![screenshot](docs/screen.png)

| Model | Size |
|-------|------|
| Gemma | 12B  |
"""


class TestCleanMarkdown:

    def test_starts_with_prose(self):
        assert _clean_markdown(_OLLAMA_STYLE).startswith("# Ollama\n\nGet up and running")

    def test_images_badges_comments_and_tags_gone(self):
        out = _clean_markdown(_OLLAMA_STYLE)
        for gone in ("<img", "<div", "<a ", "shields.io", "screen.png", "<!--", "&nbsp;", "| [!["):
            assert gone not in out

    def test_table_kept(self):
        out = _clean_markdown(_OLLAMA_STYLE)
        assert "| Model | Size |\n|-------|------|\n| Gemma | 12B  |" in out

    def test_link_text_kept(self):
        assert _clean_markdown('See <a href="x">the docs</a> or [download](https://e.com).') == (
            "See the docs or [download](https://e.com)."
        )

    def test_fenced_code_untouched(self):
        text = 'Intro <b>bold</b>\n\n```html\n<img src="x.png">\n<!-- keep -->\n```\n\nEnd ![i](i.png)'
        assert _clean_markdown(text) == 'Intro bold\n\n```html\n<img src="x.png">\n<!-- keep -->\n```\n\nEnd'
