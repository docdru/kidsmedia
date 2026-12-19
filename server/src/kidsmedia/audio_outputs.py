"""Volume cap per audio output (SPEC §5.1).

The tablet's own `max_volume_percent` caps its built-in speaker and every output without
a setting of its own. Headphones and Bluetooth devices the tablet has played through are
reported by the tablet and listed in the admin, where each can get its own cap: kids'
headphones often limit the volume themselves, so they may go louder than the speaker.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Connection, select

from kidsmedia.clock import from_db
from kidsmedia.db import audio_outputs

# A tablet meets few outputs; this only stops a broken or hostile client from filling the
# table. Outputs without a cap of their own make room for new ones (oldest first).
MAX_OUTPUTS_PER_DEVICE = 30

OutputKind = Literal["bluetooth", "wired", "usb"]


class OutputCap(BaseModel):
    """What the tablet needs: an output's cap. Only outputs with a cap of their own."""

    key: str
    # 5-100; 100 = no cap on this output.
    max_volume_percent: int


class AudioOutputOut(BaseModel):
    id: int
    key: str
    kind: OutputKind
    name: str
    # null = same cap as the tablet's speaker; 100 = no cap.
    max_volume_percent: int | None
    last_seen_at: datetime


def output_caps(conn: Connection, device_id: int) -> list[OutputCap]:
    rows = conn.execute(
        select(audio_outputs.c.key, audio_outputs.c.max_volume_percent)
        .where(
            audio_outputs.c.device_id == device_id,
            audio_outputs.c.max_volume_percent.is_not(None),
        )
        .order_by(audio_outputs.c.id)
    )
    return [OutputCap(key=r.key, max_volume_percent=r.max_volume_percent) for r in rows]


def list_outputs(conn: Connection, device_id: int) -> list[AudioOutputOut]:
    rows = conn.execute(
        select(audio_outputs)
        .where(audio_outputs.c.device_id == device_id)
        .order_by(audio_outputs.c.last_seen_at.desc(), audio_outputs.c.id)
    )
    return [
        AudioOutputOut(
            id=r.id,
            key=r.key,
            kind=r.kind,
            name=r.name,
            max_volume_percent=r.max_volume_percent,
            last_seen_at=from_db(r.last_seen_at),
        )
        for r in rows
    ]
