"""How long an employee has to raise a correction or a comp-off.

A query about 4 April is raised while people still remember 4 April. Left
open indefinitely, attendance corrections arrive months later against
periods that have already been reported on, and nobody -- the employee, the
approver or payroll -- can tell any more whether the claim is true. So each
company sets a window: `PayrollSettings.request_window_days`, counted from
the date in question, so 10 days means 4 April can be raised up to and
including 14 April -- the day itself plus ten more.

Two things this deliberately is not:

* **Not the payroll lock.** That one (website/utils/payroll_lock.py) exists
  because a finalized run is history and must not move, and it binds
  everyone without exception. This is a deadline for employees, and HR or
  Admin raising on somebody's behalf are not bound by it -- a dispute that
  surfaces in June about April still needs a way in. Both checks run; a
  date can fail either.

* **Not opt-in.** The migration that added the field writes 10 into every
  existing company, so the deadline is live everywhere the moment it is
  applied -- the window was asked for, not merely made available. Clearing
  the field turns it off for that one company.

The window is read from the *employee's company*, not a global setting, so
one company tightening to 3 days does not tighten anybody else.
"""
from datetime import timedelta

from django.utils import timezone

from ..models import PayrollSettings

# What a company with no PayrollSettings row gets. The same 10 the field
# itself defaults to, so the deadline holds everywhere rather than quietly
# not applying to whichever companies were never fully set up -- a window
# with a hole in it is not a window. A company that genuinely wants none
# says so by saving settings with the field cleared.
DEFAULT_WINDOW_DAYS = 10


def window_days(company):
    """The company's window, or None when there is no deadline."""
    if not company:
        return DEFAULT_WINDOW_DAYS
    settings = PayrollSettings.objects.filter(company=company).only("request_window_days").first()
    if settings is None:
        return DEFAULT_WINDOW_DAYS
    days = settings.request_window_days
    # 0 would mean "raise it on the day or never", which is not a policy
    # anybody wants and is far more likely to be an empty box that saved as
    # a zero. Treated as no deadline rather than locking everything out.
    return days or None


def deadline_for(company, day):
    """The last date on which `day` can still be raised, or None.

    Counted from `day` and inclusive of the deadline itself: with a 10-day
    window, 4 April returns 14 April, and a request filed on 14 April is in
    time. 15 April is too late.

    So the employee gets the day itself plus ten more, eleven dates in all.
    That is the requirement as stated ("4 April ... only till 14 April"),
    and it is the generous reading of the two -- worth preferring, because
    the cost of a day too many is a late request and the cost of a day too
    few is a correct request refused.
    """
    days = window_days(company)
    if days is None or day is None:
        return None
    return day + timedelta(days=days)


def is_open(company, day, today=None):
    """Whether `day` can still be raised by the employee themselves."""
    deadline = deadline_for(company, day)
    if deadline is None:
        return True
    return (today or timezone.localdate()) <= deadline


def window_error(company, day, *, action="raise this request", today=None):
    """A sentence explaining the refusal, or None when the date is open.

    Returns the message rather than raising, so each caller can answer in
    whatever shape its own endpoint already uses -- these views reply with
    JSON, the templates want a tooltip, and an exception would have to be
    unwrapped in both.
    """
    if day is None or is_open(company, day, today=today):
        return None
    deadline = deadline_for(company, day)
    days = window_days(company)
    return (
        f"Cannot {action}: {day:%d %b %Y} closed on {deadline:%d %b %Y}. "
        f"Requests must be raised within {days} day{'' if days == 1 else 's'} "
        f"of the date they are about. Contact HR if this is still outstanding."
    )


def earliest_open_date(company, today=None):
    """The oldest date an employee may still raise, or None.

    For the `min` attribute on a date picker, so the form refuses an old
    date before it is submitted rather than after. The mirror of
    deadline_for: a date is open exactly when it is on or after this.
    """
    days = window_days(company)
    if days is None:
        return None
    return (today or timezone.localdate()) - timedelta(days=days)
