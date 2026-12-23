"""
Tests for the calendar in chat (PLAN_calendar.md, Phase 3):
  - calendar_chat: wording gates, titles, list ranges, the model fallback's
    checks, the code-built replies
  - Planner: Priority 2-calendar (before P2) and "/calendar" at Priority 0,
    the LOCALIST_CALENDAR_ENABLED flag, and the clashes with memory recall,
    memory commands and web search
  - ControllerAgent: a calendar plan saves the entry and its memory, replies
    without inference, runs no memory hooks, and reports what changed
  - Part 2, Phase R3: weekly and monthly repeats from chat, NO_DAILY /
    NO_INTERVAL, repeat tags in lists
"""

import json
import sqlite3
from datetime import date, time
from unittest.mock import patch

import pytest

from localist import calendar_store
from localist.calendar_chat import (
    NEED_DATE, NEED_TITLE, NO_DAILY, NO_INTERVAL, CalendarIntent, clean_title, detect, draft_from_model,
    draft_from_text, handle, list_range,
)
from localist.calendar_store import CalendarStore
from localist.controller_agent import ControllerAgent
from localist.memory_manager import EpisodicMemoryWriter, MemoryManager
from localist.planner import Planner
from tests.support import make_conv_agent, make_runtime

WED = date(2026, 12, 23)


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    monkeypatch.setattr(calendar_store, "today", lambda: WED)


# ---------------------------------------------------------------------------
# Wording gates
# ---------------------------------------------------------------------------

SAVES = [
    "remind me to call the dentist on Friday at 3pm",
    "Can you remind me to call my mom tomorrow?",
    "save the date: Sam's birthday is March 4",
    "add the team lunch to my calendar for tomorrow at noon",
    "put dinner with Alex on my calendar next Saturday at 7pm",
    "set a reminder for tomorrow at 9am to take the bins out",
    "don't let me forget to renew my passport on March 4 every year",
    "remind me about the conference the week after Thanksgiving",
    "remind me to search for flights tomorrow",
    "Hey, please remind me to pay rent on the 1st, thanks!",
    "remind me that the plumber comes Monday morning",
    "mark Jan 9 on my calendar for the school play",
    "create a reminder to stretch tomorrow",
]

NOT_CALENDAR = [
    "remind me what we planned for this",
    "remind me about what we discussed yesterday",
    "remind me who the contractor was",
    "remind me how the backup works",
    "how do I set a reminder?",
    "can I add things to my calendar?",
    "what's the calendar for 2027 holidays",
    "what's the latest news on the Mars mission",
    "tell me about the history of calendars",
    "what is a reminder in iOS",
    "my schedule is busy",
]


@pytest.mark.parametrize("text", SAVES)
def test_save_wording(text):
    assert detect(text.lower(), WED) == CalendarIntent("save", None)


@pytest.mark.parametrize("text", NOT_CALENDAR)
def test_not_calendar_wording(text):
    assert detect(text.lower(), WED) is None


@pytest.mark.parametrize("text, expected", [
    ("remember that my dentist appointment is Jan 5", "save"),
    ("I want you to remember I'm participating in a Claude Impact Lab on August 6th.", "save"),
    ("Don't forget I have a dentist appointment next Tuesday.", "save"),
    ("make a note that my flight is on the 10th", "save"),
    ("keep in mind the office is closed tomorrow", "save"),
    ("remember that I prefer tea", None),
    ("remember that we decided on Jan 5 to use Postgres", None),
    ("remember that the launch was on December 1", None),
    ("remember that I met Sam yesterday", None),
    ("remember that my coffee order is a flat white in the morning", None),
])
def test_memory_phrases_need_a_future_date(text, expected):
    intent = detect(text.lower(), WED, memory_signal=True)
    assert (intent.action if intent else None) == expected


def test_memory_date_alone_without_memory_signal_is_not_a_save():
    assert detect("my dentist appointment is jan 5", WED) is None


@pytest.mark.parametrize("text, rng", [
    ("what's on my calendar this week?", "week"),
    ("What's on my calendar?", "default"),
    ("any reminders tomorrow?", "tomorrow"),
    ("what reminders do I have", "default"),
    ("do I have anything on my calendar today", "today"),
    ("what do I have on my schedule next week", "next_week"),
    ("show my calendar for this month", "month"),
    ("what's on my agenda on Jan 5", "day"),
    ("list my upcoming reminders", "default"),
    ("/calendar", "default"),
    ("/calendar today", "today"),
    ("/calendar week", "week"),
    ("/calendar next week", "next_week"),
    ("/calendar month", "month"),
    ("/calendar jan 5", "day"),
])
def test_list_wording_and_range(text, rng):
    assert detect(text.lower(), WED) == CalendarIntent("list", rng)


@pytest.mark.parametrize("text, start, end", [
    ("what's on my calendar today", WED, WED),
    ("any reminders tomorrow", date(2026, 12, 24), date(2026, 12, 24)),
    ("my calendar this week", WED, date(2026, 12, 26)),
    ("my calendar next week", date(2026, 12, 27), date(2027, 1, 2)),
    ("my calendar this month", WED, date(2026, 12, 31)),
    ("anything on my calendar on Jan 5", date(2027, 1, 5), date(2027, 1, 5)),
    ("/calendar", WED, date(2026, 12, 29)),
])
def test_list_range(text, start, end):
    assert list_range(text, WED)[:2] == (start, end)


def test_next_week_from_sunday_is_the_following_week():
    sunday = date(2027, 1, 3)
    assert list_range("next week", sunday)[:2] == (date(2027, 1, 10), date(2027, 1, 16))


# ---------------------------------------------------------------------------
# Drafts and titles
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, title, on, at, kind, repeat", [
    ("remind me to call the dentist on Friday at 3pm", "Call the dentist", date(2026, 12, 25), time(15, 0), "reminder", "none"),
    ("Can you remind me to call my mom tomorrow?", "Call my mom", date(2026, 12, 24), None, "reminder", "none"),
    ("save the date: Sam's birthday is March 4", "Sam's birthday", date(2027, 3, 4), None, "date", "yearly"),
    ("save the date for the Smith wedding on June 5", "The Smith wedding", date(2027, 6, 5), None, "date", "none"),
    ("add the team lunch to my calendar for tomorrow at noon", "Team lunch", date(2026, 12, 24), time(12, 0), "reminder", "none"),
    ("put dinner with Alex on my calendar next Saturday at 7pm", "Dinner with Alex", date(2027, 1, 2), time(19, 0), "reminder", "none"),
    ("set a reminder for tomorrow at 9am to take the bins out", "Take the bins out", date(2026, 12, 24), time(9, 0), "reminder", "none"),
    ("don't let me forget to renew my passport on March 4 every year", "Renew my passport", date(2027, 3, 4), None, "reminder", "yearly"),
    ("remember that my dentist appointment is Jan 5", "My dentist appointment", date(2027, 1, 5), None, "reminder", "none"),
    ("Hey, please remind me to pay rent on the 1st, thanks!", "Pay rent", date(2027, 1, 1), None, "reminder", "none"),
    ("I want you to remember I'm participating in a Claude Impact Lab on August 6th.",
     "I'm participating in a Claude Impact Lab", date(2027, 8, 6), None, "reminder", "none"),
    ("remind me about Mum's anniversary on 12 May", "Mum's anniversary", date(2027, 5, 12), None, "date", "yearly"),
])
def test_draft_from_text(text, title, on, at, kind, repeat):
    draft = draft_from_text(text, WED)
    assert (draft.title, draft.date, draft.time, draft.kind, draft.repeat) == (title, on, at, kind, repeat)


def test_draft_without_date():
    draft = draft_from_text("remind me about the conference the week after Thanksgiving", WED)
    assert draft.date is None
    assert draft.title == "The conference the week after Thanksgiving"


@pytest.mark.parametrize("text", ["set a reminder for tomorrow", "remind me tomorrow", "remind me", "Remind me to"])
def test_empty_title(text):
    assert draft_from_text(text, WED).title == ""


def test_clean_title_keeps_words_that_only_look_like_save_phrases():
    assert clean_title("remind me to remember the milk") == "Remember the milk"
    assert clean_title("remind me tomorrows plan") == "Tomorrows plan"


# ---------------------------------------------------------------------------
# Model fallback checks
# ---------------------------------------------------------------------------

def _infer(answer):
    def infer(**kwargs):
        infer.calls.append(kwargs)
        return answer
    infer.calls = []
    return infer


def test_model_fallback_accepted():
    infer = _infer('Sure: {"title": "the conference", "date": "2027-11-29", "time": "09:30"}')
    draft = draft_from_model("remind me about the conference the week after Thanksgiving", WED, infer)
    assert (draft.title, draft.date, draft.time) == ("The conference", date(2027, 11, 29), time(9, 30))
    assert "2026-12-23" in infer.calls[0]["prompt"]
    assert infer.calls[0]["temperature"] == 0.0


@pytest.mark.parametrize("answer", [
    "I don't know",
    '{"title": "x", "date": null, "time": null}',
    '{"title": "x", "date": "2032-01-01", "time": null}',     # more than five years on
    '{"title": "x", "date": "2027-02-30", "time": null}',
    '{"title": "x", "date": "next friday", "time": null}',
    '["2027-01-01"]',
    "{not json}",
])
def test_model_fallback_rejected(answer):
    assert draft_from_model("x", WED, _infer(answer)) is None


def test_model_fallback_past_date_rolls_to_next_year():
    # Live 2026-12-23: "the week after Thanksgiving" came back as 2026-12-02.
    draft = draft_from_model("remind me about the conference the week after Thanksgiving", WED,
                             _infer('{"title": "the conference", "date": "2026-12-02", "time": null}'))
    assert draft.date == date(2027, 12, 2)


def test_model_fallback_past_date_with_a_named_year_is_rejected():
    assert draft_from_model("remind me about the 2026 reunion", WED,
                            _infer('{"title": "reunion", "date": "2026-12-02", "time": null}')) is None


def test_model_fallback_more_than_a_year_back_is_rejected():
    assert draft_from_model("x", WED, _infer('{"title": "x", "date": "2025-06-01", "time": null}')) is None


def test_model_fallback_yesterday_is_allowed_and_bad_time_dropped():
    draft = draft_from_model("x", WED, _infer('{"title": "x", "date": "2026-12-22", "time": "25:00"}'))
    assert draft.date == date(2026, 12, 22) and draft.time is None


def test_model_fallback_call_failure_is_none():
    def boom(**kwargs):
        raise RuntimeError("model down")
    assert draft_from_model("x", WED, boom) is None


# ---------------------------------------------------------------------------
# handle(): replies
# ---------------------------------------------------------------------------

@pytest.fixture()
def store(tmp_path):
    path = tmp_path / "cal.db"
    MemoryManager(db_path=path)
    return CalendarStore(path, memory_writer=EpisodicMemoryWriter(path))


def test_handle_save_reads_the_date_without_the_model(store):
    infer = _infer("should not be called")
    reply = handle("remind me to call the dentist on Friday at 3pm", CalendarIntent("save", None),
                   store, WED, task_id="t-1", infer=infer)
    assert infer.calls == []
    assert reply.action == "saved" and reply.changed and not reply.used_model
    assert reply.answer == "Saved to your calendar: **Call the dentist**, Friday, December 25, 2026 at 3:00 PM."
    assert (reply.entry.source, reply.entry.task_id) == ("chat", "t-1")
    assert reply.entry.episode_id is not None
    meta = reply.metadata()
    assert meta["entry"]["id"] == reply.entry.id and meta["changed"] is True


def test_handle_save_yearly_reply(store):
    reply = handle("save the date: Sam's birthday is March 4", CalendarIntent("save", None), store, WED)
    assert reply.answer == ("Saved to your calendar: **Sam's birthday**, Thursday, March 4, 2027, "
                            "repeating every year.")


def test_handle_save_past_date_warns(store):
    reply = handle("remind me to file the receipt yesterday", CalendarIntent("save", None), store, WED)
    assert reply.action == "saved"
    assert "already passed" in reply.answer


def test_handle_save_uses_model_when_no_date(store):
    infer = _infer('{"title": "the conference", "date": "2027-11-29", "time": null}')
    reply = handle("remind me about the conference the week after Thanksgiving",
                   CalendarIntent("save", None), store, WED, infer=infer)
    assert len(infer.calls) == 1
    assert reply.action == "saved" and reply.used_model
    assert reply.entry.title == "The conference" and reply.entry.date == "2027-11-29"


def test_handle_save_asks_for_date_and_saves_nothing(store):
    reply = handle("remind me about the conference the week after Thanksgiving",
                   CalendarIntent("save", None), store, WED, infer=_infer("no idea"))
    assert (reply.action, reply.answer, reply.changed, reply.entry) == ("need_date", NEED_DATE, False, None)
    assert store.entries_in_range(date(2026, 1, 1), date(2030, 1, 1)) == []


def test_handle_save_with_no_model_asks_for_date(store):
    reply = handle("remind me about the conference sometime", CalendarIntent("save", None), store, WED, infer=None)
    assert reply.action == "need_date" and not reply.used_model


def test_handle_save_asks_for_title(store):
    reply = handle("set a reminder for tomorrow", CalendarIntent("save", None), store, WED)
    assert (reply.action, reply.answer) == ("need_title", NEED_TITLE)


def test_handle_list(store):
    store.save_entry("Call the dentist", "2026-12-25", "15:00")
    store.save_entry("Sam's birthday", "2020-12-24", kind="date", repeat="yearly")
    done = store.save_entry("Buy stamps", "2026-12-24")
    store.update_entry(done.id, done=True)
    store.save_entry("Too late", "2027-01-15")

    reply = handle("what's on my calendar this week", CalendarIntent("list", "week"), store, WED)
    assert reply.action == "listed" and not reply.changed
    assert reply.answer == (
        "Your calendar for this week (Wednesday, December 23, 2026 to Saturday, December 26, 2026):\n\n"
        "- **Thu, Dec 24**: Sam's birthday (every year)\n"
        "- **Thu, Dec 24**: Buy stamps (done)\n"
        "- **Fri, Dec 25** · 3:00 PM: Call the dentist"
    )
    assert reply.metadata()["range"] == ["2026-12-23", "2026-12-26"]
    assert len(reply.metadata()["entries"]) == 3


def test_handle_list_marks_only_the_ticked_year_done(store):
    """Part 2, Phase R1: done is per occurrence for a yearly entry."""
    birthday = store.save_entry("Sam's birthday", "2020-12-24", kind="date", repeat="yearly")
    store.update_entry(birthday.id, done=True, occurs_on="2025-12-24")
    reply = handle("what's on my calendar this week", CalendarIntent("list", "week"), store, WED)
    assert "- **Thu, Dec 24**: Sam's birthday (every year)" in reply.answer
    assert "(done)" not in reply.answer


def test_handle_list_empty(store):
    reply = handle("/calendar today", CalendarIntent("list", "today"), store, WED)
    assert reply.answer == "Nothing on your calendar for today (Wednesday, December 23, 2026)."


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------

@pytest.fixture()
def planner():
    return Planner(runtime=make_runtime())


@pytest.mark.parametrize("text", SAVES)
def test_planner_routes_saves_before_everything_else(planner, text):
    plan = planner.route(text, context={})
    assert plan.calendar_action == "save"
    assert plan.priority == 2
    assert plan.write_episode is False
    assert plan.tools_to_call == []


@pytest.mark.parametrize("text", [
    "remember that my dentist appointment is Jan 5",
    "I want you to remember I'm participating in a Claude Impact Lab on August 6th.",
    "Don't forget I have a dentist appointment next Tuesday.",
    "make a note that my flight is on the 10th",
])
def test_planner_dated_memory_commands_go_to_calendar(planner, text):
    plan = planner.route(text, context={})
    assert plan.calendar_action == "save"
    assert plan.write_episode is False


@pytest.mark.parametrize("text", [
    "remember that I prefer tea",
    "remember that we decided on Jan 5 to use Postgres",
    "keep in mind I like short answers",
])
def test_planner_undated_memory_commands_stay_p2(planner, text):
    plan = planner.route(text, context={})
    assert plan.calendar_action is None
    assert plan.write_episode is True and plan.priority == 2


def test_planner_recall_question_is_not_calendar(planner):
    plan = planner.route("remind me what we planned for this", context={})
    assert plan.calendar_action is None


def test_planner_search_with_reminder_wording_is_calendar_not_web(planner):
    plan = planner.route("remind me to search for the latest flights tomorrow", context={})
    assert plan.calendar_action == "save"
    assert "web_search" not in plan.tools_to_call


@pytest.mark.parametrize("text", NOT_CALENDAR)
def test_planner_leaves_other_requests_alone(planner, text):
    assert planner.route(text, context={}).calendar_action is None


@pytest.mark.parametrize("text, rng", [
    ("what's on my calendar this week?", "week"),
    ("any reminders tomorrow?", "tomorrow"),
])
def test_planner_list(planner, text, rng):
    plan = planner.route(text, context={})
    assert (plan.calendar_action, plan.calendar_range, plan.priority) == ("list", rng, 2)


@pytest.mark.parametrize("text, rng", [("/calendar", "default"), ("/calendar Month", "month")])
def test_planner_slash_calendar_is_priority_0(planner, text, rng):
    plan = planner.route(text, context={})
    assert (plan.calendar_action, plan.calendar_range, plan.priority, plan.tool_signal_source) == (
        "list", rng, 0, "slash_command")


def test_planner_flag_off(planner, monkeypatch):
    monkeypatch.setenv("LOCALIST_CALENDAR_ENABLED", "false")
    assert planner.route("remind me to call mom tomorrow", context={}).calendar_action is None
    assert planner.route("what's on my calendar?", context={}).calendar_action is None
    # The memory command goes back to P2.
    plan = planner.route("remember that my dentist appointment is Jan 5", context={})
    assert plan.write_episode is True
    # "/calendar" ignores the flag.
    assert planner.route("/calendar", context={}).calendar_action == "list"


def test_preview_route_sees_calendar(planner):
    plan = planner.preview_route("remind me to call mom tomorrow", {})
    assert plan is not None and plan.calendar_action == "save"


# ---------------------------------------------------------------------------
# ControllerAgent
# ---------------------------------------------------------------------------

@pytest.fixture()
def controller(tmp_path):
    mm = MemoryManager(db_path=tmp_path / "ctrl.db")
    runtime = make_runtime(infer_return="unused")
    ctrl = ControllerAgent(runtime=runtime, agents=[make_conv_agent()], memory_manager=mm, wiki_dir=tmp_path)
    return ctrl, runtime, mm, tmp_path


def _episodes(db_path):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM episodes ORDER BY id").fetchall()
    finally:
        conn.close()


def test_controller_saves_without_inference_or_memory_hooks(controller):
    ctrl, runtime, mm, tmp_path = controller
    with patch("localist.controller_agent.process_implicit_extraction") as implicit, \
         patch("localist.controller_agent.process_explicit_signal") as explicit:
        result = ctrl.handle_task({"instruction": "remind me to call the dentist on Friday at 3pm"})

    assert result["status"] == "complete"
    assert result["answer"] == "Saved to your calendar: **Call the dentist**, Friday, December 25, 2026 at 3:00 PM."
    runtime.infer.assert_not_called()
    implicit.assert_not_called()
    explicit.assert_not_called()

    meta = result["metadata"]
    assert (meta["agent"], meta["route"], meta["priority"]) == ("calendar", "calendar_save", 2)
    cal = meta["calendar"]
    assert cal["action"] == "saved" and cal["changed"] is True
    entry = CalendarStore(mm._db_path).get_entry(cal["entry"]["id"])
    assert (entry.title, entry.source, entry.task_id) == ("Call the dentist", "chat", result["task_id"])

    rows = _episodes(mm._db_path)
    assert [(r["episode_type"], r["subject"], r["status"]) for r in rows] == [
        ("reminder", f"calendar:{entry.id}", "active")]
    assert "Call the dentist" in (tmp_path / "MEMORY.md").read_text()


def test_controller_dated_remember_writes_one_reminder_memory_only(controller):
    ctrl, runtime, mm, _ = controller
    result = ctrl.handle_task({"instruction": "remember that my dentist appointment is Jan 5"})
    assert result["metadata"]["calendar"]["action"] == "saved"
    assert [r["episode_type"] for r in _episodes(mm._db_path)] == ["reminder"]
    runtime.infer.assert_not_called()


def test_controller_model_fallback(controller):
    ctrl, runtime, mm, _ = controller
    runtime.infer.return_value = json.dumps({"title": "the conference", "date": "2027-11-29", "time": None})
    result = ctrl.handle_task({"instruction": "remind me about the conference the week after Thanksgiving"})
    assert runtime.infer.call_count == 1
    assert result["metadata"]["calendar"]["used_model"] is True
    assert result["metadata"]["calendar"]["entry"]["date"] == "2027-11-29"


def test_controller_asks_for_date(controller):
    ctrl, runtime, mm, _ = controller
    runtime.infer.return_value = "no idea"
    result = ctrl.handle_task({"instruction": "remind me about the conference the week after Thanksgiving"})
    assert result["answer"] == NEED_DATE
    assert result["metadata"]["calendar"]["changed"] is False
    assert result["metadata"]["grounded"] is False
    assert _episodes(mm._db_path) == []


def test_controller_lists(controller):
    ctrl, runtime, mm, _ = controller
    CalendarStore(mm._db_path).save_entry("Call the dentist", "2026-12-25", "15:00")
    result = ctrl.handle_task({"instruction": "/calendar week"})
    assert result["metadata"]["route"] == "calendar_list"
    assert result["metadata"]["priority"] == 0
    assert "Call the dentist" in result["answer"]
    runtime.infer.assert_not_called()


# ---------------------------------------------------------------------------
# Part 2, Phase R3: repeats from chat
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, title, on, at, repeat", [
    # The user's examples (2026-12-23), verbatim. Before R3 these saved one
    # day, titled "…every month" / "…of every month" / "Every to write a
    # LinkedIn post", or asked for a date.
    ("remind me to pay my Claude Code subscription every month",
     "Pay my Claude Code subscription", date(2026, 12, 23), None, "monthly"),
    ("remind me to pay my Claude Code subscription on the 5th of every month",
     "Pay my Claude Code subscription", date(2027, 1, 5), None, "monthly"),
    ("remind me every Monday to write a LinkedIn post",
     "Write a LinkedIn post", date(2026, 12, 28), None, "weekly"),
    ("remind me to write a LinkedIn post every week",
     "Write a LinkedIn post", date(2026, 12, 23), None, "weekly"),
    ("set a weekly reminder to call mom on Sunday at 6pm",
     "Call mom", date(2026, 12, 27), time(18, 0), "weekly"),
    ("Can you remind me monthly to pay rent?", "Pay rent", date(2026, 12, 23), None, "monthly"),
    # Adjectives stay one-off.
    ("remind me to do the monthly budget review on Friday",
     "Do the monthly budget review", date(2026, 12, 25), None, "none"),
    ("remind me to send the weekly report tomorrow",
     "Send the weekly report", date(2026, 12, 24), None, "none"),
])
def test_draft_with_repeats(text, title, on, at, repeat):
    draft = draft_from_text(text, WED)
    assert (draft.title, draft.date, draft.time, draft.repeat, draft.unsupported) == (
        title, on, at, repeat, None)


@pytest.mark.parametrize("text", [
    "set a weekly reminder to call mom",
    "create a monthly reminder to pay rent",
    "set a daily reminder to journal",
    "make a recurring reminder to stretch every Monday",
])
def test_repeat_word_before_reminder_is_a_save(text):
    assert detect(text.lower(), WED) == CalendarIntent("save", None)


@pytest.mark.parametrize("text, expected", [
    ("remember that i pay rent on the 1st of every month", "save"),
    ("remember that i write a linkedin post every monday", "save"),
    ("remember that i run every day", None),               # daily: left to P2
    ("remember that we met every monday last year", None),  # past tense
])
def test_memory_phrase_with_a_repeat(text, expected):
    intent = detect(text, WED, memory_signal=True)
    assert (intent.action if intent else None) == expected


def test_handle_weekly_save(store):
    infer = _infer("should not be called")
    reply = handle("remind me every Monday at 9am to write a LinkedIn post",
                   CalendarIntent("save", None), store, WED, infer=infer)
    assert infer.calls == []
    assert reply.answer == ("Saved to your calendar: **Write a LinkedIn post**, every Monday at "
                            "9:00 AM, starting Monday, December 28, 2026.")
    assert (reply.entry.repeat, reply.entry.date) == ("weekly", "2026-12-28")
    assert reply.metadata()["entry"]["repeat"] == "weekly"


def test_handle_monthly_save_starting_today(store):
    reply = handle("remind me to pay my Claude Code subscription every month",
                   CalendarIntent("save", None), store, WED)
    assert reply.answer == ("Saved to your calendar: **Pay my Claude Code subscription**, "
                            "monthly on the 23rd, starting today.")


def test_handle_monthly_memory_never_expires(store):
    reply = handle("remind me to pay rent on the 1st of every month", CalendarIntent("save", None), store, WED)
    episode = _episode_row(store._db_path, reply.entry.episode_id)
    assert (episode["content"], episode["expires_at"]) == ("Reminder: Pay rent, monthly on the 1st.", None)


@pytest.mark.parametrize("text, answer", [
    ("remind me to water the plants every day at 8am", NO_DAILY),
    ("set a daily reminder to journal", NO_DAILY),
    ("remind me every other Friday to submit timesheets", NO_INTERVAL),
    ("remind me on the first Monday of every month to review goals", NO_INTERVAL),
])
def test_handle_unsupported_repeat_saves_nothing_and_skips_the_model(store, text, answer):
    infer = _infer('{"title": "x", "date": "2026-12-24", "time": null}')
    reply = handle(text, CalendarIntent("save", None), store, WED, infer=infer)
    assert (reply.action, reply.answer, reply.changed, reply.entry) == (
        "unsupported_repeat", answer, False, None)
    assert infer.calls == []
    assert store.entries_in_range(date(2026, 1, 1), date(2030, 1, 1)) == []


def test_handle_list_tags_repeats(store):
    store.save_entry("Write a LinkedIn post", "2026-12-21", "09:00", repeat="weekly")
    store.save_entry("Pay rent", "2026-11-24", repeat="monthly")
    reply = handle("what's on my calendar this week", CalendarIntent("list", "week"), store, WED)
    assert reply.answer == (
        "Your calendar for this week (Wednesday, December 23, 2026 to Saturday, December 26, 2026):\n\n"
        "- **Thu, Dec 24**: Pay rent (every month)"
    )
    reply = handle("what's on my calendar next week", CalendarIntent("list", "next_week"), store, WED)
    assert "- **Mon, Dec 28** · 9:00 AM: Write a LinkedIn post (every week)" in reply.answer


def test_handle_list_marks_only_the_ticked_week_done(store):
    post = store.save_entry("Write a LinkedIn post", "2026-12-21", repeat="weekly")
    store.update_entry(post.id, done=True, occurs_on="2026-12-28")
    reply = handle("what's on my calendar", CalendarIntent("list", "default"), store,
                   date(2026, 12, 27))
    lines = [line for line in reply.answer.splitlines() if line.startswith("- ")]
    assert lines == [
        "- **Mon, Dec 28**: Write a LinkedIn post (every week) (done)",
    ]
    reply = handle("/calendar month", CalendarIntent("list", "month"), store, date(2027, 1, 1))
    assert reply.answer.count("(done)") == 0 and reply.answer.count("(every week)") == 4


@pytest.mark.parametrize("text", [
    "remind me to pay my Claude Code subscription every month",
    "remind me every Monday to write a LinkedIn post",
    "remind me to water the plants every day at 8am",
    "set a weekly reminder to call mom",
])
def test_planner_routes_repeats_to_the_calendar(planner, text):
    plan = planner.route(text, context={})
    assert (plan.calendar_action, plan.priority) == ("save", 2)


def _episode_row(db_path, episode_id):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    finally:
        conn.close()
