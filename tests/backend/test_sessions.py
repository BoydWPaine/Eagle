"""GFEX session clock. The clock is injected. Nothing sleeps for real."""

from __future__ import annotations

import logging
import os
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from tests.backend.support import pair, prime

from eagle.engine import IDLE_CHECK_SECONDS, Engine
from eagle.execution import PaperExecutor
from eagle.market import LegQuote
from eagle.sessions import SessionsConfig, SessionWindow, is_open, next_open
from eagle.storage import Storage

SH = ZoneInfo("Asia/Shanghai")
HX = ZoneInfo("America/Halifax")
CFG = SessionsConfig()
SPEC = pair()
NAME = SPEC.name


def _at(hour: int, minute: int, second: int, day: int = 9, month: int = 12) -> datetime:
    """Beijing wall time on a 2026 date, as an aware instant."""
    return datetime(2026, month, day, hour, minute, second, tzinfo=SH)


class _IdleStop(Exception):
    pass


@pytest.fixture
def tz_halifax():
    """Pin the process to America/Halifax the way the trading host runs."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/Halifax"
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


@pytest.mark.parametrize(
    ("hour", "minute", "second", "open_"),
    [
        (8, 59, 59, False),
        (9, 0, 0, True),
        (9, 0, 1, True),
        (10, 14, 59, True),
        (10, 15, 0, True),
        (10, 15, 1, False),
        (10, 29, 59, False),
        (10, 30, 0, True),
        (10, 30, 1, True),
        (11, 29, 59, True),
        (11, 30, 0, True),
        (11, 30, 1, False),
        (12, 0, 0, False),
        (13, 29, 59, False),
        (13, 30, 0, True),
        (13, 30, 1, True),
        (14, 59, 59, True),
        (15, 0, 0, True),
        (15, 0, 1, False),
    ],
)
def test_weekday_session_edges(hour, minute, second, open_):
    # 2026-12-09 is a Wednesday in Beijing.
    moment = _at(hour, minute, second)
    assert moment.astimezone(SH).strftime("%A") == "Wednesday"
    assert is_open(moment, CFG) is open_
    assert is_open(moment.astimezone(UTC), CFG) is open_


@pytest.mark.parametrize("day", [12, 13])
def test_beijing_weekend_is_closed(day):
    moment = _at(10, 0, 0, day=day)
    assert moment.astimezone(SH).strftime("%A") in {"Saturday", "Sunday"}
    assert is_open(moment, CFG) is False


def test_friday_evening_halifax_is_saturday_beijing():
    # Friday 21:00:01 AST is Saturday 09:00:01 in Beijing, so the session is shut.
    friday_evening = datetime(2026, 12, 11, 21, 0, 1, tzinfo=HX)
    beijing = friday_evening.astimezone(SH)
    assert beijing.isoformat(timespec="seconds") == "2026-12-12T09:00:01+08:00"
    assert is_open(friday_evening, CFG) is False
    assert is_open(friday_evening.astimezone(UTC), CFG) is False
    assert next_open(friday_evening, CFG) == datetime(2026, 12, 14, 1, 0, 0, tzinfo=UTC)


def test_sunday_evening_halifax_crosses_into_monday_beijing():
    # Sunday 20:59:59 AST is Monday 08:59:59 Beijing (still closed).
    # One second later Beijing is 09:00:00, the first session's inclusive start.
    just_before = datetime(2026, 12, 13, 20, 59, 59, tzinfo=HX)
    opened = datetime(2026, 12, 13, 21, 0, 0, tzinfo=HX)
    assert just_before.astimezone(SH).isoformat(timespec="seconds") == "2026-12-14T08:59:59+08:00"
    assert opened.astimezone(SH).isoformat(timespec="seconds") == "2026-12-14T09:00:00+08:00"
    assert is_open(just_before, CFG) is False
    assert is_open(opened, CFG) is True
    assert next_open(just_before, CFG) == datetime(2026, 12, 14, 1, 0, 0, tzinfo=UTC)
    assert next_open(opened, CFG) == datetime(2026, 12, 14, 2, 30, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (_at(8, 59, 59), _at(9, 0, 0)),
        (_at(9, 0, 0), _at(10, 30, 0)),
        (_at(10, 15, 0), _at(10, 30, 0)),
        (_at(10, 15, 1), _at(10, 30, 0)),
        (_at(11, 30, 0), _at(13, 30, 0)),
        (_at(11, 30, 1), _at(13, 30, 0)),
        (_at(12, 0, 0), _at(13, 30, 0)),
        (_at(13, 30, 0), _at(9, 0, 0, day=10)),
        (_at(15, 0, 0), _at(9, 0, 0, day=10)),
        (_at(15, 0, 1), _at(9, 0, 0, day=10)),
        (_at(15, 0, 0, day=11), _at(9, 0, 0, day=14)),
        (_at(10, 0, 0, day=12), _at(9, 0, 0, day=14)),
        (_at(23, 0, 0, day=13), _at(9, 0, 0, day=14)),
    ],
)
def test_next_open_including_across_the_weekend(moment, expected):
    found = next_open(moment, CFG)
    assert found == expected.astimezone(UTC)
    assert found.utcoffset() == timedelta(0)


def test_naive_instant_is_rejected():
    naive = datetime(2026, 12, 9, 1, 0, 1)
    with pytest.raises(ValueError, match="timezone-aware"):
        is_open(naive, CFG)
    with pytest.raises(ValueError, match="timezone-aware"):
        next_open(naive, CFG)


def test_halifax_dst_transitions_do_not_change_results(tz_halifax):
    assert os.environ["TZ"] == "America/Halifax"
    assert "AST" in time.tzname or "ADT" in time.tzname
    # UTC instants around both 2026 America/Halifax transitions.
    # March 8 06:30 UTC is after the spring-forward gap (Sunday afternoon Beijing).
    # March 9 01:00:01 UTC is Monday 09:00:01 Beijing and still Sunday evening in Halifax.
    # November 1 05:30 and 06:30 UTC are the two 01:30 local times on the fall-back.
    # November 2 01:00:01 UTC is one second after the Monday 09:00:00 Beijing open.
    cases = (
        (
            datetime(2026, 3, 8, 6, 30, tzinfo=UTC),
            False,
            datetime(2026, 3, 9, 1, 0, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 3, 9, 1, 0, 1, tzinfo=UTC),
            True,
            datetime(2026, 3, 9, 2, 30, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 1, 5, 30, tzinfo=UTC),
            False,
            datetime(2026, 11, 2, 1, 0, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 1, 6, 30, tzinfo=UTC),
            False,
            datetime(2026, 11, 2, 1, 0, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 2, 1, 0, 1, tzinfo=UTC),
            True,
            datetime(2026, 11, 2, 2, 30, 0, tzinfo=UTC),
        ),
    )

    def snapshot():
        return [(is_open(moment, CFG), next_open(moment, CFG)) for moment, _, _ in cases]

    under_halifax = snapshot()
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        under_utc = snapshot()
    finally:
        os.environ["TZ"] = "America/Halifax"
        time.tzset()
    assert under_halifax == under_utc
    assert under_halifax == [(open_, nxt) for _, open_, nxt in cases]


def _quotes(leading: float, trailing: float = 100000.0):
    return {
        SPEC.leading_leg.symbol: LegQuote(
            SPEC.leading_leg.symbol, SPEC.leading_leg.symbol, leading
        ),
        SPEC.trailing_leg.symbol: LegQuote(
            SPEC.trailing_leg.symbol, SPEC.trailing_leg.symbol, trailing
        ),
    }


def _recording_market(polls: list[int], leading: float):
    class _Market:
        def poll(self):
            polls.append(1)
            return _quotes(leading)

    return _Market()


def test_idle_loop_does_not_poll_decide_or_close(tmp_path, monkeypatch, caplog, tz_halifax):
    def _boom(*args, **kwargs):
        raise AssertionError("strategy called while idle")

    monkeypatch.setattr("eagle.engine.decide", _boom)
    storage = Storage(tmp_path / "eagle.sqlite3")
    storage.insert_trade(
        "2026-12-09T01:00:01+00:00",
        NAME,
        "open",
        "long_leading",
        2,
        2,
        80000,
        100000,
        0.8,
        None,
    )
    storage.commit()
    polls: list[int] = []
    slept: list[float] = []

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        raise _IdleStop

    # 12:00 Beijing is the lunch break. A poll at 0.90 would close the long.
    engine = Engine(
        storage=storage,
        market=_recording_market(polls, 90000),
        executor=PaperExecutor(),
        pairs=(SPEC,),
        order_type="limit",
        clock=lambda: _at(12, 0, 0),
        sleeper=_sleep,
    )
    try:
        assert engine.position_for(NAME) is not None
        assert engine.position_for(NAME).side == "long_leading"
        with caplog.at_level(logging.INFO, logger="eagle.engine"):
            with pytest.raises(_IdleStop):
                engine.run(max_polls=1)
        assert polls == []
        assert slept == [IDLE_CHECK_SECONDS]
        assert engine.position_for(NAME) is not None
        assert engine.position_for(NAME).side == "long_leading"
        assert [(row["event"], row["side"]) for row in storage.rows("trades")] == [
            ("open", "long_leading"),
        ]
        assert storage.rows("orders") == []
        assert storage.rows("ticks") == []
        assert "idle outside GFEX session" in caplog.text
        assert "Beijing 2026-12-09T13:30:00+08:00" in caplog.text
        assert "local 2026-12-09T01:30:00-04:00" in caplog.text
    finally:
        storage.close()


def test_idle_sleep_does_not_run_past_the_next_open(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    slept: list[float] = []

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        raise _IdleStop

    engine = Engine(
        storage=storage,
        market=_recording_market([], 90000),
        executor=PaperExecutor(),
        pairs=(SPEC,),
        order_type="limit",
        clock=lambda: _at(8, 59, 59),
        sleeper=_sleep,
    )
    try:
        with pytest.raises(_IdleStop):
            engine.run(max_polls=1)
        assert slept == [1.0]
        assert slept[0] <= IDLE_CHECK_SECONDS
    finally:
        storage.close()


def test_run_polls_inside_a_session(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    polls: list[int] = []
    slept: list[float] = []
    engine = Engine(
        storage=storage,
        market=_recording_market(polls, 90000),
        executor=PaperExecutor(),
        pairs=(SPEC,),
        order_type="limit",
        clock=lambda: _at(10, 0, 0),
        sleeper=slept.append,
    )
    try:
        engine.run(max_polls=1)
        assert polls == [1]
        assert slept == []
        assert len(storage.rows("ticks")) == 1
        assert storage.rows("trades") == []
    finally:
        storage.close()


def test_enforce_false_polls_outside_a_session(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    polls: list[int] = []
    slept: list[float] = []
    engine = Engine(
        storage=storage,
        market=_recording_market(polls, 80000),
        executor=PaperExecutor(),
        pairs=(SPEC,),
        order_type="limit",
        clock=lambda: _at(12, 0, 0),
        sleeper=slept.append,
        ignore_sessions=True,
        **prime(storage, SPEC, "long"),
    )
    try:
        engine.run(max_polls=1)
        assert polls == [1]
        assert slept == []
        assert storage.rows("trades")[0]["event"] == "open"
    finally:
        storage.close()


def _gold_clock() -> SessionsConfig:
    return SessionsConfig(
        sessions=(
            SessionWindow(start="09:00:01", end="10:14:59"),
            SessionWindow(start="10:30:01", end="11:29:59"),
            SessionWindow(start="13:30:01", end="14:59:59"),
            SessionWindow(start="21:00:00", end="02:30:00"),
        )
    )


def test_overnight_window_belongs_to_the_start_weekday():
    clock = _gold_clock()
    friday_open = datetime(2026, 12, 11, 21, 0, 0, tzinfo=SH)
    saturday_end = datetime(2026, 12, 12, 2, 30, 0, tzinfo=SH)
    saturday_after = datetime(2026, 12, 12, 2, 30, 1, tzinfo=SH)
    monday_morning = datetime(2026, 12, 14, 0, 30, 0, tzinfo=SH)
    saturday_night = datetime(2026, 12, 12, 21, 0, 0, tzinfo=SH)
    assert friday_open.strftime("%A") == "Friday"
    assert is_open(friday_open, clock) is True
    assert is_open(saturday_end, clock) is True
    assert is_open(saturday_after, clock) is False
    assert is_open(monday_morning, clock) is False
    assert is_open(saturday_night, clock) is False
    inside = datetime(2026, 12, 12, 1, 0, 0, tzinfo=SH)
    assert is_open(inside, clock) is True
    nxt = next_open(inside, clock).astimezone(SH)
    assert nxt == datetime(2026, 12, 14, 9, 0, 1, tzinfo=SH)
    # Friday 22:00 is inside the night window. The next start is Monday morning,
    # not the Saturday continuation of the same window.
    friday_night = datetime(2026, 12, 11, 22, 0, 0, tzinfo=SH)
    assert next_open(friday_night, clock).astimezone(SH) == datetime(
        2026, 12, 14, 9, 0, 1, tzinfo=SH
    )
