"""Jurisdiction presets: weekend days, holidays, time zone and currency. A starting point, never authority: the
working paper shows the lists actually used, and holidays can be edited per run."""
from __future__ import annotations

from datetime import date

JURISDICTIONS = ("uk", "india", "other")

# England and Wales bank holidays. Verify against gov.uk/bank-holidays before each release.
UK_BANK_HOLIDAYS = {
    2025: ["01-01", "04-18", "04-21", "05-05", "05-26", "08-25", "12-25", "12-26"],
    2026: ["01-01", "04-03", "04-06", "05-04", "05-25", "08-31", "12-25", "12-28"],
    2027: ["01-01", "03-26", "03-29", "05-03", "05-31", "08-30", "12-27", "12-28"],
}
UK_COVERAGE = "2025 to 2027"
INDIA_FIXED_DAYS = ["01-26", "08-15", "10-02"]  # Republic Day, Independence Day, Gandhi Jayanti; states add their own

BASE = {
    "uk": {"weekend_days": [6, 7], "timezone": "Europe/London", "currency": "GBP"},
    "india": {"weekend_days": [7], "timezone": "Asia/Kolkata", "currency": "INR"},
    "other": {"weekend_days": [6, 7], "timezone": "UTC", "currency": ""},
}


def holidays_for(jurisdiction: str, start: date | None = None, end: date | None = None) -> list[str]:
    """ISO dates. With a period, only those inside it; without, every year the preset covers."""
    days: list[str] = []
    if jurisdiction == "uk":
        days = [f"{y}-{md}" for y, mds in UK_BANK_HOLIDAYS.items() for md in mds]
    elif jurisdiction == "india":
        years = range((start or date(2025, 1, 1)).year, (end or date(2027, 12, 31)).year + 1)
        days = [f"{y}-{md}" for y in years for md in INDIA_FIXED_DAYS]
    if start and end:
        days = [d for d in days if start.isoformat() <= d <= end.isoformat()]
    return sorted(days)


def preset(jurisdiction: str, start: date | None = None, end: date | None = None) -> dict:
    if jurisdiction not in BASE:
        raise ValueError(f"jurisdiction must be one of {', '.join(JURISDICTIONS)}")
    return {**BASE[jurisdiction], "weekend_days": list(BASE[jurisdiction]["weekend_days"]),
            "holidays": holidays_for(jurisdiction, start, end)}


def all_presets() -> dict:
    return {j: preset(j) for j in JURISDICTIONS}
