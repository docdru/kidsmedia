"""Bridge between the database and the pure rules engine (SPEC §3)."""

from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import Connection, Row, and_, func, or_, select

from kidsmedia.clock import Clock, from_db, to_db
from kidsmedia.config import Settings
from kidsmedia.db import (
    adjustments,
    boosts,
    graces,
    groups,
    media,
    play_sessions,
    plays,
    rule_groups,
    rules,
    special_days,
)
from kidsmedia.gems import gem_balance, gems_paid
from kidsmedia.rules import (
    GRACEABLE,
    Boost,
    Calendar,
    Decision,
    Rule,
    SpecialDay,
    Usage,
    Window,
    evaluate,
    with_boost,
)


class Status(BaseModel):
    """Child-facing state: reason code + params, never sentences (SPEC §3.2, §5.2)."""

    allowed: bool = True
    reason: str | None = None
    params: dict[str, str | int | None] = Field(default_factory=dict)
    items_left: int | None = None
    minutes_left: int | None = None
    unlocks_at: datetime | None = None
    remaining_seconds: int | None = None
    # §16.3: the gems a new file of the group needs today; None = no gem rule applies.
    gem_cost: int | None = None
    # §3.6: a boost ("allow now") covers the group until then; null = none.
    boost_until: datetime | None = None


def status_from(decision: Decision) -> Status:
    return Status(
        allowed=decision.allowed,
        reason=decision.reason,
        params=dict(decision.params),
        items_left=decision.items_left,
        minutes_left=decision.minutes_left,
        unlocks_at=decision.unlocks_at,
        remaining_seconds=decision.remaining_seconds,
        gem_cost=decision.gem_cost,
        boost_until=decision.boost_until,
    )


def rule_from_row(row: Row[Any], group_ids: frozenset[int]) -> Rule:
    return Rule(
        id=row.id,
        name=row.name,
        enabled=row.enabled,
        days=frozenset(int(c) for c in row.days),
        all_groups=row.all_groups,
        group_ids=group_ids,
        mode=row.mode,
        max_items=row.max_items,
        max_minutes=row.max_minutes,
        lockouts=tuple(Window.parse(a, b) for a, b in row.lockouts),
        grace_minutes=row.grace_minutes,
        count_after_seconds=row.count_after_seconds,
        replay_percent=row.replay_percent,
        gem_cost=row.gem_cost,
        message_en=row.message_en,
        message_de=row.message_de,
        message_el=row.message_el,
    )


def load_rules(conn: Connection, profile_id: int) -> list[Rule]:
    members: dict[int, set[int]] = {}
    for rule_id, group_id in conn.execute(select(rule_groups.c.rule_id, rule_groups.c.group_id)):
        members.setdefault(rule_id, set()).add(group_id)
    rows = conn.execute(
        select(rules)
        .where(or_(rules.c.profile_id.is_(None), rules.c.profile_id == profile_id))
        .order_by(rules.c.id)
    )
    return [rule_from_row(r, frozenset(members.get(r.id, ()))) for r in rows]


def load_calendar(conn: Connection, profile_id: int) -> Calendar:
    """The special days (§3.7) by precedence: where they overlap, the shorter one wins (a
    birthday inside the holidays), then the newer one."""
    found = [
        (
            r.id,
            SpecialDay(date.fromisoformat(r.start_day), date.fromisoformat(r.end_day), r.acts_as),
        )
        for r in conn.execute(select(special_days).where(special_days.c.profile_id == profile_id))
    ]
    found.sort(key=lambda e: (e[1].end - e[1].start, -e[0]))
    return Calendar(tuple(s for _, s in found))


def load_usage(conn: Connection, profile_id: int, day: str) -> Usage:
    """`day`'s usage, with the gem balance as it is now and `day`'s paid listens (§16)."""
    started: dict[int, int] = {}
    seconds: dict[int, float] = {}
    played: dict[int, float] = {}
    for p in conn.execute(
        select(
            plays.c.id, plays.c.media_id, plays.c.group_id, plays.c.seconds, plays.c.boosted
        ).where(plays.c.profile_id == profile_id, plays.c.day == day)
    ):
        # Deleted media keeps counting (SPEC §3.3): use a key that can't clash with media ids.
        key = p.media_id if p.media_id is not None else -p.id
        # §3.6: a file started in a boost isn't a started file (no item, no gems): after
        # the boost it is a new file again. Its minutes count like any others.
        if not p.boosted:
            started[key] = p.group_id
        played[key] = played.get(key, 0.0) + p.seconds
        seconds[p.group_id] = seconds.get(p.group_id, 0.0) + p.seconds
    extra_items: dict[int, int] = {}
    extra_minutes: dict[int, int] = {}
    for a in conn.execute(
        select(
            adjustments.c.rule_id,
            func.sum(adjustments.c.extra_items).label("items"),
            func.sum(adjustments.c.extra_minutes).label("minutes"),
        )
        .where(adjustments.c.profile_id == profile_id, adjustments.c.day == day)
        .group_by(adjustments.c.rule_id)
    ):
        extra_items[a.rule_id] = int(a.items or 0)
        extra_minutes[a.rule_id] = int(a.minutes or 0)
    durations = {
        m.id: m.duration_s
        for m in conn.execute(
            select(media.c.id, media.c.duration_s).where(media.c.id.in_(list(started)))
        )
    }
    return Usage(
        started=started,
        seconds=seconds,
        played=played,
        durations=durations,
        extra_items=extra_items,
        extra_minutes=extra_minutes,
        gem_balance=gem_balance(conn, profile_id),
        gems_paid=gems_paid(conn, profile_id, day),
    )


def boost_from_row(row: Row[Any], zone: tzinfo) -> Boost:
    return Boost(
        ends_at=from_db(row.ends_at).astimezone(zone),
        starts_at=from_db(row.created_at).astimezone(zone),
        all_groups=row.all_groups,
        group_ids=frozenset(int(i) for i in row.group_ids or ()),
    )


def running_boost_row(conn: Connection, profile_id: int, at: datetime) -> Row[Any] | None:
    """The boost running at `at` (§3.6), the newest if several overlap."""
    return conn.execute(
        select(boosts)
        .where(
            boosts.c.profile_id == profile_id,
            boosts.c.created_at <= to_db(at),
            boosts.c.ends_at > to_db(at),
        )
        .order_by(boosts.c.id.desc())
        .limit(1)
    ).first()


def running_boost(conn: Connection, profile_id: int, at: datetime) -> Boost | None:
    """`at` is an aware local time; the boost's end comes back in the same zone."""
    if at.tzinfo is None:
        raise ValueError("running_boost() needs an aware datetime")
    row = running_boost_row(conn, profile_id, at)
    return None if row is None else boost_from_row(row, at.tzinfo)


def all_group_ids(conn: Connection) -> list[int]:
    return list(conn.execute(select(groups.c.id)).scalars())


def local_now(clock: Clock, settings: Settings) -> datetime:
    return clock.local(settings.zone)


def day_of(moment: datetime | date) -> str:
    return (moment.date() if isinstance(moment, datetime) else moment).isoformat()


class Evaluator:
    """Loads rules and a day's usage once, then evaluates many groups/items.

    session_day: for a file that is already playing, the day its session started
    (§3.3 "a session belongs to the day it started"). Usage and limits are that day's,
    lockouts and blocks follow the clock. None = today (a new start).
    """

    def __init__(
        self,
        conn: Connection,
        profile_id: int,
        now_local: datetime,
        session_day: str | None = None,
    ) -> None:
        self.now = now_local
        self.day = session_day or day_of(now_local)
        self.calendar = load_calendar(conn, profile_id)
        # The day kind (§3.7) whose limits and gem costs apply: the session's day's (§3.3).
        self.day_kind = self.calendar.kind(date.fromisoformat(self.day))
        self.rules = load_rules(conn, profile_id)
        self.usage = load_usage(conn, profile_id, self.day)
        self.group_ids = all_group_ids(conn)
        self.boost = running_boost(conn, profile_id, now_local)

    def boosted(self, group_id: int) -> bool:
        """A boost covers `group_id` now (§3.6)."""
        return self.boost is not None and self.boost.covers(group_id, self.now)

    def decide(
        self,
        group_id: int,
        media_id: int | None,
        *,
        ignore_item_limit: bool = False,
        boost: bool = True,
    ) -> Decision:
        """boost=False: the rules alone, as if no boost ran (§3.6)."""
        decision = evaluate(
            self.rules,
            self.usage,
            self.group_ids,
            group_id,
            media_id,
            self.now,
            ignore_item_limit=ignore_item_limit,
            limits_day=self.day_kind,
            calendar=self.calendar,
        )
        return with_boost(decision, self.boost, group_id, self.now) if boost else decision


# §3.3: a session without progress for this long is over. The heartbeat answers 404 (the app
# starts again) and the stream needs a new start.
SESSION_MAX_IDLE = timedelta(hours=24)


def has_play_session(conn: Connection, device_id: int, group_id: int, now: datetime) -> bool:
    """§5.3: the tablet has a session that isn't over for a file of this group. Not for this
    very file: ExoPlayer loads the next files of the queue, which is one group, before
    their start calls."""
    return (
        conn.execute(
            select(play_sessions.c.id)
            .join(media, media.c.id == play_sessions.c.media_id)
            .where(
                play_sessions.c.device_id == device_id,
                media.c.group_id == group_id,
                play_sessions.c.last_heartbeat_at >= to_db(now - SESSION_MAX_IDLE),
            )
            .limit(1)
        ).first()
        is not None
    )


RUNNING_SESSION = timedelta(minutes=10)


def running_session_day(
    conn: Connection, profile_id: int, media_id: int, now: datetime
) -> str | None:
    """The day of the newest session of this file that is still running (a heartbeat in
    the last 10 minutes), for the stream endpoint, which has no session id."""
    return conn.execute(
        select(play_sessions.c.day)
        .where(
            play_sessions.c.profile_id == profile_id,
            play_sessions.c.media_id == media_id,
            play_sessions.c.last_heartbeat_at >= to_db(now - RUNNING_SESSION),
        )
        .order_by(play_sessions.c.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def active_grace(conn: Connection, profile_id: int, media_id: int, clock: Clock) -> Row[Any] | None:
    return conn.execute(
        select(graces).where(
            and_(
                graces.c.profile_id == profile_id,
                graces.c.media_id == media_id,
                graces.c.ended_at.is_(None),
                graces.c.expires_at > to_db(clock.now()),
            )
        )
    ).first()


def grace_rule_ids(grace: Row[Any]) -> frozenset[int]:
    """The rules a grace covers. Rows from before migration 0004 only have rule_id."""
    ids = {int(i) for i in (grace.rule_ids or [])}
    if grace.rule_id is not None:
        ids.add(grace.rule_id)
    return frozenset(ids)


def covered_by_grace(decision: Decision, grace: Row[Any] | None) -> bool:
    """A running grace keeps an item going through the minute limits and lockouts of the
    rules that granted it, and nothing else (§3.3a): a rule that expires later must
    grant its own grace (see play._extend_grace)."""
    if grace is None:
        return False
    covered = grace_rule_ids(grace)
    return all(d.reason in GRACEABLE and d.rule_id in covered for d in decision.denials)
