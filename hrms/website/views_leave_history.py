"""Look up one employee's leave record, by financial year.

The request pages (views_requests.history) answer "what is waiting for a
decision"; they default to the pending queue and are organised by request, not
by person. Nothing answered "when has this person taken leave, and how much,
this year and before" -- the question an approver asks before deciding the
next request, and the one HR asks at appraisal time or when someone disputes
a balance.

Who may read whose:

* Super Admin, Admin, Payroll Officer and HR hold leave_management:view, so
  they read anyone's, scoped to their own company when they are not a
  global-access role (get_company_filter decides that, as everywhere else).
* A HOD or anyone else with reportees reads their own team -- the whole
  subtree under them, matching Team Attendance and is_reporting_line_of, so
  nobody is shown a row whose detail they would then be refused.
* Everyone reads their own.

Deliberately no company-wide access for a HOD: the reporting line is where
their authority comes from, and leave is attendance data about a named
colleague, not a roster.
"""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from website.models import Employee, LeaveApplication
from website.services import leave_history
from website.utils.permissions import has_feature_permission


def _reads_everyone(user):
    return (user.is_superuser or user.is_staff
            or has_feature_permission(user, "leave_management", "view"))


def readable_employees(user):
    """Employees whose leave record `user` may open, as a queryset.

    A queryset rather than a list because it is both the picker's options and
    the permission check for a chosen employee -- one definition, so the
    dropdown can never offer somebody the page then refuses.
    """
    from website.dashboard_reports import reporting_tree
    from website.views import get_company_filter

    people = Employee.objects.select_related("company").order_by(
        "first_name", "last_name", "employee_code")
    if _reads_everyone(user):
        company = get_company_filter(user)
        return people.filter(company=company) if company else people

    me = getattr(user, "employee_profile", None)
    if me is None:
        return people.none()
    # Their own record plus everyone under them, however deep. reporting_tree
    # already excludes the employee themselves, hence the explicit pk.
    return people.filter(Q(pk=me.pk) | Q(pk__in=reporting_tree(me).values("pk")))


@login_required
def leave_history_view(request):
    """The page: pick a person, pick a year, see the leave they took.

    `?employee=` and `?year=` rather than a path segment, so the filters
    survive a bookmark and the employee directory can deep-link straight to
    one person's record.
    """
    people = readable_employees(request.user)
    today = timezone.localdate()

    employee = None
    raw_employee = (request.GET.get("employee") or "").strip()
    if raw_employee.isdigit():
        # Filtered through `people`, so an id the viewer may not read is a 404
        # rather than a leaked name -- and so a HOD guessing ids learns
        # nothing about who exists outside their team.
        employee = get_object_or_404(people, pk=int(raw_employee))
    elif not raw_employee:
        # Default to themselves when they have a record, so the page opens on
        # something useful rather than an empty picker.
        own = getattr(request.user, "employee_profile", None)
        if own is not None and people.filter(pk=own.pk).exists():
            employee = own

    context = {
        "people": people, "employee": employee, "today": today,
        "can_read_others": _reads_everyone(request.user) or people.count() > 1,
    }
    if employee is None:
        return render(request, "leave_balance/leave_history.html", context)

    start_month = leave_history.start_month_for(employee.company)
    applications = list(
        LeaveApplication.objects.filter(employee=employee)
        .select_related("work_handover_to")
        .order_by("-start_date", "-pk")
    )
    years = leave_history.tally(applications, start_month, today)

    current_year = leave_history.year_of(today, start_month)
    raw_year = (request.GET.get("year") or "").strip()
    if raw_year == "all":
        selected = None
    elif raw_year.lstrip("-").isdigit():
        selected = int(raw_year)
    else:
        selected = current_year

    if selected is None:
        shown = applications
        period = None
    else:
        first, last = leave_history.bounds(selected, start_month)
        # Overlapping, not contained: a leave running 28 Mar - 3 Apr belongs on
        # both years' pages, and its days are already split between them in the
        # totals above.
        shown = [leave for leave in applications
                 if leave.start_date <= last and leave.end_date >= first]
        period = {"year": selected, "label": leave_history.label(selected, start_month),
                  "first": first, "last": last}

    context.update({
        "years": years,
        "selected_year": selected,
        "period": period,
        "current_year": current_year,
        "start_month": start_month,
        "summary": next((row for row in years if row["year"] == selected), None),
        "page": Paginator(shown, 25).get_page(request.GET.get("page")),
        "total_applications": len(applications),
    })
    return render(request, "leave_balance/leave_history.html", context)
