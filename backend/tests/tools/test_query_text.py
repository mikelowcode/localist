"""
Shared search-text cleanup (PLAN_tool_fetch_targeting.md, Phase A,
2026-12-18): localist.query_text.strip_request_framing / quoted_title.
"""

from __future__ import annotations

import pytest

from localist.query_text import quoted_title, strip_request_framing


class TestStripRequestFraming:

    @pytest.mark.parametrize("text, expected", [
        ("Find me the Skillworld", "Skillworld"),
        ("I want you to get live top headlines in the US right now.", "live top headlines in the US"),
        ("can you look up the FastAPI docs", "FastAPI docs"),
        ("tell me more about rust today?", "rust"),
        ("Yes please, can you find me the latest on Zig", "latest on Zig"),
        ("Is there a fix for CVE-2026-1234", "fix for CVE-2026-1234"),
        ("who is Sam Altman", "Sam Altman"),
        ("/research quantum dots", "quantum dots"),
        ("right now?", ""),
    ])
    def test_strips(self, text, expected):
        assert strip_request_framing(text) == expected

    @pytest.mark.parametrize("text", [
        "Open models are catching up",
        "Read the Docs outage",
        "Reading list app",
        "Showcase of open models",
        "Thenable promises",
        "Live Aid anniversary",
    ])
    def test_subjects_left_alone(self, text):
        assert strip_request_framing(text) == text


class TestQuotedTitle:

    def test_straight_quotes(self):
        assert quoted_title('Tell me more about this story: "Introducing MiniMax M4"') == "Introducing MiniMax M4"

    def test_curly_quotes_and_trailing_punctuation(self):
        assert quoted_title("story: “How Far Behind Are Open-Weight Models?”") == "How Far Behind Are Open-Weight Models"

    def test_short_quote_ignored(self):
        assert quoted_title('what does "LLM" mean') is None
