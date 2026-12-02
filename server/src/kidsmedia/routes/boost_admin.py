"""Admin: "Allow now", a quick boost that lifts the rules for a while (SPEC §3.6)."""

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import Connection, insert, select, update

from kidsmedia.clock import Clock, from_db, to_db
from kidsmedia.db import begin_immediate, boosts, groups
from kidsmedia.deps import (
    Admin,
    get_clock,
    get_conn,
    require_admin,
    require_admin_csrf,
)
from kidsmedia.errors import ApiError
from kidsmedia.routes.devices import DEFAULT_PROFILE_ID
from kidsmedia.usage import running_boost_row

router = APIRouter(prefix="/api/admin", tags=["admin: boost"])

MAX_MINUTES = 240


class BoostIn(BaseModel):
    minutes: int = Field(ge=1, le=MAX_MINUTES)
    all_groups: bool = True
    group_ids: list[int] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def _some_groups(self) -> "BoostIn":
        if not self.all_groups and not self.group_ids:
            raise ValueError("choose at least one group, or all groups")
        return self


class BoostOut(BaseModel):
    id: int
    all_groups: bool
    group_ids: list[int]
    minutes: int
    created_at: datetime
    ends_at: datetime


class BoostState(BaseModel):
    boost: BoostOut | None  # the running boost, null = none


def _state(conn: Connection, now: datetime) -> BoostState:
    row = running_boost_row(conn, DEFAULT_PROFILE_ID, now)
    if row is None:
        return BoostState(boost=None)
    return BoostState(
        boost=BoostOut(
            id=row.id,
            all_groups=row.all_groups,
            group_ids=sorted(row.group_ids or []),
            minutes=row.minutes,
            created_at=from_db(row.created_at),
            ends_at=from_db(row.ends_at),
        )
    )


def _end_running(conn: Connection, now: datetime) -> None:
    conn.execute(
        update(boosts)
        .where(
            boosts.c.profile_id == DEFAULT_PROFILE_ID,
            boosts.c.ends_at > to_db(now),
        )
        .values(ends_at=to_db(now))
    )


@router.get("/boost", response_model=BoostState)
def get_boost(
    _: Admin = Depends(require_admin),
    conn: Connection = Depends(get_conn, scope="function"),
    clock: Clock = Depends(get_clock),
) -> BoostState:
    return _state(conn, clock.now())


@router.post("/boost", response_model=BoostState)
def start_boost(
    body: BoostIn,
    _: Admin = Depends(require_admin_csrf),
    conn: Connection = Depends(get_conn, scope="function"),
    clock: Clock = Depends(get_clock),
) -> BoostState:
    """Lift every rule for the chosen groups for `minutes`, from now (§3.6). A running
    boost is replaced, so "allow now" again resets the time and the groups."""
    begin_immediate(conn)
    gids: list[int] = []
    if not body.all_groups:
        wanted = set(body.group_ids)
        known = set(conn.execute(select(groups.c.id).where(groups.c.id.in_(wanted))).scalars())
        if missing := sorted(wanted - known):
            raise ApiError(404, "group_not_found", group_id=missing[0])
        gids = sorted(known)
    now = clock.now()
    _end_running(conn, now)
    conn.execute(
        insert(boosts).values(
            profile_id=DEFAULT_PROFILE_ID,
            all_groups=body.all_groups,
            group_ids=gids,
            minutes=body.minutes,
            created_at=to_db(now),
            ends_at=to_db(now + timedelta(minutes=body.minutes)),
        )
    )
    return _state(conn, now)


@router.delete("/boost", response_model=BoostState)
def stop_boost(
    _: Admin = Depends(require_admin_csrf),
    conn: Connection = Depends(get_conn, scope="function"),
    clock: Clock = Depends(get_clock),
) -> BoostState:
    """End the running boost now; the normal rules (with grace) apply again (§3.6)."""
    now = clock.now()
    _end_running(conn, now)
    return _state(conn, now)
