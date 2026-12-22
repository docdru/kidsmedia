"""Admin: special days, e.g. vacations, that override the usual weekdays (SPEC §3.7)."""

from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Connection, delete, insert, select, update

from kidsmedia.clock import Clock, to_db
from kidsmedia.db import insert_id, special_days
from kidsmedia.deps import Admin, get_clock, get_conn, require_admin, require_admin_csrf
from kidsmedia.errors import ApiError
from kidsmedia.routes.devices import DEFAULT_PROFILE_ID
from kidsmedia.rules import SPECIAL

router = APIRouter(prefix="/api/admin/special-days", tags=["admin: special days"])


class SpecialDayIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    start: date
    end: date  # included
    # Whose rules apply on these dates: a weekday's (0 = Monday … 6 = Sunday), or 7 = the
    # rules that have "special days" among their days.
    acts_as: int = Field(ge=0, le=SPECIAL)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("the name must not be blank")
        return v.strip()


class SpecialDayOut(SpecialDayIn):
    id: int


def _load(conn: Connection, special_id: int) -> SpecialDayOut:
    row = conn.execute(
        select(special_days).where(
            special_days.c.id == special_id, special_days.c.profile_id == DEFAULT_PROFILE_ID
        )
    ).first()
    if row is None:
        raise ApiError(404, "unknown_special_day", id=special_id)
    return SpecialDayOut(
        id=row.id, name=row.name, start=row.start_day, end=row.end_day, acts_as=row.acts_as
    )


def _values(body: SpecialDayIn) -> dict[str, str | int]:
    if body.end < body.start:
        raise ApiError(422, "days_off_order")
    return {
        "name": body.name,
        "start_day": body.start.isoformat(),
        "end_day": body.end.isoformat(),
        "acts_as": body.acts_as,
    }


@router.get("", response_model=list[SpecialDayOut])
def list_special_days(
    _: Admin = Depends(require_admin), conn: Connection = Depends(get_conn, scope="function")
) -> list[SpecialDayOut]:
    ids = conn.execute(
        select(special_days.c.id)
        .where(special_days.c.profile_id == DEFAULT_PROFILE_ID)
        .order_by(special_days.c.start_day, special_days.c.id)
    ).scalars()
    return [_load(conn, i) for i in ids]


@router.post("", response_model=SpecialDayOut, status_code=201)
def create_special_day(
    body: SpecialDayIn,
    _: Admin = Depends(require_admin_csrf),
    conn: Connection = Depends(get_conn, scope="function"),
    clock: Clock = Depends(get_clock),
) -> SpecialDayOut:
    special_id = insert_id(
        conn.execute(
            insert(special_days).values(
                profile_id=DEFAULT_PROFILE_ID, created_at=to_db(clock.now()), **_values(body)
            )
        )
    )
    return _load(conn, special_id)


@router.put("/{special_id}", response_model=SpecialDayOut)
def replace_special_day(
    special_id: int,
    body: SpecialDayIn,
    _: Admin = Depends(require_admin_csrf),
    conn: Connection = Depends(get_conn, scope="function"),
) -> SpecialDayOut:
    _load(conn, special_id)
    conn.execute(
        update(special_days).where(special_days.c.id == special_id).values(**_values(body))
    )
    return _load(conn, special_id)


@router.delete("/{special_id}", status_code=204)
def delete_special_day(
    special_id: int,
    _: Admin = Depends(require_admin_csrf),
    conn: Connection = Depends(get_conn, scope="function"),
) -> None:
    _load(conn, special_id)
    conn.execute(delete(special_days).where(special_days.c.id == special_id))
