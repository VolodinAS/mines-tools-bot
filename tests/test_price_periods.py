from datetime import datetime, timezone as tz

from app.price_periods import SAMARA_TZ, get_period_bounds


def local(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=SAMARA_TZ)


def test_current_periods_use_samara_boundaries():
    now = local("2026-12-16T14:30:00")
    assert get_period_bounds("today", now) == (local("2026-12-16T00:00:00"), now)
    assert get_period_bounds("week", now) == (local("2026-12-14T00:00:00"), now)
    assert get_period_bounds("month", now) == (local("2026-12-01T00:00:00"), now)


def test_previous_periods_are_half_open():
    now = local("2026-12-16T14:30:00")
    assert get_period_bounds("yesterday", now) == (
        local("2026-12-15T00:00:00"),
        local("2026-12-16T00:00:00"),
    )
    assert get_period_bounds("previous_week", now) == (
        local("2026-12-07T00:00:00"),
        local("2026-12-14T00:00:00"),
    )
    assert get_period_bounds("previous_month", now) == (
        local("2026-11-01T00:00:00"),
        local("2026-12-01T00:00:00"),
    )


def test_previous_month_crosses_year_boundary():
    now = local("2027-01-03T10:00:00")
    assert get_period_bounds("previous_month", now) == (
        local("2026-12-01T00:00:00"),
        local("2027-01-01T00:00:00"),
    )
