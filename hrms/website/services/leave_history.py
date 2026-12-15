"""An employee's leave record, read by year.

HR, a HOD or an approver looking at someone's leave could only see what was
currently pending: the request pages filter to the open queue, and nothing
answered "when has this person taken leave, and how much of it, this year and
before". That is the question asked when approving the next request, running
an appraisal, or settling a dispute about a balance.

Financial years, not calendar years, because that is the year the rest of the
application counts in -- PayrollSettings.financial_year_start_month drives the
earned-leave generation already, so leave totals are read against the same
boundary. A company configured to start in April gets 1 Apr - 31 Mar; one
configured to start in January gets the calendar year, and the labels follow
("2026-27" against "2026") rather than pretending there is a split year.

Days are counted from LeaveApplication.working_dates(), the same source the
balance uses, so a Friday-to-Monday leave over a weekend counts as two days
here as well. A leave straddling the year boundary has each of its days
counted in the year that day falls in, rather than being attributed whole to
the year it started in -- otherwise the totals for two adjacent years would
each be wrong by the same few days, in opposite directions.
"""
from collections import OrderedDict
from datetime import date
from decimal import Decimal

DEFAULT_START_MONTH = 4  # April, matching MonthlyEarnedLeaves' own fallback


def start_month_for(company):
    """The month a financial year opens on for `company`, 1-12."""
    from website.models import PayrollSettings

    if company is None:
        return DEFAULT_START_MONTH
    settings = PayrollSettings.objects.filter(company=company).only(
        "financial_year_start_month").first()
    return getattr(settings, "financial_year_start_month", None) or DEFAULT_START_MONTH


def bounds(fy_start_year, start_month):
    """First and last day of the financial year opening in `fy_start_year`."""
    first = date(fy_start_year, start_month, 1)
    if start_month == 1:
        return first, date(fy_start_year, 12, 31)
    return first, date(fy_start_year + 1, start_month, 1) - _one_day()


def _one_day():
    from datetime import timedelta

    return timedelta(days=1)


def year_of(day, start_month):
    """Which financial year `day` falls in, as its opening year."""
    return day.year if day.month >= start_month else day.year - 1


def label(fy_start_year, start_month):
    """"2026-27" for a split year, "2026" when the year is the calendar one."""
    if start_month == 1:
        return str(fy_start_year)
    return f"{fy_start_year}-{str(fy_start_year + 1)[-2:]}"


def years_covered(applications, start_month, today):
    """Financial years to offer in the picker, newest first.

    Spans every year any leave touches, plus the current one, with no gaps.

    Both ends matter. Backwards, so a year in which someone took no leave is
    still selectable and answers "did they take any?" with an empty list
    rather than going missing from the dropdown and looking like a bug.
    Forwards, because leave is usually applied for before it is taken: a
    pending leave for next April is the single most common pending leave
    there is, and stopping at the current year would drop it from the totals
    and the list entirely.
    """
    current = year_of(today, start_month)
    earliest = latest = current
    for leave in applications:
        earliest = min(earliest, year_of(leave.start_date, start_month))
        latest = max(latest, year_of(leave.end_date or leave.start_date, start_month))
    return list(range(latest, earliest - 1, -1))


def day_count(leave):
    """`leave`'s working days, split by the dates they fall on.

    Returns (total, {date: 1}) -- the dates rather than just a number, so the
    caller can attribute each day to the financial year it falls in without
    asking the database a second time. working_dates() queries holidays and
    weekly offs, so it is called exactly once per application.

    A half day is 0.5 and only ever covers one date, mirroring total_days();
    a range that turns out to be nothing but weekly offs and holidays is 0,
    which is a real state -- such a leave cannot be applied for now, but older
    rows predate that rule.
    """
    dates = leave.working_dates()
    if leave.is_half_day:
        return (Decimal("0.50"), {dates[0]: Decimal("0.50")}) if len(dates) == 1 else (Decimal("0.00"), {})
    return Decimal(len(dates)), {day: Decimal(1) for day in dates}


def tally(applications, start_month, today):
    """Per-financial-year totals, newest year first.

    Also sets `.days` on each application, so the detail list below the
    summary shows the same number the summary added up rather than
    recomputing it.
    """
    years = years_covered(applications, start_month, today)
    rows = OrderedDict(
        (year, {
            "year": year, "label": label(year, start_month),
            "first": bounds(year, start_month)[0], "last": bounds(year, start_month)[1],
            "approved": Decimal("0.00"), "pending": Decimal("0.00"),
            "lwp": Decimal("0.00"), "applications": 0, "rejected": 0,
        })
        for year in years
    )
    for leave in applications:
        status = (leave.status or "").lower()
        total, by_date = day_count(leave)
        leave.days = total

        per_year = {}
        for day, amount in by_date.items():
            year = year_of(day, start_month)
            per_year[year] = per_year.get(year, Decimal("0.00")) + amount
        if not per_year:
            # No working days at all: still count the application against the
            # year it was asked for, so it is not silently absent.
            per_year = {year_of(leave.start_date, start_month): Decimal("0.00")}

        for year, days in per_year.items():
            row = rows.get(year)
            if row is None:
                continue
            row["applications"] += 1
            if status == "approved":
                row["approved"] += days
                if leave.leave_type == "LWP":
                    row["lwp"] += days
            elif status == "pending":
                row["pending"] += days
            elif status == "rejected":
                row["rejected"] += 1
    return list(rows.values())
