"""
Tests for the /calendar endpoints (PLAN_calendar.md, Phase 1): month,
upcoming, add, change, delete, and the 404/422/503 answers.
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from localist import calendar_store, main
from localist.memory_manager import MemoryManager


@pytest.fixture()
def client(app_state, tmp_path, monkeypatch):
    # wiki_dir: MEMORY.md is rewritten on every memory write (Phase 2), so
    # keep it in the temp folder, not the default <backend>/wiki.
    app_state.set(
        memory_manager=MemoryManager(db_path=tmp_path / "calendar_api.db"),
        wiki_dir=tmp_path,
    )
    monkeypatch.setattr(calendar_store, "today", lambda: date(2026, 12, 23))
    return TestClient(main.app)


def _add(client, **body):
    payload = {"title": "Dentist", "date": "2026-12-28", **body}
    response = client.post("/calendar", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


class TestCalendarMonth:

    def test_defaults_to_this_month(self, client):
        data = client.get("/calendar").json()
        assert data == {"month": "2026-12", "today": "2026-12-23", "entries": [], "marked_days": []}

    def test_lists_entries_and_marked_days(self, client):
        _add(client, title="A", date="2027-01-05", time="15:00")
        _add(client, title="B", date="2027-01-05")
        _add(client, title="C", date="2027-01-20")
        _add(client, title="Other month", date="2027-02-01")

        data = client.get("/calendar", params={"month": "2027-01"}).json()
        assert [e["title"] for e in data["entries"]] == ["B", "A", "C"]
        assert data["marked_days"] == ["2027-01-05", "2027-01-20"]
        assert all(e["occurs_on"] for e in data["entries"])

    def test_yearly_entry_marks_its_day_in_later_years(self, client):
        _add(client, title="Birthday", date="2020-03-04", kind="date", repeat="yearly")
        data = client.get("/calendar", params={"month": "2027-03"}).json()
        assert data["marked_days"] == ["2027-03-04"]
        assert data["entries"][0]["date"] == "2020-03-04"
        assert data["entries"][0]["occurs_on"] == "2027-03-04"

    @pytest.mark.parametrize("month", ["2027-13", "2027-1", "jan", "2027-00"])
    def test_bad_month_is_422(self, client, month):
        assert client.get("/calendar", params={"month": month}).status_code == 422


class TestCalendarUpcoming:

    def test_upcoming_from_today_skips_done(self, client):
        _add(client, title="Past", date="2026-12-22")
        _add(client, title="Soon", date="2026-12-24")
        done = _add(client, title="Done", date="2026-12-25")
        client.patch(f"/calendar/{done['id']}", json={"done": True})
        _add(client, title="Later", date="2027-01-15")

        data = client.get("/calendar/upcoming").json()
        assert (data["start"], data["end"]) == ("2026-12-23", "2026-12-30")
        assert [e["title"] for e in data["entries"]] == ["Soon"]

        data = client.get("/calendar/upcoming", params={"days": 30}).json()
        assert [e["title"] for e in data["entries"]] == ["Soon", "Later"]

    def test_days_out_of_range_is_422(self, client):
        assert client.get("/calendar/upcoming", params={"days": 400}).status_code == 422


class TestCalendarWrites:

    def test_post_saves_manual_entry(self, client):
        entry = _add(client, time="15:00", notes="bring card")
        assert entry["source"] == "manual"
        assert (entry["time"], entry["notes"], entry["done"]) == ("15:00", "bring card", False)

    @pytest.mark.parametrize("body", [
        {"title": "", "date": "2027-01-01"},
        {"title": "x", "date": "2027-02-30"},
        {"title": "x", "date": "tomorrow"},
        {"title": "x", "date": "2027-01-01", "time": "3pm"},
        {"title": "x", "date": "2027-01-01", "kind": "meeting"},
        {"title": "x", "date": "2027-01-01", "repeat": "daily"},
        {"title": "x"},
    ])
    def test_post_bad_input_is_422(self, client, body):
        assert client.post("/calendar", json=body).status_code == 422

    def test_patch_changes_fields(self, client):
        entry = _add(client, time="15:00")
        response = client.patch(f"/calendar/{entry['id']}", json={"title": "Dentist (moved)", "date": "2026-12-29"})
        assert response.status_code == 200
        data = response.json()
        assert (data["title"], data["date"], data["time"]) == ("Dentist (moved)", "2026-12-29", "15:00")

    def test_patch_null_time_clears_it(self, client):
        entry = _add(client, time="15:00")
        assert client.patch(f"/calendar/{entry['id']}", json={"time": None}).json()["time"] is None

    def test_patch_null_done_is_ignored(self, client):
        entry = _add(client)
        response = client.patch(f"/calendar/{entry['id']}", json={"done": None})
        assert response.status_code == 200
        assert response.json()["done"] is False

    def test_patch_bad_date_is_422(self, client):
        entry = _add(client)
        assert client.patch(f"/calendar/{entry['id']}", json={"date": "2027-02-30"}).status_code == 422

    def test_patch_missing_is_404(self, client):
        assert client.patch("/calendar/999", json={"title": "x"}).status_code == 404

    def test_delete_then_gone(self, client):
        entry = _add(client)
        assert client.delete(f"/calendar/{entry['id']}").json() == {"deleted": True, "id": entry["id"]}
        assert client.delete(f"/calendar/{entry['id']}").status_code == 404
        assert client.get("/calendar").json()["entries"] == []


def test_no_memory_manager_is_503(app_state):
    app_state.set(memory_manager=None)
    client = TestClient(main.app)
    assert client.get("/calendar").status_code == 503
    assert client.post("/calendar", json={"title": "x", "date": "2027-01-01"}).status_code == 503


class TestCalendarMemoryThroughApi:
    """Phase 2: the API's store writes memories, visible in /memory/episodes."""

    def test_post_writes_memory_and_delete_retracts_it(self, client):
        entry = _add(client, title="Call the dentist", date="2099-01-08", time="15:00")
        assert entry["episode_id"] is not None

        active = client.get("/memory/episodes", params={"status": "active", "episode_type": "reminder"}).json()
        assert [e["id"] for e in active["episodes"]] == [entry["episode_id"]]
        item = active["episodes"][0]
        assert item["content"] == "Reminder: Call the dentist on Thursday, January 8, 2099 at 3:00 PM."
        assert item["expires_at"] is not None

        client.delete(f"/calendar/{entry['id']}")
        retracted = client.get("/memory/episodes", params={"status": "retracted"}).json()
        assert [e["id"] for e in retracted["episodes"]] == [entry["episode_id"]]

    def test_done_moves_memory_to_expired(self, client):
        entry = _add(client, date="2099-01-08")
        client.patch(f"/calendar/{entry['id']}", json={"done": True})
        expired = client.get("/memory/episodes", params={"status": "expired"}).json()
        assert [(e["id"], e["status"]) for e in expired["episodes"]] == [(entry["episode_id"], "expired")]
        assert client.get("/memory/episodes", params={"status": "active"}).json()["episodes"] == []


class TestDonePerOccurrenceApi:
    """Part 2, Phase R1: ticking a repeating entry ticks one occurrence."""

    def test_tick_one_year_of_a_birthday(self, client):
        birthday = _add(client, title="Birthday", date="2020-03-04", kind="date", repeat="yearly")
        response = client.patch(f"/calendar/{birthday['id']}",
                                json={"done": True, "occurs_on": "2026-03-04"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["done"], body["occurs_on"]) == (True, "2026-03-04")

        this_year = client.get("/calendar", params={"month": "2026-03"}).json()["entries"]
        next_year = client.get("/calendar", params={"month": "2027-03"}).json()["entries"]
        assert [e["done"] for e in this_year] == [True]
        assert [e["done"] for e in next_year] == [False]

    def test_repeating_tick_without_occurs_on_is_422(self, client):
        birthday = _add(client, title="Birthday", date="2020-03-04", repeat="yearly")
        response = client.patch(f"/calendar/{birthday['id']}", json={"done": True})
        assert response.status_code == 422
        assert "occurs_on" in response.json()["detail"]

    def test_repeating_tick_on_a_wrong_day_is_422(self, client):
        birthday = _add(client, title="Birthday", date="2020-03-04", repeat="yearly")
        response = client.patch(f"/calendar/{birthday['id']}",
                                json={"done": True, "occurs_on": "2026-03-05"})
        assert response.status_code == 422

    def test_one_off_with_its_own_date(self, client):
        entry = _add(client)
        response = client.patch(f"/calendar/{entry['id']}",
                                json={"done": True, "occurs_on": entry["date"]})
        assert response.status_code == 200 and response.json()["done"] is True

    def test_one_off_with_another_date_is_422(self, client):
        entry = _add(client)
        response = client.patch(f"/calendar/{entry['id']}",
                                json={"done": True, "occurs_on": "2027-01-01"})
        assert response.status_code == 422

    def test_upcoming_drops_only_the_ticked_occurrence(self, client):
        birthday = _add(client, title="Birthday", date="2020-12-24", repeat="yearly")
        client.patch(f"/calendar/{birthday['id']}", json={"done": True, "occurs_on": "2026-12-24"})
        upcoming = client.get("/calendar/upcoming", params={"days": 366}).json()["entries"]
        assert [e["occurs_on"] for e in upcoming] == ["2027-12-24"]


class TestWeeklyMonthlyApi:
    """Part 2, Phase R2."""

    def test_weekly_entry_marks_each_week(self, client):
        post = _add(client, title="Write a LinkedIn post", date="2026-12-28", time="09:00", repeat="weekly")
        assert post["repeat"] == "weekly"
        data = client.get("/calendar", params={"month": "2027-01"}).json()
        assert data["marked_days"] == ["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"]

    def test_monthly_entry_on_a_month_end(self, client):
        _add(client, title="Pay rent", date="2027-01-31", repeat="monthly")
        data = client.get("/calendar", params={"month": "2027-02"}).json()
        assert data["marked_days"] == ["2027-02-28"]

    def test_change_repeat_to_monthly(self, client):
        entry = _add(client, title="Pay my Claude Code subscription", date="2026-12-23")
        response = client.patch(f"/calendar/{entry['id']}", json={"repeat": "monthly"})
        assert response.status_code == 200 and response.json()["repeat"] == "monthly"
        upcoming = client.get("/calendar/upcoming", params={"days": 62}).json()["entries"]
        assert [e["occurs_on"] for e in upcoming] == ["2026-12-23", "2027-01-23", "2027-02-23"]

    def test_tick_one_week(self, client):
        post = _add(client, title="Write a LinkedIn post", date="2026-12-28", repeat="weekly")
        response = client.patch(f"/calendar/{post['id']}", json={"done": True, "occurs_on": "2027-01-04"})
        assert response.status_code == 200 and response.json()["done"] is True
        entries = client.get("/calendar", params={"month": "2027-01"}).json()["entries"]
        assert [e["done"] for e in entries] == [True, False, False, False]
