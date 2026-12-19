"""Schedules for automations: every N minutes, daily at a local time, or on chosen weekdays.

Local times are interpreted in the schedule's IANA time zone, so "09:00 Europe/Berlin" stays 09:00
across daylight-saving changes. A local time that doesn't exist on a given day (the hour skipped when
clocks go forward) runs an hour later that day; a repeated hour (clocks go back) runs once.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator

MIN_INTERVAL_MINUTES = 15
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {name!r}") from exc


class Interval(BaseModel):
    kind: Literal["interval"]
    every_minutes: int = Field(ge=MIN_INTERVAL_MINUTES, le=7 * 24 * 60)


class _Local(BaseModel):
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="HH:MM, 24-hour")
    timezone: str = Field(default="UTC", max_length=64)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        _zone(v)
        return v

    def clock(self) -> time:
        h, m = self.time.split(":")
        return time(int(h), int(m))


class Daily(_Local):
    kind: Literal["daily"]


class Weekly(_Local):
    kind: Literal["weekly"]
    days: list[int] = Field(min_length=1, max_length=7, description="0 = Monday … 6 = Sunday")

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("days must be 0 (Monday) to 6 (Sunday)")
        return sorted(set(v))


Schedule = Annotated[Interval | Daily | Weekly, Field(discriminator="kind")]


class ScheduleModel(BaseModel):
    schedule: Schedule


def parse(raw: dict) -> Interval | Daily | Weekly:
    return ScheduleModel.model_validate({"schedule": raw}).schedule


def _local_to_utc(day: date, clock: time, tz: ZoneInfo) -> datetime:
    # fold=0: a repeated local time (clocks go back) means its first occurrence; a skipped one (clocks
    # go forward) is read with the offset from before the change, i.e. it runs one hour later
    # (02:30 becomes 03:30).
    return datetime.combine(day, clock, tzinfo=tz).astimezone(UTC)


def next_after(raw: dict, after: datetime) -> datetime:
    """The first run time strictly after `after` (aware), in UTC."""
    s = parse(raw)
    after = after.astimezone(UTC)
    if isinstance(s, Interval):
        return after + timedelta(minutes=s.every_minutes)
    tz = _zone(s.timezone)
    start = after.astimezone(tz).date()
    for offset in range(0, 15):
        day = start + timedelta(days=offset)
        if isinstance(s, Weekly) and day.weekday() not in s.days:
            continue
        candidate = _local_to_utc(day, s.clock(), tz)
        if candidate > after:
            return candidate
    raise ValueError("no run time found in the next two weeks")  # unreachable for valid schedules


def describe(raw: dict) -> str:
    s = parse(raw)
    if isinstance(s, Interval):
        m = s.every_minutes
        if m % 1440 == 0:
            return f"Every {m // 1440} day{'s' if m // 1440 > 1 else ''}"
        if m % 60 == 0:
            return f"Every {m // 60} hour{'s' if m // 60 > 1 else ''}"
        return f"Every {m} minutes"
    if isinstance(s, Daily):
        return f"Daily at {s.time} ({s.timezone})"
    days = ", ".join(WEEKDAYS[d] for d in s.days)
    return f"{days} at {s.time} ({s.timezone})"
