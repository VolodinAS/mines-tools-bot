from datetime import datetime, time, timedelta, timezone as tz
from zoneinfo import ZoneInfo


SAMARA_TZ = ZoneInfo("Europe/Samara")
UTC = tz.utc


def _start_of_day(value: datetime) -> datetime:
    local = value.astimezone(SAMARA_TZ)
    return datetime.combine(local.date(), time.min, tzinfo=SAMARA_TZ)


def get_period_bounds(period: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    """Return [start, end) bounds for a price-report period in Samara time."""
    current = (now or datetime.now(UTC)).astimezone(SAMARA_TZ)
    today = _start_of_day(current)

    if period == "today":
        return today, current
    if period == "yesterday":
        return today - timedelta(days=1), today

    monday = today - timedelta(days=today.weekday())
    if period == "week":
        return monday, current
    if period == "previous_week":
        return monday - timedelta(days=7), monday

    month_start = today.replace(day=1)
    if period == "month":
        return month_start, current
    if period == "previous_month":
        previous_month_end = month_start
        previous_month_start = (month_start - timedelta(days=1)).replace(day=1)
        return previous_month_start, previous_month_end

    raise ValueError(f"Unknown price period: {period}")


def to_utc_naive(value: datetime) -> datetime:
    """Convert an aware datetime to the naive UTC form used by SQLite here."""
    return value.astimezone(UTC).replace(tzinfo=None)
