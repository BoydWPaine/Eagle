"""GFEX session clock.

`is_open` and `next_open` are pure. Pass a timezone-aware UTC instant.
Both convert with `zoneinfo` and never read a naive local datetime.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_SET = frozenset(WEEKDAYS)

# GFEX day session, Beijing time, bounds inclusive.
_DEFAULT_WINDOWS = (
    ("09:00:01", "10:14:59"),
    ("10:30:01", "11:29:59"),
    ("13:30:01", "14:59:59"),
)


class SessionWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: time
    end: time

    @field_validator("start", "end", mode="before")
    @classmethod
    def _clock(cls, value: object) -> time:
        return _parse_hms(value)

    @model_validator(mode="after")
    def _start_before_end(self) -> Self:
        if self.start >= self.end:
            raise ValueError("start must be before end")
        return self


def _default_windows() -> tuple[SessionWindow, ...]:
    return tuple(SessionWindow(start=start, end=end) for start, end in _DEFAULT_WINDOWS)


class SessionsConfig(BaseModel):
    """When the engine may poll, evaluate LCE, and send orders."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enforce: bool = True
    timezone: str = "Asia/Shanghai"
    weekdays: tuple[str, ...] = Field(default=("mon", "tue", "wed", "thu", "fri"))
    sessions: tuple[SessionWindow, ...] = Field(default_factory=_default_windows)

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"invalid timezone: {value}") from exc
        return value

    @field_validator("weekdays", mode="before")
    @classmethod
    def _weekdays(cls, value: object) -> object:
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise ValueError("weekdays must be a list of weekday names")
        names: list[str] = []
        for day in value:
            if not isinstance(day, str) or day not in _WEEKDAY_SET:
                raise ValueError(f"invalid weekday: {day}")
            names.append(day)
        if not names:
            raise ValueError("weekdays must not be empty")
        if len(names) != len(set(names)):
            raise ValueError("duplicate weekday")
        return names

    @model_validator(mode="after")
    def _no_overlaps(self) -> Self:
        if not self.sessions:
            raise ValueError("sessions must not be empty")
        ordered = sorted(self.sessions, key=lambda window: (window.start, window.end))
        for index in range(len(ordered) - 1):
            if ordered[index + 1].start <= ordered[index].end:
                raise ValueError("sessions overlap")
        return self


def is_open(now_utc: datetime, cfg: SessionsConfig) -> bool:
    """True when `now_utc` falls inside a configured session, bounds inclusive."""
    moment = _in_zone(now_utc, cfg)
    if WEEKDAYS[moment.weekday()] not in cfg.weekdays:
        return False
    clock = moment.time()
    return any(window.start <= clock <= window.end for window in cfg.sessions)


def next_open(now_utc: datetime, cfg: SessionsConfig) -> datetime:
    """Next session start strictly after `now_utc`, as timezone-aware UTC.

    A closed instant just before a window returns that window's start.
    An instant that is already inside a window returns the following start,
    including Monday after a Friday close.
    """
    zone = ZoneInfo(cfg.timezone)
    moment = _in_zone(now_utc, cfg)
    windows = sorted(cfg.sessions, key=lambda window: (window.start, window.end))
    allowed = set(cfg.weekdays)
    for offset in range(8):
        day = moment.date() + timedelta(days=offset)
        if WEEKDAYS[day.weekday()] not in allowed:
            continue
        for window in windows:
            start = datetime.combine(day, window.start, tzinfo=zone)
            if start > moment:
                return start.astimezone(UTC)
    raise ValueError("no upcoming session")


def _in_zone(now_utc: datetime, cfg: SessionsConfig) -> datetime:
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise ValueError("now_utc must be timezone-aware")
    return now_utc.astimezone(UTC).astimezone(ZoneInfo(cfg.timezone))


def _parse_hms(value: object) -> time:
    if isinstance(value, time):
        if value.tzinfo is not None or value.microsecond != 0:
            raise ValueError("must be HH:MM:SS")
        return value.replace(tzinfo=None)
    if not isinstance(value, str) or len(value) != 8 or value[2] != ":" or value[5] != ":":
        raise ValueError("must be HH:MM:SS")
    hour_text, minute_text, second_text = value.split(":")
    if not (hour_text.isdigit() and minute_text.isdigit() and second_text.isdigit()):
        raise ValueError("must be HH:MM:SS")
    hour, minute, second = int(hour_text), int(minute_text), int(second_text)
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError("must be HH:MM:SS")
    return time(hour, minute, second)
