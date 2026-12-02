""" "Allow now": a quick boost that lifts the rules for a while (SPEC §3.6, §3.4).

The fixed clock starts on Saturday 2026-11-07 14:20 Europe/Berlin.
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from kidsmedia.clock import FixedClock
from kidsmedia.config import Settings
from kidsmedia.db import gem_ledger, make_engine, plays
from kidsmedia.rules import Boost, Rule, Usage, Window, evaluate, with_boost
from tests.conftest import BERLIN
from tests.test_play import Tablet, add_media, group, rule

NOW = datetime(2026, 11, 7, 14, 20, tzinfo=BERLIN)  # Saturday
LOCKED = Rule(
    id=1, days=frozenset(range(7)), all_groups=True, lockouts=(Window.parse("14:00", "15:00"),)
)


def boost(admin: TestClient, minutes: int = 30, groups: list[int] | None = None) -> dict[str, Any]:
    body = {"minutes": minutes, "all_groups": groups is None, "group_ids": groups or []}
    r = admin.post("/api/admin/boost", json=body)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


def library(tablet: Tablet) -> dict[str, Any]:
    body: dict[str, Any] = tablet.c.get("/api/library", headers=tablet.h).json()
    return body


def boosted_rows(settings: Settings) -> dict[int | None, bool]:
    with make_engine(settings.db_path).connect() as conn:
        return {m: b for m, b in conn.execute(select(plays.c.media_id, plays.c.boosted)).tuples()}


# --- the pure engine -------------------------------------------------------------------


def test_with_boost_lifts_a_denial_until_the_boost_ends() -> None:
    denied = evaluate([LOCKED], Usage(), [1], 1, None, NOW)
    assert not denied.allowed
    b = Boost(ends_at=NOW + timedelta(minutes=30))
    d = with_boost(denied, b, 1, NOW)
    assert (d.allowed, d.reason, d.remaining_seconds, d.boost_until) == (
        True,
        None,
        1800,
        b.ends_at,
    )
    # Over: the rules alone again.
    assert with_boost(denied, b, 1, NOW + timedelta(minutes=30)) is denied


def test_with_boost_only_for_its_groups() -> None:
    denied = evaluate([LOCKED], Usage(), [1, 2], 2, None, NOW)
    b = Boost(ends_at=NOW + timedelta(minutes=30), all_groups=False, group_ids=frozenset({1}))
    assert with_boost(denied, b, 2, NOW) is denied
    assert with_boost(denied, b, 1, NOW).allowed


def test_with_boost_never_stops_playback_before_its_end() -> None:
    """A lockout that starts in 10 minutes doesn't cut a 30-minute boost short; no limit
    in sight stays no limit."""
    soon = Rule(
        id=1, days=frozenset(range(7)), all_groups=True, lockouts=(Window.parse("14:30", "15:00"),)
    )
    allowed = evaluate([soon], Usage(), [1], 1, None, NOW)
    assert allowed.remaining_seconds == 600
    b = Boost(ends_at=NOW + timedelta(minutes=30))
    assert with_boost(allowed, b, 1, NOW).remaining_seconds == 1800
    free = evaluate([], Usage(), [1], 1, None, NOW)
    assert with_boost(free, b, 1, NOW).remaining_seconds is None


def test_with_boost_also_lifts_block_and_gems() -> None:
    block = Rule(id=1, days=frozenset(range(7)), all_groups=True, mode="block")
    gems = Rule(id=2, days=frozenset(range(7)), all_groups=True, gem_cost=2)
    b = Boost(ends_at=NOW + timedelta(minutes=5))
    for r in (block, gems):
        d = with_boost(evaluate([r], Usage(), [1], 1, None, NOW), b, 1, NOW)
        assert d.allowed and d.gem_cost is None


# --- over HTTP (§3.4 rows) -------------------------------------------------------------


def test_allow_now_opens_a_lockout_for_the_chosen_groups(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path, clock: FixedClock
) -> None:
    """§3.4 "Allow now during a lockout"."""
    stories = group(admin, "audiobook", "Stories")
    cartoons = group(admin, "video", "Cartoons")
    s1 = add_media(settings, audio_file, stories, 3600, "s1")
    c1 = add_media(settings, audio_file, cartoons, 600, "c1")
    rule(admin, lockouts=[{"start": "14:00", "end": "16:00"}])
    assert not tablet.start(s1)["allowed"]
    assert tablet.stream_status(s1) == 403

    state = boost(admin, 30, groups=[stories])["boost"]
    assert state["minutes"] == 30 and state["group_ids"] == [stories]
    assert state["ends_at"].startswith("2026-11-07T13:50")  # UTC

    lib = library(tablet)
    assert lib["boost"]["group_ids"] == [stories]
    by_id = {g["id"]: g["status"] for g in lib["groups"]}
    assert by_id[stories]["allowed"] and by_id[stories]["boost_until"] is not None
    assert not by_id[cartoons]["allowed"] and by_id[cartoons]["boost_until"] is None
    assert not tablet.start(c1)["allowed"]

    out = tablet.start(s1)
    assert out["allowed"] and out["remaining_seconds"] == 1800 and out["boost_until"]
    assert tablet.stream_status(s1) == 206
    hb = tablet.play(s1, 600, 600_000)
    assert hb["allowed"] and hb["remaining_seconds"] == 1200 and hb["boost_until"]

    # The boost ends at 14:50; the lockout runs until 16:00 and 40 min are left: stop.
    clock.advance(minutes=20)
    hb = tablet.beat(s1, tablet.total + 1200, 1_800_000)
    assert (hb["allowed"], hb["reason"]) == (False, "lockout")
    assert tablet.stream_status(s1) == 403


def test_grace_applies_when_the_boost_ends(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path, clock: FixedClock
) -> None:
    """§3.6: after the boost the normal rules return, with grace as at a lockout start."""
    stories = group(admin, "audiobook", "Stories")
    s1 = add_media(settings, audio_file, stories, 1200, "s1")
    rule(admin, lockouts=[{"start": "14:00", "end": "16:00"}], grace_minutes=10)
    boost(admin, 15)
    assert tablet.start(s1)["allowed"]
    tablet.play(s1, 900, 900_000)  # 14:35, boost over, 5 min of the episode left
    hb = tablet.play(s1, 15, 915_000)
    assert hb["allowed"] and hb["grace"]["active"] and hb["boost_until"] is None


def test_a_file_started_in_a_boost_uses_up_no_item(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path, clock: FixedClock
) -> None:
    """§3.4 "Allow now after today's story": the extra story doesn't use up tomorrow-style
    allowance, and isn't free to replay once the boost is over."""
    stories = group(admin, "audiobook", "Stories")
    s1, s2 = (add_media(settings, audio_file, stories, 1200, n) for n in ("s1", "s2"))
    rule(admin, max_items=1)
    assert tablet.start(s1)["allowed"]
    tablet.play(s1, 60)
    assert tablet.start(s2)["reason"] == "item_limit"

    boost(admin, 20)
    assert tablet.start(s2)["allowed"]
    tablet.play(s2, 600, 600_000)  # minutes still count
    assert boosted_rows(settings) == {s1: False, s2: True}
    usage = admin.get("/api/admin/usage").json()
    assert usage["groups"][0]["items"] == 1 and usage["groups"][0]["seconds"] == 660
    assert [p["boosted"] for p in usage["plays"]] == [False, True]

    clock.advance(minutes=11)  # 14:41, the boost ended at 14:40
    hb = tablet.beat(s2, tablet.total + 60, 660_000)
    assert (hb["allowed"], hb["reason"]) == (False, "item_limit")
    assert tablet.start(s2)["reason"] == "item_limit"
    assert tablet.start(s1)["allowed"]  # today's own story stays replayable


def test_a_boosted_file_counts_once_started_normally(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path, clock: FixedClock
) -> None:
    stories = group(admin, "audiobook", "Stories")
    s1 = add_media(settings, audio_file, stories, 1200, "s1")
    rule(admin, max_items=1)
    boost(admin, 5)
    assert tablet.start(s1)["allowed"]
    assert boosted_rows(settings) == {s1: True}
    clock.advance(minutes=6)
    assert tablet.start(s1)["allowed"]  # a free slot: now it is today's story
    assert boosted_rows(settings) == {s1: False}
    assert admin.get("/api/admin/usage").json()["groups"][0]["items"] == 1


def test_a_file_tapped_before_the_boost_is_free_in_it(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path, clock: FixedClock
) -> None:
    """§3.6: a file only tapped before the boost (under count_after_seconds) and then played
    in it uses up no item; one that already counted keeps counting."""
    stories = group(admin, "audiobook", "Stories")
    s1, s2 = (add_media(settings, audio_file, stories, 1200, n) for n in ("s1", "s2"))
    rule(admin, max_items=1, count_after_seconds=10)
    assert tablet.start(s1)["allowed"]
    tablet.play(s1, 5)  # a tap: doesn't count yet
    assert tablet.start(s2)["allowed"]
    tablet.play(s2, 60)  # today's story
    assert boosted_rows(settings) == {s1: False, s2: False}

    boost(admin, 20)
    assert tablet.start(s1)["allowed"]
    tablet.play(s1, 600, 600_000)
    assert tablet.start(s2)["allowed"]  # already counted: stays counted
    assert boosted_rows(settings) == {s1: True, s2: False}
    usage = admin.get("/api/admin/usage").json()
    assert usage["groups"][0]["items"] == 1
    history = admin.get("/api/admin/usage/history?days=1").json()
    assert history[0]["items"] == 1  # the history agrees with the Today tiles


def test_a_boost_spends_no_gems_on_a_file_tapped_before(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path
) -> None:
    cartoons = group(admin, "video", "Cartoons")
    v1 = add_media(settings, audio_file, cartoons, 600, "v1")
    rule(admin, all_groups=False, group_ids=[cartoons], gem_cost=2, count_after_seconds=10)
    assert admin.post("/api/admin/gems", json={"delta": 2}).status_code == 200
    assert tablet.start(v1)["allowed"]
    tablet.play(v1, 5)  # a tap: no gems yet
    boost(admin, 30)
    assert tablet.start(v1)["allowed"]
    assert tablet.play(v1, 60)["allowed"]
    assert admin.get("/api/admin/gems").json()["balance"] == 2


def test_a_boost_spends_no_gems(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path
) -> None:
    cartoons = group(admin, "video", "Cartoons")
    v1 = add_media(settings, audio_file, cartoons, 600, "v1")
    rule(admin, all_groups=False, group_ids=[cartoons], gem_cost=2, count_after_seconds=10)
    assert tablet.start(v1)["reason"] == "gems"
    boost(admin, 30)
    assert library(tablet)["groups"][0]["status"]["gem_cost"] is None
    assert tablet.start(v1)["allowed"]
    assert tablet.play(v1, 60)["allowed"]
    with make_engine(settings.db_path).connect() as conn:
        assert conn.execute(select(gem_ledger)).first() is None


def test_a_boost_lifts_a_blocked_day(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path
) -> None:
    cartoons = group(admin, "video", "Cartoons")
    v1 = add_media(settings, audio_file, cartoons, 600, "v1")
    rule(admin, mode="block")
    assert tablet.start(v1)["reason"] == "blocked_today"
    boost(admin, 10)
    assert tablet.start(v1)["allowed"]


def test_stop_and_replace(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path, clock: FixedClock
) -> None:
    stories = group(admin, "audiobook", "Stories")
    s1 = add_media(settings, audio_file, stories, 600, "s1")
    rule(admin, lockouts=[{"start": "14:00", "end": "16:00"}])
    assert admin.get("/api/admin/boost").json() == {"boost": None}
    first = boost(admin, 30)["boost"]
    clock.advance(minutes=5)
    second = boost(admin, 15)["boost"]  # replaces the first: 15 min from now
    assert second["id"] != first["id"] and second["ends_at"].startswith("2026-11-07T13:40")
    assert admin.get("/api/admin/boost").json()["boost"]["id"] == second["id"]
    # The preview ("Right now") shows the boost too.
    assert admin.get("/api/admin/preview").json()[0]["status"]["allowed"]

    r = admin.delete("/api/admin/boost")
    assert r.status_code == 200 and r.json() == {"boost": None}
    assert not tablet.start(s1)["allowed"]
    assert not admin.get("/api/admin/preview").json()[0]["status"]["allowed"]


def test_boost_validation(admin: TestClient) -> None:
    for bad in (
        {"minutes": 0},
        {"minutes": 241},
        {"minutes": 10, "all_groups": False, "group_ids": []},
    ):
        assert admin.post("/api/admin/boost", json=bad).status_code == 422, bad
    r = admin.post("/api/admin/boost", json={"minutes": 10, "all_groups": False, "group_ids": [9]})
    assert r.status_code == 404 and r.json()["reason"] == "group_not_found"


def test_boost_needs_the_admin(client: TestClient) -> None:
    assert client.post("/api/admin/boost", json={"minutes": 10}).status_code in (401, 403)


def test_offline_snapshot_and_batch_honour_the_boost(
    admin: TestClient, tablet: Tablet, settings: Settings, audio_file: Path, clock: FixedClock
) -> None:
    stories = group(admin, "audiobook", "Stories")
    s1, s2 = (add_media(settings, audio_file, stories, 1200, n) for n in ("s1", "s2"))
    rule(admin, max_items=1)
    assert tablet.c.get("/api/offline/snapshot", headers=tablet.h).json()["boost"] is None
    boost(admin, 30, groups=[stories])
    snap = tablet.c.get("/api/offline/snapshot", headers=tablet.h).json()
    assert snap["boost"]["group_ids"] == [stories] and not snap["boost"]["all_groups"]
    assert snap["boost"]["starts_at"].startswith("2026-11-07T14:20")  # local, with offset

    events = [
        {  # before the boost (14:20): today's story
            "event_id": "e-0001-boost",
            "media_id": s1,
            "started_at": "2026-11-07T10:00:00+01:00",
            "seconds": 600,
        },
        {  # in the boost: free
            "event_id": "e-0002-boost",
            "media_id": s2,
            "started_at": "2026-11-07T14:25:00+01:00",
            "seconds": 60,
        },
    ]
    clock.advance(minutes=10)
    r = tablet.c.post("/api/play/batch", headers=tablet.h, json={"events": events}).json()
    assert r["accepted"] == 2
    assert boosted_rows(settings) == {s1: False, s2: True}
