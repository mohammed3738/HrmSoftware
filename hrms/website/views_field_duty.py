"""Field Duty: the two buttons a field employee works from, and the log the
office reads.

Kept out of website/views.py for the same reason views_biometric.py is --
that file is already 12,000 lines and this is a self-contained piece.

The shape of the thing
----------------------
One record per trip out (website/models.py, FieldDuty). Start Field Duty
opens it, End Field Duty closes it, and both ends capture the same three
pieces of evidence: the time, the place and a photograph of who it was. A
client meeting additionally stays Pending Report until its minutes are
uploaded; everything else completes when the employee gets back.

What is trusted and what is not
-------------------------------
The timestamps come from the server clock, never from the request. A
browser could claim any `started_at` it liked, and this record's whole
purpose is to be evidence about when somebody was somewhere.

The coordinates and the selfie necessarily come from the device, so they
are evidence of what the device reported, not proof of fact -- which is why
`start_accuracy_m` is kept and shown: a fix with a 2 km accuracy radius was
a network lookup, not GPS, and must not be read as a location. What the
server can enforce is that *something* was captured, and it does: a punch
with no photo or no coordinates is refused rather than stored half-blind.

The selfies are faces and the coordinates are an employee's movements, so
neither is ever served from a raw /media/ URL (nginx serves those with no
authentication at all -- DEPLOYMENT.md, tracker D-23). They go through
field_duty_selfie below, behind a permission check.
"""
import csv
import datetime
import os
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.core.files.images import get_image_dimensions
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from .models import Attendance, Branch, Company, FieldDuty
from .services import field_duty as field_duty_service
from .utils.permissions import can_access_employee_record

# A phone selfie is a few hundred KB. The page downscales to 720px wide
# before uploading, so anything near this ceiling is not a selfie.
SELFIE_MAX_BYTES = getattr(settings, "FIELD_DUTY_SELFIE_MAX_BYTES", 5 * 1024 * 1024)
REPORT_MAX_BYTES = getattr(settings, "FIELD_DUTY_REPORT_MAX_BYTES", 10 * 1024 * 1024)

# Minutes of Meeting arrive as a document or a photo of a signed sheet.
# An allow-list rather than a block-list: nothing validates the content of
# an upload, so anything that could execute in this origin stays out
# (_NEVER_INLINE_EXTENSIONS in views.py forces a download for those that
# slip in by another route, but there is no reason to accept them here).
REPORT_EXTENSIONS = frozenset({
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".txt", ".rtf",
    ".jpg", ".jpeg", ".png", ".webp", ".heic",
})

SELFIE_SIDES = {"start": "start_selfie", "end": "end_selfie"}


# ---------------------------------------------------------------------------
# Request parsing
# ---------------------------------------------------------------------------

class CaptureError(ValidationError):
    """Something the employee can fix, phrased for them rather than for a log."""


def _employee_or_none(user):
    return getattr(user, "employee_profile", None)


def _parse_coordinate(raw, name, limit):
    if raw in (None, ""):
        raise CaptureError(
            "Location is required for a field duty punch. Allow location "
            "access for this site and try again."
        )
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise CaptureError(f"{name} is not a number.")
    if not (-limit <= value <= limit):
        raise CaptureError(f"{name} is out of range.")
    # The column is DecimalField(max_digits=9, decimal_places=6): about
    # 10 cm of precision, which is finer than any phone reports.
    return value.quantize(Decimal("0.000001"))


def _parse_accuracy(raw):
    if raw in (None, ""):
        return None
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    # Anything beyond this is a nonsense reading, not a location.
    return min(value, 100000)


def _parse_location(post):
    return {
        "latitude": _parse_coordinate(post.get("latitude"), "Latitude", 90),
        "longitude": _parse_coordinate(post.get("longitude"), "Longitude", 180),
        "accuracy_m": _parse_accuracy(post.get("accuracy")),
    }


def _validated_selfie(files):
    upload = files.get("selfie")
    if not upload:
        raise CaptureError(
            "A selfie is required for a field duty punch. Allow camera "
            "access for this site and try again."
        )
    if upload.size > SELFIE_MAX_BYTES:
        raise CaptureError(
            f"That photo is {upload.size // 1024} KB, over the "
            f"{SELFIE_MAX_BYTES // 1024 // 1024} MB limit."
        )
    # Not the content type the browser claims -- that is caller-supplied
    # text. get_image_dimensions actually decodes the header, so a renamed
    # file fails here.
    try:
        width, height = get_image_dimensions(upload)
    except Exception:
        width = height = None
    if not width or not height:
        raise CaptureError("That file is not an image.")
    upload.seek(0)
    return upload


def _validated_report(files):
    upload = files.get("report")
    if not upload:
        raise CaptureError("Choose the file to upload.")
    if upload.size > REPORT_MAX_BYTES:
        raise CaptureError(
            f"That file is over the {REPORT_MAX_BYTES // 1024 // 1024} MB limit."
        )
    extension = os.path.splitext(upload.name)[1].lower()
    if extension not in REPORT_EXTENSIONS:
        raise CaptureError(
            "That file type isn't accepted. Upload a PDF, Word or Excel "
            "document, or a photo."
        )
    return upload


def _error(exc, status=400):
    message = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
    return JsonResponse({"success": False, "error": message}, status=status)


def _attendance_note(outcome):
    """One sentence about what the punch did to the day's attendance."""
    if outcome.get("applied"):
        parts = []
        if outcome.get("in_time"):
            parts.append(f"in-time {outcome['in_time']:%H:%M}")
        if outcome.get("out_time"):
            parts.append(f"out-time {outcome['out_time']:%H:%M}")
        return "Today's attendance now shows " + " and ".join(parts) + "."
    if outcome.get("skipped"):
        return "Attendance was not changed: " + outcome["skipped"]
    return ""


# ---------------------------------------------------------------------------
# The employee's own page
# ---------------------------------------------------------------------------

@login_required
def field_duty_home(request):
    """Start / End Field Duty, plus this employee's own recent duties.

    Not feature-gated: like My Attendance and Leave Apply, this is
    self-service and only ever reads request.user's own records, so there is
    no other employee's data here to get wrong.
    """
    employee = _employee_or_none(request.user)
    if employee is None:
        from django.contrib import messages
        messages.error(request, "Your account isn't linked to an employee profile.")
        return redirect("login")

    today = timezone.localdate()
    duties = FieldDuty.objects.filter(employee=employee)

    # The history is browsed a month at a time -- a payroll month, so that it
    # lines up with the attendance and the payslip for the same period. The
    # open duty and anything awaiting a report are deliberately *not*
    # month-filtered: they are live work, and hiding them because the employee
    # was looking at last month would hide the End button itself.
    month_start, month_end, month_value = month_range(
        request.GET.get("month"), employee.company)

    return render(request, "field_duty/home.html", {
        "employee": employee,
        "open_duty": duties.filter(ended_at__isnull=True).first(),
        "month_duties": list(duties.filter(
            duty_date__gte=month_start, duty_date__lte=month_end,
        )),
        "month_value": month_value,
        "month_start": month_start,
        "month_end": month_end,
        "awaiting_report": list(duties.filter(status=FieldDuty.Status.PENDING_REPORT)),
        "today_attendance": Attendance.objects.filter(employee=employee, date=today).first(),
        "activities": FieldDuty.Activity.choices,
        "report_required_activities": [a.value for a in FieldDuty.REPORT_REQUIRED_ACTIVITIES],
        "today": today,
    })


@login_required
@require_POST
def field_duty_start(request):
    """Open a duty. Server clock, device location, live selfie."""
    employee = _employee_or_none(request.user)
    if employee is None:
        return JsonResponse(
            {"success": False, "error": "Your account isn't linked to an employee profile."},
            status=403,
        )

    activity = (request.POST.get("activity") or "").strip()
    if activity not in FieldDuty.Activity.values:
        return JsonResponse({"success": False, "error": "Choose what you are going out for."}, status=400)

    try:
        location = _parse_location(request.POST)
        selfie = _validated_selfie(request.FILES)
    except ValidationError as exc:
        return _error(exc)

    started_at = timezone.now()

    try:
        with transaction.atomic():
            duty = FieldDuty(
                employee=employee,
                activity=activity,
                purpose=(request.POST.get("purpose") or "").strip()[:255],
                notes=(request.POST.get("notes") or "").strip(),
                started_at=started_at,
                start_latitude=location["latitude"],
                start_longitude=location["longitude"],
                start_accuracy_m=location["accuracy_m"],
                start_selfie=selfie,
            )
            duty.save()
    except IntegrityError:
        # one_open_field_duty_per_employee. Two taps, or a second device.
        return JsonResponse({
            "success": False,
            "error": "You already have a field duty running. End that one first.",
        }, status=409)

    outcome = field_duty_service.apply_to_attendance(duty)

    return JsonResponse({
        "success": True,
        "duty_id": duty.id,
        "message": f"{duty.get_activity_display()} started at "
                   f"{timezone.localtime(duty.started_at):%H:%M}.",
        "attendance_note": _attendance_note(outcome),
        "redirect": "",
    })


@login_required
@require_POST
def field_duty_end(request):
    """Close the caller's own open duty."""
    employee = _employee_or_none(request.user)
    if employee is None:
        return JsonResponse(
            {"success": False, "error": "Your account isn't linked to an employee profile."},
            status=403,
        )

    duty = FieldDuty.objects.filter(employee=employee, ended_at__isnull=True).first()
    if duty is None:
        return JsonResponse(
            {"success": False, "error": "You have no field duty running."}, status=404,
        )

    try:
        location = _parse_location(request.POST)
        selfie = _validated_selfie(request.FILES)
    except ValidationError as exc:
        return _error(exc)

    duty.ended_at = timezone.now()
    duty.end_latitude = location["latitude"]
    duty.end_longitude = location["longitude"]
    duty.end_accuracy_m = location["accuracy_m"]
    duty.end_selfie = selfie
    closing_notes = (request.POST.get("notes") or "").strip()
    if closing_notes:
        duty.notes = (duty.notes + "\n" if duty.notes else "") + closing_notes
    duty.save()

    outcome = field_duty_service.apply_to_attendance(duty)

    pending = duty.status == FieldDuty.Status.PENDING_REPORT
    message = f"{duty.get_activity_display()} ended at {timezone.localtime(duty.ended_at):%H:%M} ({duty.duration_display})."
    if pending:
        message += f" Upload the {duty.report_label} to close it."

    return JsonResponse({
        "success": True,
        "duty_id": duty.id,
        "status": duty.status,
        "pending_report": pending,
        "report_label": duty.report_label,
        "message": message,
        "attendance_note": _attendance_note(outcome),
    })


@login_required
@require_POST
def field_duty_upload_report(request, pk):
    """Attach the Minutes of Meeting (or field report) that closes a duty.

    The employee uploads their own; whoever may edit the field duty log can
    upload on anyone's behalf, for the employee who sends the minutes by
    email instead.
    """
    duty = get_object_or_404(FieldDuty.objects.select_related("employee"), pk=pk)

    own = _employee_or_none(request.user) == duty.employee
    if not own and not can_access_employee_record(
        request.user, duty.employee, "field_duty", "edit",
    ):
        raise PermissionDenied

    if duty.is_open:
        return JsonResponse({
            "success": False,
            "error": "End the field duty before uploading its report.",
        }, status=400)

    try:
        upload = _validated_report(request.FILES)
    except ValidationError as exc:
        return _error(exc)

    duty.report = upload
    duty.report_notes = (request.POST.get("report_notes") or "").strip()
    duty.report_uploaded_at = timezone.now()
    duty.save()

    return JsonResponse({
        "success": True,
        "status": duty.status,
        "message": f"{duty.report_label} uploaded. This duty is now {duty.get_status_display().lower()}.",
    })


# ---------------------------------------------------------------------------
# The office's log
# ---------------------------------------------------------------------------

def month_range(raw, company=None):
    """'YYYY-MM' -> (first day, last day, 'YYYY-MM') of that *payroll* month.

    A month here means the company's payroll cycle, not 1st-to-31st: on a
    27-to-26 cycle, November is 27 Oct - 26 Nov. Field duty is read next to
    the attendance and the payslip for the same period, so a calendar month
    put the opening days of every run on the previous page and dropped the
    closing days of the one before it -- the log disagreed with the payroll
    it is evidence for.

    November is 27 Oct - 26 Nov rather than 27 Nov - 26 Dec because a cycle
    is named after the month it ENDS in, which is how payroll runs are
    labelled everywhere else (test_payroll_month_label).

    `company` picks whose cycle applies. A company with none configured, or
    no company at all (the log's "All companies"), falls back to the cycle
    most companies use, as the attendance pages do; with none configured
    anywhere, _compute_payroll_dates gives the calendar month, which is what
    this did before.

    Returned as a triple so the template can put the value straight back
    into its <input type="month"> without reformatting it, and a junk or
    missing value quietly becomes the current payroll month rather than an
    error page -- this is a filter, not a form submission.
    """
    # Imported here, not at module scope: website.views is the 12,000-line
    # module this file was split out of, and urls.py imports both.
    from .views import (
        _compute_payroll_dates, _payroll_settings_with_cycle,
        get_payroll_period_for_date,
    )

    cycle = _payroll_settings_with_cycle(company)
    year = month = None
    if raw:
        try:
            parsed = datetime.datetime.strptime(raw.strip(), "%Y-%m")
            year, month = parsed.year, parsed.month
        except (ValueError, AttributeError):
            pass
    if year is None:
        # Today's payroll month, which is not today's calendar month: on the
        # 28th of a 27-to-26 cycle the open period is already next month's,
        # and that is the one the employee is punching into today.
        end = get_payroll_period_for_date(cycle, timezone.localdate())[1] if cycle else timezone.localdate()
        year, month = end.year, end.month
    first, last = _compute_payroll_dates(cycle, year, month)
    return first, last, f"{year:04d}-{month:02d}"


# Who a Field Duty Log reader may see.
SCOPE_EVERYONE = "everyone"
SCOPE_TEAM = "team"


def log_scope(user):
    """(scope, viewer) for the log, or (None, None) for somebody who may not
    open it at all.

    Two separate ways in, and they answer different questions:

    * `field_duty:view` is a company-wide grant -- Admin, HR, Payroll
      Officer. It is a role decision, taken on the Roles & Permissions page.
    * sitting on somebody's reporting line is not a role at all. A team
      leader or manager is whoever a department or an employee record points
      at, so it cannot be granted from the permission matrix, and giving
      HOD the company-wide right instead would show one team's leader every
      other team as well. They get their own reportees, from the same
      reporting line that already routes approvals to them.
    """
    if user.is_superuser or user.is_staff:
        return SCOPE_EVERYONE, None
    from .utils.permissions import has_feature_permission
    if has_feature_permission(user, "field_duty", "view"):
        return SCOPE_EVERYONE, None

    viewer = _employee_or_none(user)
    if viewer is not None and _reportee_filter(viewer, exclude_self=True).exists():
        return SCOPE_TEAM, viewer
    return None, None


def _reportee_filter(viewer, exclude_self=False):
    from .models import Employee

    reports_to_viewer = Q(reporting_person_id=viewer.pk) | Q(manager_id=viewer.pk)
    if exclude_self:
        return Employee.objects.filter(reports_to_viewer).exclude(pk=viewer.pk)
    return Employee.objects.filter(reports_to_viewer | Q(pk=viewer.pk))


def _can_see_employees_duty(user, employee):
    """Own record, the company-wide grant, or being this employee's own
    reporting person or manager."""
    if can_access_employee_record(user, employee, "field_duty", "view"):
        return True
    viewer = _employee_or_none(user)
    if viewer is None:
        return False
    return viewer.id in {employee.reporting_person_id, employee.manager_id}


def filtered_duties(request, scope, viewer):
    """(queryset, chosen) -- what this reader asked for, inside what they
    may see.

    Split out of the log view so the CSV download runs the *same* query.
    An export that rebuilt its own filters would eventually disagree with
    the page above it, and the way that goes wrong is not a missing row
    but an extra one: a team leader downloading somebody else's branch.
    Scope is applied here, in the same expression as the filters, so it
    cannot be the step the export forgets.

    `chosen` carries the filter values back for the form to redraw and for
    the download to name its file after.
    """
    duties = FieldDuty.objects.select_related(
        "employee", "employee__company", "employee__branch",
    )
    if scope == SCOPE_TEAM:
        # Their own duties belong on their team's list too -- a team leader
        # goes out to meetings like everyone else.
        duties = duties.filter(employee__in=_reportee_filter(viewer))

    # Read before the month filter, because the payroll cycle a month means
    # is the selected company's. With "All companies" there is no one answer,
    # so month_range falls back to the cycle most of them share.
    company_id = request.GET.get("company") or ""
    company = Company.objects.filter(pk=int(company_id)).first() if company_id.isdigit() else None
    if company:
        duties = duties.filter(employee__company_id=company.pk)
    else:
        company_id = ""

    # Branch is the employee's, not the duty's: a field duty happens
    # wherever the client is, so asking "which branch" can only mean the
    # branch the person is posted to. That is what a branch manager wants
    # and what the payroll and attendance pages already mean by it.
    branch_id = request.GET.get("branch") or ""
    branch = Branch.objects.filter(pk=int(branch_id)).first() if branch_id.isdigit() else None
    if branch:
        duties = duties.filter(employee__branch_id=branch.pk)
    else:
        branch_id = ""

    month_start, month_end, month_value = month_range(request.GET.get("month"), company)
    duties = duties.filter(duty_date__gte=month_start, duty_date__lte=month_end)

    employee_id = request.GET.get("employee") or ""
    if employee_id.isdigit():
        duties = duties.filter(employee_id=int(employee_id))

    status = request.GET.get("status") or ""
    if status in FieldDuty.Status.values:
        duties = duties.filter(status=status)

    activity = request.GET.get("activity") or ""
    if activity in FieldDuty.Activity.values:
        duties = duties.filter(activity=activity)

    search = (request.GET.get("q") or "").strip()
    for term in search.split(maxsplit=7):
        duties = duties.filter(
            Q(employee__first_name__icontains=term)
            | Q(employee__last_name__icontains=term)
            | Q(employee__employee_code__icontains=term)
            | Q(purpose__icontains=term)
        )

    return duties, {
        "company_id": company_id, "company": company,
        "branch_id": branch_id, "branch": branch,
        "employee_id": employee_id, "status": status, "activity": activity,
        "search": search, "month_start": month_start, "month_end": month_end,
        "month_value": month_value,
    }


def _filter_people(scope, viewer):
    """Exactly who this reader may see, for the employee dropdown -- so it
    cannot be used to probe for people outside their scope."""
    if scope == SCOPE_TEAM:
        return _reportee_filter(viewer).order_by("first_name", "last_name")
    from .models import Employee
    return Employee.objects.filter(status="Active").order_by("first_name", "last_name")


@login_required
def field_duty_log(request):
    """Field duty for everybody, or for one leader's own team.

    Not `@feature_required`: that decorator can only ask about the role
    matrix, and a team leader's authority here comes from the reporting
    line instead. `log_scope` answers both, and refuses anyone with
    neither -- an ordinary employee reads their own duties on the Field
    Duty page, which needs no grant at all.
    """
    scope, viewer = log_scope(request.user)
    if scope is None:
        raise PermissionDenied

    duties, chosen = filtered_duties(request, scope, viewer)

    counts = duties.aggregate(
        total=Count("pk"),
        open=Count("pk", filter=Q(status=FieldDuty.Status.IN_PROGRESS)),
        pending=Count("pk", filter=Q(status=FieldDuty.Status.PENDING_REPORT)),
    )
    page = Paginator(duties.order_by("-started_at", "-pk"), 50).get_page(request.GET.get("page"))

    # The download keeps whatever is on screen, so the button is a link
    # carrying the current filters rather than a second form to fill in.
    export_query = request.GET.copy()
    export_query.pop("page", None)

    return render(request, "field_duty/log.html", {
        "duties": page.object_list,
        "page": page,
        "scope": scope,
        "is_team_scope": scope == SCOPE_TEAM,
        "month_value": chosen["month_value"],
        "month_start": chosen["month_start"],
        "month_end": chosen["month_end"],
        "selected_employee": chosen["employee_id"],
        "selected_status": chosen["status"],
        "selected_activity": chosen["activity"],
        "selected_company": chosen["company_id"],
        "selected_branch": chosen["branch_id"],
        "search": chosen["search"],
        "people": _filter_people(scope, viewer),
        "statuses": FieldDuty.Status.choices,
        "activities": FieldDuty.Activity.choices,
        "companies": Company.objects.all().order_by("name"),
        "branches": Branch.objects.filter(is_active=True).order_by("branch_name"),
        "counts": counts,
        "export_query": export_query.urlencode(),
    })


# What the download holds, in order. One list, so a heading can never drift
# away from the value printed under it.
#
# "In time" and "Out time" are the duty's two punches, named the way the
# attendance side names them -- a duty's start is what fills the day's
# in-time and its end the out-time (website/services/field_duty.py). The
# `Filled attendance` column says whether it actually did, because a duty
# next to an office punch is evidence of a trip, not of the hours paid.
EXPORT_HEADERS = [
    "Branch", "Employee", "Employee code", "Department", "Designation", "Company",
    "Date", "Day", "Activity", "Client / Site / Destination",
    "In time", "Out time", "Hours", "Status",
    "Filled attendance", "In location", "Out location", "Report", "Notes",
]


def _local(moment):
    return timezone.localtime(moment) if moment else None


def _coordinates(latitude, longitude):
    """'18.520430, 73.856744' -- one cell, so it can be pasted straight into
    a map. Blank rather than a half pair when only one survived."""
    if latitude is None or longitude is None:
        return ""
    return f"{latitude}, {longitude}"


def _hours(duty):
    """Decimal hours, e.g. 2.75. A timedelta renders in Excel as a date, and
    'two hours forty-five' cannot be summed; a number can."""
    if duty.duration is None:
        return ""
    return f"{duty.duration.total_seconds() / 3600:.2f}"


def _attendance_fill(duty):
    filled = [name for name, yes in
              (("in", duty.filled_attendance_in), ("out", duty.filled_attendance_out)) if yes]
    return " and ".join(filled)


def _export_row(duty):
    person = duty.employee
    started, ended = _local(duty.started_at), _local(duty.ended_at)
    return [
        person.branch.branch_name if person.branch_id else "",
        f"{person.first_name or ''} {person.last_name or ''}".strip(),
        person.employee_code, person.department or "", person.designation or "",
        person.company.name if person.company_id else "",
        duty.duty_date.strftime("%d-%m-%Y"), duty.duty_date.strftime("%A"),
        duty.get_activity_display(), duty.purpose or "",
        started.strftime("%H:%M") if started else "",
        ended.strftime("%H:%M") if ended else "",
        _hours(duty), duty.get_status_display(),
        _attendance_fill(duty),
        _coordinates(duty.start_latitude, duty.start_longitude),
        _coordinates(duty.end_latitude, duty.end_longitude),
        "Yes" if duty.report else ("Required" if duty.needs_report else ""),
        duty.notes or "",
    ]


def _csv_safe(value):
    """Defuse a cell Excel would run as a formula.

    `purpose` and `notes` are typed by employees, so a client named
    '=cmd|...' would otherwise execute when somebody in HR opens the file.
    """
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")) or text[:1] in ("\t", "\r", "\n"):
        return "'" + text
    return text


def _export_filename(chosen):
    parts = ["field-duty", chosen["month_value"]]
    if chosen["branch"]:
        parts.append(slugify(chosen["branch"].branch_name) or "branch")
    return "-".join(parts) + ".csv"


@login_required
def field_duty_export(request):
    """The filtered log as a CSV, for HR, Admin and team leaders.

    Same gate and same query as the page -- `log_scope` and
    `filtered_duties` -- so there is no second place where "who may read
    whose" is decided. Downloading is the point of the page for anyone
    reconciling a month: 50 rows at a time in a browser is not how you
    check a branch's field work against its claims.

    CSV rather than xlsx: it opens in Excel, needs no new dependency, and
    streams. The BOM is what makes Excel read it as UTF-8 instead of
    mangling names.
    """
    scope, viewer = log_scope(request.user)
    if scope is None:
        raise PermissionDenied

    duties, chosen = filtered_duties(request, scope, viewer)
    # Branch, then person, then the day: the order somebody reads it in.
    # Null branches sort last rather than first -- an unassigned employee
    # is the exception and belongs at the bottom, not above every branch.
    duties = duties.order_by(
        F("employee__branch__branch_name").asc(nulls_last=True),
        "employee__first_name", "employee__last_name", "employee_id",
        "duty_date", "started_at",
    )

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{_export_filename(chosen)}"'
    response.write("﻿")
    writer = csv.writer(response)
    writer.writerow(EXPORT_HEADERS)
    for duty in duties.iterator():
        writer.writerow(map(_csv_safe, _export_row(duty)))
    return response


def _visible_duty_or_403(request, pk):
    """A duty the caller may see: their own, one the company-wide grant
    covers, or one belonging to somebody who reports to them.

    Deliberately the same three answers as the log itself -- otherwise a
    row a team leader can see in the list would refuse to open, or worse,
    a selfie would open for somebody the list would never have shown."""
    duty = get_object_or_404(
        FieldDuty.objects.select_related("employee", "employee__company"), pk=pk,
    )
    if not _can_see_employees_duty(request.user, duty.employee):
        raise PermissionDenied
    return duty


@login_required
def field_duty_detail(request, pk):
    """One duty, as the modal on either page reads it."""
    duty = _visible_duty_or_403(request, pk)
    return render(request, "field_duty/_detail.html", {"duty": duty})


@login_required
def field_duty_selfie(request, pk, side):
    """A start or end selfie.

    Deliberately not FieldFile.url: that is a raw /media/ path, which nginx
    serves to anybody who has it. These are photographs of employees'
    faces.
    """
    field_name = SELFIE_SIDES.get(side)
    if field_name is None:
        raise Http404("Unknown selfie")
    duty = _visible_duty_or_403(request, pk)
    from .views import _stream_protected_file
    return _stream_protected_file(request, getattr(duty, field_name))


@login_required
def field_duty_report(request, pk):
    """The Minutes of Meeting / field report attached to a duty."""
    duty = _visible_duty_or_403(request, pk)
    from .views import _stream_protected_file
    return _stream_protected_file(request, duty.report)
