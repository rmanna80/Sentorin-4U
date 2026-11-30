"""Holidays and busy days that change how a crowd behaves.

Federal holidays follow 5 U.S.C. 6103. "High-activity" days are the ones police
departments commonly staff up for because of drinking and late crowds. A
department adds its own (homecoming, a town festival) under custom dates.
"""

from __future__ import annotations

from datetime import date, timedelta


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def federal_holidays(year: int) -> dict[date, str]:
    return {
        date(year, 1, 1): "New Year's Day",
        _nth_weekday(year, 1, 0, 3): "Martin Luther King Jr. Day",
        _nth_weekday(year, 2, 0, 3): "Washington's Birthday",
        _last_weekday(year, 5, 0): "Memorial Day",
        date(year, 6, 19): "Juneteenth",
        date(year, 7, 4): "Independence Day",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        _nth_weekday(year, 10, 0, 2): "Columbus Day / Indigenous Peoples' Day",
        date(year, 11, 11): "Veterans Day",
        _nth_weekday(year, 11, 3, 4): "Thanksgiving Day",
        date(year, 12, 25): "Christmas Day",
    }


def high_activity_days(year: int) -> dict[date, str]:
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    return {
        date(year, 12, 31): "New Year's Eve",
        date(year, 1, 1): "New Year's Day (overnight)",
        date(year, 3, 17): "St. Patrick's Day",
        date(year, 5, 5): "Cinco de Mayo",
        date(year, 7, 4): "Independence Day",
        date(year, 10, 31): "Halloween",
        thanksgiving - timedelta(days=1): "Thanksgiving Eve",
    }


def day_factor(day: date, settings: dict) -> list[dict]:
    """Factors that apply to this date: [{"label", "value", "kind"}]."""
    out: list[dict] = []
    for c in settings.get("custom_dates") or []:
        raw = str(c.get("date", "")).strip()
        hit = raw == day.isoformat() or raw == day.strftime("%m-%d")
        if hit:
            out.append({"label": c.get("name") or "Department date", "value": float(c.get("factor", 1.0)),
                        "kind": "custom"})
    busy = high_activity_days(day.year).get(day)
    if busy:
        out.append({"label": f"{busy} (high-activity day)", "value": settings["high_activity_day_factor"],
                    "kind": "high_activity"})
    else:
        fed = federal_holidays(day.year).get(day)
        if fed:
            out.append({"label": f"{fed} (federal holiday)", "value": settings["holiday_factor"],
                        "kind": "holiday"})
    return out


def describe(day: date) -> dict:
    return {
        "date": day.isoformat(),
        "weekday": day.strftime("%A"),
        "federal_holiday": federal_holidays(day.year).get(day),
        "high_activity": high_activity_days(day.year).get(day),
    }
