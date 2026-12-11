"""Beijing labels for timestamps the engine stored in UTC.

Charts and the trades table share this helper. It does not import Plotly.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

# China Standard Time, no daylight-saving transition. The label always says UTC+8.
_BEIJING = ZoneInfo("Asia/Shanghai")


def parse_utc(ts: object) -> datetime:
    """Read one stored ``ts`` as a timezone-aware UTC instant.

    A trailing ``Z`` is UTC. A string with no offset is UTC, not the host's
    local zone.
    """
    text = str(ts).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def format_beijing(ts: object) -> str:
    """Format one stored ``ts`` as Beijing wall time.

    The engine writes ``datetime.isoformat()`` of a timezone-aware UTC clock,
    for example ``2026-12-08T02:00:00+00:00``. The label is
    ``YYYY-MM-DD HH:MM:SS Beijing (UTC+8)``.
    """
    local = parse_utc(ts).astimezone(_BEIJING)
    return local.strftime("%Y-%m-%d %H:%M:%S") + " Beijing (UTC+8)"


def beijing_date(ts: object) -> str:
    """Calendar date of a stored ``ts`` in Asia/Shanghai, ``YYYY-MM-DD``.

    Same UTC parse and ``Asia/Shanghai`` zone as ``format_beijing``. The host
    timezone is not consulted. ``2026-03-02T16:00:00Z`` is ``2026-03-03``.
    """
    return parse_utc(ts).astimezone(_BEIJING).date().isoformat()
