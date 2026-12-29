"""Special days: vacations and other dates that follow other rules (SPEC §3.7, §3.4).

The fixed clock starts on Saturday 2026-11-07 14:20 Europe/Berlin.
"""

from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kidsmedia.clock import FixedClock
from kidsmedia.config import Settings
from kidsmedia.rules import SPECIAL, Calendar, Decision, Rule, SpecialDay, Usage, Window, evaluate
from tests.conftest import BERLIN
from tests.test_play import Tablet, add_media, group, rule

WEEKDAYS = frozenset(range(5))
SCHOOL_NIGHTS = Rule(
    id=1,
    days=frozenset({6, 0, 1, 2, 3}),
    all_groups=True,
    lockouts=(Window.parse("19:30", "07:00"),),
)
NO_VIDEO_ON_WEEKDAYS = Rule(id=2, days=WEEKDAYS, all_groups=True, mode="block")


def at(day: int, hhmm: str) -> datetime:
    """November 2026; the 2nd is a Monday."""
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 11, day, h, m, tzinfo=BERLIN)


def calendar(*days: tuple[int, int, int]) -> Calendar:
    return Calendar(
        tuple(SpecialDay(date(2026, 11, a), date(2026, 11, b), kind) for a, b, kind in days)
    )


def ask(rules: list[Rule], now: datetime, cal: Calendar, usage: Usage | None = None) -> Decision:
    return evaluate(rules, usage or Usage(), [1], 1, None, now, calendar=cal)


# --- the pure engine -------------------------------------------------------------------


def test_the_range_includes_both_ends() -> None:
    cal = calendar((3, 4, 5))
    assert [cal.kind(date(2026, 11, d)) for d in (2, 3, 4, 5)] == [0, 5, 5, 3]


def test_the_first_special_day_that_matches_decides() -> None:
    cal = calendar((4, 4, 6), (2, 8, SPECIAL))
    assert [cal.kind(date(2026, 11, d)) for d in (3, 4, 5)] == [SPECIAL, 6, SPECIAL]


def test_vacation_like_a_saturday_lifts_the_weekday_block() -> None:
    rules = [NO_VIDEO_ON_WEEKDAYS]
    assert ask(rules, at(3, "10:00"), Calendar()).reason == "blocked_today"
    assert ask(rules, at(3, "10:00"), calendar((3, 4, 5))).allowed
    # The day before says when it opens: tomorrow, a Tuesday.
    before = ask(rules, at(2, "10:00"), calendar((3, 4, 5)))
    assert before.params["next_day"] == 1


def test_an_evening_lockout_belongs_to_the_evening_s_day_kind() -> None:
    """Mon-Wed off, like a Saturday: Sunday night still locks Monday morning, the nights of
    the vacation are free, and Thursday night locks again."""
    cal = calendar((9, 11, 5))
    rules = [SCHOOL_NIGHTS]
    assert ask(rules, at(9, "06:59"), cal).params == {"until": "07:00"}
    assert ask(rules, at(9, "07:00"), cal).allowed
    assert ask(rules, at(9, "20:00"), cal).allowed
    assert ask(rules, at(11, "23:59"), cal).allowed
    assert ask(rules, at(12, "06:00"), cal).allowed  # the night of the last day off
    assert ask(rules, at(12, "19:29"), cal).remaining_seconds == 60
    assert ask(rules, at(12, "19:30"), cal).reason == "lockout"


def test_a_public_holiday_like_a_sunday_brings_its_evening_lockout() -> None:
    friday = calendar((6, 6, 6))
    assert ask([SCHOOL_NIGHTS], at(6, "20:00"), Calendar()).allowed
    assert ask([SCHOOL_NIGHTS], at(6, "20:00"), friday).reason == "lockout"
    assert ask([SCHOOL_NIGHTS], at(7, "06:59"), friday).reason == "lockout"
    assert ask([SCHOOL_NIGHTS], at(7, "07:00"), friday).allowed


def test_rules_for_special_days_replace_the_usual_ones() -> None:
    late = Rule(
        id=3,
        days=frozenset({SPECIAL}),
        all_groups=True,
        max_minutes=120,
        lockouts=(Window.parse("21:00", "08:00"),),
    )
    rules = [SCHOOL_NIGHTS, NO_VIDEO_ON_WEEKDAYS, late]
    cal = calendar((3, 4, SPECIAL))
    d = ask(rules, at(3, "20:00"), cal, Usage(seconds={1: 90 * 60}))
    assert (d.allowed, d.minutes_left, d.remaining_seconds) == (True, 30, 30 * 60)
    assert ask(rules, at(3, "21:00"), cal).params == {"until": "08:00"}
    # Without a special day the rule never applies.
    assert ask([late], at(3, "22:00"), Calendar(), Usage(seconds={1: 9e9})).allowed


def test_a_block_tomorrow_counts_down_to_midnight_only_if_it_applies() -> None:
    rules = [NO_VIDEO_ON_WEEKDAYS]
    sunday = at(8, "23:50")
    assert ask(rules, sunday, Calendar()).remaining_seconds == 600
    assert ask(rules, sunday, calendar((9, 9, 5))).remaining_seconds is None
    # And the other way round: a Saturday that follows Monday's rules.
    assert ask(rules, at(6, "12:00"), calendar((6, 6, 5))).remaining_seconds is None
    assert ask(rules, at(6, "23:50"), calendar((6, 6, 5), (7, 7, 0))).remaining_seconds == 600


# --- API -------------------------------------------------------------------------------


def special(admin: TestClient, start: str, end: str, acts_as: int, name: str = "Vacation") -> int:
    body = {"name": name, "start": start, "end": end, "acts_as": acts_as}
    r = admin.post("/api/admin/special-days", json=body)
    assert r.status_code == 201, r.text
    sid: int = r.json()["id"]
    return sid


@pytest.fixture
def tablet(client: TestClient, device_token: str, clock: FixedClock) -> Tablet:
    return Tablet(client, device_token, clock)


def test_crud(admin: TestClient) -> None:
    url = "/api/admin/special-days"
    b = special(admin, "2026-12-21", "2027-01-03", 7)
    a = special(admin, "2026-11-20", "2026-11-20", 6, " Birthday ")
    assert [(d["id"], d["name"]) for d in admin.get(url).json()] == [
        (a, "Birthday"),
        (b, "Vacation"),
    ]
    changed = {"name": "Xmas", "start": "2026-12-24", "end": "2026-12-26", "acts_as": 5}
    assert admin.put(f"{url}/{b}", json=changed).json() == {"id": b, **changed}
    assert admin.delete(f"{url}/{a}").status_code == 204
    assert [d["id"] for d in admin.get(url).json()] == [b]
    assert admin.put(f"{url}/{a}", json=changed).json()["reason"] == "unknown_special_day"
    assert admin.delete(f"{url}/{a}").status_code == 404


def test_validation_and_login(admin: TestClient) -> None:
    url = "/api/admin/special-days"
    ok: dict[str, Any] = {"name": "x", "start": "2026-11-09", "end": "2026-11-09", "acts_as": 5}
    r = admin.post(url, json={**ok, "end": "2026-11-08"})
    assert (r.status_code, r.json()["reason"]) == (422, "days_off_order")
    for bad in ({"acts_as": 8}, {"acts_as": -1}, {"name": "  "}, {"start": "2026-02-30"}):
        assert admin.post(url, json={**ok, **bad}).status_code == 422
    del admin.headers["X-CSRF-Token"]
    assert admin.post(url, json=ok).status_code == 403
    admin.cookies.clear()
    assert admin.get(url).status_code == 401


def test_rules_accept_special_days(admin: TestClient) -> None:
    rule(admin, days=[7, 5])
    assert admin.get("/api/admin/rules").json()[0]["days"] == [5, 7]
    body = {"name": "r", "days": [8], "all_groups": True}
    assert admin.post("/api/admin/rules", json=body).status_code == 422


def test_play_stream_library_and_preview_follow_the_special_day(
    admin: TestClient, settings: Settings, audio_file: Path, tablet: Tablet
) -> None:
    g = group(admin, "music", "Songs")
    m = add_media(settings, audio_file, g, 600)
    rule(admin, days=[5, 6], mode="block")
    assert tablet.start(m)["reason"] == "blocked_today"
    sid = special(admin, "2026-11-07", "2026-11-07", 2)
    assert tablet.start(m)["allowed"]
    assert tablet.c.get(f"/api/media/{m}/stream", headers=tablet.h).status_code == 200
    lib = tablet.c.get("/api/library", headers=tablet.h).json()
    assert lib["groups"][0]["status"]["allowed"]
    # "Simulate" shows a day in the future too.
    preview = "/api/admin/preview?at=2026-11-08T12:00"
    assert not admin.get(preview).json()[0]["status"]["allowed"]
    special(admin, "2026-11-08", "2026-11-08", 2)
    assert admin.get(preview).json()[0]["status"]["allowed"]
    # Removed while playing: the heartbeat and the stream stop it.
    admin.delete(f"/api/admin/special-days/{sid}")
    assert tablet.play(m, 15)["reason"] == "blocked_today"
    assert tablet.c.get(f"/api/media/{m}/stream", headers=tablet.h).status_code == 403


def test_a_file_playing_past_midnight_keeps_its_special_day_s_limit(
    admin: TestClient, settings: Settings, audio_file: Path, tablet: Tablet, clock: FixedClock
) -> None:
    g = group(admin, "video", "Cartoons")
    m = add_media(settings, audio_file, g, 7200)
    rule(admin, days=[7], max_minutes=30)
    rule(admin, days=[6], max_minutes=60)
    special(admin, "2026-11-07", "2026-11-07", 7)
    clock.set(at(7, "23:50"))
    assert tablet.start(m)["remaining_seconds"] == 30 * 60
    assert tablet.play(m, 15 * 60)["remaining_seconds"] == 15 * 60  # Sunday 00:05


def test_the_shorter_then_the_newer_special_day_wins(admin: TestClient) -> None:
    group(admin, "music", "Songs")
    rule(admin, days=[0], mode="block")

    def allowed() -> bool:
        ok: bool = admin.get("/api/admin/preview").json()[0]["status"]["allowed"]
        return ok

    special(admin, "2026-11-07", "2026-11-07", 0, "Short")
    special(admin, "2026-11-01", "2026-11-30", 5, "Long")
    assert not allowed()
    special(admin, "2026-11-07", "2026-11-07", 5, "Newer")
    assert allowed()


def test_the_offline_snapshot_carries_the_special_days(
    admin: TestClient, tablet: Tablet, clock: FixedClock
) -> None:
    def days() -> list[dict[str, Any]]:
        body = tablet.c.get("/api/offline/snapshot", headers=tablet.h).json()
        out: list[dict[str, Any]] = body["special_days"]
        return out

    assert days() == []
    special(admin, "2026-11-01", "2026-11-05", 5)  # over
    special(admin, "2026-11-06", "2026-11-20", 7)
    special(admin, "2026-11-06", "2026-11-06", 6)  # yesterday: its night still matters
    assert days() == [
        {"start": "2026-11-06", "end": "2026-11-06", "acts_as": 6},
        {"start": "2026-11-06", "end": "2026-11-20", "acts_as": 7},
    ]
    clock.advance(days=1)
    assert [d["acts_as"] for d in days()] == [7]


def test_star_swaps_follow_the_special_day(admin: TestClient, tablet: Tablet) -> None:
    rid = rule(admin, days=[7], max_items=1)
    r = admin.post("/api/admin/rewards/swaps", json={"stars": 1, "rule_id": rid, "extra_items": 1})
    assert r.status_code in (200, 201), r.text

    def swaps() -> int:
        return len(tablet.c.get("/api/rewards", headers=tablet.h).json()["swaps"])

    assert swaps() == 0
    special(admin, "2026-11-07", "2026-11-07", 7)
    assert swaps() == 1
