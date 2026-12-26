from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def utcnow() -> datetime:
    return datetime.now(UTC)


def ist_date(moment: datetime) -> date:
    return moment.astimezone(IST).date()


def shift_window(work_date: date, start: time, end: time) -> tuple[datetime, datetime]:
    """UTC start and end. A night shift belongs to the IST date on which it starts."""
    end_date = work_date if end > start else work_date + timedelta(days=1)
    return (
        datetime.combine(work_date, start, IST).astimezone(UTC),
        datetime.combine(end_date, end, IST).astimezone(UTC),
    )
