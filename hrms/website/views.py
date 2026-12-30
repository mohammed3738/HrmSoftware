from urllib import request

from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from .forms import *
from .utils.dates import day_in_month
from django.http import HttpResponse, Http404, FileResponse
from django.conf import settings
# from .tasks import *
# Create your views here.
from django.utils.timezone import make_aware
import datetime
from django.contrib import messages
import pandas as pd
from django.http import HttpResponse
from .models import *  # Import your Employee model
from datetime import datetime,timedelta,time
from django.http import JsonResponse, HttpResponseBadRequest
from django.utils.timezone import now
import json
import logging
from django.views.decorators.http import require_http_methods
from django.contrib.auth import authenticate, login, logout
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from django.core.paginator import Paginator
from dateutil.relativedelta import relativedelta
from django.template.loader import render_to_string
from django.utils import timezone    
from django.utils.formats import date_format
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Sum
# from .signals import recalculate_leave_balance_for_employee
from django.db.models import Q
from django.db.models import Case, Exists, F, IntegerField, OuterRef, When
import io
import os
from django.http import FileResponse, Http404
import openpyxl
from .services import *  # from previous services.py
from .services.roles import assign_employee_role
from .services.audit import log_audit, snapshot, diff
from .services.onboarding import (
    bulk_onboarding_progress, onboarding_progress, onboarding_edit_deadline, ONBOARDING_EDIT_DAYS,
)
from .services.attendance_rules import exclude_finalized, finalized_q, reapply_weekend_rule
from .services.pending_approvals import pending_approvals_for_payroll, pending_approvals_message
from .services.employee_changes import (
    ChangeRequestError, build_change_request, apply_change_request, reject_change_request,
    can_approve_changes, edit_needs_approval, pending_request_for,
    can_approve_self_changes, can_decide_change_request, decidable_self_requests,
)
from .utils.payroll_lock import (
    get_locking_run,
    get_locking_run_for_period,
    lock_response,
    build_date_locked_cache,
    date_in_cache,
    _lock_message,
)
from django.forms.models import model_to_dict
from django.contrib.auth.decorators import login_required
from django.contrib.auth.decorators import permission_required
from .utils.decorators import (
    group_required, feature_required, approval_required, create_or_edit_required,
)
from .permissions_registry import GLOBAL_ACCESS_ROLES, SELF_SERVICE_ROLES, SYSTEM_ROLES
from .utils.permissions import (
    can_access_employee_record, has_feature_permission,
    can_approve_for_employee, approvable_employees,
    is_admin, is_super_admin, is_reporting_line_of,
)
from django.core.exceptions import PermissionDenied, ValidationError

# def parse_time(time_value):
#     """Convert time string or float to a proper datetime.time object."""
#     if pd.isna(time_value) or time_value is None:
#         return None  # Return None if NaN or None
    
#     # If the value is a float (Excel's internal time format)
#     if isinstance(time_value, float):
#         hours = int(time_value * 24)  # Convert float to hours
#         minutes = int((time_value * 24 * 60) % 60)  # Convert to minutes
#         seconds = int((time_value * 24 * 3600) % 60)  # Convert to seconds
#         return timedelta(hours=hours, minutes=minutes, seconds=seconds).time()

#     # If it's a string, use strptime to convert it
#     try:
#         return datetime.strptime(time_value, "%H:%M:%S").time()
#     except ValueError:
#         print(f"⚠️ Invalid time format: {time_value}")
#         return None  # Return None if parsing fails

# atul
@login_required
@feature_required("company_management", action="view")

def company_details_api(request, pk):
    company = get_object_or_404(Company, pk=pk)

    data = {
        "short_name": company.short_name,
        "name": company.name,
        "phone": company.phone,
        "email": company.email,
        "address": company.address,
        "tan_number": company.tan_number,
        "pan_number": company.pan_number,
        "employer_pf": company.employer_pf,
        "ptrc_number": company.ptrc_number,
        "ptec_number": company.ptec_number,
        "esic_number": company.esic_number,
        "status": company.status,
        "logo_url": company.logo.url if company.logo else "",
    }

    return JsonResponse(data)


# json.dumps escapes quotes and backslashes but not "<", and an HTML parser
# ends a <script> element at the first "</script" whatever the JavaScript
# quoting around it. So a holiday called "</script><img src=x onerror=...>"
# serialized into an inline script body closes the tag and the rest of the
# page is parsed as markup -- stored XSS against everyone who later opens
# that page. Escaping "<", ">" and "&" as \uXXXX is exactly what Django's
# own json_script filter does, and it is value-preserving: a \u003C
# escape inside a JavaScript string literal *is* the character "<".
_JSON_SCRIPT_ESCAPES = {
    ord("<"): "\\u003C",
    ord(">"): "\\u003E",
    ord("&"): "\\u0026",
}


def json_for_script(value):
    """json.dumps() safe to interpolate straight into a <script> body.

    Use this, never a bare json.dumps(), for anything reaching a template
    through |safe inside <script>...</script>."""
    return json.dumps(value).translate(_JSON_SCRIPT_ESCAPES)


def report_unexpected(request, exc, doing, *, as_json=False, status=500):
    """Log an unexpected exception and tell the user something neutral.

    `messages.error(request, f"Error: {exc}")` was the house pattern, which
    put raw exception text on the page: "duplicate key value violates
    unique constraint website_holiday_holiday_date_key" names a table and a
    column to whoever provoked it, and means nothing to the HR officer who
    did. Worse, with the whole handler wrapped in `except Exception` the
    message was also the only record that anything had gone wrong -- it
    never reached the log.

    `doing` is a short phrase for the user, e.g. "saving the holiday
    settings". Expected, actionable problems (a bad date, a bad number)
    should be caught specifically and reported in their own words; this is
    only for the ones nobody anticipated.
    """
    logging.getLogger(__name__).exception("Unexpected error while %s", doing)
    text = (f"Something went wrong while {doing}. It has been logged. "
            f"Please try again, and tell your administrator if it keeps "
            f"happening.")
    if as_json:
        return JsonResponse({"success": False, "error": text}, status=status)
    messages.error(request, text)
    return None


def can_see_archived(user):
    """Archive Records -> View (or Edit, which archives and restores):
    whether the "Archived" / "All" tabs on list pages show anything."""
    return (user.is_superuser or user.is_staff
            or has_feature_permission(user, "archive_records", "view")
            or has_feature_permission(user, "archive_records", "edit"))


def _archive_show(request):
    """The list's ?show= filter, kept to "active" for anyone who may not
    see archived records."""
    show = request.GET.get("show", "active")
    if show != "active" and not can_see_archived(request.user):
        return "active"
    return show


def _can_assign_roles(user):
    """Changing someone's login role (e.g. to Admin) is account
    administration, not employee-record editing: HR may edit details but
    must not be able to promote anyone."""
    return user.is_superuser or user.is_staff or has_feature_permission(user, "user_accounts", "edit")


@login_required
@feature_required("employee_delete", action="edit")
@feature_required("archive_records", action="edit")
def delete_employee(request, employee_id):
    employee = get_object_or_404(Employee, id=employee_id)

    if request.method == "POST":
        employee.status = "Archived"
        employee.save(update_fields=["status"])
        log_audit(request.user, AuditLog.Action.EMPLOYEE_ARCHIVED, employee,
                   summary=f"Archived employee {employee}")
        messages.success(request, "Employee archived successfully.")
        return redirect("employee_create")

    messages.error(request, "Invalid request.")
    return redirect("employee_create")


# atul

# Vaishu
@login_required
@feature_required("branch_management", action="view")
def branch_details_api(request, pk):
    branch = get_object_or_404(Branch, pk=pk)

    data = {
        "branch_name": branch.branch_name,
        "branch_address": branch.branch_address,
        # "tan_number": company.tan_number,
        # "pan_number": company.pan_number,
        # "employer_pf": company.employer_pf,
        # "ptrc_number": company.ptrc_number,
        # "ptec_number": company.ptec_number,
        # "esic_number": company.esic_number,
        # "status": company.status,
    }

    return JsonResponse(data)
# Vaishu



def parse_time(time_value):
    """
    Convert time value to a proper datetime.time object.
    Handles multiple formats:
    - Excel time format (decimal 0-1)
    - String format "HH:MM:SS" or "HH:MM"
    - datetime.time objects
    - Pandas Timestamp objects
    """
    if pd.isna(time_value) or time_value is None:
        return None
    
    # If it's already a time object, return it
    if isinstance(time_value, time):
        return time_value
    
    # If it's a pandas Timestamp, extract the time
    if isinstance(time_value, pd.Timestamp):
        return time_value.time()
    
    # Convert to string and strip whitespace
    time_str = str(time_value).strip()
    
    if not time_str or time_str.lower() == 'nan':
        return None
    
    # Try to parse as string format (HH:MM:SS or HH:MM)
    for fmt in ["%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p"]:
        try:
            return datetime.strptime(time_str, fmt).time()
        except ValueError:
            continue
    
    # If all string formats fail, try to handle Excel decimal format
    try:
        # Excel stores time as decimal where 0.5 = 12:00 PM
        time_float = float(time_value)
        if 0 <= time_float <= 1:
            seconds = int(time_float * 86400)  # 86400 seconds in a day
            hours = seconds // 3600
            minutes = (seconds % 3600) // 60
            secs = seconds % 60
            return time(hours, minutes, secs)
    except (ValueError, TypeError):
        pass
    
    logging.getLogger(__name__).warning("Could not parse time value %r (%s)", time_value, type(time_value).__name__)
    return None





def fill_holiday_attendance_for_month(year, month):
    from calendar import monthrange
    first_day = date(year, month, 1)
    last_day = date(year, month, monthrange(year, month)[1])
    
    # Build per-company branch_specific_holidays flag
    company_branch_specific = {
        ps.company_id: getattr(ps, 'branch_specific_holidays', True)
        for ps in PayrollSettings.objects.all()
    }

    # Get all holidays in month
    all_holidays = Holiday.objects.filter(
        holiday_date__gte=first_day,
        holiday_date__lte=last_day,
        is_active=True,
    ).select_related('holiday_calendar__branch').prefetch_related('branches')

    # Get half-day scenarios with branch info
    half_day_scenarios = HalfDayScenario.objects.filter(
        scenario_date__gte=first_day,
        scenario_date__lte=last_day,
        is_approved=True
    ).select_related('branch')

    # Build half-day dict: {date: set(branch_ids)}; None means "all branches"
    half_day_by_date = {}
    for s in half_day_scenarios:
        half_day_by_date.setdefault(s.scenario_date, set()).add(s.branch_id)  # branch_id=None → all

    employees = Employee.objects.filter(status='Active').select_related('branch', 'company')
    created_count = 0
    
    for employee in employees:
        dates_to_create = set()
        branch_specific = company_branch_specific.get(employee.company_id, True)

        # Determine which holiday dates apply to this employee
        for holiday in all_holidays:
            # Branch-specific setting OFF: every holiday applies to all.
            if not branch_specific or holiday.is_applicable_to_branch(employee.branch):
                dates_to_create.add(holiday.holiday_date)
        
        # Half-day: None in branch_ids means "all branches" scenario
        for hd_date, branch_ids in half_day_by_date.items():
            if None in branch_ids or (employee.branch_id and employee.branch_id in branch_ids):
                dates_to_create.add(hd_date)
        
        for special_date in dates_to_create:
            if Attendance.objects.filter(
                employee=employee, date=special_date
            ).exists():
                continue
            
            attendance = Attendance(
                employee=employee,
                date=special_date,
                in_time=None,
                out_time=None,
            )
            attendance.save()
            
            if attendance.status in ('Holiday', 'Present (Half-Day)'):
                created_count += 1
            else:
                attendance.delete()
    
    return created_count

# @login_required
# @group_required("Admin", "HR")    
# def upload_attendance_excel(request):
#     if request.method != "POST" or not request.FILES.get("attendance_file"):
#         return JsonResponse(
#             {"success": False, "message": "No file uploaded!"},
#             status=400
#         )

#     file = request.FILES["attendance_file"]

#     try:
#         # Read Excel with proper time parsing
#         df = pd.read_excel(file)

#         # Clean column names
#         df.columns = df.columns.str.strip()

#         print(f"📄 Columns found: {df.columns.tolist()}")
#         print(f"📊 Data types:\n{df.dtypes}\n")

#         for index, row in df.iterrows():
#             employee_code = row.get("Employee Code")
#             attendance_date = row.get("Date")
#             in_time_raw = row.get("In Time")
#             out_time_raw = row.get("Out Time")

#             # Validate mandatory fields
#             if not employee_code or pd.isna(attendance_date):
#                 print(f"⚠️ Invalid row {index}, skipping")
#                 continue

#             # Parse date & time
#             attendance_date = pd.to_datetime(attendance_date).date()
#             in_time = parse_time(in_time_raw)
#             out_time = parse_time(out_time_raw)

#             print(f"🔍 Row {index}: Employee={employee_code}, Date={attendance_date}, "
#                   f"In={in_time}, Out={out_time}")

#             # Fetch employee
#             employee = Employee.objects.filter(employee_code=employee_code).first()
#             if not employee:
#                 print(f"⚠️ Employee not found: {employee_code}")
#                 continue

#             # 🔐 Prevent overwrite (ANTI-CHEAT)
#             if Attendance.objects.filter(employee=employee, date=attendance_date).exists():
#                 print(
#                     f"🔒 Attendance already exists for {employee_code} on {attendance_date}, skipped"
#                 )
#                 continue

#             # ✅ Create attendance (NO calculation here)
#             attendance = Attendance(
#                 employee=employee,
#                 date=attendance_date,
#                 in_time=in_time if in_time else None,
#                 out_time=out_time if out_time else None,
#             )

#             try:
#                 attendance.save()  # 🔥 shift-based calculation happens here
#                 print(
#                     f"✅ Saved: {employee_code} | {attendance_date} | "
#                     f"In: {attendance.in_time} | Out: {attendance.out_time} | "
#                     f"Status: {attendance.status} | Count: {attendance.count}"
#                 )
#             except Exception as e:
#                 print(
#                     f"❌ Error saving attendance for {employee_code} "
#                     f"on {attendance_date}: {str(e)}"
#                 )
#                 continue

#         uploaded_months = set()
#         for index, row in df.iterrows():
#             attendance_date_raw = row.get("Date")
#             if attendance_date_raw and not pd.isna(attendance_date_raw):
#                 d = pd.to_datetime(attendance_date_raw).date()
#                 uploaded_months.add((d.year, d.month))

#         for year, month in uploaded_months:
#             count = fill_holiday_attendance_for_month(year, month)
#             print(f"✅ Auto-created {count} holiday/half-day attendance records for {month}/{year}")


#         messages.success(request, "Attendance uploaded successfully!")
#         return JsonResponse(
#             {"success": True, "message": "Attendance uploaded successfully!"}
#         )

#     except Exception as e:
#         print(f"❌ File processing error: {str(e)}")
#         messages.error(request, f"Error processing file: {str(e)}")
#         return JsonResponse(
#             {"success": False, "message": str(e)}
#         )

ATTENDANCE_UPLOAD_CHUNK_SIZE = 200


@login_required
@feature_required("attendance_data", action="edit")
def upload_attendance_excel(request):
    if request.method == "GET":
        return render(request, "attendance/attendance_upload.html")

    # Legacy single-shot POST — kept for backward compatibility with any
    # external callers, but the UI now uses the chunked init/chunk flow below.
    try:
        return _do_import_attendance(request)
    except Exception as e:
        logging.getLogger(__name__).exception("Attendance import failed")
        return JsonResponse({"success": False, "error": str(e)})


def _parse_excel_time(val):
    """Parse a cell value into a datetime.time. Returns None if blank/invalid
    -- and also for midnight (00:00 / 00:00:00), which is this app's source
    files' convention for "no punch recorded" (an absent employee shows
    00:00 in both In Time and Out Time), not a literal midnight check-in.
    Without this, an absent row's in_time/out_time end up as
    datetime.time(0, 0) instead of None -- calculate_status()'s "no in/out
    time -> Absent" check never fires (datetime.time(0, 0) is truthy in
    Python), and the overnight-shift adjustment (out_time <= in_time -> add
    a day) then treats it as a ~24-hour shift, so absentees were being
    marked Present instead of Absent."""
    import datetime as dt

    def parse():
        if val is None:
            return None
        try:
            if pd.isna(val):
                return None
        except (TypeError, ValueError):
            pass
        # Already a time object
        if isinstance(val, dt.time):
            return val
        # datetime / Timestamp → extract .time()
        if hasattr(val, "time") and callable(val.time):
            try:
                return val.time()
            except Exception:
                pass
        # Excel stores times as fraction of a day (float 0–1)
        if isinstance(val, float) and 0 <= val < 1:
            total_sec = int(round(val * 86400))
            return dt.time(total_sec // 3600, (total_sec % 3600) // 60, total_sec % 60)
        # String parsing
        s = str(val).strip()
        if s.lower() in ("", "nan", "none", "nat"):
            return None
        for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p"):
            try:
                return dt.datetime.strptime(s, fmt).time()
            except ValueError:
                continue
        try:
            t = pd.to_datetime(s, errors="coerce")
            if t is not None and not pd.isna(t):
                return t.time()
        except Exception:
            pass
        return None

    parsed = parse()
    if parsed is not None and parsed.hour == 0 and parsed.minute == 0 and parsed.second == 0:
        return None
    return parsed


def _excel_engine_for(uploaded_file):
    """Pick the right pandas engine from the filename extension: legacy
    .xls needs xlrd, modern .xlsx/.xlsm needs openpyxl."""
    filename = (getattr(uploaded_file, "name", "") or "").lower()
    return "xlrd" if filename.endswith(".xls") else "openpyxl"


def _read_attendance_table(uploaded_file, header):
    """Read the uploaded attendance file into a DataFrame, dispatching to
    pandas' CSV or Excel reader based on the filename extension. `header` is
    the row index to use as column names, or None to read every row as data."""
    filename = (getattr(uploaded_file, "name", "") or "").lower()
    if filename.endswith(".csv"):
        return pd.read_csv(uploaded_file, header=header)
    engine = _excel_engine_for(uploaded_file)
    return pd.read_excel(uploaded_file, engine=engine, header=header)


def _normalize_attendance_excel(uploaded_file):
    """Parse an uploaded attendance file (.xlsx, .xls, or .csv) into a
    cleaned DataFrame with detected/normalized headers. Raises ValueError
    with a user-facing message on failure."""
    try:
        # Read without assuming a header row — check if row 0 is the header
        df_raw = _read_attendance_table(uploaded_file, header=None)
    except Exception as e:
        raise ValueError(f"Cannot read file: {e}")

    # ── Auto-detect header row ────────────────────────────────────────────────
    # Some exports put the header in row 0 as data (columns become Unnamed).
    # Check if the first row contains known header values.
    header_row = None
    for i in range(min(5, len(df_raw))):  # check first 5 rows
        row_vals = [str(v).strip().lower() for v in df_raw.iloc[i].tolist()]
        if "emp code" in row_vals or "employee code" in row_vals or "employee" in row_vals:
            header_row = i
            break

    if header_row is not None:
        # Re-read using the detected header row
        uploaded_file.seek(0)  # rewind file pointer
        df = _read_attendance_table(uploaded_file, header=header_row)
    else:
        df = df_raw

    # Coerce to str before stripping — if header detection above found
    # nothing, df's columns fall back to a plain 0..N RangeIndex (integers),
    # and pandas' .str accessor raises on non-string column dtypes.
    df.columns = [str(c).strip() for c in df.columns]

    # ── Normalize column names ────────────────────────────────────────────────
    # Handle variants: "Att. Date", "Att.Date", "Date", "Attendance Date", "AttendanceDate"
    col_aliases = {
        "emp code":        "Emp Code",
        "employee code":   "Emp Code",
        "employee":        "Emp Code",
        "att. date":       "Att.Date",
        "att.date":        "Att.Date",
        "attendance date": "Att.Date",
        "attendancedate":  "Att.Date",
        "date":            "Att.Date",
        "in time":         "In Time",
        "intime":          "In Time",
        "out time":        "Out Time",
        "outtime":         "Out Time",
    }
    df.rename(columns={c: col_aliases.get(c.strip().lower(), c) for c in df.columns}, inplace=True)

    # Verify required columns exist after normalization
    required = ["Emp Code", "Att.Date"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(
            f"Missing column(s): {', '.join(missing)}. "
            f"Columns found after normalizing: {', '.join(df.columns.tolist())}"
        )

    return df


def _process_attendance_rows(df_chunk):
    """Process a slice of the normalized attendance DataFrame.
    Returns (created_count, updated_count, skipped_count, errors)."""
    from website.signals import suspend_leave_balance_auto_recalc, recalculate_leave_balance_for_employee

    created_count = 0
    updated_count = 0
    skipped_count = 0
    errors = []

    # Build the lock cache lazily — we'll add company ids as we discover them
    _lock_cache = {}

    # Auto-recalculating leave balance per .save() would mean re-deriving
    # the same employee's balance once per day uploaded for them -- wasted
    # work at upload scale. Suspend it for the whole chunk and recalculate
    # once per distinct employee touched (from their earliest affected
    # date, so the recalc cascades through every date this chunk touched
    # for them), after the loop.
    touched_employees = {}
    employees_by_code = {}

    # One transaction for the chunk (a commit per row was most of the
    # upload time), with a savepoint per row so one bad row is still just
    # skipped and reported, never the whole chunk.
    with suspend_leave_balance_auto_recalc(), transaction.atomic():
        for row_idx, row in df_chunk.iterrows():
            row_num = row_idx + 2
            try:
                emp_code_raw = row.get("Emp Code")

                # Skip blank or header-repeat rows
                if emp_code_raw is None or str(emp_code_raw).strip().lower() in ("nan", "none", "", "emp code"):
                    skipped_count += 1
                    continue

                emp_code = str(emp_code_raw).strip()
                # Remove trailing ".0" if pandas read it as float (e.g. 2.0 → "2")
                if emp_code.endswith(".0"):
                    emp_code = emp_code[:-2]

                if emp_code not in employees_by_code:
                    employees_by_code[emp_code] = Employee.objects.filter(employee_code=emp_code).first()
                employee = employees_by_code[emp_code]
                if not employee:
                    errors.append(f"Row {row_num}: Employee code '{emp_code}' not found")
                    skipped_count += 1
                    continue

                att_date_raw = row.get("Att.Date")
                att_date = parse_excel_date(att_date_raw)
                if not att_date:
                    errors.append(f"Row {row_num}: Invalid or missing date '{att_date_raw}'")
                    skipped_count += 1
                    continue

                if employee.company_id and employee.company_id not in _lock_cache:
                    _lock_cache.update(build_date_locked_cache([employee.company_id]))
                if date_in_cache(_lock_cache, employee.company_id, att_date):
                    errors.append(
                        f"Row {row_num}: {att_date:%d %b %Y} is part of a finalized payroll run — attendance cannot be modified."
                    )
                    skipped_count += 1
                    continue

                if employee.date_of_joining and att_date < employee.date_of_joining:
                    errors.append(
                        f"Row {row_num}: {att_date:%d %b %Y} is before {employee.employee_code}'s date of joining "
                        f"({employee.date_of_joining:%d %b %Y}) — not recorded."
                    )
                    skipped_count += 1
                    continue

                in_time  = _parse_excel_time(row.get("In Time"))
                out_time = _parse_excel_time(row.get("Out Time"))

                # A re-upload of the same employee/date must overwrite the punch
                # times with the latest source data — get_or_create only applies
                # its defaults when creating a NEW row, so a previously-blank
                # row (e.g. left that way by a parsing bug) would never get
                # fixed by a corrected re-upload. Deliberately NOT using
                # Django's update_or_create() here: on the update path it calls
                # save(update_fields=<only the defaults keys>), which silently
                # drops status/count/late — calculate_status() computes them
                # in-memory but update_fields excludes them from the SQL UPDATE,
                # so the stale status would never actually persist. A plain
                # full .save() (no update_fields) writes every field. A manual
                # status override (status_overridden) is still preserved either
                # way — calculate_status() skips recomputation for those rows
                # regardless of what in/out time gets written here.
                with transaction.atomic():  # savepoint: a failing row rolls back alone
                    try:
                        attendance = Attendance.objects.get(employee=employee, date=att_date)
                        created = False
                    except Attendance.DoesNotExist:
                        attendance = Attendance(employee=employee, date=att_date)
                        created = True
                    attendance.in_time = in_time
                    attendance.out_time = out_time
                    # Times that came from a file somebody prepared are a
                    # human decision: the biometric sync must not quietly
                    # replace them with what the punch machine thinks.
                    attendance.times_locked = True
                    attendance.save()

                touched = touched_employees.get(employee.id)
                if touched is None or att_date < touched[1]:
                    touched_employees[employee.id] = (employee, att_date)

                if created:
                    created_count += 1
                else:
                    updated_count += 1

            except Exception as e:
                logging.getLogger(__name__).exception("Attendance upload row %s failed", row_num)
                errors.append(f"Row {row_num}: {e}")
                skipped_count += 1

    with transaction.atomic(), attendance_rule_cache():
        for employee, min_date in touched_employees.values():
            recalculate_leave_balance_for_employee(employee, min_date)

    return created_count, updated_count, skipped_count, errors


def _do_import_attendance(request):
    uploaded_file = request.FILES.get("file") or request.FILES.get("attendance_file")
    if not uploaded_file:
        return JsonResponse({"success": False, "error": "No file uploaded."})

    try:
        df = _normalize_attendance_excel(uploaded_file)
    except ValueError as e:
        return JsonResponse({"success": False, "error": str(e)})

    created_count, updated_count, skipped_count, errors = _process_attendance_rows(df)

    return JsonResponse({
        "success": True,
        "created": created_count,
        "updated": updated_count,
        "skipped": skipped_count,
        "total_rows": len(df),
        "errors": errors[:50],  # cap at 50 so response doesn't get huge
    })


@login_required
@feature_required("attendance_data", action="edit")
@require_http_methods(["POST"])
def upload_attendance_init(request):
    """
    Step 1 of the chunked upload flow: save the file and report how many
    rows it has, without processing any of them yet. The frontend then
    calls upload_attendance_chunk repeatedly to process it in small batches,
    so a single large file never has to be handled inside one long-running
    request (which is what caused uploads of 2000+ rows to fail/time out).
    """
    uploaded_file = request.FILES.get("file") or request.FILES.get("attendance_file")
    if not uploaded_file:
        return JsonResponse({"success": False, "error": "No file uploaded."})

    try:
        df = _normalize_attendance_excel(uploaded_file)
    except ValueError as e:
        return JsonResponse({"success": False, "error": str(e)})

    uploaded_file.seek(0)
    upload = AttendanceUpload.objects.create(
        file=uploaded_file,
        total_rows=len(df),
        processed_rows=0,
        status="processing" if len(df) else "completed",
    )

    return JsonResponse({
        "success": True,
        "upload_id": upload.id,
        "total_rows": upload.total_rows,
        "chunk_size": ATTENDANCE_UPLOAD_CHUNK_SIZE,
    })


@login_required
@feature_required("attendance_data", action="edit")
@require_http_methods(["POST"])
def upload_attendance_chunk(request, upload_id):
    """Step 2 of the chunked upload flow: process the next batch of rows
    for a previously-initialized upload and report cumulative progress."""
    upload = get_object_or_404(AttendanceUpload, id=upload_id)

    if upload.status == "completed":
        return JsonResponse({
            "success": True, "done": True,
            "upload_id": upload.id,
            "processed_rows": upload.processed_rows,
            "total_rows": upload.total_rows,
            "created": upload.created_count,
            "updated": upload.updated_count,
            "skipped": upload.skipped_count,
            "errors": upload.errors,
        })

    try:
        upload.file.open("rb")
        try:
            df = _normalize_attendance_excel(upload.file)
        finally:
            upload.file.close()
    except ValueError as e:
        upload.status = "failed"
        upload.save(update_fields=["status"])
        return JsonResponse({"success": False, "error": str(e)})

    offset = upload.processed_rows
    chunk = df.iloc[offset: offset + ATTENDANCE_UPLOAD_CHUNK_SIZE]
    created_count, updated_count, skipped_count, errors = _process_attendance_rows(chunk)

    upload.processed_rows = min(offset + len(chunk), upload.total_rows)
    upload.created_count += created_count
    upload.updated_count += updated_count
    upload.skipped_count += skipped_count
    if errors:
        upload.errors = ((upload.errors or []) + errors)[:50]  # cap so it never grows unbounded
    done = upload.processed_rows >= upload.total_rows
    upload.status = "completed" if done else "processing"
    upload.save(update_fields=["processed_rows", "created_count", "updated_count", "skipped_count", "errors", "status"])

    return JsonResponse({
        "success": True,
        "done": done,
        "upload_id": upload.id,
        "processed_rows": upload.processed_rows,
        "total_rows": upload.total_rows,
        "created": upload.created_count,
        "updated": upload.updated_count,
        "skipped": upload.skipped_count,
        "errors": upload.errors,
    })


ATTENDANCE_RECALC_CHUNK_SIZE = 200


def _recalculate_attendance_queryset(request):
    """Build the (optionally date-filtered, company-scoped) Attendance
    queryset shared by the recalculate init/chunk endpoints.

    Days inside a finalized payroll run are excluded: recalculation re-saves
    each row and Attendance.save() recomputes status/count, so without this
    a rules change (or a bug fix) would silently rewrite the numbers behind
    payslips that have already gone out. Attendance upload takes the same
    stance row by row."""
    qs = Attendance.objects.select_related('employee', 'employee__company')
    company = get_company_filter(request.user)
    if company:
        qs = qs.filter(employee__company=company)

    date_from = request.POST.get("date_from")
    date_to = request.POST.get("date_to")
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)

    return exclude_finalized(qs).order_by("id")


def _locked_attendance_count(request):
    """How many days in the requested range sit inside a finalized payroll
    run and so are left as they are."""
    qs = Attendance.objects.all()
    company = get_company_filter(request.user)
    if company:
        qs = qs.filter(employee__company=company)
    if request.POST.get("date_from"):
        qs = qs.filter(date__gte=request.POST["date_from"])
    if request.POST.get("date_to"):
        qs = qs.filter(date__lte=request.POST["date_to"])
    return qs.filter(finalized_q()).count()


@login_required
@feature_required("attendance_data", action="edit")
@require_http_methods(["POST"])
def recalculate_attendance_init(request):
    """Step 1: report how many existing Attendance rows match the (optional)
    date range, without touching any of them yet."""
    total = _recalculate_attendance_queryset(request).count()
    return JsonResponse({
        "success": True,
        "total": total,
        "locked": _locked_attendance_count(request),
        "chunk_size": ATTENDANCE_RECALC_CHUNK_SIZE,
    })


@login_required
@feature_required("attendance_data", action="edit")
@require_http_methods(["POST"])
def recalculate_attendance_chunk(request):
    """Step 2: re-run calculate_status()/calculate_lateness() on the next
    batch of existing Attendance rows (via their normal .save(), so any
    calculation-logic fix takes effect immediately without deleting and
    re-uploading the Excel file). Offset-driven and stateless — the caller
    just keeps advancing `offset` by however many rows this returned until
    processed_in_chunk comes back as 0."""
    try:
        offset = int(request.POST.get("offset", 0))
    except (TypeError, ValueError):
        offset = 0

    from website.signals import suspend_leave_balance_auto_recalc, recalculate_leave_balance_for_employee

    qs = _recalculate_attendance_queryset(request)
    chunk = list(qs[offset: offset + ATTENDANCE_RECALC_CHUNK_SIZE])

    touched_employees = {}
    with suspend_leave_balance_auto_recalc(), transaction.atomic():
        for attendance in chunk:
            attendance.save()  # triggers calculate_status() via Attendance.save()
            touched = touched_employees.get(attendance.employee_id)
            if touched is None or attendance.date < touched[1]:
                touched_employees[attendance.employee_id] = (attendance.employee, attendance.date)

    with transaction.atomic(), attendance_rule_cache():
        for employee, min_date in touched_employees.values():
            recalculate_leave_balance_for_employee(employee, min_date)

    return JsonResponse({"success": True, "processed_in_chunk": len(chunk)})


LATE_REVIEW_SORT_FIELDS = {
    "employee": "employee__first_name",
    "code": "employee__employee_code",
    "date": "date",
    "in_time": "in_time",
    "out_time": "out_time",
    # No stored "hours worked" field, but for Late Present rows the shortfall
    # (late minutes) is a direct 1:1 inverse of hours worked, so it's sorted
    # via the existing `late` column with the direction flipped (see below).
    "worked": "late",
}


@login_required
@feature_required("attendance_review", action="edit")
def late_attendance_review(request):
    """
    Payroll-time review of every 'Late Present' day for the selected month,
    with a per-row dropdown letting a manager convert a late day into
    Present / Half Day / Holiday (i.e. forgive it) or leave it as Late
    Present. Also reports each employee's total late-day count for the
    selected period, so a manager can decide e.g. "forgive 5 of this
    person's 10 late days this month."
    """
    company_filter = get_company_filter(request.user)

    base_qs = Attendance.objects.filter(status="Late Present").select_related("employee")
    if company_filter:
        base_qs = base_qs.filter(employee__company=company_filter)

    years = base_qs.dates("date", "year", order="DESC")
    raw_months_all = base_qs.dates("date", "month", order="DESC")
    seen_months = set()
    months = []
    for m in raw_months_all:
        if m.month not in seen_months:
            seen_months.add(m.month)
            months.append(m)

    # Show everything by default (no year/month filter) — a silent
    # "current month" default previously hid all data whenever the current
    # month had no late records, while the dropdown still rendered as if
    # "All Months" was selected, making the page look broken.
    selected_year = request.GET.get("year", "").strip()
    selected_month = request.GET.get("month", "").strip()

    qs = base_qs
    if selected_year:
        try:
            qs = qs.filter(date__year=int(selected_year))
        except ValueError:
            pass
    if selected_month:
        try:
            qs = qs.filter(date__month=int(selected_month))
        except ValueError:
            pass

    employee_search = request.GET.get("employee", "").strip()
    if employee_search:
        qs = apply_employee_search(qs, employee_search)

    # Late-day count per employee within the current filters. Computed from
    # an unordered copy — order_by() fields leak into GROUP BY otherwise,
    # which would fragment the count down to one row per (employee, date).
    late_counts = dict(
        qs.order_by().values("employee_id")
        .annotate(late_count=Count("id"))
        .values_list("employee_id", "late_count")
    )

    sort_key = request.GET.get("sort", "")
    sort_dir = request.GET.get("dir", "asc")
    if sort_key in LATE_REVIEW_SORT_FIELDS:
        field = LATE_REVIEW_SORT_FIELDS[sort_key]
        effective_dir = sort_dir
        if sort_key == "worked":
            # "Hours Worked" ascending should mean fewest hours worked, which
            # is the MOST late-minutes — so the DB sort direction is inverted.
            effective_dir = "desc" if sort_dir == "asc" else "asc"
        order_field = field if effective_dir == "asc" else f"-{field}"
        qs = qs.order_by(order_field, "employee__first_name", "date")
    else:
        sort_key, sort_dir = "", "asc"
        qs = qs.order_by("employee__first_name", "employee__last_name", "date")

    paginator = Paginator(qs, 50)
    records = paginator.get_page(request.GET.get("page"))

    return render(request, "attendance/late_attendance_review.html", {
        "records": records,
        "late_counts": late_counts,
        "years": years,
        "months": months,
        "selected_year": selected_year,
        "selected_month": selected_month,
        "employee_search": employee_search,
        "sort_key": sort_key,
        "sort_dir": sort_dir,
    })


ATTENDANCE_OVERRIDE_STATUS_MAP = {
    "Present":  Decimal("1.00"),
    "Half Day": Decimal("0.50"),
    "Holiday":  Decimal("1.00"),
    "Absent":   Decimal("0.00"),
}


ATTENDANCE_OVERRIDE_VALID_STATUSES = {"Present", "Half Day", "Holiday", "Absent", "Late Present"}


def _override_attendance_status_item(attendance, new_status, company_filter=None):
    """Apply a single status conversion to one Attendance record. Returns an
    error message string on failure (permission/payroll lock), or None on
    success. Shared by the single-record and bulk override endpoints."""
    if company_filter and attendance.employee.company_id != company_filter.id:
        return "Permission denied."

    locking_run = get_locking_run(attendance.employee.company, attendance.date)
    if locking_run:
        return _lock_message(locking_run, action="change this attendance status")

    if new_status == "Late Present":
        attendance.status_overridden = False
        attendance.save()
    else:
        attendance.status_overridden = True
        attendance.status = new_status
        attendance.count = ATTENDANCE_OVERRIDE_STATUS_MAP[new_status]
        attendance.is_holiday = (new_status == "Holiday")
        attendance.is_half_day = (new_status == "Half Day")
        attendance.save()
    return None


def _can_edit_attendance_days(user):
    """Changing a recorded day's status: Attendance Monitoring & Review ->
    Edit (Late Attendance Review) or Attendance Register -> Edit."""
    return (user.is_superuser or user.is_staff or has_feature_permission(user, "attendance_review", "edit")
            or has_feature_permission(user, "attendance_register", "edit"))


def _attendance_day_editors_only(view):
    from functools import wraps

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not _can_edit_attendance_days(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapped


@login_required
@_attendance_day_editors_only
@require_http_methods(["POST"])
def override_attendance_status(request):
    """Manually convert a single Attendance record's status — used on the
    late-attendance review page to forgive/reclassify late days at payroll
    time, and on the Attendance Register (including weekend cells, which
    have no Attendance row at all until the first time one gets
    overridden -- calculate_status() already auto-credits an
    un-overridden weekend as a free day, so no row is created for one
    unless someone actually changes it). Choosing 'Late Present' clears any
    prior override and lets the normal calculate_status() logic run again
    (a weekend reverts to its normal free-day credit, not literally
    "Late Present")."""
    attendance_id = request.POST.get("attendance_id")
    new_status = request.POST.get("new_status", "").strip()

    if new_status not in ATTENDANCE_OVERRIDE_VALID_STATUSES:
        return JsonResponse({"success": False, "error": "Invalid status choice."}, status=400)

    if attendance_id:
        attendance = get_object_or_404(
            Attendance.objects.select_related("employee__company"), id=attendance_id
        )
    else:
        employee_id = request.POST.get("employee_id")
        date_str = request.POST.get("date")
        if not employee_id or not date_str:
            return JsonResponse({"success": False, "error": "Missing attendance_id or employee_id/date."}, status=400)
        try:
            att_date = date.fromisoformat(date_str)
        except ValueError:
            return JsonResponse({"success": False, "error": "Invalid date."}, status=400)
        employee = get_object_or_404(Employee.objects.select_related("company"), id=employee_id)
        attendance, _ = Attendance.objects.get_or_create(employee=employee, date=att_date)

    company_filter = get_company_filter(request.user)
    error = _override_attendance_status_item(attendance, new_status, company_filter)
    if error:
        status_code = 403 if error == "Permission denied." else 400
        return JsonResponse({"success": False, "error": error}, status=status_code)

    return JsonResponse({
        "success": True,
        "attendance_id": attendance.id,
        "status": attendance.status,
        "count": str(attendance.count),
    })


@login_required
@_attendance_day_editors_only
@require_http_methods(["POST"])
def bulk_override_attendance_status(request):
    """Convert a batch of Attendance records to the same status in one
    action — the 'select multiple, apply one status' option on the
    late-attendance review page."""
    new_status = request.POST.get("new_status", "").strip()
    if request.content_type == "application/json":
        try:
            new_status = new_status or json.loads(request.body or "{}").get("new_status", "").strip()
        except ValueError:
            pass

    if new_status not in ATTENDANCE_OVERRIDE_VALID_STATUSES:
        return JsonResponse({"success": False, "error": "Invalid status choice."}, status=400)

    from website.signals import suspend_leave_balance_auto_recalc, recalculate_leave_balance_for_employee

    ids = _extract_bulk_ids(request)
    company_filter = get_company_filter(request.user)

    updated, failed = [], []
    attendances = Attendance.objects.select_related("employee__company").filter(id__in=ids)
    attendances_by_id = {a.id: a for a in attendances}

    touched_employees = {}
    with suspend_leave_balance_auto_recalc():
        for att_id in ids:
            attendance = attendances_by_id.get(att_id)
            if not attendance:
                failed.append({"id": att_id, "error": "Record not found."})
                continue
            error = _override_attendance_status_item(attendance, new_status, company_filter)
            if error:
                failed.append({"id": att_id, "error": error})
            else:
                updated.append(att_id)
                touched = touched_employees.get(attendance.employee_id)
                if touched is None or attendance.date < touched[1]:
                    touched_employees[attendance.employee_id] = (attendance.employee, attendance.date)

    with transaction.atomic(), attendance_rule_cache():
        for employee, min_date in touched_employees.values():
            recalculate_leave_balance_for_employee(employee, min_date)

    return JsonResponse({"success": True, "status": new_status, "updated": updated, "failed": failed})


def _current_payroll_period(company):
    """Return (period_from, period_to) for the payroll cycle containing
    today, for the given company — falls back to the calendar month if no
    custom cycle is configured, or (None, None) if there's no company/settings."""
    if not company:
        return None, None
    payroll_settings = PayrollSettings.objects.filter(company=company).first()
    if not payroll_settings:
        return None, None
    return get_payroll_period_for_date(payroll_settings, now().date())


# How far into the next payroll period a roster may already be planned.
ROSTER_ADVANCE_DAYS = 7


def _roster_last_date(company):
    """The last date a shift may be rostered for: the end of the current
    payroll period plus the first week of the next one, so next month's
    first week can be planned in advance. None without a payroll cycle."""
    _, period_to = _current_payroll_period(company)
    return period_to + timedelta(days=ROSTER_ADVANCE_DAYS) if period_to else None


def _validate_shift_dates_within_current_period(company, start_date_str, end_date_str):
    """Shift assignments may only be scheduled from today through the end of
    the current payroll period plus the first week of the next one -- not in
    the past, and not further ahead than that. Returns an error message, or
    None if OK (or if the company has no payroll cycle configured, in which
    case it doesn't block)."""
    period_to = _roster_last_date(company)
    if not period_to:
        return None

    today = now().date()
    try:
        start = date.fromisoformat(start_date_str)
        end = date.fromisoformat(end_date_str)
    except (TypeError, ValueError):
        return "Invalid date."

    if start < today:
        return f"Start date cannot be before today ({today.strftime('%d %b %Y')})."
    if end > period_to:
        return (f"End date cannot be after {period_to.strftime('%d %b %Y')}: rosters can be planned "
                f"up to the first week of the next payroll period only.")
    return None


@login_required
@feature_required("shift_roster", action="view")
def shift_roster_list(request):
    """List/filter shift roster assignments — 'who's on which shift, and
    when' at a glance, for planning day/night/rotational shifts. Purely a
    scheduling record; does not feed attendance calculation."""
    company_filter = get_company_filter(request.user)

    base_qs = ShiftAssignment.objects.select_related("employee", "created_by")
    if company_filter:
        base_qs = base_qs.filter(employee__company=company_filter)

    show = _archive_show(request)
    if show == "active":
        base_qs = base_qs.filter(is_active=True)
    elif show == "archived":
        base_qs = base_qs.filter(is_active=False)

    qs = base_qs

    employee_search = request.GET.get("employee", "").strip()
    if employee_search:
        qs = apply_employee_search(qs, employee_search)

    shift_name = request.GET.get("shift_name", "").strip()
    if shift_name:
        qs = qs.filter(shift_name=shift_name)

    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    if date_from:
        qs = qs.filter(end_date__gte=date_from)
    if date_to:
        qs = qs.filter(start_date__lte=date_to)

    shift_names = list(
        base_qs.order_by("shift_name").values_list("shift_name", flat=True).distinct()
    )

    qs = qs.order_by("-start_date", "employee__first_name")
    paginator = Paginator(qs, 50)
    assignments = paginator.get_page(request.GET.get("page"))

    today = now().date()
    week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)

    # Bounds for the Assign/Edit date pickers: today through the end of the
    # current payroll period. Based on the logged-in user's own company when
    # scoped; for global-access users this is just a UI hint — the actual
    # enforcement in add/edit happens per employee's own company.
    period_to = _roster_last_date(company_filter or get_user_company(request.user))

    return render(request, "attendance/shift_roster.html", {
        "assignments": assignments,
        "employee_search": employee_search,
        "shift_name": shift_name,
        "date_from": date_from,
        "date_to": date_to,
        "shift_names": shift_names,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "roster_min_date": today.isoformat(),
        "roster_max_date": period_to.isoformat() if period_to else "",
        "show": show,
    })


def _parse_week_off_day(raw):
    """The Weekly Off Day field from a roster form: 0-6, or None for
    "leave it to the employee / company default"."""
    raw = (raw or "").strip()
    if raw == "":
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError("Weekly off day must be a day of the week.")
    if not 0 <= value <= 6:
        raise ValueError("Weekly off day must be a day of the week.")
    return value


@login_required
@feature_required("shift_roster", action="create")
@require_http_methods(["POST"])
def add_shift_assignment(request):
    """Assign one shift (name + date range) to one or more employees at
    once — HR typically rosters a whole team's rotation in one action."""
    from django.core.exceptions import ValidationError

    employee_ids = request.POST.getlist("employee_ids")
    shift_name = request.POST.get("shift_name", "").strip()
    start_date = request.POST.get("start_date", "").strip()
    end_date = request.POST.get("end_date", "").strip()
    shift_start_time = request.POST.get("shift_start_time", "").strip() or None
    shift_end_time = request.POST.get("shift_end_time", "").strip() or None
    # Explicit beats guessing: without this the biometric sync can only infer
    # an overnight shift from the timings or the name (see
    # services/biometric_sync.py, NightShiftResolver).
    is_night_shift = request.POST.get("is_night_shift") in ("1", "true", "on", "yes")
    # The weekly off travels with the roster: a rotating crew's off day
    # moves with the shift, which the standing tick on the employee record
    # cannot express. Blank means "keep using whatever applied before".
    try:
        week_off_day = _parse_week_off_day(request.POST.get("week_off_day"))
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    notes = request.POST.get("notes", "").strip()

    if not employee_ids:
        return JsonResponse({"success": False, "error": "Select at least one employee."}, status=400)
    if not shift_name or not start_date or not end_date:
        return JsonResponse({"success": False, "error": "Shift name, start date, and end date are required."}, status=400)

    company_filter = get_company_filter(request.user)
    created, failed = [], []

    for emp_id in employee_ids:
        try:
            employee = Employee.objects.get(id=emp_id)
        except (Employee.DoesNotExist, ValueError):
            failed.append({"employee_id": emp_id, "error": "Employee not found."})
            continue
        if company_filter and employee.company_id != company_filter.id:
            failed.append({"employee_id": emp_id, "employee": str(employee), "error": "Permission denied."})
            continue

        window_error = _validate_shift_dates_within_current_period(employee.company, start_date, end_date)
        if window_error:
            failed.append({"employee_id": emp_id, "employee": str(employee), "error": window_error})
            continue

        assignment = ShiftAssignment(
            employee=employee, shift_name=shift_name,
            start_date=start_date, end_date=end_date,
            shift_start_time=shift_start_time, shift_end_time=shift_end_time,
            is_night_shift=is_night_shift, week_off_day=week_off_day,
            notes=notes, created_by=request.user,
        )
        try:
            assignment.full_clean()
            assignment.save()
            created.append(assignment.id)
        except ValidationError as e:
            failed.append({
                "employee_id": emp_id, "employee": str(employee),
                "error": "; ".join(e.messages),
            })

    return JsonResponse({"success": True, "created": created, "failed": failed})


@login_required
@feature_required("shift_roster", action="edit")
@require_http_methods(["POST"])
def edit_shift_assignment(request, pk):
    from django.core.exceptions import ValidationError

    assignment = get_object_or_404(ShiftAssignment.objects.select_related("employee"), id=pk)

    company_filter = get_company_filter(request.user)
    if company_filter and assignment.employee.company_id != company_filter.id:
        return JsonResponse({"success": False, "error": "Permission denied."}, status=403)

    new_start_date = request.POST.get("start_date", "").strip()
    new_end_date = request.POST.get("end_date", "").strip()
    window_error = _validate_shift_dates_within_current_period(
        assignment.employee.company, new_start_date, new_end_date
    )
    if window_error:
        return JsonResponse({"success": False, "error": window_error}, status=400)

    assignment.shift_name = request.POST.get("shift_name", "").strip()
    assignment.start_date = new_start_date
    assignment.end_date = new_end_date
    assignment.shift_start_time = request.POST.get("shift_start_time", "").strip() or None
    assignment.shift_end_time = request.POST.get("shift_end_time", "").strip() or None
    assignment.is_night_shift = request.POST.get("is_night_shift") in ("1", "true", "on", "yes")
    try:
        assignment.week_off_day = _parse_week_off_day(request.POST.get("week_off_day"))
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    assignment.notes = request.POST.get("notes", "").strip()

    try:
        assignment.full_clean()
        assignment.save()
    except ValidationError as e:
        return JsonResponse({"success": False, "error": "; ".join(e.messages)}, status=400)

    return JsonResponse({"success": True})


@login_required
@feature_required("shift_roster", action="edit")
@require_http_methods(["POST"])
@feature_required("archive_records", action="edit")
def delete_shift_assignment(request, pk):
    assignment = get_object_or_404(ShiftAssignment.objects.select_related("employee"), id=pk)
    company_filter = get_company_filter(request.user)
    if company_filter and assignment.employee.company_id != company_filter.id:
        return JsonResponse({"success": False, "error": "Permission denied."}, status=403)
    assignment.is_active = False
    assignment.save(update_fields=["is_active"])
    log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, assignment,
               summary=f"Archived shift assignment for {assignment.employee}")
    return JsonResponse({"success": True})


@login_required
@feature_required("shift_roster", action="view")
def api_get_shift_assignment(request, pk):
    assignment = get_object_or_404(
        ShiftAssignment.objects.select_related("employee", "created_by"), id=pk
    )
    return JsonResponse({
        "id": assignment.id,
        "employee_id": assignment.employee_id,
        "employee_name": f"{assignment.employee.first_name} {assignment.employee.last_name}",
        "employee_code": assignment.employee.employee_code,
        "shift_name": assignment.shift_name,
        "start_date": assignment.start_date.isoformat(),
        "end_date": assignment.end_date.isoformat(),
        "shift_start_time": assignment.shift_start_time.strftime("%H:%M") if assignment.shift_start_time else "",
        "shift_end_time": assignment.shift_end_time.strftime("%H:%M") if assignment.shift_end_time else "",
        "is_night_shift": assignment.is_night_shift,
        "week_off_day": "" if assignment.week_off_day is None else assignment.week_off_day,
        "week_off_display": assignment.get_week_off_day_display() or "",
        "notes": assignment.notes,
        "created_by": assignment.created_by.get_full_name() or assignment.created_by.username if assignment.created_by else "—",
        "created_at": assignment.created_at.strftime("%d %b %Y, %I:%M %p"),
    })


@login_required
def attendance_upload_progress(request, upload_id):
    try:
        upload = AttendanceUpload.objects.get(id=upload_id)
        progress = 0 if upload.total_rows == 0 else int((upload.processed_rows / upload.total_rows) * 100)
        return JsonResponse({"progress": progress, "status": upload.status})
    except AttendanceUpload.DoesNotExist:
        return JsonResponse({"progress": 0, "status": "not_found"})

    
def _attendance_years(qs=None):
    """Years that have attendance, newest first, as date(year, 1, 1) --
    what `.dates("date", "year")` returned, but from MIN/MAX on the date
    index instead of a DISTINCT over every attendance row ever recorded."""
    bounds = (qs if qs is not None else Attendance.objects.all()).aggregate(lo=Min("date"), hi=Max("date"))
    if not bounds["lo"]:
        return []
    return [date(y, 1, 1) for y in range(bounds["hi"].year, bounds["lo"].year - 1, -1)]


@login_required
@feature_required("attendance_review", action="view")
def attendance_list(request):
    user = request.user

    # 🔁 If employee → redirect to own attendance page
    if user.groups.filter(name="Employee").exists():
        try:
            employee = user.employee_profile  # OneToOne relation
            return redirect(
                "employee_attendance_detail",
                employee_id=employee.id
            )
        except Exception:
            # Safety fallback if employee profile missing
            return redirect("dashboard")


    """View attendance by selected date (default: today), or by a whole
    calendar month / payroll period when one of those filters is used --
    only one mode applies at a time, in that order of precedence, since a
    single table of records (not a per-day grid) can show any date range."""
    period_str = request.GET.get('period')
    year_str = request.GET.get('year')
    month_str = request.GET.get('month')
    date_str = request.GET.get('date')

    available_periods = get_merged_payroll_periods_for_active_companies()

    view_mode = 'date'
    range_start = range_end = None

    # A From / To range (any number of days) beats every other picker.
    from_date, to_date = _parse_date_range(request.GET.get('from_date'), request.GET.get('to_date'))
    if from_date or to_date:
        view_mode = 'range'
        range_start = from_date or Attendance.objects.aggregate(m=Min('date'))['m'] or to_date
        range_end = to_date or now().date()

    selected_period = None
    if view_mode == 'date' and period_str:
        for p in available_periods:
            if p['to_date'].isoformat() == period_str:
                selected_period = p
                break
        if selected_period:
            view_mode = 'period'
            range_start, range_end = selected_period['from_date'], selected_period['to_date']

    if view_mode == 'date' and (year_str or month_str):
        try:
            y = int(year_str) if year_str else now().year
        except (TypeError, ValueError):
            y = now().year
        try:
            m = int(month_str) if month_str else now().month
        except (TypeError, ValueError):
            m = now().month
        if 1 <= m <= 12:
            view_mode = 'month'
            range_start = date(y, m, 1)
            range_end = (range_start + relativedelta(months=1)) - timedelta(days=1)

    selected_date = None
    prev_date = next_date = None
    if view_mode in ('period', 'month', 'range'):
        attendance_records = (
            Attendance.objects.filter(date__gte=range_start, date__lte=range_end)
            .select_related('employee')
            .order_by('-date', 'employee__first_name')
        )
    else:
        if date_str:
            try:
                selected_date = date.fromisoformat(date_str)
            except ValueError:
                selected_date = now().date()
        else:
            selected_date = now().date()

        attendance_records = Attendance.objects.filter(date=selected_date).select_related('employee')

        # For navigation buttons
        prev_date = selected_date - timedelta(days=1)
        next_date = selected_date + timedelta(days=1)

    scope = _attendance_list_scope(request)
    attendance_records = scope['apply'](attendance_records)
    status_filter = request.GET.get('status', '').strip()
    if status_filter in {'Present', 'Late Present', 'Half Day', 'Present (Half-Day)', 'Absent', 'Weekend', 'Holiday'}:
        attendance_records = attendance_records.filter(status=status_filter)

    # A long range across every employee can be tens of thousands of rows --
    # more than a browser table copes with -- so past this the page asks
    # for the Excel download instead of drawing the table.
    too_many_rows = view_mode == 'range' and attendance_records.count() > ATTENDANCE_LIST_MAX_ROWS

    # Year/month dropdown options, drawn from actual attendance history so
    # the dropdown never offers an empty month.
    years = _attendance_years()
    months = [{'value': m, 'name': calendar.month_name[m]} for m in range(1, 13)]

    context = {
        "attendance_records": attendance_records,
        "selected_date": selected_date.isoformat() if selected_date else "",
        "prev_date": prev_date.isoformat() if prev_date else "",
        "next_date": next_date.isoformat() if next_date else "",
        "view_mode": view_mode,
        "available_periods": available_periods,
        "selected_period": period_str or "",
        "years": years,
        "months": months,
        "selected_year": year_str or "",
        "selected_month": month_str or "",
        # HR and employees raise corrections / comp-offs for themselves only.
        "raise_correction_for_others": _can_raise_for_others(user, "attendance_corrections"),
        "raise_compoff_for_others": _can_raise_for_others(user, "comp_off"),
        "own_employee_id": getattr(getattr(user, "employee_profile", None), "pk", None),
        "from_date": from_date.isoformat() if from_date else "",
        "to_date": to_date.isoformat() if to_date else "",
        "range_start": range_start,
        "range_end": range_end,
        "too_many_rows": too_many_rows,
        "max_rows": ATTENDANCE_LIST_MAX_ROWS,
        # Download -> "What's on screen now": the range above, or the day.
        "export_from": (range_start or selected_date).isoformat(),
        "export_to": (range_end or selected_date).isoformat(),
        "current_year": now().year,
        **scope['context'],
    }
    if too_many_rows:
        context["attendance_records"] = []

    # The raising deadline, for the comp-off dialog's date pickers. This
    # list spans whoever the viewer may see, so the window is read from
    # their own company; somebody raising for others is exempt anyway and
    # gets no limit. The server-side check is what actually decides.
    from .services.request_window import earliest_open_date, window_days as _window_days
    own_company = getattr(getattr(user, "employee_profile", None), "company", None)
    if context["raise_correction_for_others"] and context["raise_compoff_for_others"]:
        context["window_from"] = None
        context["window_days"] = None
    else:
        context["window_from"] = earliest_open_date(own_company)
        context["window_days"] = _window_days(own_company)
    return render(request, "attendance/today.html", context)

ATTENDANCE_LIST_MAX_ROWS = 15000


def _attendance_list_scope(request):
    """Company / department filters shared by the all-employees Attendance
    page and its Excel download. A user without company-wide access is
    always held to their own company, whatever the URL says."""
    from website.models import Company, Branch
    own_company = get_company_filter(request.user)
    company_id = request.GET.get('company_id', '').strip()
    department = request.GET.get('department', '').strip()
    branch_id = request.GET.get('branch_id', '').strip()

    company = own_company
    if own_company is None and company_id.isdigit():
        company = Company.objects.filter(pk=company_id).first()

    employees = Employee.objects.all()
    if company:
        employees = employees.filter(company=company)
    # Built before the filters below narrow `employees`: the dropdown has to
    # offer every department in the company, not only the one already chosen,
    # or picking one would leave you unable to pick another.
    departments = sorted(set(
        employees.exclude(department__isnull=True).exclude(department='')
        .values_list('department', flat=True).distinct()
    ))

    def apply(qs, prefix='employee__'):
        if company:
            qs = qs.filter(**{prefix + 'company': company})
        if department:
            qs = qs.filter(**{prefix + 'department': department})
        if branch_id:
            qs = qs.filter(**{prefix + 'branch_id': branch_id})
        return qs

    # The same three filters, applied to the employees themselves rather than
    # to their attendance rows. The Excel download builds its one-row-per-
    # employee sheet from this, so while it was only company-filtered a
    # branch-wise or department-wise download quietly returned the whole
    # company -- and disagreed with its own Detailed sheet, which went
    # through apply() and did narrow. Reusing apply() is what keeps the two
    # from drifting apart again.
    employees = apply(employees, prefix='')

    return {
        'company': company,
        'department': department,
        'branch': Branch.objects.filter(pk=branch_id).first() if branch_id.isdigit() else None,
        'apply': apply,
        'context': {
            'all_companies': Company.objects.order_by('name') if own_company is None else None,
            'selected_company_id': str(company.pk) if company else '',
            'departments': departments,
            'all_branches': Branch.objects.filter(is_active=True).order_by('branch_name'),
            'selected_department': department,
            'selected_branch_id': branch_id,
            'can_download_attendance': (
                request.user.is_superuser or request.user.is_staff
                or has_feature_permission(request.user, 'attendance_register', 'download')
            ),
        },
        'employees': employees,
    }


@login_required
def team_attendance(request):
    """Attendance review for a reporting person: everyone beneath them on the
    reporting line, for a single day or a date range.

    Deliberately not behind attendance_review:view. That grant is
    company-wide and HODs do not hold it (see permissions_registry
    GLOBAL_ACCESS_ROLES), yet a HOD who signs off their team's leave and
    attendance corrections has to be able to read the attendance they are
    signing off on. The authority here is the reporting line, as it is for
    approvals, so the page opens only for someone who has reportees and the
    queryset never reaches past them -- including the employee filter, which
    is applied after the team scope."""
    from collections import Counter

    from .dashboard_reports import reporting_tree

    approver = getattr(request.user, "employee_profile", None)
    if approver is None:
        raise PermissionDenied
    # Gated on having reportees at all, not on having active ones, so the
    # page and its nav entry (navigation.py, has_reportees) agree even for a
    # reporting person whose whole team has since left.
    reportees = reporting_tree(approver)
    if not reportees.exists():
        raise PermissionDenied
    team = reportees.filter(status="Active")

    today = timezone.localdate()
    members = list(team.order_by("first_name", "last_name"))
    chosen = request.GET.get("employee", "").strip()
    # Same shape of guard as the company filter on admin_dashboard: a value
    # too long for a primary key is dropped rather than handed to the DB.
    if chosen.isascii() and chosen.isdecimal() and len(chosen) <= 19:
        team = team.filter(pk=int(chosen))
    else:
        chosen = ""

    from_date, to_date = _parse_date_range(request.GET.get("from_date"), request.GET.get("to_date"))
    day = None
    if from_date or to_date:
        range_start, range_end = from_date or to_date, to_date or today
        roster = []
        # A whole team over a long range is a page of records, not a page of
        # people, so it is paginated: a year across fifty reportees is tens
        # of thousands of rows (attendance_list caps its own table for the
        # same reason).
        records = Paginator(
            Attendance.objects.filter(employee__in=team, date__range=(range_start, range_end))
            .select_related("employee")
            .order_by("-date", "employee__first_name", "employee__last_name"),
            200,
        ).get_page(request.GET.get("page"))
    else:
        day, _ = _parse_date_range(request.GET.get("date"), None)
        day = day or today
        range_start = range_end = day
        records = []
        # The day view classifies everyone, including people with no
        # attendance row yet, the way the dashboard roster does -- an
        # Attendance query alone would silently drop them.
        roster = _dashboard_attendance(team, day)

    totals = Counter(row.category for row in roster)
    return render(request, "attendance/team_attendance.html", {
        "team_size": len(members),
        "members": members,
        "selected_employee": chosen,
        "day": day,
        "roster": roster,
        "records": records,
        # report_pagination.html reads `page`; in day mode there is nothing
        # to page through, so it renders nothing.
        "page": records,
        "totals": sorted(totals.items()),
        "from_date": from_date.isoformat() if from_date else "",
        "to_date": to_date.isoformat() if to_date else "",
        "range_start": range_start,
        "range_end": range_end,
        "pending_corrections": AttendanceCorrectionRequest.objects.filter(
            attendance__employee__in=team, status="Pending").count(),
        "today": today,
    })


@login_required
@feature_required("attendance_register", action="download")
def attendance_list_export(request):
    """Export one row per employee and one compact cell per day.

    ``period`` is the payroll period end date. This deliberately resolves
    through the same merged payroll-period helper as the Attendance page, so
    a 27th-to-26th payroll cycle never becomes a calendar-month export.
    """
    from openpyxl.styles import Alignment, Font, PatternFill

    scope = _attendance_list_scope(request)
    period_end = request.GET.get("period", "").strip()
    periods = get_merged_payroll_periods_for_active_companies()
    selected = next((p for p in periods if p["to_date"].isoformat() == period_end), None)
    if selected:
        date_from, date_to = selected["from_date"], selected["to_date"]
    else:
        date_from, date_to = _parse_date_range(request.GET.get("from_date"), request.GET.get("to_date"))
        if not (date_from or date_to):
            return HttpResponse("Choose a payroll month before downloading.", status=400)
        date_from = date_from or date_to
        date_to = date_to or date_from
        if (date_to - date_from).days > 366:
            return HttpResponse("Please choose a range of one year or less.", status=400)

    employees = scope["employees"].filter(status="Active").select_related("branch", "company")
    employee_ids = list(employees.values_list("id", flat=True))
    attendance_lookup = {
        (a.employee_id, a.date): a
        for a in Attendance.objects.filter(
            employee_id__in=employee_ids, date__range=(date_from, date_to)
        )
    }
    days = []
    day = date_from
    while day <= date_to:
        days.append(day)
        day += timedelta(days=1)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Attendance"
    headers = ["Employee Name", "Branch", "Department"] + [d.strftime("%d %b") for d in days]
    ws.append(headers)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1F4E79")
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for employee in employees.order_by("first_name", "last_name"):
        line = [
            " ".join(filter(None, [employee.first_name, employee.last_name])),
            employee.branch.branch_name if employee.branch else "",
            employee.department or "",
        ]
        for day in days:
            attendance = attendance_lookup.get((employee.id, day))
            in_time = attendance.in_time.strftime("%I:%M %p").lstrip("0") if attendance and attendance.in_time else "-"
            out_time = attendance.out_time.strftime("%I:%M %p").lstrip("0") if attendance and attendance.out_time else "-"
            working = "-"
            if attendance and attendance.in_time and attendance.out_time:
                minutes = attendance.get_worked_minutes()
                hours, remainder = divmod(minutes, 60)
                working = f"{hours} hrs" if not remainder else f"{hours} hrs {remainder} mins"
            line.append(f"In: {in_time}\nOut: {out_time}\nWorking: {working}")
        ws.append(line)

    ws.freeze_panes = "D2"
    ws.auto_filter.ref = ws.dimensions
    for index, column in enumerate(ws.iter_cols(1, ws.max_column), start=1):
        letter = column[0].column_letter
        ws.column_dimensions[letter].width = 28 if index == 1 else (20 if index <= 3 else 24)
        if index >= 4:
            for cell in column[1:]:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.row_dimensions[1].height = 30

    # Keep the former worksheet names as hidden compatibility sheets for
    # existing integrations and saved Excel macros. The first visible sheet
    # above is the new employee-by-day format requested by the UI.
    legacy_records = scope["apply"](
        Attendance.objects.filter(date__range=(date_from, date_to))
    ).select_related("employee", "employee__company").order_by(
        "employee__employee_code", "employee__first_name", "date"
    )
    detailed = wb.create_sheet("Detailed")
    detailed.sheet_state = "hidden"
    detailed.append([f"Attendance - {date_from:%d %b %Y} to {date_to:%d %b %Y}"])
    detailed.append([])
    detailed_headers = ["Emp Code", "Name", "Department", "Company", "Date", "Day", "In Time", "Out Time", "Work Hours", "Status"]
    detailed.append(detailed_headers)
    for cell in detailed[3]:
        cell.font = header_font
        cell.fill = header_fill
    totals = {}
    for attendance in legacy_records:
        employee = attendance.employee
        name = " ".join(filter(None, [employee.first_name, employee.last_name]))
        minutes = attendance.get_worked_minutes() if attendance.in_time and attendance.out_time else None
        detailed.append([
            employee.employee_code, name, employee.department or "",
            employee.company.name if employee.company else "",
            attendance.date.strftime("%d-%m-%Y"), attendance.date.strftime("%a"),
            attendance.in_time.strftime("%H:%M") if attendance.in_time else "",
            attendance.out_time.strftime("%H:%M") if attendance.out_time else "",
            f"{minutes // 60}:{minutes % 60:02d}" if minutes is not None else "",
            attendance.status or "",
        ])
        summary = totals.setdefault(employee.pk, {
            "row": [employee.employee_code, name, employee.department or "", employee.company.name if employee.company else ""],
            "present": 0, "late": 0, "half": 0, "absent": 0, "weekoff": 0, "holiday": 0, "other": 0, "minutes": 0,
        })
        status = attendance.status or ""
        if status in {"Present", "Late Present"}:
            summary["present"] += 1
            summary["late"] += status == "Late Present"
        elif status in {"Half Day", "Present (Half-Day)"}:
            summary["half"] += 1
        elif status == "Absent":
            summary["absent"] += 1
        elif "weekend" in status.lower() or "week off" in status.lower():
            summary["weekoff"] += 1
        elif "holiday" in status.lower():
            summary["holiday"] += 1
        else:
            summary["other"] += 1
        summary["minutes"] += minutes or 0

    summary_ws = wb.create_sheet("Summary")
    summary_ws.sheet_state = "hidden"
    summary_ws.append([f"Summary - {date_from:%d %b %Y} to {date_to:%d %b %Y}"])
    summary_ws.append([])
    summary_headers = ["Emp Code", "Name", "Department", "Company", "Present", "of which Late", "Half Day", "Absent", "Week Off", "Holiday", "Other", "Total Hours"]
    summary_ws.append(summary_headers)
    for cell in summary_ws[3]:
        cell.font = header_font
        cell.fill = header_fill
    for summary in totals.values():
        summary_ws.append(summary["row"] + [
            summary["present"], summary["late"], summary["half"], summary["absent"],
            summary["weekoff"], summary["holiday"], summary["other"],
            f"{summary['minutes'] // 60}:{summary['minutes'] % 60:02d}",
        ])

    # The filters go in the filename because the alternative is a folder of
    # files all called attendance_all_<dates>.xlsx, one per branch, with no
    # way to tell them apart once they have been downloaded.
    label = f"{date_from:%Y-%m-%d}_to_{date_to:%Y-%m-%d}"
    for part in (scope["branch"].branch_name if scope["branch"] else "", scope["department"]):
        if part:
            label = slugify(part).replace("-", "_") + "_" + label
    if scope["company"]:
        label = (scope["company"].short_name or scope["company"].name).replace(" ", "_") + "_" + label
    output = io.BytesIO()
    wb.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="attendance_all_{label}.xlsx"'
    return response


def _payroll_settings_with_cycle(company):
    from website.models import _rule_lookup  # cached only inside a bulk run
    return _rule_lookup(("settings-with-cycle", company.pk if company else None),
                        lambda: _find_payroll_settings_with_cycle(company))


def _find_payroll_settings_with_cycle(company):
    """The PayrollSettings whose 27th-to-26th style cycle applies to `company`.
    Falls back to the cycle most companies use when the company has none
    configured, or when there is no company at all (an employee not yet
    assigned to one) -- otherwise those pages silently dropped to calendar
    months. Returns None only if no company anywhere has a cycle."""
    ps = PayrollSettings.objects.filter(company=company).first() if company else None
    if ps and ps.from_date and ps.to_date:
        return ps
    configured = list(
        PayrollSettings.objects.exclude(from_date__isnull=True).exclude(to_date__isnull=True)
    )
    if not configured:
        return None
    from collections import Counter
    dominant = Counter((p.from_date, p.to_date) for p in configured).most_common(1)[0][0]
    return next(p for p in configured if (p.from_date, p.to_date) == dominant)


def _employee_payroll_periods(employee, payroll_settings):
    """Every payroll period this employee has attendance in, plus the current
    one (so it's selectable before any attendance is uploaded), newest first."""
    stats = Attendance.objects.filter(employee=employee).aggregate(first=Min("date"), last=Max("date"))
    today = date.today()
    first = min(filter(None, [stats["first"], today]))
    last = max(filter(None, [stats["last"], today]))
    with_attendance = set(
        Attendance.objects.filter(employee=employee).values_list("date", flat=True)
    )
    periods = []
    from_d, to_d = get_payroll_period_for_date(payroll_settings, first)
    while from_d <= last:
        has_rows = any(from_d <= d <= to_d for d in with_attendance)
        if has_rows or from_d <= today <= to_d:
            periods.append({"from_date": from_d, "to_date": to_d})
        from_d, to_d = get_payroll_period_for_date(payroll_settings, to_d + timedelta(days=1))
    return list(reversed(periods))


def _parse_date_range(from_raw, to_raw):
    """(from, to) dates from two YYYY-MM-DD strings; a blank or malformed
    one comes back as None, and a reversed pair is swapped."""
    def parse(raw):
        try:
            return date.fromisoformat((raw or "").strip())
        except ValueError:
            return None
    date_from, date_to = parse(from_raw), parse(to_raw)
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


@login_required
def employee_attendance_export(request, employee_id):
    """Excel download of one employee's attendance between from_date and
    to_date (either may be blank: open-ended; both blank: everything). The
    page's Download menu turns "Month", "Year" and "Current filter" into a
    from/to pair, so this is the only shape the endpoint has to handle."""
    employee = get_object_or_404(Employee, id=employee_id)
    # A reporting person / manager gets their own team's attendance without
    # the company-wide attendance_review grant, which HODs don't hold.
    if not (can_access_employee_record(request.user, employee, "attendance_review", "view")
            or is_reporting_line_of(request.user, employee)):
        raise PermissionDenied

    date_from, date_to = _parse_date_range(request.GET.get("from_date"), request.GET.get("to_date"))
    records = Attendance.objects.filter(employee=employee).order_by("date")
    if date_from:
        records = records.filter(date__gte=date_from)
    if date_to:
        records = records.filter(date__lte=date_to)

    from openpyxl.styles import Font, PatternFill
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Attendance"
    name = " ".join(filter(None, [employee.first_name, employee.last_name]))
    span = f"{date_from:%d %b %Y}" if date_from else "Start"
    span += f" to {date_to:%d %b %Y}" if date_to else " to Latest"
    ws.append([f"{employee.employee_code} - {name}", span])
    ws[1][0].font = Font(bold=True)
    ws.append([])
    headers = ["Date", "Day", "In Time", "Out Time", "Working Hours", "Status"]
    ws.append(headers)
    for cell in ws[3]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E79")

    counts = {}
    for a in records.only("date", "in_time", "out_time", "status"):
        ws.append([
            a.date.strftime("%d-%m-%Y"), a.date.strftime("%A"),
            a.in_time.strftime("%H:%M") if a.in_time else "",
            a.out_time.strftime("%H:%M") if a.out_time else "",
            a.working_hours_display if a.in_time and a.out_time else "",
            a.status or "",
        ])
        counts[a.status or "-"] = counts.get(a.status or "-", 0) + 1

    ws.append([])
    ws.append(["Summary"])
    ws[ws.max_row][0].font = Font(bold=True)
    for status, n in sorted(counts.items()):
        ws.append([status, n])
    for col, width in zip("ABCDEF", (14, 12, 10, 10, 15, 22)):
        ws.column_dimensions[col].width = width

    label = (f"{date_from:%Y-%m-%d}" if date_from else "start") + "_to_" + (f"{date_to:%Y-%m-%d}" if date_to else "latest")
    f = io.BytesIO()
    wb.save(f)
    response = HttpResponse(
        f.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="attendance_{employee.employee_code}_{label}.xlsx"'.replace(" ", "_")
    return response


@login_required
def employee_attendance_detail(request, employee_id):
    employee = get_object_or_404(Employee, id=employee_id)
    # A reporting person / manager gets their own team's attendance without
    # the company-wide attendance_review grant, which HODs don't hold.
    if not (can_access_employee_record(request.user, employee, "attendance_review", "view")
            or is_reporting_line_of(request.user, employee)):
        raise PermissionDenied

    attendance_records = Attendance.objects.filter(employee=employee)

    # Filter by the actual payroll period (e.g. 27th to 26th) instead of the
    # naive calendar month — "June" should mean 27 May - 26 Jun, not 1-30 Jun.
    payroll_settings = _payroll_settings_with_cycle(employee.company)
    uses_custom_period = payroll_settings is not None

    selected_year = request.GET.get("year")
    selected_month = request.GET.get("month")
    years = months = []
    payroll_periods = []

    # Bounds of the currently selected range, if any — used both to filter
    # the attendance table and to scope the leave-taken summary below to
    # the same window (a payroll period, a calendar month/year, or "all time").
    range_start = range_end = None

    if uses_custom_period:
        payroll_periods = _employee_payroll_periods(employee, payroll_settings)
        # Opens on the current payroll period; "all" shows everything.
        current_from, current_to = get_payroll_period_for_date(payroll_settings, date.today())
        selected_period = request.GET.get("period") or current_to.isoformat()
        for p in payroll_periods:
            if p["to_date"].isoformat() == selected_period:
                range_start, range_end = p["from_date"], p["to_date"]
                attendance_records = attendance_records.filter(
                    date__gte=range_start, date__lte=range_end
                )
                break
    else:
        selected_period = ""
        dates_qs = Attendance.objects.filter(employee=employee)
        years = dates_qs.dates("date", "year", order="DESC")
        months = dates_qs.dates("date", "month", order="DESC")
        if selected_month and not selected_year:
            # A month on its own means its latest occurrence that has data.
            latest = dates_qs.filter(date__month=selected_month).order_by("-date").first()
            selected_year = str(latest.date.year if latest else date.today().year)
        if selected_year:
            attendance_records = attendance_records.filter(date__year=selected_year)
        if selected_month:
            attendance_records = attendance_records.filter(date__month=selected_month)
        if selected_year and selected_month:
            range_start = date(int(selected_year), int(selected_month), 1)
            range_end = (range_start + relativedelta(months=1)) - timedelta(days=1)
        elif selected_year:
            range_start = date(int(selected_year), 1, 1)
            range_end = date(int(selected_year), 12, 31)

    # A custom From / To range (e.g. just the 2nd to the 7th) takes over
    # from the period / year / month pickers when either date is given.
    date_from, date_to = _parse_date_range(request.GET.get("from_date"), request.GET.get("to_date"))
    if date_from or date_to:
        range_start = date_from or Attendance.objects.filter(employee=employee).aggregate(m=Min("date"))["m"] or date_to
        range_end = date_to or date.today()
        attendance_records = Attendance.objects.filter(employee=employee, date__gte=range_start, date__lte=range_end)

    # ── Summary counters (Present / Late / Half Day / Leaves Taken) ────────
    days_present_count = attendance_records.filter(status__in=["Present", "Late Present"]).count()
    late_remarks_count = attendance_records.filter(status="Late Present").count()
    half_days_count = attendance_records.filter(status__in=["Half Day", "Present (Half-Day)"]).count()

    # Leaves Taken used to count only approved LeaveApplications, and count
    # them as whole calendar days. That is wrong twice over: most leave here
    # is recorded by marking the day Absent in the attendance upload and no
    # application is ever raised, so the card sat at 0 for employees with
    # plenty of leave; and a leave spanning a weekend or a holiday was
    # charged for days nobody works anyway. It now uses the same rule as the
    # attendance register and the leave balance report.
    leave_from, leave_to = range_start, range_end
    if not (leave_from and leave_to):
        # "All time": everything the employee has either attendance or
        # approved leave for.
        bounds = Attendance.objects.filter(employee=employee).aggregate(
            first=Min("date"), last=Max("date"))
        leave_bounds = LeaveApplication.objects.filter(
            employee=employee, status="Approved").aggregate(
            first=Min("start_date"), last=Max("end_date"))
        firsts = [d for d in (bounds["first"], leave_bounds["first"]) if d]
        lasts = [d for d in (bounds["last"], leave_bounds["last"]) if d]
        leave_from = min(firsts) if firsts else None
        leave_to = max(lasts) if lasts else None

    leaves_taken = count_leave_days_in_range(
        employee, leave_from, leave_to, payroll_settings)

    attendance_records = attendance_records.only(
        "date", "in_time", "out_time", "status"
    ).order_by("-date")

    # A specific payroll period / month has a bounded, known number of days
    # (at most ~31), so show it all on one page instead of splitting it
    # across "Next" pages. Only paginate the unfiltered "all time" view,
    # which can span years of records.
    page_size = get_page_size(request, default=30)
    if not (range_start and range_end) or (range_end - range_start).days > 62:
        paginator = Paginator(attendance_records, page_size)
        page = request.GET.get("page")
        attendance_records = paginator.get_page(page)

    # ── Calendar tab: a day -> status map for whichever range the filter
    # above currently selects (period, or year+month). With nothing
    # selected it shows the current payroll period (or the current calendar
    # month for companies without a custom cycle).
    if range_start and range_end:
        calendar_start, calendar_end = max(range_start, range_end - timedelta(days=41)), range_end
    elif uses_custom_period:
        calendar_start, calendar_end = get_payroll_period_for_date(payroll_settings, date.today())
    else:
        today = date.today()
        calendar_start = today.replace(day=1)
        calendar_end = (calendar_start + relativedelta(months=1)) - timedelta(days=1)

    period_links = {}
    if uses_custom_period:
        earlier = [period["to_date"] for period in payroll_periods if period["to_date"] < calendar_end]
        later = [period["to_date"] for period in payroll_periods if period["to_date"] > calendar_end]
        if earlier:
            period_links["previous"] = "?period=" + max(earlier).isoformat()
        if later:
            period_links["next"] = "?period=" + min(later).isoformat()
    else:
        for label, offset in (("previous", -1), ("next", 1)):
            if 1 < calendar_end.year < 9999:
                month = calendar_end + relativedelta(months=offset)
                period_links[label] = f"?year={month.year}&month={month.month}"

    calendar_records = Attendance.objects.filter(
        employee=employee, date__range=(calendar_start, calendar_end)
    ).only("date", "status", "in_time", "out_time")
    calendar_attendance = {}
    day_details = {}
    for record in calendar_records:
        key = record.date.isoformat()
        calendar_attendance[key] = record.status
        day_details[key] = {
            "id": record.pk,
            "start": record.in_time.strftime("%H:%M") if record.in_time else "",
            "end": record.out_time.strftime("%H:%M") if record.out_time else "",
            "worked": record.get_worked_duration_display(),
        }
    punches = employee.biometric_punches.filter(punch_date__range=(calendar_start, calendar_end))
    for row in punches.values("punch_date").annotate(first=Min("punch_time"), last=Max("punch_time")).order_by("punch_date"):
        detail = day_details.setdefault(row["punch_date"].isoformat(), {})
        endpoints = [[row["first"].strftime("%H:%M"), "First punch"]]
        if row["last"] != row["first"]:
            endpoints.append([row["last"].strftime("%H:%M"), "Last punch"])
        detail["punches"] = endpoints

    today_local = timezone.localdate()
    next_monday = today_local + timedelta(days=7 - today_local.weekday())
    next_sunday = next_monday + timedelta(days=6)
    shifts = list(employee.shift_assignments.filter(is_active=True, start_date__lte=next_sunday,
        end_date__gte=next_monday).order_by("-start_date", "-pk"))
    weekend_policy = PayrollSettings.objects.filter(company=employee.company).values_list("weekend_days", flat=True).first()
    days_off = week_off_dates_in_range(employee, next_monday, next_sunday, weekend_policy == "sun")
    next_roster = []
    for offset in range(7):
        day = next_monday + timedelta(days=offset)
        shift = next((item for item in shifts if item.start_date <= day <= item.end_date), None)
        next_roster.append({"day": day, "shift": shift, "off": day in days_off})

    context = {
        "employee": employee,
        # The "search employee" box jumps to someone else's attendance, so
        # only people who may open other employees' attendance get it.
        "can_switch_employee": (request.user.is_superuser or request.user.is_staff
                                or has_feature_permission(request.user, "attendance_review", "view")),
        "attendance_records": attendance_records,
        "years": years,
        "months": months,
        "selected_year": selected_year,
        "selected_month": selected_month,
        "uses_custom_period": uses_custom_period,
        "payroll_periods": payroll_periods,
        "selected_period": selected_period,
        "payroll_settings": payroll_settings,
        "days_present_count": days_present_count,
        "late_remarks_count": late_remarks_count,
        "half_days_count": half_days_count,
        "leaves_taken": leaves_taken,
        "calendar_start": calendar_start,
        "calendar_end": calendar_end,
        "calendar_attendance_json": json_for_script(calendar_attendance),
        "period_links": period_links,
        "day_details": day_details,
        "next_roster": next_roster,
        "today_local": today_local,
        "page_size": page_size,
        "page_size_choices": PAGE_SIZE_CHOICES,
        "from_date": date_from.isoformat() if date_from else "",
        "to_date": date_to.isoformat() if date_to else "",
        # What "Download -> Current filter" exports (blank = everything).
        "export_from": range_start.isoformat() if range_start else "",
        "export_to": range_end.isoformat() if range_end else "",
        "current_year": date.today().year,
    }
    own = getattr(request.user, "employee_profile", None)
    is_own = own is not None and own.pk == employee.pk
    raise_correction_for_others = _can_raise_for_others(request.user, "attendance_corrections")
    raise_compoff_for_others = _can_raise_for_others(request.user, "comp_off")
    context["can_raise_correction"] = is_own or raise_correction_for_others
    context["can_raise_compoff"] = is_own or raise_compoff_for_others

    # The oldest date whose Raise buttons are still live, or None when the
    # company sets no deadline. Left as None for HR and Admin too, who are
    # not bound by the window -- showing them a closed row would be telling
    # them they cannot do something they can.
    from .services.request_window import earliest_open_date, window_days as _window_days
    exempt = raise_correction_for_others and raise_compoff_for_others
    context["window_from"] = None if exempt else earliest_open_date(employee.company)
    context["window_days"] = _window_days(employee.company)
    return render(request, "attendance/employee_attendance_detail.html", context)



def apply_employee_search(qs, term, prefix="employee__"):
    """Filter `qs` by a typed employee search term -- a name or a code.

    Every word has to land somewhere in the name, in any order, so both
    "john doe" and "doe john" find John Doe; matching the whole string
    against each name column on its own finds neither, because no single
    column holds both words. A single word can be a code instead -- a
    multi-word term is a name by definition.

    `prefix` is the lookup path to the Employee: "" when filtering
    Employee itself, "employee__" from a related model.
    """
    term = (term or "").strip()
    if not term:
        return qs
    words = term.split()
    for word in words:
        match = (
            Q(**{prefix + "first_name__icontains": word}) |
            Q(**{prefix + "middle_name__icontains": word}) |
            Q(**{prefix + "last_name__icontains": word})
        )
        if len(words) == 1:
            match |= Q(**{prefix + "employee_code__icontains": word})
        qs = qs.filter(match)
    return qs


@login_required
def employee_search(request):
    """Type-ahead suggestions for every employee picker in the app
    (static/js/employee_autocomplete.js).

    Scoped the same way the list pages are: a user without global access
    only ever sees their own company. Without that, a type-ahead would
    happily name employees of a company the person cannot otherwise open --
    and it is used on a dozen pages, so the scoping belongs here rather
    than in each caller.
    """
    q = request.GET.get("q", "").strip()
    if not q:
        # An empty query used to match everything (icontains="") and return
        # the first ten employees in the database to anybody who asked.
        return JsonResponse([], safe=False)

    employees = apply_employee_search(Employee.objects.all(), q, prefix="")

    if not user_has_global_access(request.user):
        company = get_user_company(request.user)
        if company is None:
            return JsonResponse([], safe=False)
        employees = employees.filter(company=company)

    # Someone who has left is still worth finding -- their old attendance
    # and payroll are still being looked at -- but the living come first.
    employees = employees.order_by(
        Case(When(status="Active", then=0), default=1, output_field=IntegerField()),
        "employee_code",
    ).only(
        "id", "first_name", "middle_name", "last_name",
        "employee_code", "department", "status",
    )[:15]

    data = [
        {
            "id": emp.id,
            # Middle name included: it is searchable, so a row matched on it
            # has to show why it is in the list.
            "name": " ".join(
                part for part in (emp.first_name, emp.middle_name, emp.last_name) if part
            ).strip() or "(no name)",
            "code": emp.employee_code or "",
            "department": emp.department or "",
            "status": emp.status or "",
        }
        for emp in employees
    ]

    return JsonResponse(data, safe=False)


@login_required
def submit_correction_request(request):
    if request.method == "POST":
        attendance_id = request.POST.get("attendance_id")
        new_in_time = request.POST.get("new_in_time")
        new_out_time = request.POST.get("new_out_time")
        reason = request.POST.get("reason")

        attendance = get_object_or_404(
            Attendance.objects.select_related("employee__company"), id=attendance_id
        )

        # Raise requests for your own attendance only -- this used to accept
        # any attendance_id from any logged-in user. HR/Admin keep the
        # ability to raise on someone's behalf via the feature permission.
        own = getattr(request.user, "employee_profile", None)
        raising_for_others = _can_raise_for_others(request.user, "attendance_corrections")
        if not (own and own.pk == attendance.employee_id) and not raising_for_others:
            return JsonResponse({"error": "You can only raise a request for your own attendance."}, status=403)

        # Block raising a correction request for a finalized payroll period
        locking_run = get_locking_run(attendance.employee.company, attendance.date)
        if locking_run:
            return lock_response(locking_run, action="raise a correction request")

        # The company's deadline for raising a query about a past day. HR
        # and Admin are exempt: a dispute that surfaces late still needs a
        # route in, and they are the route. Checked after the payroll lock
        # because a finalized period is the stronger refusal and the one
        # worth naming first.
        if not raising_for_others:
            from .services.request_window import window_error
            closed = window_error(attendance.employee.company, attendance.date,
                                  action="raise a correction request")
            if closed:
                return JsonResponse({"error": closed, "window_closed": True}, status=400)

        # ── Minutes of Meeting (optional) ─────────────────────────────
        # Ticking MoM turns this into "I was on a call": the call timings
        # and the minutes themselves are what the approver reviews, so
        # both timings are required once the box is on.
        is_mom = request.POST.get("is_mom") in ("on", "true", "1", "True")
        meeting_in_time = (request.POST.get("meeting_in_time") or "").strip() or None
        meeting_out_time = (request.POST.get("meeting_out_time") or "").strip() or None
        mom_attachment = request.FILES.get("mom_attachment")

        if is_mom and not (meeting_in_time and meeting_out_time):
            return JsonResponse(
                {"error": "Meeting in-call and out-call times are required for a Minutes of Meeting request."},
                status=400,
            )
        if not is_mom:
            # Ignore anything left behind in the fields when the box was
            # ticked and then unticked again.
            meeting_in_time = meeting_out_time = None
            mom_attachment = None

        # Create a correction request
        correction_request = AttendanceCorrectionRequest.objects.create(
            attendance=attendance,
            # requested_by=request.user,
            old_in_time=attendance.in_time,
            old_out_time=attendance.out_time,
            new_in_time=new_in_time,
            new_out_time=new_out_time,
            reason=reason,
            is_mom=is_mom,
            meeting_in_time=meeting_in_time,
            meeting_out_time=meeting_out_time,
            mom_attachment=mom_attachment,
        )

        return JsonResponse({
            "message": (
                "Minutes of Meeting request submitted successfully!"
                if is_mom else "Correction request submitted successfully!"
            ),
            "is_mom": is_mom,
        })

    # Every path above is inside `if request.method == "POST"`, so without
    # this a GET fell off the end of the function returning None, which
    # Django reports as "didn't return an HttpResponse object" -- a 500 with
    # a traceback, for what is only a request made with the wrong method.
    #
    # 405 rather than the sibling submit_comp_off_request's 400: nothing is
    # wrong with the request except its method, and saying so lets a caller
    # tell "you asked incorrectly" from "your data was rejected". JSON
    # because every caller of this endpoint is fetch().
    return JsonResponse({"error": "POST required to raise a correction request."},
                        status=405)


# approval
# Statuses an approver may explicitly grant when approving a correction
# request. Deliberately a different set from ATTENDANCE_OVERRIDE_STATUS_MAP
# (the late-review forgiveness map): that one offers Holiday and treats
# "Late Present" as "clear the override and recompute from the punch times",
# whereas here the approver is deciding the outcome of a request that may
# not change any times at all (e.g. "I came in late for a medical reason"),
# so an explicit Late Present and Absent both have to be grantable.
CORRECTION_APPROVAL_STATUS_MAP = {
    "Present": Decimal("1.00"),
    "Late Present": Decimal("1.00"),
    "Half Day": Decimal("0.50"),
    "Absent": Decimal("0.00"),
}


def _approve_correction_item(correction_request, actor=None, status_decision=None, remark=""):
    """Approve a single AttendanceCorrectionRequest and write the corrected
    times onto its Attendance record. Returns an error message string on
    failure (e.g. payroll lock, invalid status), or None on success.

    ``status_decision`` is the status the approver explicitly grants for the
    day (Present / Late Present / Half Day / Absent). Left blank, the day is
    recalculated from the corrected punch times as before -- which is all a
    plain time-fix needs. It matters for the other kind of request, where
    the employee submits the same times they already had and is really
    asking their manager to make a judgement call about the day."""
    attendance = correction_request.attendance
    if actor is not None and not can_approve_for_employee(actor, attendance.employee, "attendance_corrections"):
        return "You aren't authorised to approve this employee's request."

    locking_run = get_locking_run(attendance.employee.company, attendance.date)
    if locking_run:
        return _lock_message(locking_run, action="approve this correction")

    if status_decision and status_decision not in CORRECTION_APPROVAL_STATUS_MAP:
        return "Invalid status choice."

    old_in_time, old_out_time = attendance.in_time, attendance.out_time
    old_status = attendance.status

    attendance.in_time = correction_request.new_in_time
    attendance.out_time = correction_request.new_out_time
    # An approved correction outranks the punch machine -- the next
    # biometric sync leaves this day alone (see
    # services/biometric_sync.py).
    attendance.times_locked = True

    if status_decision:
        # An explicit grant is a manual override, so it has to survive
        # calculate_status() here and any later bulk recalculation --
        # the same guarantee override_attendance_status already gives.
        attendance.status_overridden = True
        attendance.status = status_decision
        attendance.count = CORRECTION_APPROVAL_STATUS_MAP[status_decision]
        attendance.is_half_day = (status_decision == "Half Day")
        attendance.is_holiday = False
    else:
        # "Recalculate from the corrected times" is the whole point of a
        # plain time fix, so clear any earlier manual override -- otherwise
        # calculate_status() returns early and the new times get written
        # without ever changing the status they were meant to correct.
        attendance.status_overridden = False

    attendance.save()

    correction_request.status = "Approved"
    correction_request.approved_status = status_decision or None
    correction_request.reviewed_at = now()
    correction_request.save()

    changes = {
        "in_time": {"old": str(old_in_time) if old_in_time else None, "new": str(attendance.in_time) if attendance.in_time else None},
        "out_time": {"old": str(old_out_time) if old_out_time else None, "new": str(attendance.out_time) if attendance.out_time else None},
        "status": {"old": old_status, "new": attendance.status},
    }
    if status_decision:
        changes["granted_status"] = {"old": None, "new": status_decision}
    if remark:
        changes["remark"] = {"old": None, "new": remark}

    log_audit(actor, AuditLog.Action.CORRECTION_APPROVED, correction_request, employee=attendance.employee,
               summary=f"Approved attendance correction for {attendance.employee} on {attendance.date}"
                       + (f" as {status_decision}" if status_decision else ""),
               changes=changes)
    from .services.push_notifications import send_request_status_notification
    send_request_status_notification(attendance.employee, category="attendance", request_label="attendance correction", status="Approved", remark=remark, url="/my-dashboard/requests/correction/")
    return None


@login_required
@approval_required("attendance_corrections")
@require_http_methods(["POST"])
def approve_correction_request(request, request_id):
    correction_request = get_object_or_404(AttendanceCorrectionRequest, id=request_id)

    status_decision = (request.POST.get("status_decision") or "").strip()
    if not status_decision and request.content_type == "application/json":
        try:
            status_decision = (json.loads(request.body or "{}").get("status_decision") or "").strip()
        except ValueError:
            status_decision = ""

    error = _approve_correction_item(correction_request, actor=request.user, status_decision=status_decision or None, remark=request.POST.get("remark", "").strip())
    if error:
        return JsonResponse({"success": False, "error": error}, status=400)

    attendance = correction_request.attendance
    attendance.refresh_from_db()
    return JsonResponse({
        "message": (
            f"Correction approved — marked as {attendance.status}."
            if status_decision else "Correction Approved!"
        ),
        "status": attendance.status,
        "count": str(attendance.count),
    })


@login_required
@approval_required("attendance_corrections")
@require_http_methods(["POST"])
def bulk_approve_correction(request):
    ids = _extract_bulk_ids(request)
    approved, failed = [], []
    for req_id in ids:
        try:
            correction_request = AttendanceCorrectionRequest.objects.get(id=req_id)
        except AttendanceCorrectionRequest.DoesNotExist:
            failed.append({"id": req_id, "error": "Request not found."})
            continue
        error = _approve_correction_item(correction_request, actor=request.user)
        if error:
            failed.append({"id": req_id, "error": error})
        else:
            approved.append(req_id)
    return JsonResponse({"success": True, "approved": approved, "failed": failed})


@login_required
@approval_required("attendance_corrections")
def reject_correction_request(request, request_id):
    correction_request = get_object_or_404(AttendanceCorrectionRequest, id=request_id)

    if not can_approve_for_employee(request.user, correction_request.attendance.employee, "attendance_corrections"):
        return JsonResponse({"error": "You aren't authorised to reject this employee's request."}, status=403)

    if request.method == "POST":
        data = json.loads(request.body) if request.content_type == "application/json" else request.POST
        rejection_reason = data.get("reason", data.get("remark", ""))

        if not rejection_reason:
            return JsonResponse({"error": "Rejection reason is required."}, status=400)

        # Update request as rejected
        correction_request.status = "Rejected"
        correction_request.rejection_reason = rejection_reason  # Save reason for employee reference
        correction_request.reviewed_at = now()
        correction_request.save()

        log_audit(request.user, AuditLog.Action.CORRECTION_REJECTED, correction_request,
                   employee=correction_request.attendance.employee,
                   summary=f"Rejected attendance correction for {correction_request.attendance.employee} on {correction_request.attendance.date}")
        from .services.push_notifications import send_request_status_notification
        send_request_status_notification(correction_request.attendance.employee, category="attendance", request_label="attendance correction", status="Rejected", remark=rejection_reason, url="/my-dashboard/requests/correction/")

        return JsonResponse({"message": "Correction Request Rejected!"})

    return JsonResponse({"error": "Invalid request"}, status=400)


# --- Date / Time helpers (platform-safe) ---
def _format_date(d):
    """Return 'Dec. 5, 2025' or None."""
    if not d:
        return None
    month_abbr = d.strftime("%b")  # e.g. "Dec"
    return f"{month_abbr}. {d.day}, {d.year}"

def _format_time(t):
    """Return '9 a.m.' or '1:30 p.m.' or '—' for None."""
    if not t:
        return "—"
    hour_24 = t.hour
    minute = t.minute
    period = "a.m." if hour_24 < 12 else "p.m."
    hour_12 = hour_24 % 12
    if hour_12 == 0:
        hour_12 = 12
    if minute == 0:
        return f"{hour_12} {period}"
    return f"{hour_12}:{minute:02d} {period}"

def _format_date_iso(d):
    """Return ISO string or None."""
    return d.isoformat() if d else None

@login_required
def attendance_correction_requests_list(request):
    """Correction requests. Anyone holding attendance_corrections:view sees
    the whole company's; everyone else sees only the ones they raised, so
    an employee can follow their own request without a company-wide grant."""
    from .models import AttendanceCorrectionRequest, Attendance

    can_see_all = (
        request.user.is_superuser or request.user.is_staff
        or has_feature_permission(request.user, "attendance_corrections", "view")
    )
    own_employee = getattr(request.user, "employee_profile", None)

    # Base queryset
    base_qs = AttendanceCorrectionRequest.objects.select_related("attendance__employee")
    if not can_see_all:
        base_qs = base_qs.filter(attendance__employee=own_employee) if own_employee else base_qs.none()

    # Dropdown values come from the requests' own dates. (They used to be
    # read from the whole Attendance table -- a scan of every row ever
    # recorded on each page load, ~3 s at a year of 1,000 employees.)
    request_dates = sorted(set(base_qs.values_list("attendance__date", flat=True)) - {None}, reverse=True)
    years = sorted({date(d.year, 1, 1) for d in request_dates}, reverse=True)

    def _months_of(dates_):
        # One entry per calendar month (Nov-2024 and Nov-2025 appear once).
        seen, out = set(), []
        for d in dates_:
            if d.month not in seen:
                seen.add(d.month)
                out.append(date(d.year, d.month, 1))
        return out

    months_all = _months_of(request_dates)

    # Read filters
    selected_year = request.GET.get("year", "").strip()
    selected_month = request.GET.get("month", "").strip()

    # Start with all correction requests
    qs = base_qs

    # ----------------
    # YEAR FILTER
    # ----------------
    if selected_year:
        try:
            year_int = int(selected_year)
            qs = qs.filter(attendance__date__year=year_int)

            # Month dropdown only for that year
            months_qs = _months_of([d for d in request_dates if d.year == year_int])

        except ValueError:
            months_qs = months_all
    else:
        months_qs = months_all

    if selected_month:
        try:
            month_int = int(selected_month)
            qs = qs.filter(attendance__date__month=month_int)
        except ValueError:
            pass

    search = request.GET.get("q", "").strip()
    for word in search.split():
        qs = qs.filter(Q(attendance__employee__first_name__icontains=word)
                       | Q(attendance__employee__last_name__icontains=word)
                       | Q(attendance__employee__employee_code__icontains=word)
                       | Q(reason__icontains=word))
    counts = dict(qs.values_list("status").annotate(total=Count("pk")).order_by())
    status = request.GET.get("status", "")
    if status in ("Pending", "Approved", "Rejected"):
        qs = qs.filter(status=status)
    else:
        status = ""
    page = Paginator(qs.order_by("-created_at", "-pk"), 15).get_page(request.GET.get("page"))
    rows = []
    for req in page:
        att = req.attendance
        emp = att.employee

        rows.append({
            "id": req.id, "reason": req.reason, "rejection_reason": req.rejection_reason,
            "employee": emp,
            "submitted": req.created_at,
            "emp_name": f"{emp.first_name} {emp.last_name}".strip(),
            "emp_code": emp.employee_code,
            "shift_date": att.date,
            "shift_date_str": _format_date(att.date),
            "old_in_time": _format_time(req.old_in_time),
            "old_out_time": _format_time(req.old_out_time),
            "new_in_time": _format_time(req.new_in_time),
            "new_out_time": _format_time(req.new_out_time),
            "status": req.status,
            "approved_status": req.approved_status,
            "created_at": _format_date_iso(req.created_at),
            "is_mom": req.is_mom,
            "meeting_in_time": _format_time(req.meeting_in_time),
            "meeting_out_time": _format_time(req.meeting_out_time),
            "meeting_duration": req.meeting_duration_display,
            "mom_attachment_url": req.mom_attachment.url if req.mom_attachment else None,
        })

    # Render
    return render(request, "attendance/attendance_request_status.html", {
        "can_see_all_requests": can_see_all, "page": page, "search": search, "status": status,
        "status_counts": [(label, counts.get(label, 0)) for label in ("Pending", "Approved", "Rejected")],
        "total_requests": sum(counts.values()),
        "years": years,
        "months": months_qs,
        "selected_year": selected_year,
        "selected_month": selected_month,
        "attendance_requests": rows,
    })

@login_required
def attendance_correction_detail(request, pk):
    obj = get_object_or_404(AttendanceCorrectionRequest, pk=pk)

    att = obj.attendance  # related Attendance object
    employee = att.employee  # related Employee object
    # Your own request, or anyone's with attendance_corrections:view.
    if not can_access_employee_record(request.user, employee, "attendance_corrections", "view"):
        raise PermissionDenied

    data = {
        "attendance": {
            "id": att.id,
            "date": att.date.isoformat() if att.date else None,
            "in_time": att.in_time.isoformat() if att.in_time else None,
            "out_time": att.out_time.isoformat() if att.out_time else None,
            "status": att.status,
        },
        "old_in_time": obj.old_in_time.isoformat() if obj.old_in_time else None,
        "old_out_time": obj.old_out_time.isoformat() if obj.old_out_time else None,
        "new_in_time": obj.new_in_time.isoformat() if obj.new_in_time else None,
        "new_out_time": obj.new_out_time.isoformat() if obj.new_out_time else None,
        "reason": obj.reason,
        "rejection_reason": obj.rejection_reason,
        "created_at": obj.created_at.strftime("%Y-%m-%d") if obj.created_at else None,
        "status": obj.status,
        "approved_status": obj.approved_status,
        "is_mom": obj.is_mom,
        "meeting_in_time": obj.meeting_in_time.isoformat() if obj.meeting_in_time else None,
        "meeting_out_time": obj.meeting_out_time.isoformat() if obj.meeting_out_time else None,
        "meeting_duration": obj.meeting_duration_display,
        "mom_attachment_url": obj.mom_attachment.url if obj.mom_attachment else None,
        "employee": {
            "id": employee.id,
            "first_name": employee.first_name,
            "last_name": employee.last_name,
            "employee_code": employee.employee_code,
        },
    }

    return JsonResponse(data)


# def comp_off_requests_list(request): 
#     # Pull attendance correction requests and avoid N+1 queries 
#     attendance_requests = CompOffRequest.objects.select_related( 'employee' ) 
#     rows = [] 
#     for r in attendance_requests: 
#         employee = r.employee # Employee object 
#         # employee = attendance.employee # Employee object 
#         # Build clean row for frontend table 
#         rows.append({ 
#             "id": r.id, 
#             "emp_name": f"{employee.first_name} {employee.last_name}".strip(), 
#             "emp_code": getattr(employee, "employee_code", "—"), 
#             "from_date": r.from_date,
#             "to_date": r.to_date,
#             "reason": r.reason,
#             "status": r.status,
#             }) 
#             # Debug print (optional) 
#             # for row in rows: 
#             # print(row) 
#         return render(request, "attendance/comp_off_request.html", { "attendance_requests": rows }) 
from django.db.models import Count
from django.db.models.functions import ExtractMonth, ExtractYear, Trim
import calendar        

# def comp_off_requests_list(request):

#     # read optional filters from GET
#     selected_year = request.GET.get("year")   # e.g. "2025" or empty
#     selected_month = request.GET.get("month") # e.g. "12" or empty

#     # base queryset: only requests that have from_date (safe)
#     qs = CompOffRequest.objects.filter(from_date__isnull=False).select_related("employee")

#     # annotate year/month using from_date
#     qs = qs.annotate(year=ExtractYear("from_date"), month=ExtractMonth("from_date"))

#     # apply filters if provided
#     if selected_year:
#         try:
#             qs = qs.filter(year=int(selected_year))
#         except ValueError:
#             pass
#     if selected_month:
#         try:
#             qs = qs.filter(month=int(selected_month))
#         except ValueError:
#             pass

#     # group by employee + year + month and count requests
#     grouped = (
#         qs.values(
#             "employee__id",
#             "employee__first_name",
#             "employee__last_name",
#             "employee__employee_code",
#             "year",
#             "month",
#         )
#         .annotate(requests_count=Count("id"))
#         .order_by("employee__employee_code", "year", "month")
#     )

#     # build rows for frontend
#     rows = []
#     for g in grouped:
#         month_num = g["month"]
#         month_name = calendar.month_abbr[month_num] if month_num else "—"
#         emp_name = f"{g['employee__first_name'] or ''} {g['employee__last_name'] or ''}".strip()

#         rows.append(
#             {
#                 "emp_id": g["employee__id"],
#                 "emp_code": g.get("employee__employee_code") or "—",
#                 "emp_name": emp_name or "—",
#                 "year": g.get("year"),
#                 "month": month_name,
#                 "month_number": month_num,
#                 "count": g["requests_count"],  # number of comp-off requests in that month
#             }
#         )

#     return render(
#         request,
#         "attendance/comp_off_request.html",
#         {
#             "comp_off_requests": rows,
#             "selected_year": selected_year,
#             "selected_month": selected_month,
#         },
#     )


import calendar
from django.db.models import Count
from django.db.models.functions import ExtractYear, ExtractMonth
from django.shortcuts import render

@login_required
def comp_off_requests_list(request):
    """Comp-off requests. Holders of comp_off:view see the whole company's;
    everyone else sees only their own."""
    can_see_all = (
        request.user.is_superuser or request.user.is_staff
        or has_feature_permission(request.user, "comp_off", "view")
    )
    can_import = (
        request.user.is_superuser or request.user.is_staff
        or has_feature_permission(request.user, "comp_off", "create")
    )
    own_employee = getattr(request.user, "employee_profile", None)

    # read optional filters from GET
    selected_year = request.GET.get("year")   # e.g. "2025" or ""
    selected_month = request.GET.get("month") # e.g. "12" or ""

    # base queryset: only requests that have from_date (safe)
    qs = CompOffRequest.objects.filter(from_date__isnull=False).select_related("employee")
    if not can_see_all:
        qs = qs.filter(employee=own_employee) if own_employee else qs.none()

    # annotate year/month using from_date
    qs = qs.annotate(year=ExtractYear("from_date"), month=ExtractMonth("from_date"))

    # Build distinct year/month lists from the annotated queryset for the dropdowns
    years_qs = qs.values("year").distinct().order_by("-year")
    years = [{"year": y["year"]} for y in years_qs if y.get("year") is not None]

    months_qs = qs.values("month").distinct().order_by("month")
    # convert numeric month to name for template convenience
    months = []
    for m in months_qs:
        mn = m.get("month")
        if mn:
            months.append({"month": mn, "name": calendar.month_name[mn]})

    # apply filters if provided
    if selected_year:
        try:
            qs = qs.filter(year=int(selected_year))
        except ValueError:
            pass
    if selected_month:
        try:
            qs = qs.filter(month=int(selected_month))
        except ValueError:
            pass

    # Group by employee + year + month and total the comp-off DAYS (each
    # request's `count` is its day span, or 0.5 for a half day) rather than
    # counting requests -- one request for 3 days must show 3, not 1.
    # Approved days are what's actually credited to Leave Balance; pending
    # days are shown alongside; rejected ones don't count at all.
    grouped = (
        qs.values(
            "employee__id",
            "employee__first_name",
            "employee__last_name",
            "employee__employee_code",
            "year",
            "month",
        )
        .annotate(
            approved_days=Sum("count", filter=Q(status="Approved")),
            pending_days=Sum("count", filter=Q(status="Pending")),
        )
        .order_by("employee__employee_code", "year", "month")
    )

    # build rows for frontend
    rows = []
    for g in grouped:
        month_num = g["month"]
        month_name = calendar.month_abbr[month_num] if month_num else "—"
        emp_name = f"{g['employee__first_name'] or ''} {g['employee__last_name'] or ''}".strip()

        rows.append(
            {
                "emp_id": g["employee__id"],
                "emp_code": g.get("employee__employee_code") or "—",
                "emp_name": emp_name or "—",
                "year": g.get("year"),
                "month": month_name,
                "month_number": month_num,
                "count": g["approved_days"] or Decimal("0"),
                "pending": g["pending_days"] or Decimal("0"),
            }
        )

    return render(
        request,
        "attendance/comp_off_request.html",
        {
            "comp_off_requests": rows,
            "approved_total": sum(row["count"] for row in rows),
            "pending_total": sum(row["pending"] for row in rows),
            "selected_year": selected_year,
            "selected_month": selected_month,
            "years": years,
            "months": months,
            "can_see_all_requests": can_see_all,
            "can_import_compoff": can_import,
        },
    )

from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from datetime import datetime
import datetime as dt


@login_required
def comp_off_requests(request, pk):
    """
    Return all comp-off requests for the employee with id=pk for the requested month/year.
    Expects optional GET params: ?year=2025&month=12
    If year/month are missing, falls back to the current month/year.
    Renders a template fragment that can be loaded into a modal.
    """
    # ensure employee exists (optional, helpful for clearer 404)
    employee = get_object_or_404(Employee, pk=pk)
    # Your own requests, or anyone's with comp_off:view.
    if not can_access_employee_record(request.user, employee, "comp_off", "view"):
        raise PermissionDenied

    # read optional filters from GET; fallback to current month/year
    selected_year = request.GET.get("year")
    selected_month = request.GET.get("month")

    now = timezone.now().date()
    try:
        year = int(selected_year) if selected_year else now.year
    except (TypeError, ValueError):
        year = now.year

    try:
        month = int(selected_month) if selected_month else now.month
    except (TypeError, ValueError):
        month = now.month

    # filter requests for the employee and month/year
    qs = (
        CompOffRequest.objects.filter(employee__id=pk, from_date__isnull=False)
        .filter(from_date__year=year, from_date__month=month)
        .order_by("from_date")
    )

    # build rows for the modal table (individual requests)
    rows = []
    for r in qs:
        rows.append(
            {
                "id": r.id,
                "from_date": r.from_date,
                "to_date": r.to_date,
                "days_count": r.count,    # the per-request day span from your model
                "start_time": r.start_time,
                "end_time": r.end_time,
                "reviewer": r.decided_by,
                "remark": r.decision_note or r.rejection_reason,
                "reason": r.reason,
                "status": r.status,
                "rejection_reason": r.rejection_reason
            }
        )

    context = {
        "employee": employee,
        "year": year,
        "month": month,
        # "month_name": datetime.date(year, month, 1).strftime("%b"),
        "month_name": dt.date(year, month, 1).strftime("%b"),
        "comp_off_entries": rows,
    }

    # Render a fragment suitable for modal body
    return render(request, "attendance/comp_off_request_table.html", context)

@login_required(login_url="login")
def admin_dashboard(request):
    today = timezone.localdate()
    # This is the site's home page ("/"), so employees land here whenever
    # they type the address or use a bookmark. Send anyone who may not see
    # it to their own dashboard instead of a bare "403 Forbidden" page.
    user = request.user
    if not (user.is_superuser or user.is_staff):
        from website.utils.permissions import has_feature_permission
        if not has_feature_permission(user, "admin_dashboard", "view"):
            if hasattr(user, "employee_profile"):
                return redirect("employee-dashboard")
            raise PermissionDenied
    user_company = get_user_company(user)
    company_filter = get_company_filter(user)

    global_scope = user_has_global_access(user)
    company_choices = Company.objects.order_by("name") if global_scope else Company.objects.none()
    selected_company = request.GET.get("company", "")
    if selected_company and global_scope:
        if not selected_company.isascii() or not selected_company.isdecimal() or len(selected_company) > 19:
            raise Http404("Unknown company")
        company_filter = get_object_or_404(company_choices, pk=int(selected_company))
    base_qs = Employee.objects.all() if global_scope else Employee.objects.none()
    if company_filter:
        base_qs = Employee.objects.filter(company=company_filter)
    active_qs = base_qs.filter(status='Active')

    # ── KPI numbers ──────────────────────────────────────────────
    total_active = active_qs.count()
    total_left   = base_qs.filter(status='Left').count()

    new_joiners_month = active_qs.filter(
        date_of_joining__year=today.year,
        date_of_joining__month=today.month,
        date_of_joining__lte=today,
    ).count()

    pending_leaves      = LeaveApplication.objects.filter(employee__in=active_qs, status='Pending').count()
    pending_compoffs    = CompOffRequest.objects.filter(employee__in=active_qs, status='Pending').count()
    pending_corrections = AttendanceCorrectionRequest.objects.filter(
        attendance__employee__in=active_qs, status='Pending'
    ).count()
    total_pending       = pending_leaves + pending_compoffs + pending_corrections

    # ── Today's attendance breakdown ─────────────────────────────
    from collections import Counter
    attendance_today = _dashboard_attendance(active_qs, today)
    totals = Counter(row.category for row in attendance_today)
    absent_employees_today = _absent_today(Employee.objects.all(), today)
    attendance_colors = (
        ("Present", "success"), ("Absent", "danger"), ("Late Present", "warning"),
        ("On Leave", "accent"), ("Checked in", "success"), ("Field duty", "accent"),
        ("Weekend", "muted"), ("Holiday", "muted"),
    )

    # ── Department distribution ───────────────────────────────────
    department_counts = active_qs.annotate(name=Trim("department")).values("name").annotate(
        count=Count("pk")).order_by("-count", "name")
    dept_data = []
    unassigned_count = 0
    for row in department_counts:
        if row["name"]:
            dept_data.append({"department": row["name"], "count": row["count"]})
        else:
            unassigned_count += row["count"]


    # ── Detail lists ──────────────────────────────────────────────
    recent_joiners = active_qs.filter(date_of_joining__lte=today).order_by('-date_of_joining')[:6]

    anniversary_employees = active_qs.filter(
        date_of_joining__month=today.month,
        date_of_joining__isnull=False,
        date_of_joining__lt=date(today.year, 1, 1),
    ).order_by('date_of_joining__day', 'pk')

    # Capped at 50 (rather than showing every pending row) so the dashboard
    # stays fast, while still being generous enough that "select all" in the
    # bulk-approve UI covers realistic pending queues, not just a handful.
    leave_requests = (
        LeaveApplication.objects.select_related('employee')
        .filter(employee__in=active_qs, status='Pending').order_by('-id')[:50]
    )
    compoff_requests = (
        CompOffRequest.objects.select_related('employee')
        .filter(employee__in=active_qs, status='Pending').order_by('-id')[:50]
    )
    correction_requests = (
        AttendanceCorrectionRequest.objects.select_related('attendance__employee')
        .filter(attendance__employee__in=active_qs, status='Pending').order_by('-id')[:50]
    )
    upcoming_offboarding = (
        Offboarding.objects.select_related('employee')
        .filter(employee__in=base_qs, is_active=True, date_of_relieving__gte=today, date_of_relieving__lte=today + timedelta(days=30))
        .order_by('date_of_relieving')[:5]
    )

    birthdays = _upcoming_birthdays(active_qs if selected_company and global_scope else Employee.objects.filter(status="Active"), today)

    # HR, Admin and the other global-access roles land here rather than on the
    # employee dashboard, so the Wish button has to live on this page too --
    # without it they were the one group who could see every birthday and
    # wish nobody. Same rows the employee dashboard builds, split per card.
    sender = Employee.objects.filter(user=user, status="Active").first()
    celebrations = _wishable_celebrations(
        sender, list(_celebration_rows(birthdays, anniversary_employees, today)),
    )
    birthday_celebrations = [row for row in celebrations if row["occasion"] == "birthday"]
    anniversary_celebrations = [row for row in celebrations if row["occasion"] == "anniversary"]

    # The reader's own punches for today, the same card the employee
    # dashboard carries. HR and the other global-access roles land here
    # instead of there, so this was the one page that showed them everybody's
    # attendance but not their own. Skipped for a login with no employee
    # record behind it -- a superuser account, typically -- which has no
    # punches to show.
    today_card = _today_punch_card(sender, today, timezone.localtime()) if sender else None

    # Onboarding still short of 100% (Active and Pending staff); each drops
    # off this list the moment its checklist is complete.
    # The card shows the most urgent few -- past the window first, then the
    # least complete -- and links to the full list; rendering (or building
    # a model object for) every pending employee made the dashboard slow
    # at a few hundred staff.
    onboarding_qs = base_qs.filter(status__in=['Active', 'Pending'])
    progress = {pk: p for pk, p in bulk_onboarding_progress(onboarding_qs).items() if not p['complete']}
    started = dict(onboarding_qs.filter(pk__in=list(progress)).values_list('pk', 'onboarding_started_at'))
    def _days(pk):
        return (today - (started.get(pk) or today)).days
    urgent = sorted(progress, key=lambda pk: (_days(pk) < ONBOARDING_EDIT_DAYS, progress[pk]['percent']))[:10]
    pending_onboarding_total = len(progress)
    pending_onboarding = list(Employee.objects.filter(pk__in=urgent))
    for emp in pending_onboarding:
        emp.onboarding = progress[emp.pk]
        emp.onboarding_days = _days(emp.pk)
        emp.onboarding_locked = emp.onboarding_days >= ONBOARDING_EDIT_DAYS
    pending_onboarding.sort(key=lambda e: urgent.index(e.pk))
    pending_change_requests = EmployeeChangeRequest.objects.filter(
        status=EmployeeChangeRequest.STATUS_PENDING, employee__in=base_qs,
    )
    if not can_approve_changes(user):
        pending_change_requests = decidable_self_requests(user, pending_change_requests)
    pending_change_requests = pending_change_requests.count()

    return render(request, 'd/f.html', {
        'birthdays': birthdays,
        'pending_onboarding': pending_onboarding,
        'pending_onboarding_total': pending_onboarding_total,
        'pending_change_requests': pending_change_requests,
        'onboarding_edit_days': ONBOARDING_EDIT_DAYS,
        'dashboard_company': company_filter,
        'dashboard_companies': company_choices,
        'can_filter_company': global_scope,
        'user': user,
        'today': today,
        'user_company': user_company,
        # KPI
        'total_active': total_active,
        'total_left': total_left,
        'new_joiners_month': new_joiners_month,
        'total_pending': total_pending,
        'attendance_headcount': len(attendance_today),
        'attendance_breakdown': [(label, totals[label], tone) for label, tone in attendance_colors],
        'present_today': totals["Present"],
        'absent_today': totals["Absent"],
        'late_today': totals["Late Present"],
        'on_leave_today': totals["On Leave"],
        'not_marked': 0,  # Eligible working-day employees without a punch are counted as absent.
        # Pending counts
        'pending_leaves': pending_leaves,
        'pending_compoffs': pending_compoffs,
        'pending_corrections': pending_corrections,
        # Lists
        'recent_joiners': recent_joiners,
        # Birthdays and anniversaries go to the cards as celebration rows,
        # which carry the Wish button's state; `birthdays` stays as well
        # because it is the group-wide list the dashboard tests read.
        'birthday_celebrations': birthday_celebrations,
        'anniversary_celebrations': anniversary_celebrations,
        'today_card': today_card,
        'leave_requests': leave_requests,
        'compoff_requests': compoff_requests,
        'correction_requests': correction_requests,
        'upcoming_offboarding': upcoming_offboarding,
        'dept_data': dept_data,
        'unassigned_department_count': unassigned_count,
        'absent_employees_today': absent_employees_today,
        **_dashboard_panels_for(user, active_qs, company_filter),
    })


def _without_salary_structure(employees):
    return employees.exclude(pk__in=SalaryMaster.objects.filter(is_active=True).values("employee_id"))


def _dashboard_panels_for(user, active_qs, company_filter):
    """Which dashboard panels this user sees, and the data only some of them
    need.

    Driven by feature permissions rather than role names, so the shipped
    roles each land on a dashboard shaped to their job -- Payroll Officer
    gets the payroll panel, HR gets the people panels -- and a custom role
    built in the permission matrix gets a coherent dashboard too, instead of
    a page full of buttons that 403 when clicked."""
    def allowed(feature_key, action):
        return (
            user.is_superuser or user.is_staff
            or has_feature_permission(user, feature_key, action)
        )

    can_view_payroll = allowed("payroll", "view")
    panels = {
        'show_people_panels': allowed("employee_records", "view"),
        'show_attendance_panels': allowed("attendance_review", "view"),
        'show_department_panel': allowed("department_management", "view"),
        'show_attendance_tools': allowed("attendance_data", "edit"),
        'show_leave_approvals': allowed("leave_management", "approve"),
        'show_compoff_approvals': allowed("comp_off", "approve"),
        'show_correction_approvals': allowed("attendance_corrections", "approve"),
        'show_offboarding_panel': allowed("offboarding", "view"),
        'show_change_approvals': (allowed("employee_change_approval", "approve")
                                  or allowed("employee_self_change_approval", "approve")),
        'show_payroll_panel': can_view_payroll,
        'can_create_salary': allowed('salary_structure', 'create'),
        'can_run_payroll': allowed("payroll", "edit"),
    }
    panels['show_any_approvals'] = any((
        panels['show_leave_approvals'],
        panels['show_compoff_approvals'],
        panels['show_correction_approvals'],
    ))

    if allowed("audit_log", "view"):
        audit = AuditLog.objects.select_related("actor").order_by("-created_at")
        audit_company = get_user_company(user)
        if audit_company:
            audit = audit.filter(company=audit_company)
        elif not user_has_global_access(user):
            audit = audit.none()
        if company_filter:
            audit = audit.filter(company=company_filter)
        panels["dashboard_audit"] = audit[:5]
    if not company_filter and user_has_global_access(user) and allowed("attendance_data", "edit"):
        panels["latest_sync"] = BiometricSyncRun.objects.order_by("-started_at").first()
    if allowed("employee_records", "view"):
        panels["hr_summary"] = {
            "company_count": active_qs.exclude(company_id=None).values("company_id").distinct().count(),
            "branch_count": active_qs.exclude(branch_id=None).values("branch_id").distinct().count(),
            "department_count": active_qs.exclude(department__isnull=True).exclude(department="").values("department").distinct().count(),
        }
    # Leave requests for someone who may see leave but not decide it (HR):
    # every recent request with its status -- pending, approved, rejected --
    # read-only, no approve/reject controls.
    panels['show_leave_overview'] = (
        allowed("leave_management", "view") and not panels['show_leave_approvals']
    )
    if panels['show_leave_overview']:
        panels['leave_overview'] = list(
            LeaveApplication.objects.select_related('employee')
            .filter(employee__in=active_qs).order_by('-applied_on', '-id')[:60]
        )

    if not can_view_payroll:
        return panels

    # ── Payroll panel ─────────────────────────────────────────────────
    runs = PayrollRun.objects.all()
    if company_filter:
        runs = runs.filter(company=company_filter)
    elif not user_has_global_access(user):
        runs = runs.none()
    recent_runs = list(runs.select_related("company").order_by("-month", "-pk")[:5])

    # An employee with no active salary structure can't be paid, so this is
    # the first thing that blocks a payroll run.
    employees_without_salary = _without_salary_structure(active_qs).count()

    panels.update({
        'recent_payroll_runs': recent_runs,
        'draft_run_count': runs.filter(status=PayrollRun.STATUS_DRAFT).count(),
        'finalized_run_count': runs.filter(status=PayrollRun.STATUS_FINALIZED).count(),
        'employees_without_salary': employees_without_salary,
    })
    return panels


@transaction.atomic
def _approve_compoff_item(compoff, actor=None, half_day=None, remark=""):
    """Approve a single CompOffRequest. `half_day`, if not None, lets the
    approver override the employee's original Full/Half Day choice at
    approval time (e.g. granting only half of what was requested) --
    True/False sets is_half_day (only valid for a single-day request),
    None leaves whatever the request already had. Returns an error message
    string on failure (e.g. payroll lock, half day on a multi-day request,
    not this approver's reportee), or None on success."""
    from .services.compoff_verification import verification_error
    compoff = CompOffRequest.objects.select_for_update().get(pk=compoff.pk)
    error = verification_error(compoff)
    if error:
        return error
    if actor is not None and not can_approve_for_employee(actor, compoff.employee, "comp_off"):
        return "You aren't authorised to approve this employee's request."

    locking_run = get_locking_run_for_period(
        compoff.employee.company, compoff.from_date, compoff.to_date
    )
    if locking_run:
        return _lock_message(locking_run, action="approve this comp-off")

    if half_day is not None:
        if half_day and compoff.from_date != compoff.to_date:
            return "Half Day only applies to a single-day request."
        compoff.is_half_day = half_day

    compoff.status = "Approved"
    compoff.decision_note = remark.strip()
    compoff.decided_by = actor
    compoff.decided_at = now()
    compoff.rejection_reason = ""
    compoff.save()

    log_audit(actor, AuditLog.Action.COMPOFF_APPROVED, compoff,
               summary=f"Approved comp-off request for {compoff.employee}"
               + (f" ({'half' if compoff.is_half_day else 'full'} day)" if half_day is not None else ""))
    from .services.push_notifications import send_request_status_notification
    send_request_status_notification(compoff.employee, category="comp_off", request_label="comp-off", status="Approved", remark=remark, url="/my-dashboard/requests/comp-off/")
    return None


def _parse_half_day_param(raw):
    """Read an optional half_day override from a POST body: None/absent
    means "leave as-is", otherwise True/False. Shared by approve_compoff
    and bulk_approve_compoff so both interpret the same values the same way."""
    if raw is None or raw == "":
        return None
    return raw in ("true", "1", "on", "yes", "half")


def _extract_bulk_ids(request):
    """Read a list of ids from a bulk-action POST — accepts a JSON body
    ({"ids": [...]}) or a regular form POST with repeated 'ids' fields."""
    if request.content_type == "application/json":
        try:
            data = json.loads(request.body or "{}")
        except ValueError:
            data = {}
        raw_ids = data.get("ids", [])
    else:
        raw_ids = request.POST.getlist("ids")
    ids = []
    for raw in raw_ids:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    return ids


@login_required
@approval_required("comp_off")
@require_http_methods(["POST"])
def approve_compoff(request, compoff_id):
    try:
        compoff = CompOffRequest.objects.get(id=compoff_id)
    except CompOffRequest.DoesNotExist:
        return JsonResponse({"message": "Request not found!"}, status=404)

    half_day = _parse_half_day_param(request.POST.get("half_day"))
    error = _approve_compoff_item(compoff, actor=request.user, half_day=half_day, remark=request.POST.get("remark", ""))
    if error:
        return JsonResponse({"success": False, "error": error}, status=400)
    return JsonResponse({"message": "CompOff request approved successfully!"})


@login_required
@approval_required("comp_off")
@require_http_methods(["POST"])
def bulk_approve_compoff(request):
    ids = _extract_bulk_ids(request)
    approved, failed = [], []
    for compoff_id in ids:
        try:
            compoff = CompOffRequest.objects.get(id=compoff_id)
        except CompOffRequest.DoesNotExist:
            failed.append({"id": compoff_id, "error": "Request not found."})
            continue
        error = _approve_compoff_item(compoff, actor=request.user)
        if error:
            failed.append({"id": compoff_id, "error": error})
        else:
            approved.append(compoff_id)
    return JsonResponse({"success": True, "approved": approved, "failed": failed})

# @csrf_exempt
# def reject_compoff(request, compoff_id):
#     if request.method == "POST":
#         try:
#             compoff = CompOffRequest.objects.get(id=compoff_id)
#             data = json.loads(request.body)
#             compoff.status = "Rejected"
#             compoff.rejection_reason = data.get("reason", "No reason provided")
#             compoff.save()
#             return JsonResponse({"message": "CompOff request rejected successfully!"})
#         except CompOffRequest.DoesNotExist:
#             return JsonResponse({"message": "Request not found!"}, status=404)

@login_required
@approval_required("comp_off")
@require_http_methods(["POST"])
@transaction.atomic
def reject_compoff(request, compoff_id):
    from .services.compoff_verification import verification_error
    correction_request = get_object_or_404(CompOffRequest.objects.select_for_update(), id=compoff_id)
    error = verification_error(correction_request)
    if error:
        return JsonResponse({"error": error}, status=400)

    if not can_approve_for_employee(request.user, correction_request.employee, "comp_off"):
        return JsonResponse({"error": "You aren't authorised to reject this employee's request."}, status=403)

    if request.method == "POST":
        data = json.loads(request.body) if request.content_type == "application/json" else request.POST
        rejection_reason = data.get("reason", data.get("remark", ""))

        if not rejection_reason:
            return JsonResponse({"error": "Rejection reason is required."}, status=400)

        # Update request as rejected
        correction_request.status = "Rejected"
        correction_request.rejection_reason = rejection_reason  # Save reason for employee reference
        correction_request.decision_note = rejection_reason
        correction_request.decided_by = request.user
        correction_request.decided_at = now()
        correction_request.reviewed_at = now()
        correction_request.save()

        log_audit(request.user, AuditLog.Action.COMPOFF_REJECTED, correction_request,
                   summary=f"Rejected comp-off request for {correction_request.employee}")
        from .services.push_notifications import send_request_status_notification
        send_request_status_notification(correction_request.employee, category="comp_off", request_label="comp-off", status="Rejected", remark=rejection_reason, url="/my-dashboard/requests/comp-off/")

        return JsonResponse({"message": "Correction Request Rejected!"})

    return JsonResponse({"error": "Invalid request"}, status=400)


@login_required
@feature_required("employee_records", action="view")
def download_employees_excel(request):
    # Fetch active employees
    employees = Employee.objects.filter(status="Active").values(
        "employee_code", "first_name", "middle_name", "last_name", "father_name",
        "gender", "blood_group", "date_of_birth", "place_of_birth",
        "personal_email", "personal_mobile", "present_address", "permanent_address",
        "date_of_marriage", "designation", "department", "date_of_joining",
        "date_of_confirmation", "location", "shift_start_time", "shift_end_time",
        "pan_no", "aadhar_no", "voter_id", "passport", "uan_no", "pf_no", "esic_no",
        "name_as_per_bank", "salary_account_number", "ifsc_code",
        "emergency_contact_name1", "emergency_contact_relation1", "emergency_contact_mobile1",
        "emergency_contact_name2", "emergency_contact_relation2", "emergency_contact_mobile2"
    )

    # Convert QuerySet to Pandas DataFrame
    df = pd.DataFrame(list(employees))

    # Rename columns for better readability
    df.rename(columns={
        "employee_code": "Employee Code",
        "first_name": "First Name",      
        "middle_name": "Middle Name",
        "last_name": "Last Name",
        "father_name": "Father's Name",
        "gender": "Gender",
        "blood_group": "Blood Group",
        "date_of_birth": "Date of Birth",
        "place_of_birth": "Place of Birth",
        "personal_email": "Personal Email",
        "personal_mobile": "Personal Mobile",
        "present_address": "Present Address",
        "permanent_address": "Permanent Address",
        "date_of_marriage": "Date of Marriage",
        "designation": "Designation",
        "department": "Department",
        "date_of_joining": "Date of Joining",
        "date_of_confirmation": "Date of Confirmation",
        "location": "Location",
        # "shift": "Shift",
        "shift_start_time": "Shift Start Time",
        "shift_end_time": "Shift End Time",
        "pan_no": "PAN Number",
        "aadhar_no": "Aadhar Number",
        "voter_id": "Voter ID",
        "passport": "Passport",
        "uan_no": "UAN Number",
        "pf_no": "PF Number",
        "esic_no": "ESIC Number",
        "name_as_per_bank": "Bank Name",
        "salary_account_number": "Salary Account Number",
        "ifsc_code": "IFSC Code",
        "emergency_contact_name1": "Emergency Contact Name 1",
        "emergency_contact_relation1": "Emergency Contact Relation 1",
        "emergency_contact_mobile1": "Emergency Contact Mobile 1",
        "emergency_contact_name2": "Emergency Contact Name 2",
        "emergency_contact_relation2": "Emergency Contact Relation 2",
        "emergency_contact_mobile2": "Emergency Contact Mobile 2",
    }, inplace=True)

    # Create HTTP response with Excel content type
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="active_employees.xlsx"'

    # Save DataFrame to Excel in response
    with pd.ExcelWriter(response, engine="xlsxwriter") as writer:
        df.to_excel(writer, sheet_name="Active Employees", index=False)

    return response


def _shift_label(employee):
    """An employee's working hours as one readable cell, or "" if unset.

    Both times are optional on Employee -- somebody onboarded without a
    shift has neither -- so a half-filled pair prints whichever end is
    known rather than "None - 18:30".
    """
    start = employee.shift_start_time
    end = employee.shift_end_time
    if not start and not end:
        return ""
    span = f"{start:%H:%M}" if start else "?"
    span += " - "
    span += f"{end:%H:%M}" if end else "?"
    return f"{span} (night)" if employee.is_night_shift else span


@login_required
@feature_required("leave_management", action="view")
def download_leave_excel(request):
    # Fetch active leave balances along with related employee info
    leave_balances = LeaveBalance.objects.select_related("employee").filter(employee__status="Active")

    data = []
    for lb in leave_balances:
        emp = lb.employee
        data.append({
            "Employee Code": emp.employee_code,
            "First Name": emp.first_name,
            "Middle Name": emp.middle_name,
            "Last Name": emp.last_name,
            "Father's Name": emp.father_name,
            "Gender": emp.gender,
            "Blood Group": emp.blood_group,
            "Date of Birth": emp.date_of_birth,
            "Place of Birth": emp.place_of_birth,
            "Personal Email": emp.personal_email,
            "Personal Mobile": emp.personal_mobile,
            "Present Address": emp.present_address,
            "Permanent Address": emp.permanent_address,
            "Date of Marriage": emp.date_of_marriage,
            "Designation": emp.designation,
            "Department": emp.department,
            "Date of Joining": emp.date_of_joining,
            "Date of Confirmation": emp.date_of_confirmation,
            "Location": emp.location,
            # Employee has no `shift` field -- the columns are
            # shift_start_time / shift_end_time / is_night_shift. Reading
            # emp.shift raised AttributeError, so this whole download was a
            # 500 for everyone who clicked it, from the day it was written.
            "Shift": _shift_label(emp),
            "PAN Number": emp.pan_no,
            "Aadhar Number": emp.aadhar_no,
            "Voter ID": emp.voter_id,
            "Passport": emp.passport,
            "UAN Number": emp.uan_no,
            "PF Number": emp.pf_no,
            "ESIC Number": emp.esic_no,
            "Bank Name": emp.name_as_per_bank,
            "Salary Account Number": emp.salary_account_number,
            "IFSC Code": emp.ifsc_code,
            "Emergency Contact Name 1": emp.emergency_contact_name1,
            "Emergency Contact Relation 1": emp.emergency_contact_relation1,
            "Emergency Contact Mobile 1": emp.emergency_contact_mobile1,
            "Emergency Contact Name 2": emp.emergency_contact_name2,
            "Emergency Contact Relation 2": emp.emergency_contact_relation2,
            "Emergency Contact Mobile 2": emp.emergency_contact_mobile2,
            # Leave-specific fields
            "Opening Balance": lb.opening_balance,
            "Leave Taken": lb.leave_taken,
            "Number of Days Present": lb.number_of_days_present,
            "Total Number of Days": lb.total_number_of_days,
            "Late": lb.late,
            "Comp Off": lb.compoff,
            "Leave Without Pay": lb.leave_without_pay,
            "Closing Balance": lb.closing_balance,
            "Leave Balance": lb.leave_balance,
        })

    # Convert to DataFrame
    df = pd.DataFrame(data)

    # Create response with Excel
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="leave_balance.xlsx"'

    with pd.ExcelWriter(response, engine="xlsxwriter") as writer:
        df.to_excel(writer, sheet_name="Active Leave Balance", index=False)

    return response


def test(request):
    test_func.delay()

    employees = Employee.objects.filter(status='Active')
    return HttpResponse("Done")


@login_required
def home(request):
    return render(request, 'base2.html')


# working code 
# def create_employee(request):
#     if request.method == 'POST':
#         form = EmployeeForm(request.POST, request.FILES)
#         if form.is_valid():
#             # Get unsaved employee instance
#             employee = form.save(commit=False)
#             # Get branch id from POST and assign the branch if valid
#             branch_id = request.POST.get('branch')
#             if branch_id:
#                 try:
#                     branch = Branch.objects.get(id=branch_id)
#                     employee.branch = branch
#                 except Branch.DoesNotExist:
#                     pass
#             # Instantiate formset with the employee instance
#             formset = PreviousEmploymentFormSet(request.POST, instance=employee)
#             if formset.is_valid():
#                 employee.save()       # Save the employee first
#                 formset.save()        # Then save all previous employment records
#                 messages.success(request, "Employee created successfully!")
#                 return redirect('home')
#             else:
#                 messages.error(request, "There were errors in the previous employment details.")
#                 print("Formset errors:", formset.errors)
#                 print("Formset non-form errors:", formset.non_form_errors())
#         else:
#             messages.error(request, "There were errors in the employee details.")
#             print("Form errors:", form.errors)
#             # Instantiate formset with POST data to re-render errors
#             formset = PreviousEmploymentFormSet(request.POST)
#     else:
#         form = EmployeeForm()
#         formset = PreviousEmploymentFormSet(instance=Employee())

#     # For context, also retrieve all employees and branches if needed in the template.
#     employees = Employee.objects.all()
#     branches = Branch.objects.all()
#     active_employees = Employee.objects.filter(status="Active")
#     employee_count = active_employees.count()
#     inactive_employees = Employee.objects.filter(status="Left ")
#     employee_count_inactive = inactive_employees.count()
#     companies = Company.objects.all()
#     context = {
#         'form': form,
#         'formset': formset,
#         'employees': employees,
#         'branches': branches,
#         'employee_count': employee_count,
#         'employee_count_inactive': employee_count_inactive,
#         'companies': companies,
#     }
#     return render(request, 'employee/create_employee2.html', context)

# working
# def create_employee(request):
#     if request.method == 'POST':
#         form = EmployeeForm(request.POST, request.FILES)
        
#         if form.is_valid():
#             employee = form.save(commit=False)

#             # Assign branch if selected
#             branch_id = request.POST.get("branch")
#             if branch_id:
#                 try:
#                     employee.branch = Branch.objects.get(id=branch_id)
#                 except Branch.DoesNotExist:
#                     pass

#             # Formset for previous employments
#             prev_formset = PreviousEmploymentFormSet(request.POST, request.FILES, instance=employee)

#             # ---- NEW: Prepare Attachment Formsets for each previous employment row ----
#             attachment_sets = []  # store child formsets

#             if prev_formset.is_valid():
#                 # Save employee first, then previous rows
#                 employee.save()
#                 prev_instances = prev_formset.save(commit=False)

#                 for index, prev_obj in enumerate(prev_instances):
#                     prev_obj.employee = employee  # attach FK
#                     prev_obj.save()

#                     # Detect nested attachment forms by prefix
#                     prefix = f"attach-{index}"

#                     attach_formset = AttachmentFormSet(
#                         request.POST,
#                         request.FILES,
#                         prefix=prefix,
#                         instance=prev_obj
#                     )

#                     attachment_sets.append(attach_formset)

#                 # Validate all nested attachment formsets
#                 if all([fs.is_valid() for fs in attachment_sets]):
#                     # Save attachments
#                     for fs in attachment_sets:
#                         fs.save()

#                     messages.success(request, "Employee created successfully with nested attachments!")
#                     return redirect('home')
#                 else:
#                     messages.error(request, "Error in nested attachments")
#                     print("Attachment errors:", [fs.errors for fs in attachment_sets])

#             else:
#                 messages.error(request, "There were validation errors in previous employment.")
#                 print("Previous Employment Errors:", prev_formset.errors)

#         else:
#             messages.error(request, "Employee form has errors.")
#             print("Employee Form Errors:", form.errors)

#         # If failing validation → rebuild formsets for re-render
#         prev_formset = PreviousEmploymentFormSet(request.POST, request.FILES)

#     else:
#         # GET request → empty forms
#         form = EmployeeForm()
#         prev_formset = PreviousEmploymentFormSet(instance=Employee())

#     # Context
#     context = {
#         'form': form,
#         'formset': prev_formset,
#         'employees': Employee.objects.all(),
#         'branches': Branch.objects.all(),
#         'employee_count': Employee.objects.filter(status="Active").count(),
#         'employee_count_inactive': Employee.objects.filter(status="Left ").count(),
#         'companies': Company.objects.all(),
#     }

#     return render(request, 'employee/create_employee2.html', context)

from django.contrib.auth.models import Group

# Add to context in both views:

from django.contrib.auth.models import Group, User

# Curated subset of Employee fields worth diffing in the audit trail --
# not all ~40 personal-detail fields, just the ones whose change is
# operationally significant (role/reporting/status changes, not e.g. a
# typo fix to an address).
EMPLOYEE_AUDIT_FIELDS = ("designation", "department", "status", "company_id", "branch_id", "date_of_joining")

_EMPLOYEE_FORM_TABS = {
    "basic-info": "Basic Information",
    "previous-employment": "Previous Employment",
    "attachment": "KYC",
}


def _employee_form_errors(form, formset, attachment_formset):
    """Every error on the employee form, its previous-employment rows and
    its KYC rows, as [{"tab", "tab_label", "field", "message"}] -- the form
    reopens on the first tab, so errors in the other two were invisible."""
    items = []

    def add(tab, field, messages_):
        for message in messages_:
            items.append({"tab": tab, "tab_label": _EMPLOYEE_FORM_TABS[tab], "field": field, "message": message})

    for name, errors in form.errors.items():
        if name == "__all__":
            add("basic-info", "", errors)
        else:
            tab = "previous-employment" if name == "is_fresher" else "basic-info"
            add(tab, str(form.fields[name].label or name.replace("_", " ").title()), errors)

    for prefix_tab, label, fs in (("previous-employment", "Previous employment", formset),
                                  ("attachment", "Document", attachment_formset)):
        add(prefix_tab, label, fs.non_form_errors())
        for row, f in enumerate(fs.forms, 1):
            for name, errors in f.errors.items():
                field = "" if name == "__all__" else str(f.fields[name].label or name) if name in f.fields else name
                add(prefix_tab, f"{label} row {row}" + (f" – {field}" if field else ""), errors)
    return items


def _employee_list_with_onboarding(request, show):
    """Rows for the employee list as plain dicts (rendered in the browser
    by DataTables, a page at a time), each with its onboarding progress;
    ?onboarding=pending keeps only incomplete onboardings.

    One flat query, no model objects: rendering a <tr> per employee on the
    server made the page ~2 MB and ~1 s at a thousand employees."""
    from django.core.files.storage import default_storage

    employees = Employee.objects.all()
    if show == "active":
        employees = employees.exclude(status="Archived")
    elif show == "archived":
        employees = employees.filter(status="Archived")
    if request.GET.get("onboarding") == "pending" and show == "active":
        employees = employees.filter(status__in=["Active", "Pending"])
    company_id = request.GET.get("company")
    if company_id:
        if not company_id.isascii() or not company_id.isdecimal() or len(company_id) > 18:
            raise Http404
        employees = employees.filter(company_id=int(company_id))
    status_filter = request.GET.get("status", "").strip()
    if status_filter in {"Active", "Pending", "Left", "Archived"}:
        employees = employees.filter(status=status_filter)
    if request.GET.get("joined") == "month":
        today = timezone.localdate()
        employees = employees.filter(
            date_of_joining__year=today.year,
            date_of_joining__month=today.month,
            date_of_joining__lte=today,
        )
    progress = bulk_onboarding_progress(employees)

    values = list(employees.values(
        "id", "employee_code", "first_name", "last_name", "gender", "status", "photo",
        "company__short_name", "company__name", "branch_id", "branch__branch_name",
        "shift_start_time", "shift_end_time", "department", "designation", "location",
    ))
    # Today's shift: today's Shift Roster entry when there is one (night if
    # ticked night, its timings cross midnight, or its name says night),
    # otherwise the employee's own shift timings (night if they cross
    # midnight, e.g. 23:00-06:00). The profile's Night shift tick is not
    # used -- the timings decide.
    from types import SimpleNamespace
    from .services.biometric_sync import NightShiftResolver
    today = timezone.localdate()
    resolver = NightShiftResolver([e["id"] for e in values], today, today)

    rows = []
    for e in values:
        p = progress[e["id"]]
        if request.GET.get("onboarding") == "pending" and p["complete"]:
            continue
        rows.append({
            "id": e["id"],
            "code": e["employee_code"] or "",
            "company": f'{e["company__short_name"]} - {e["company__name"]}' if e["company__short_name"] else "None",
            "photo": default_storage.url(e["photo"]) if e["photo"] else "",
            "first": e["first_name"] or "",
            "last": e["last_name"] or "",
            "gender": e["gender"] or "",
            "branch_id": e["branch_id"],
            "branch": e["branch__branch_name"] or "",
            "department": e["department"] or "",
            "designation": e["designation"] or "",
            "location": e["location"] or "",
            "shift": "night" if resolver.is_night(SimpleNamespace(
                id=e["id"], is_night_shift=False,
                shift_start_time=e["shift_start_time"], shift_end_time=e["shift_end_time"],
            ), today) else "day",
            "status": e["status"] or "",
            "percent": p["percent"],
            "complete": p["complete"],
            "missing": ", ".join(p["missing"]),
        })
    return rows

def _can_see_change_requests(user):
    """The Employee Changes queue: Employee Changes -> View, or -> Approve
    (an approver obviously has to see what they approve)."""
    return (user.is_superuser or user.is_staff
            or has_feature_permission(user, "employee_change_approval", "view")
            or has_feature_permission(user, "employee_change_approval", "approve")
            or can_approve_self_changes(user))


@login_required
def employee_change_requests(request):
    """Employee edits waiting for (or already given) a decision. Everyone
    with employee access can follow them; approvers also decide them."""
    if not _can_see_change_requests(request.user):
        raise PermissionDenied
    status = request.GET.get("status", EmployeeChangeRequest.STATUS_PENDING)
    requests_qs = EmployeeChangeRequest.objects.select_related(
        "employee", "requested_by", "decided_by",
    ).prefetch_related("files")
    if status in dict(EmployeeChangeRequest.STATUS_CHOICES):
        requests_qs = requests_qs.filter(status=status)
    query = request.GET.get("q", "").strip()
    requests_qs = apply_employee_search(requests_qs, query)
    page = Paginator(requests_qs.order_by("-requested_at", "-pk"), 50).get_page(request.GET.get("page"))
    change_requests = list(page.object_list)
    for cr in change_requests:
        cr.can_decide = can_decide_change_request(request.user, cr)
    return render(request, "employee/change_requests.html", {
        "change_requests": change_requests,
        "page": page,
        "query": query,
        "onboarding_edit_days": ONBOARDING_EDIT_DAYS,
        "status": status,
        "status_choices": EmployeeChangeRequest.STATUS_CHOICES,
        # Bulk bar: shown when at least one listed request is theirs to decide.
        "can_approve_changes": any(cr.can_decide for cr in change_requests),
    })


@login_required
@require_http_methods(["POST"])
def employee_change_requests_bulk(request):
    """Approve or reject several pending change requests at once. Each is
    decided on its own (one failing doesn't undo the others), oldest first
    so later requests for the same employee apply on top of earlier ones."""
    if not can_approve_self_changes(request.user):
        raise PermissionDenied
    decision = request.POST.get("decision")
    if decision not in ("approve", "reject"):
        messages.error(request, "Choose approve or reject.")
        return redirect("employee_change_requests")
    ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
    if not ids:
        messages.error(request, "Select at least one request.")
        return redirect("employee_change_requests")
    note = request.POST.get("note", "").strip()

    done, failed = 0, []
    pending = (EmployeeChangeRequest.objects.filter(pk__in=ids, status=EmployeeChangeRequest.STATUS_PENDING)
               .select_related("employee").order_by("requested_at"))
    if not can_approve_changes(request.user):
        pending = decidable_self_requests(request.user, pending)
    for cr in pending:
        try:
            if decision == "approve":
                apply_change_request(cr, request.user, note)
            else:
                reject_change_request(cr, request.user, note)
            done += 1
        except Exception as exc:
            logging.getLogger(__name__).exception("Bulk %s of change request %s failed", decision, cr.pk)
            failed.append(f"{cr.employee} ({exc})")
    skipped = len(ids) - done - len(failed)

    verb = "approved and applied" if decision == "approve" else "rejected"
    if done:
        messages.success(request, f"{done} change request{'s' if done != 1 else ''} {verb}.")
    if skipped:
        messages.info(request, f"{skipped} request{'s were' if skipped != 1 else ' was'} already decided and left as is.")
    if failed:
        messages.error(request, "Could not process: " + "; ".join(failed))
    return redirect("employee_change_requests")


@login_required
def employee_change_request_detail(request, pk):
    if not _can_see_change_requests(request.user):
        raise PermissionDenied
    cr = get_object_or_404(
        EmployeeChangeRequest.objects.select_related("employee", "requested_by", "decided_by"), pk=pk,
    )
    can_approve = can_decide_change_request(request.user, cr)

    if request.method == "POST":
        if not can_approve:
            raise PermissionDenied
        if cr.status != EmployeeChangeRequest.STATUS_PENDING:
            messages.error(request, "This request has already been decided.")
            return redirect("employee_change_request_detail", pk=cr.pk)
        note = request.POST.get("note", "").strip()
        decision = request.POST.get("decision")
        if decision == "approve":
            apply_change_request(cr, request.user, note)
            messages.success(request, f"Changes to {cr.employee} approved and applied.")
        elif decision == "reject":
            reject_change_request(cr, request.user, note)
            messages.info(request, f"Changes to {cr.employee} rejected.")
        else:
            messages.error(request, "Choose approve or reject.")
            return redirect("employee_change_request_detail", pk=cr.pk)
        return redirect("employee_change_requests")

    files = list(cr.files.all())
    prev_labels = {}
    for row in (cr.previous_employment or {}).get("update", []):
        prev_labels[f"id:{row['id']}"] = row["label"]
    for row in (cr.previous_employment or {}).get("create", []):
        prev_labels[row["key"]] = row["label"]
    for f in files:
        f.prev_label = prev_labels.get(f.prev_key) or f.prev_key
    prev = cr.previous_employment or {}
    labels = [("employer_name", "Employer"), ("from_date", "From"), ("to_date", "To"), ("last_ctc", "Last CTC")]
    kyc_labels = dict(EmployeeAttachment.FILE_NAME_CHOICES)
    for f in files:
        f.kind_label = f.other_file_name if f.file_name == "other" else kyc_labels.get(f.file_name, f.file_name)

    return render(request, "employee/change_request_detail.html", {
        "cr": cr,
        "kyc_files": [f for f in files if f.kind == EmployeeChangeRequestFile.KIND_KYC],
        "prev_files": [f for f in files if f.kind == EmployeeChangeRequestFile.KIND_PREVIOUS_EMPLOYMENT],
        "prev_create": [
            [(label, row["new"].get(key)) for key, label in labels]
            for row in prev.get("create", [])
        ],
        "prev_update": [
            {"label": row["label"], "changes": [
                (label, row["old"].get(key), row["new"].get(key))
                for key, label in labels if row["old"].get(key) != row["new"].get(key)
            ]}
            for row in prev.get("update", [])
        ],
        "prev_delete": prev.get("delete", []),
        "can_approve_changes": can_approve,
    })


def _backfill_gap_before_record_creation(employee):
    """A new employee's record is often entered a few days late (HR creates
    it on 7 Apr for someone who joined on 5 Apr). date_of_joining already
    gates every other day-of-joining check in the system, so without this
    the two missed days between joining and record-creation are simply
    never given a row: not Present, not Absent, just absent from the
    attendance list entirely. Backfill them now, the one moment the gap is
    knowable, rather than leaving it for someone to notice later.

    Safe to call unconditionally: mark_unrecorded_days() already skips days
    that have a row, days before date_of_joining, and days from today
    onward."""
    if not employee.date_of_joining:
        return
    from .services.biometric_sync import mark_unrecorded_days
    yesterday = date.today() - timedelta(days=1)
    if employee.date_of_joining > yesterday:
        return
    mark_unrecorded_days(
        employee.date_of_joining, yesterday, employees=[employee], require_reported=False,
    )


@login_required
@create_or_edit_required(
    "employee_records",
    # An employee_id in the URL means an existing record is being opened.
    resolve_action=lambda request, *a, **kw: "edit" if (kw.get("employee_id") or a) else "create",
)
def create_or_edit_employee(request, employee_id=None):
    employee = None
    is_edit = False
    employee_before = None

    needs_approval = False
    pending_change = None
    if employee_id:
        employee = get_object_or_404(Employee, id=employee_id)
        is_edit = True
        employee_before = snapshot(employee, EMPLOYEE_AUDIT_FIELDS)
        # Decided before the form is bound: binding copies the submitted
        # values onto `employee`, which would change its onboarding progress.
        needs_approval = edit_needs_approval(request.user, employee)
        pending_change = pending_request_for(employee)

    if request.method == 'POST':
        form = EmployeeForm(request.POST, request.FILES, instance=employee)
        formset = PreviousEmploymentFormSet(request.POST, instance=employee)
        attachment_formset = AttachmentFormSet(request.POST, request.FILES, instance=employee)

        if needs_approval and pending_change:
            messages.error(request, f"{employee} already has changes waiting for approval. "
                                    "They must be approved or rejected before more changes can be submitted.")
            return redirect("employee_create")

        if needs_approval and form.is_valid() and formset.is_valid() and attachment_formset.is_valid():
            try:
                change = build_change_request(
                    Employee.objects.get(pk=employee.pk), form, formset, attachment_formset, request,
                )
            except ChangeRequestError as exc:
                messages.error(request, str(exc))
                return redirect("employee_create")
            if change:
                messages.success(request, f"Changes to {employee} were sent for approval. "
                                          "They will apply once an approver accepts them.")
            else:
                messages.info(request, "Nothing was changed, so nothing was sent for approval.")
            return redirect("employee_create")

        if not needs_approval and form.is_valid() and formset.is_valid() and attachment_formset.is_valid():
            with transaction.atomic():
                emp_obj = form.save(commit=False)
                emp_obj.save()

                # Role changes need user_accounts:edit; without it the field
                # isn't shown and anything posted is ignored. New employees
                # still get the default "Employee" role (sync_user signal).
                selected_group_id = request.POST.get("employee_group")
                if selected_group_id and _can_assign_roles(request.user):
                    try:
                        group = Group.objects.get(id=selected_group_id)
                        assign_employee_role(emp_obj, group, actor=request.user)
                    except Group.DoesNotExist:
                        pass

                # ... rest of your existing formset saving logic
                formset.instance = emp_obj
                attachment_formset.instance = emp_obj

                for f in formset.forms:
                    if not f.cleaned_data or f.cleaned_data.get("DELETE"):
                        continue
                    record = f.instance
                    record.employee = emp_obj
                    record.save()

                    form_index = f.prefix.split("-")[-1]
                    prefix = f"attach-{form_index}-"
                    file_keys = [k for k in request.FILES.keys() if k.startswith(prefix)]

                    for key in file_keys:
                        uploaded_file = request.FILES.get(key)
                        if not uploaded_file:
                            continue
                        file_index = key.split("-")[2]
                        doc_name = request.POST.get(f"attach-{form_index}-{file_index}-document_name", "")
                        PreviousEmploymentAttachment.objects.create(
                            previous_employment=record,
                            file=uploaded_file,
                            document_name=doc_name
                        )

                attachments = attachment_formset.save(commit=False)
                has_attachment_error = False
                for attachment in attachments:
                    attachment.employee = emp_obj
                    if attachment.file_name == "other" and not attachment.other_file_name:
                        messages.error(request, "Please enter a document name for the 'Other' file type in KYC tab.")
                        has_attachment_error = True
                        break
                    attachment.save()

                if not has_attachment_error:
                    for obj in attachment_formset.deleted_objects:
                        obj.delete()

                    if is_edit:
                        log_audit(request.user, AuditLog.Action.EMPLOYEE_UPDATED, emp_obj,
                                   summary=f"Updated employee record for {emp_obj}",
                                   changes=diff(employee_before, emp_obj, EMPLOYEE_AUDIT_FIELDS))
                    else:
                        log_audit(request.user, AuditLog.Action.EMPLOYEE_CREATED, emp_obj,
                                   summary=f"Created employee record for {emp_obj}")
                        _backfill_gap_before_record_creation(emp_obj)

                    messages.success(
                        request,
                        "Employee updated successfully!" if is_edit else "Employee created successfully!"
                    )
                    return redirect("employee_create")

        else:
            messages.error(request, "The employee was not saved. Please fix the problems listed in the form.")

    else:
        form = EmployeeForm(instance=employee)
        formset = PreviousEmploymentFormSet(instance=employee)
        attachment_formset = AttachmentFormSet(instance=employee)

    # ✅ Get current group of employee's user (for pre-selecting in edit mode)
    current_group_id = None
    if employee and employee.user:
        first_group = employee.user.groups.first()
        current_group_id = first_group.id if first_group else None

    form_errors = (
        _employee_form_errors(form, formset, attachment_formset) if request.method == "POST" else []
    )

    show = _archive_show(request)
    employees_list = _employee_list_with_onboarding(request, show)

    # Progress for the edited employee comes from the database copy: on an
    # invalid POST the bound form has already overwritten `employee`.
    employee_onboarding = None
    if employee:
        stored = Employee.objects.prefetch_related("attachments", "previous_employments").get(pk=employee.pk)
        employee_onboarding = onboarding_progress(stored)

    return render(request, "employee/create_employee2.html", {
        "form": form,
        "formset": formset,
        "attachment_formset": attachment_formset,
        "employees": employees_list,
        "list_branches": Branch.objects.order_by("-is_active", "branch_name"),
        "show": show,
        "onboarding_filter": request.GET.get("onboarding", ""),
        "is_edit": is_edit,
        "employee": employee,
        "employee_onboarding": employee_onboarding,
        "needs_approval": needs_approval,
        "onboarding_edit_days": ONBOARDING_EDIT_DAYS,
        "pending_change": pending_change,
        "edit_deadline": onboarding_edit_deadline(employee) if employee else None,
        # Only worth mentioning to someone the lock will catch, while it's still open.
        "direct_edit_until": (
            onboarding_edit_deadline(employee)
            if employee and employee_onboarding and not employee_onboarding["complete"]
            and not needs_approval and not can_approve_changes(request.user)
            and not (request.user.is_superuser or request.user.is_staff)
            else None
        ),
        "groups": Group.objects.all(),
        "current_group_id": current_group_id,
        "all_groups": Group.objects.all(),
        "can_assign_roles": _can_assign_roles(request.user),
        "can_delete_employees": request.user.is_superuser or request.user.is_staff or (
            has_feature_permission(request.user, "employee_delete", "edit")
            and has_feature_permission(request.user, "archive_records", "edit")),
        "open_modal": request.method == "POST",
        "form_errors": form_errors,
        "error_tabs": [i["tab"] for i in form_errors],
    })

from django.contrib.auth.models import Group

# Add to context in both views:

# @permission_required("website.view_employee", raise_exception=True)
@login_required
@feature_required("employee_records", action="view")
def employee_list(request):
    show = _archive_show(request)

    return render(request, "employee/create_employee2.html", {
        "form": EmployeeForm(),
        "formset": PreviousEmploymentFormSet(),
        "attachment_formset": AttachmentFormSet(),
        "employees": _employee_list_with_onboarding(request, show),
        "list_branches": Branch.objects.order_by("-is_active", "branch_name"),
        "show": show,
        "onboarding_filter": request.GET.get("onboarding", ""),
        "is_edit": False,
        "groups": Group.objects.all(),
        "current_group_id": None,
        "all_groups": Group.objects.all(),
        "can_assign_roles": _can_assign_roles(request.user),
        "can_delete_employees": request.user.is_superuser or request.user.is_staff or (
            has_feature_permission(request.user, "employee_delete", "edit")
            and has_feature_permission(request.user, "archive_records", "edit")),
    })




# def employee_detail(request, pk):
#     employee = get_object_or_404(Employee, pk=pk)
#     employeement= PreviousEmployment.objects.filter(employee=employee)
#     first_name = getattr(employee, "first_name", None) or (getattr(user, "first_name", None) if user else None)
#     # last_name  = getattr(employee, "last_name", None)  or (getattr(user, "last_name", None) if user else None)
#     context = {
#         'employee': employee,
#         'employeement': employeement,
#         'display': {
#             'first_name': first_name,
#         }
#     }
#     print('Employee Details:', employee)
#     print('Previous Employeement Details:', employeement)
#     return render(request, 'employee/employee_detail.html', context)


@login_required
@feature_required("employee_records", action="edit")
@require_http_methods(["POST"])
def bulk_employee_action(request):
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    employee_ids = data.get("employee_ids", [])
    new_status   = data.get("status", "").strip()
    new_role     = data.get("role", "").strip()

    if not employee_ids:
        return JsonResponse({"success": False, "error": "No employees selected."}, status=400)
    if not new_status and not new_role:
        return JsonResponse({"success": False, "error": "No action specified."}, status=400)
    if new_role and not _can_assign_roles(request.user):
        return JsonResponse({"success": False, "error": "You don't have permission to change roles."}, status=403)

    valid_statuses = {"Active", "Pending", "Left"}
    if new_status and new_status not in valid_statuses:
        return JsonResponse({"success": False, "error": f"Invalid status: {new_status}"}, status=400)

    employees = Employee.objects.filter(id__in=employee_ids).prefetch_related("attachments", "previous_employments")
    updated = 0
    locked = 0

    for emp in employees:
        # A status change is an edit to the employee: someone whose edits go
        # for approval can't apply it in bulk to a locked record.
        if new_status and edit_needs_approval(request.user, emp):
            locked += 1
            continue
        changed = False
        if new_status:
            emp.status = new_status
            changed = True
        if new_role and emp.user:
            try:
                group = Group.objects.get(name=new_role)
                assign_employee_role(emp, group, actor=request.user)
                changed = True
            except Group.DoesNotExist:
                pass
        if changed:
            emp.save(update_fields=["status"] if new_status else [])
            updated += 1

    return JsonResponse({"success": True, "updated": updated, "skipped_locked": locked})

from django.shortcuts import get_object_or_404, render

@login_required
def employee_detail(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    if not can_access_employee_record(request.user, employee, "employee_records", "view"):
        raise PermissionDenied
    # employeement = PreviousEmployment.objects.filter(employee=employee)
    # previous_employments = employee.previous_employments.all().order_by('-to_date')
    previous_employments = PreviousEmployment.objects.filter(employee=employee).order_by('-to_date')
    previous_employments_attachment = PreviousEmploymentAttachment.objects.filter(previous_employment__employee=employee)
    # attachments = employee.attachments.all().order_by('-uploaded_at')
    attachments = EmployeeAttachment.objects.filter(employee=employee).order_by('-uploaded_at')
    from website.pay_visibility import can_see_pay
    # TEMPORARY: salary for Admin / Super Admin only while PAY_ADMIN_ONLY is on.
    salary = (SalaryMaster.objects.filter(employee=employee, is_active=True).first()
              if can_see_pay(request.user) else None)
    # safe related user (if Employee has a user FK/OneToOne)
    user = getattr(employee, "user", None)

    # safe lookups with fallbacks
    first_name = getattr(employee, "first_name", None) or (getattr(user, "first_name", None) if user else None)
    last_name  = getattr(employee, "last_name", None)  or (getattr(user, "last_name", None) if user else None)
    email      = getattr(employee, "email", None)      or (getattr(user, "email", None) if user else None)
    phone      = getattr(employee, "phone", None)      or getattr(employee, "contact", None) or ""

    full_name = " ".join(filter(None, [first_name, last_name])) or getattr(employee, "full_name", None) or str(employee)

    # photo url safe
    photo_url = None
    photo_field = getattr(employee, "photo", None) or getattr(employee, "avatar", None)
    if photo_field:
        try:
            photo_url = photo_field.url
        except Exception:
            photo_url = None

    employee_history = AuditLog.objects.filter(employee=employee).select_related("actor")[:50]

    pending_change = pending_request_for(employee)
    context = {
        'employee': employee,
        'onboarding': onboarding_progress(employee),
        'pending_change': pending_change,
        'can_approve_changes': pending_change is not None and can_decide_change_request(request.user, pending_change),
        'previous_employments': previous_employments,
        'attachments': attachments,
        'previous_employments_attachment': previous_employments_attachment,
        'salary': salary,
        'employee_history': employee_history,
        'display': {
            'first_name': first_name,
            'last_name': last_name,
            'full_name': full_name,
            'email': email,
            'phone': phone,
            'photo_url': photo_url,
        }
    }

    # debug prints (ok to remove later)

    return render(request, 'employee/employee_detail.html', context)




@login_required
def my_profile(request):
    if not hasattr(request.user, 'employee_profile'):
        # 'dashboard' isn't a real URL name -- this used to raise
        # NoReverseMatch for any user with no linked Employee record.
        return redirect('admin-dashboard')

    return redirect('employee_detail', pk=request.user.employee_profile.pk)


@login_required
def my_details_edit(request):
    """An employee changes their own personal details (EmployeeSelfEditForm:
    contact, addresses, emergency contacts, photo). Nothing is saved to the
    record: it becomes an EmployeeChangeRequest that an approver accepts or
    rejects on the Employee Changes page, like HR's edits after onboarding."""
    employee = getattr(request.user, "employee_profile", None)
    if employee is None:
        messages.error(request, "Your account isn't linked to an employee profile.")
        return redirect("admin-dashboard")

    pending = pending_request_for(employee)
    if request.method == "POST":
        if pending:
            messages.error(request, "You already have changes waiting for review. "
                                    "Wait until they are approved or rejected before sending more.")
            return redirect("my_details_edit")
        form = EmployeeSelfEditForm(request.POST, request.FILES, instance=employee)
        if form.is_valid():
            try:
                change = build_change_request(
                    Employee.objects.get(pk=employee.pk), form, None, None, request,
                )
            except ChangeRequestError as exc:
                messages.error(request, str(exc))
                return redirect("my_details_edit")
            if change:
                messages.success(request, "Your changes were sent for review. "
                                          "They will show on your profile once approved.")
            else:
                messages.info(request, "Nothing was changed, so nothing was sent for review.")
            return redirect("my_details_edit")
    else:
        form = EmployeeSelfEditForm(instance=employee)

    return render(request, "employee/my_details_edit.html", {
        "form": form,
        "employee": employee,
        "pending": pending,
        "recent_requests": employee.change_requests.filter(requested_by=request.user)
                                                   .select_related("decided_by").order_by("-requested_at")[:5],
    })


@login_required
def my_attendance(request):
    """Send the signed-in user to their own attendance page. Mirrors
    my_profile: the nav can't know an employee's id, and resolving it
    server-side keeps the link from being edited into a colleague's."""
    if not hasattr(request.user, 'employee_profile'):
        return redirect('admin-dashboard')
    return redirect('employee_attendance_detail', employee_id=request.user.employee_profile.pk)


def _placeholder_punches(row):
    """Spreadsheet imports use a pair of midnight times for an employee with no punches."""
    return row is not None and row.in_time == row.out_time == dt.time.min


def _dashboard_recorded_status(row):
    if _placeholder_punches(row) and not row.status_overridden and row.status in {"Present", "Late Present", "Half Day"}:
        return "Absent"
    return row.status


def _dashboard_attendance(employees, today):
    """Classify each eligible person once for the attendance cards, roster and absence lists."""
    from types import SimpleNamespace
    from website.models import BiometricPunch, attendance_rule_cache, prime_roster_week_offs

    employees = (
        employees.filter(status="Active")
        .filter(Q(date_of_joining__isnull=True) | Q(date_of_joining__lte=today))
        .select_related("branch", "company")
        .order_by("first_name", "last_name")
    )
    rows = {a.employee_id: a for a in Attendance.objects.filter(employee__in=employees, date=today)}
    on_duty = set(FieldDuty.objects.filter(employee__in=employees, duty_date=today).values_list("employee_id", flat=True))
    on_leave = set(LeaveApplication.objects.filter(
        employee__in=employees, status="Approved", start_date__lte=today, end_date__gte=today,
    ).values_list("employee_id", flat=True))

    device_ins = set(BiometricPunch.objects.filter(
        employee__in=employees, punch_date=today, direction__iexact="in",
    ).values_list("employee_id", flat=True))
    employees = list(employees)
    snapshot = []
    with attendance_rule_cache():
        prime_roster_week_offs([e.pk for e in employees if e.pk not in rows], today)
        for emp in employees:
            row = rows.get(emp.pk)
            if row is None:
                probe = Attendance(employee=emp, date=today)
                probe.calculate_status()
                status = probe.status
            else:
                status = _dashboard_recorded_status(row)
            punched = emp.pk in device_ins or (row and row.in_time is not None and not _placeholder_punches(row))
            if status == "Late Present":
                category = status
            elif status in {"Present", "Half Day", "Present (Half-Day)"}:
                category = "Present"
            elif punched:
                category = "Checked in"
            elif emp.pk in on_duty:
                category = "Field duty"
            elif status in {"Weekend", "Holiday"}:
                category = status
            elif emp.pk in on_leave or status == "On Leave":
                category = "On Leave"
            else:
                category = "Absent"
            remark = {"Absent": "No punch", "On Leave": "On leave"}.get(category, "")
            snapshot.append(SimpleNamespace(employee=emp, attendance=row, category=category,
                                            status=remark or (status if category == "Present" else category),
                                            remark=remark))
    return snapshot


def _dashboard_teammates(employee):
    """Everyone this employee shares a team with, for the dashboard's
    teammate cards: their own reportees, whoever they report to, everyone who
    reports to the same person, and everyone in their own department.

    The reporting line on its own left colleagues out of "Team on leave
    today". Employee.save() clears an approver's self-reference, so a
    department's own HOD shares no approver with the team they sign off for
    and never showed up as anyone's teammate; and a colleague inside the same
    department pointed at a different reporting person (the whole reason
    use_department_defaults is per-employee) shared no approver either.
    Department membership covers both, while the reporting line still covers
    teams that span departments."""
    from django.db.models.functions import Trim

    peers = (Employee.objects.filter(company_id=employee.company_id, status="Active")
             .exclude(pk=employee.pk).annotate(team_name=Trim("department")))
    team = Q(manager_id=employee.pk) | Q(reporting_person_id=employee.pk)
    for approver_id in {employee.manager_id, employee.reporting_person_id} - {None}:
        team |= Q(pk=approver_id) | Q(manager_id=approver_id) | Q(reporting_person_id=approver_id)
    department = (employee.department or "").strip()
    if department:
        team |= Q(team_name__iexact=department)
    return peers.filter(team)


def _absent_today(employees, today):
    return [row for row in _dashboard_attendance(employees, today) if row.remark]


def _today_punch_card(employee, today, local_now, attendance=None):
    """Everything the Today card shows for one person: the shift the day is
    measured against, the day's last few punches, the time elapsed and the
    recorded status.

    Pulled out of employee_dashboard so the admin dashboard can carry the
    same card. HR, Admin and the other global-access roles land there rather
    than on the employee dashboard, so they had nowhere to see their own
    punches at all -- the same gap the Wish button had.

    `attendance` is the day's row when the caller already holds it; left out,
    it is fetched here.
    """
    if attendance is None:
        attendance = Attendance.objects.filter(employee=employee, date=today).first()
    shift = employee.shift_assignments.filter(
        is_active=True, start_date__lte=today, end_date__gte=today
    ).order_by("-start_date", "-pk").first()
    elapsed = elapsed_minutes = shift_minutes = shift_duration = None
    if shift and shift.shift_start_time and shift.shift_end_time:
        duration = datetime.combine(today, shift.shift_end_time) - datetime.combine(today, shift.shift_start_time)
        shift_minutes = duration.seconds // 60
        hours, minutes = divmod(shift_minutes, 60)
        shift_duration = f"{hours}h {minutes:02d}m" if minutes else f"{hours}h"
    punches = employee.biometric_punches.filter(punch_date=today)
    placeholder = _placeholder_punches(attendance)
    check_in = attendance.in_time if attendance and not placeholder else None
    check_out = attendance.out_time if attendance and not placeholder else None
    if check_in is None:
        check_in = punches.filter(direction__iexact="in").aggregate(first=Min("punch_time"))["first"]
    status = _dashboard_recorded_status(attendance) if attendance else "No attendance record yet"
    if check_in is not None:
        if not attendance or status == "Absent":
            status = "Checked in"
        start = datetime.combine(today, check_in)
        finish = datetime.combine(today, check_out or local_now.time())
        if check_out and finish < start:
            finish += timedelta(days=1)
        if finish >= start:
            elapsed_minutes = int((finish - start).total_seconds() // 60)
            hours, minutes = divmod(elapsed_minutes, 60)
            elapsed = f"{hours}h {minutes:02d}m"
    recent = list(punches.order_by("-punch_time", "-pk")[:3])
    recent.reverse()
    return {
        "employee": employee, "attendance": attendance, "shift": shift,
        "elapsed": elapsed, "elapsed_minutes": elapsed_minutes,
        "shift_minutes": shift_minutes, "shift_duration": shift_duration,
        "punches": recent, "status": status, "check_in": check_in, "check_out": check_out,
        "last_punch_received": punches.aggregate(latest=Max("received_at"))["latest"] if recent else None,
    }


def _upcoming_birthdays(employees, today, days=7):
    """Birthdays from today through the next `days` days, soonest first.
    Only the day and month are used (never the year, so no ages are shown).
    A 29 February birthday falls on 28 February in non-leap years."""
    def this_year(dob, year):
        try:
            return dob.replace(year=year)
        except ValueError:  # 29 Feb in a non-leap year
            return date(year, 2, 28)

    found = []
    for emp in employees.filter(date_of_birth__isnull=False):
        upcoming = this_year(emp.date_of_birth, today.year)
        if upcoming < today:
            upcoming = this_year(emp.date_of_birth, today.year + 1)
        days_away = (upcoming - today).days
        if days_away <= days:
            found.append({"employee": emp, "date": upcoming, "days_away": days_away, "is_today": days_away == 0})
    return sorted(found, key=lambda b: (b["days_away"], b["employee"].first_name or ""))


@login_required
@feature_required("executive_dashboard", action="view")
def executive_dashboard(request):
    from .dashboard_reports import dashboard_report
    return dashboard_report(request, "executive")


@login_required
@feature_required("admin_dashboard", action="view")
def workforce_analytics(request):
    from .dashboard_reports import dashboard_report
    return dashboard_report(request, "operations")


@login_required
def team_analytics(request):
    from .dashboard_reports import dashboard_report
    return dashboard_report(request, "team")


def _latest_employee_leave_balance(employee):
    return (LeaveBalance.objects.filter(employee=employee)
            .order_by(F("period_to_date").desc(nulls_last=True), "-pk").first())


def _upcoming_employee_holidays(employee, today):
    payroll_settings = PayrollSettings.objects.filter(company=employee.company).first()
    branch_specific = getattr(payroll_settings, "branch_specific_holidays", True) if payroll_settings else True
    upcoming_holidays = []
    for holiday in (Holiday.objects.filter(holiday_date__gte=today, is_active=True)
                    .order_by("holiday_date", "pk").select_related("holiday_calendar__branch").prefetch_related("branches")):
        if not branch_specific or holiday.is_applicable_to_branch(employee.branch):
            if holiday.is_applicable_to_employee(employee):
                upcoming_holidays.append(holiday)
        if len(upcoming_holidays) >= 5:
            break

    return upcoming_holidays


def _anniversary_employees(employees, today):
    """This month's work anniversaries among `employees`.

    Takes a queryset rather than one person, the same shape as
    _upcoming_birthdays, so the caller owns the scope: a dashboard passes
    whoever that reader may see, and a wish passes the one recipient. It used
    to hard-code the sender's own company, which is what stopped HR -- who
    sees every company's anniversaries on the admin dashboard -- from wishing
    most of them.
    """
    return employees.filter(status="Active",
        date_of_joining__month=today.month, date_of_joining__lt=date(today.year, 1, 1),
    ).order_by("date_of_joining__day", "first_name")


def _celebration_rows(birthdays, anniversaries, today):
    """One row per wishable occasion. Birthdays keep is_today / days_away so
    a card can label them Today / Tomorrow without a second pass over
    _upcoming_birthdays."""
    from calendar import monthrange

    for birthday in birthdays:
        yield {"person": birthday["employee"], "date": birthday["date"], "occasion": "birthday",
               "label": "Birthday", "is_today": birthday["is_today"],
               "days_away": birthday["days_away"]}
    for person in anniversaries:
        joined = person.date_of_joining
        day = min(joined.day, monthrange(today.year, joined.month)[1])
        years = today.year - joined.year
        yield {"person": person, "date": date(today.year, joined.month, day), "occasion": "anniversary",
               "label": f"{years}-year work anniversary", "years": years,
               "is_today": date(today.year, joined.month, day) == today, "days_away": None}


def _wishable_celebrations(sender, celebrations):
    """Flag each row with whether `sender` may wish it and whether they
    already have, so a Wish button and its "Wish sent" state are decided in
    one place for every dashboard that shows them.

    The rules are send_celebration_wish's, so a button never appears for a
    POST that would be refused: a wish needs an active employee record as its
    sender, and nobody wishes themselves. Both occasions are group-wide --
    anniversaries used to stop at the sender's own company, which left HR
    looking at a list of anniversaries across every company with a Wish
    button on almost none of them."""
    sent = set()
    if sender is not None and celebrations:
        sent = set(sender.wishes_sent.filter(event_date__in={e["date"] for e in celebrations})
                   .values_list("recipient_id", "occasion", "event_date"))
    for event in celebrations:
        person = event["person"]
        event["sent"] = (person.pk, event["occasion"], event["date"]) in sent
        event["can_wish"] = sender is not None and person.pk != sender.pk
    return celebrations


# Dashboards that carry a Wish button. The form posts the name of the one it
# was clicked on so the sender lands back where they were -- a whitelist of
# route names rather than a URL, so it can never be turned into a redirect to
# somewhere else.
WISH_RETURN_ROUTES = frozenset({"employee-dashboard", "admin-dashboard"})


@login_required
@require_http_methods(["POST"])
def send_celebration_wish(request, recipient_id, occasion):
    """Record one wish. Open to every role, not just self-service ones: HR
    and Admin land on the admin dashboard, which lists the same birthdays and
    anniversaries, and they were the one group with no way to wish anybody.
    The only requirement of a sender is an active employee record, because a
    wish carries a person's name.

    Both occasions reach across companies. The group is one workplace for
    this purpose -- the birthday list has always been group-wide, and an
    anniversary that is worth showing HR is worth letting them wish. What is
    still checked is that the occasion is real: the date posted must be a
    birthday or joining anniversary the recipient actually has, so a wish
    cannot be recorded against an arbitrary day."""
    requested = request.POST.get("next", "")
    back = reverse(requested if requested in WISH_RETURN_ROUTES else "employee-dashboard")

    sender = Employee.objects.filter(user=request.user, status="Active").first()
    if sender is None:
        messages.error(request, "Your login isn't linked to an active employee record, "
                                "so a wish would have no sender.")
        return redirect(back)

    recipients = Employee.objects.filter(pk=recipient_id, status="Active").exclude(pk=sender.pk)
    today = timezone.localdate()
    birthdays = _upcoming_birthdays(recipients, today) if occasion == "birthday" else []
    anniversaries = _anniversary_employees(recipients, today) if occasion == "anniversary" else []
    for event in _celebration_rows(birthdays, anniversaries, today):
        if event["date"].isoformat() == request.POST.get("event_date"):
            CelebrationWish.objects.get_or_create(sender=sender, recipient=event["person"],
                                                  occasion=occasion, event_date=event["date"])
            return redirect(back + "#celebrations")
    raise Http404("This celebration is no longer available.")


def _employee_request_groups(employees):
    return {
        "leave": ("Leave", LeaveApplication.objects.filter(employee__in=employees).select_related("employee"), "start_date"),
        "correction": ("Attendance correction", AttendanceCorrectionRequest.objects.filter(
            attendance__employee__in=employees).select_related("attendance__employee"), "attendance__date"),
        "comp-off": ("Comp-off", CompOffRequest.objects.filter(employee__in=employees).select_related("employee"), "from_date"),
        "profile": ("Profile change", EmployeeChangeRequest.objects.filter(employee__in=employees).select_related("employee"), "requested_at"),
    }


@login_required
def employee_request_history(request, kind, pk=None):
    from .views_requests import history
    return history(request, kind, pk=pk)


@login_required
def employee_dashboard(request):
    """Self-service landing page for an Employee-role login: only ever
    queries request.user.employee_profile's own records, never a URL
    parameter, so there is no ownership check to get wrong here -- unlike
    employee_detail/employee_attendance_detail/salary_slip_view, which used
    to have none at all (see can_access_employee_record)."""
    if not hasattr(request.user, 'employee_profile'):
        messages.error(request, "Your account isn't linked to an employee profile.")
        return redirect('login')

    employee = request.user.employee_profile
    local_now = timezone.localtime(now())
    today = local_now.date()

    today_attendance = Attendance.objects.filter(employee=employee, date=today).first()

    # Everyone absent today across every company in the group, like birthdays.
    absent_employees_today = _absent_today(Employee.objects.all(), today)

    period_from, period_to = _current_payroll_period(employee.company)
    if not period_from:
        period_from = today.replace(day=1)
        period_to = today

    period_attendance = Attendance.objects.filter(employee=employee, date__range=[period_from, period_to])
    attendance_counts = period_attendance.aggregate(
        present=Count("pk", filter=Q(status__in=["Present", "Late Present"])),
        late=Count("pk", filter=Q(status="Late Present")),
        half=Count("pk", filter=Q(status__in=["Half Day", "Present (Half-Day)"])),
        absent=Count("pk", filter=Q(status="Absent")),
    )

    # Same rule as the Leave Balance report: never a period that hasn't
    # started, and an employee sees a period's balance only once payroll has
    # been run for it.
    _runs = _payroll_run_ranges(employee.company)
    leave_balance = next(
        (lb for lb in LeaveBalance.objects.filter(employee=employee, period_from_date__lte=today)
         .order_by("-period_to_date")
         if _period_has_payroll_run(_runs, lb.period_from_date, lb.period_to_date)),
        None,
    )


    upcoming_holidays = _upcoming_employee_holidays(employee, today)

    from website.pay_visibility import can_see_pay
    show_pay = can_see_pay(request.user)
    recent_payslips = (
        PayrollRecord.objects.filter(employee=employee, payroll__status=PayrollRun.STATUS_FINALIZED)
        .select_related("payroll")
        .order_by("-payroll__end_date")[:6]
    )

    # Everybody's birthdays, across every company in the group.
    birthdays = _upcoming_birthdays(Employee.objects.filter(status="Active"), today)
    celebrations = _wishable_celebrations(
        employee if employee.status == "Active" else None,
        list(_celebration_rows(
            birthdays,
            # Birthdays are group-wide here (above); the anniversary card
            # stays the employee's own company, which is the colleagues they
            # would actually congratulate. Wishing is not limited to it.
            _anniversary_employees(Employee.objects.filter(company_id=employee.company_id), today),
            today)),
    )
    my_birthday_today = any(b["is_today"] and b["employee"].pk == employee.pk for b in birthdays)

    # The dashboard's Field Duty button says Start or End depending on
    # whether one is running, so it needs the open duty rather than just a
    # link. One query; the partial unique index guarantees at most one row.
    open_field_duty = FieldDuty.objects.filter(
        employee=employee, ended_at__isnull=True,
    ).first()

    today_card = _today_punch_card(employee, today, local_now, today_attendance)
    leave_apps = LeaveApplication.objects.filter(employee=employee)
    recent_requests = []
    pending_count = 0
    for kind, (label, records, day_field) in _employee_request_groups([employee]).items():
        pending_count += records.filter(status__iexact="pending").count()
        for pk, day, status in records.order_by("-" + day_field, "-pk").values_list("pk", day_field, "status")[:4]:
            if kind == "profile":
                day = timezone.localtime(day).date()
            verification_status = ""
            if kind == "comp-off":
                request_record = records.filter(pk=pk).first()
                if request_record and request_record.verification_status == "returned" and status.lower() == "pending":
                    status = "Needs clarification"
                verification_status = request_record.verification_status if request_record else ""
            recent_requests.append({"label": label, "day": day, "status": status.title(),
                                    "kind": kind, "pk": pk, "verification_status": verification_status})
    recent_requests.sort(key=lambda row: row["day"] or date.min, reverse=True)
    notices = _current_announcements(request.user, local_now)
    teammates = _dashboard_teammates(employee)
    from website.daily_quotes import daily_work_quote
    from website.utils.permissions import department_member_ids
    company_today = _dashboard_attendance(Employee.objects.filter(company_id=employee.company_id), today) if employee.company_id else []
    present_categories = {"Present", "Late Present", "Checked in", "Field duty"}
    present_ids = {row.employee.pk for row in company_today if row.category in present_categories}
    team_leave = (teammates.exclude(pk__in=present_ids)
                  .filter(leaveapplication__status="Approved",
                          leaveapplication__start_date__lte=today, leaveapplication__end_date__gte=today)
                  .annotate(leave_through=Max("leaveapplication__end_date"))
                  .order_by("first_name", "last_name", "pk"))
    clarification_requests = CompOffRequest.objects.filter(
        employee=employee, status="Pending", verification_status="returned",
    ).order_by("-pk")
    # Everything waiting on them plus whatever they already answered that is
    # still running -- not just approved leaves, which is what this used to
    # show and why the handover was always asked for too late.
    from .services.handover import visible_for as _handovers_visible_for
    handover_leaves = list(_handovers_visible_for(employee, today))
    department_ids = set(department_member_ids(employee).values_list("pk", flat=True))
    department_today = [row for row in company_today if row.employee.pk in department_ids]
    for row in department_today:
        row.status = "Present" if row.employee.pk in present_ids else "Absent"
    return render(request, "employee/employee_dashboard.html", {
        "daily_quote": daily_work_quote(today),
        "department_today": department_today,
        "company_absent": [row.employee for row in company_today if row.category == "Absent"],
        "greeting": "Good morning" if local_now.hour < 12 else "Good afternoon" if local_now.hour < 18 else "Good evening",
        "local_now": local_now,
        "today_card": today_card,
        "my_requests": recent_requests[:4],
        "my_pending_count": pending_count,
        "clarification_requests": clarification_requests,
        "handover_leaves": handover_leaves,
        "dashboard_notices": notices[:5],
        "team_leave_today": team_leave,
        "profile_progress": onboarding_progress(employee),
        "advance_balance": (employee.advances.aggregate(balance=Sum("outstanding_amount"))["balance"] or 0) if show_pay else 0,
        "approved_upcoming": leave_apps.filter(status="Approved", start_date__gt=today).order_by("start_date")[:3],
        "birthdays": birthdays,
        "celebrations": celebrations,
        "received_wishes": employee.wishes_received.filter(sent_at__gte=local_now - timedelta(days=30))
            .select_related("sender").order_by("-sent_at"),
        "my_birthday_today": my_birthday_today,
        "employee": employee,
        "open_field_duty": open_field_duty,
        "today_attendance": today_attendance,
        "period_from": period_from,
        "period_to": period_to,
        "days_present": attendance_counts["present"],
        "days_late": attendance_counts["late"],
        "days_half": attendance_counts["half"],
        "days_absent": attendance_counts["absent"],
        "leave_balance": leave_balance,
        "upcoming_holidays": upcoming_holidays,
        # TEMPORARY: payslips for Admin / Super Admin only while PAY_ADMIN_ONLY is on.
        "recent_payslips": recent_payslips if show_pay else [],
        "absent_employees_today": absent_employees_today,
        "today": today,
        **_team_panel_for(employee, today),
    })


def _team_panel_for(approver, today):
    """The extra 'My Team' block a HOD (or anyone else on a reporting line)
    sees on top of the ordinary self-service dashboard: who reports to them,
    how many requests are waiting, and who isn't in today.

    Keyed off actually having reportees rather than off holding the HOD
    role, so a reporting person from any role gets it and a HOD with nobody
    under them isn't shown an empty panel."""
    reportees = Employee.objects.filter(
        Q(reporting_person_id=approver.id) | Q(manager_id=approver.id)
    ).exclude(pk=approver.pk).filter(status="Active")

    if not reportees.exists():
        return {"has_team": False, "team_absences_today": []}

    pending_leave = (
        LeaveApplication.objects.select_related("employee")
        .filter(employee__in=reportees, status="Pending").order_by("-id")
    )
    pending_compoff = (
        CompOffRequest.objects.select_related("employee")
        .filter(employee__in=reportees, status="Pending").order_by("-id")
    )
    pending_corrections = (
        AttendanceCorrectionRequest.objects.select_related("attendance__employee")
        .filter(attendance__employee__in=reportees, status="Pending").order_by("-id")
    )

    snapshot = _dashboard_attendance(reportees, today)
    team_today = [vars(row) for row in snapshot]
    absent_today = [row for row in snapshot if row.remark]

    return {
        "has_team": True,
        "team_size": len(team_today),
        "team_pending_leave": pending_leave.count(),
        "team_pending_compoff": pending_compoff.count(),
        "team_pending_corrections": pending_corrections.count(),
        "team_pending_total": pending_leave.count() + pending_compoff.count() + pending_corrections.count(),
        "team_today": team_today,
        "team_absent_today": sum(row.category == "Absent" for row in absent_today),
        "team_absences_today": absent_today,
        # The queues themselves, so approving happens on the dashboard
        # rather than only behind a link to My Approvals. Same names the
        # shared approvals/_pending_queues.html partial reads.
        "leave_requests": pending_leave,
        "compoff_requests": pending_compoff,
        "correction_requests": pending_corrections,
    }

# Extensions a browser will execute in the page's own origin if it is
# allowed to render them inline. Nothing validates the type of an uploaded
# KYC or offboarding document (see HRMS_QUALITY_TRACKER.md D-24), so an
# .html or .svg attachment served inline from this app's own domain runs
# with the viewer's session. These always download instead of rendering;
# PDFs and images still preview, which is what the "view file" links want.
_NEVER_INLINE_EXTENSIONS = frozenset({
    ".html", ".htm", ".xhtml", ".shtml", ".xml", ".svg", ".svgz",
    ".js", ".mjs", ".mhtml", ".mht",
})


def _stream_protected_file(request, field_file):
    """Stream a file from MEDIA_ROOT after the caller has already decided
    the request is allowed. Never call this without a permission check in
    front of it.

    Opens in the browser; ?download=1 saves it. Types that would execute
    script in this origin are forced to download whatever the caller asked
    for (an uploaded .html or .svg otherwise runs with the viewer's
    session, since nothing validates the type of an upload).

    With MEDIA_ACCEL_REDIRECT set, the body is handed to nginx through
    X-Accel-Redirect instead of being pushed through Python. That is what
    makes it practical to take the public `location /media/` away: nginx
    still serves the bytes, but only when this view says so. See
    DEPLOYMENT.md.
    """
    if not field_file:
        raise Http404("File not found")

    name = os.path.basename(field_file.name)
    executable_inline = os.path.splitext(name)[1].lower() in _NEVER_INLINE_EXTENSIONS
    as_attachment = bool(request.GET.get("download")) or executable_inline

    accel_prefix = getattr(settings, "MEDIA_ACCEL_REDIRECT", "")
    if accel_prefix:
        response = HttpResponse()
        # nginx fills in the body, so Django must not set a length.
        del response["Content-Type"]
        response["X-Accel-Redirect"] = "%s%s" % (
            accel_prefix.rstrip("/") + "/", field_file.name.lstrip("/"),
        )
        disposition = "attachment" if as_attachment else "inline"
        response["Content-Disposition"] = '%s; filename="%s"' % (disposition, name)
        response["X-Content-Type-Options"] = "nosniff"
        return response

    try:
        file_handle = field_file.open("rb")
    except Exception:
        raise Http404("Unable to open file")
    response = FileResponse(file_handle, as_attachment=as_attachment, filename=name)
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _serve_employee_file(request, field_file, employee):
    """Stream an employee document to someone allowed to see that
    employee's record."""
    if not can_access_employee_record(request.user, employee, "employee_records", "view"):
        raise PermissionDenied
    return _stream_protected_file(request, field_file)


# Offboarding paperwork is gated by the offboarding feature rather than by
# the employee's own record: these are HR documents about a leaver, and the
# leaver has no login by the time they exist.
_OFFBOARDING_DOCUMENT_FIELDS = (
    "experience_certificate", "relieving_letter", "other_documents", "fnf_documents",
)
_ASSET_DOCUMENT_FIELDS = ("asset_photo", "receipt")


@login_required
@feature_required("offboarding", action="view")
def download_offboarding_document(request, off_id, field):
    """One of an Offboarding record's four document fields."""
    if field not in _OFFBOARDING_DOCUMENT_FIELDS:
        raise Http404("Unknown document")
    offboarding = get_object_or_404(Offboarding, id=off_id)
    return _stream_protected_file(request, getattr(offboarding, field))


@login_required
@feature_required("offboarding", action="view")
def download_asset_document(request, asset_id, field):
    """An AssetHandover photo or receipt."""
    if field not in _ASSET_DOCUMENT_FIELDS:
        raise Http404("Unknown document")
    asset = get_object_or_404(AssetHandover, id=asset_id)
    return _stream_protected_file(request, getattr(asset, field))


@login_required
def download_change_request_file(request, pk):
    """A file attached to an EmployeeChangeRequest. Visible to whoever may
    see that employee's record, and to the approvers who act on it."""
    doc = get_object_or_404(
        EmployeeChangeRequestFile.objects.select_related("change_request__employee"), pk=pk,
    )
    employee = doc.change_request.employee
    if not can_access_employee_record(request.user, employee, "employee_records", "view"):
        raise PermissionDenied
    return _stream_protected_file(request, doc.file)


def _offboarding_document_url(offboarding, field):
    """The gated URL for one of an Offboarding record's documents, or None.

    Deliberately not `FieldFile.url`: that is a raw /media/ path, which
    nginx serves with no authentication at all (DEPLOYMENT.md). Handing
    those out in a JSON response published them to anyone who received the
    response, permanently."""
    if not getattr(offboarding, field):
        return None
    return reverse("download-offboarding-document", args=[offboarding.id, field])


def _asset_document_url(asset, field):
    if not getattr(asset, field):
        return None
    return reverse("download-asset-document", args=[asset.id, field])


@login_required
def download_attachment(request, pk):
    """A KYC document (EmployeeAttachment)."""
    attachment = get_object_or_404(EmployeeAttachment.objects.select_related("employee"), pk=pk)
    return _serve_employee_file(request, attachment.file, attachment.employee)


@login_required
def download_previous_attachment(request, pk):
    """A previous-employment document. These used to be linked through
    download_attachment with their own pk, which opened whichever KYC
    document happened to share that number."""
    doc = get_object_or_404(
        PreviousEmploymentAttachment.objects.select_related("previous_employment__employee"), pk=pk,
    )
    return _serve_employee_file(request, doc.file, doc.previous_employment.employee)


# def employee_edit(request, pk):
#     employee = get_object_or_404(Employee, pk=pk)
#     form = EmployeeForm(instance=employee)
#     prev_formset = PreviousEmploymentFormSet(instance=employee)
#     attachment_formset = AttachmentFormSet(instance=employee)

#     if request.method == "POST":
#         form = EmployeeForm(request.POST, request.FILES, instance=employee)
#         prev_formset = PreviousEmploymentFormSet(request.POST, request.FILES, instance=employee)
#         attachment_formset = AttachmentFormSet(request.POST, request.FILES, instance=employee)

#         if form.is_valid() and prev_formset.is_valid() and attachment_formset.is_valid():
#             form.save()
#             prev_formset.save()
#             attachment_formset.save()
#             return redirect("employee_list")

#     return render(request, "employee/create_employee2.html", {
#         "form": form,
#         "formset": prev_formset,
#         "attachment_formset": attachment_formset
#     })

# def create_offboarding(request):
#     if request.method == 'POST':
#         print('POST data:', request.POST)  # Debugging line
#         form = OffboardingForm(request.POST, request.FILES)
#         if form.is_valid():
#             form.save()
#             return redirect('home')  # Redirect after successful save
#         else:
#             print(form.errors)  # Debugging validation errors
#     else:
#         form = OffboardingForm()
#     employees = Employee.objects.all() 
#     offboarding = Offboarding.objects.all() 
#     context = {
#         'form': form,
#         'employees': employees,
#         'offboarding': offboarding,
#     }
#     return render(request, 'employee/offboarding2.html', context)



# Formset definition


# Formset definition

# Formset definition - Remove custom prefix, use Django default
# Create the formset
AssetHandoverFormSet = inlineformset_factory(
    Offboarding,
    AssetHandover,
    form=AssetHandoverForm,
    extra=0,
    can_delete=True
)

@login_required
@create_or_edit_required(
    "offboarding",
    # One page for list / add / change: a GET is just reading the list.
    resolve_action=lambda request, *a, **kw: (
        "view" if request.method != "POST"
        else ("edit" if request.POST.get("offboarding_id") else "create")
    ),
)
def offboarding_list(request):
    """Main page - List, Create, Edit, View, Delete all in one"""
    if request.method == 'POST':
        off_id = request.POST.get("offboarding_id")

        if off_id:
            offboarding_instance = get_object_or_404(Offboarding, id=off_id)
            form = OffboardingForm(request.POST, request.FILES, instance=offboarding_instance)
            formset = AssetHandoverFormSet(request.POST, request.FILES, instance=offboarding_instance)
        else:
            offboarding_instance = None
            form = OffboardingForm(request.POST, request.FILES)
            formset = AssetHandoverFormSet(request.POST, request.FILES, instance=Offboarding())

        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                offboarding = form.save()
                formset.instance = offboarding
                formset.save()

                # Auto-mark employee as Left when creating a new offboarding
                if not off_id:
                    employee = offboarding.employee
                    if employee.status != 'Left':
                        employee.status = 'Left'
                        employee.save(update_fields=['status'])

            if off_id:
                log_audit(request.user, AuditLog.Action.OFFBOARDING_UPDATED, offboarding,
                           summary=f"Updated offboarding for {offboarding.employee}")
                messages.success(request, "Offboarding updated successfully!")
            else:
                log_audit(request.user, AuditLog.Action.OFFBOARDING_CREATED, offboarding,
                           summary=f"Started offboarding for {offboarding.employee}")
                messages.success(request, f"Offboarding created. {offboarding.employee} has been marked as Left.")

            return redirect('offboarding-list')
        else:
            messages.error(request, "Please fix the errors below.")
    else:
        form = OffboardingForm()
        formset = AssetHandoverFormSet(instance=Offboarding())

    show = _archive_show(request)
    offboardings = Offboarding.objects.all().select_related('employee')
    if show == 'active':
        offboardings = offboardings.filter(is_active=True)
    elif show == 'archived':
        offboardings = offboardings.filter(is_active=False)
    employees = Employee.objects.filter(status__in=['Active', 'Pending'])

    return render(request, 'employee/offboarding2.html', {
        'form': form,
        'formset': formset,
        'offboardings': offboardings,
        'employees': employees,
        'show': show,
    })


@login_required
@feature_required("offboarding", action="view")
def offboarding_export_excel(request):
    """Export the Employees Offboarding listing -- its Export button only
    called window.print(), so there was no actual Excel export."""
    show = _archive_show(request)
    offboardings = Offboarding.objects.all().select_related('employee')
    if show == 'active':
        offboardings = offboardings.filter(is_active=True)
    elif show == 'archived':
        offboardings = offboardings.filter(is_active=False)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Offboarding"
    ws.append([
        "Employee Code", "Employee Name", "Date of Resignation",
        "Date of Relieving", "Status",
    ])
    for off in offboardings:
        emp = off.employee
        ws.append([
            getattr(emp, "employee_code", ""),
            f"{getattr(emp, 'first_name', '') or ''} {getattr(emp, 'last_name', '') or ''}".strip(),
            off.date_of_resignation.isoformat() if off.date_of_resignation else "",
            off.date_of_relieving.isoformat() if off.date_of_relieving else "",
            "Active" if off.is_active else "Archived",
        ])

    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    resp = HttpResponse(f.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="offboarding.xlsx"'
    return resp


@login_required
@feature_required("offboarding", action="view")
def offboarding_detail(request, off_id):
    """Return JSON data for view modal"""
    off = get_object_or_404(Offboarding, id=off_id)
    emp = off.employee
    assets = off.asset_handovers.all()

    asset_data = []
    for a in assets:
        asset_data.append({
            "asset_type": a.asset_type,
            "quantity": a.quantity,
            "condition": a.condition_on_return,
            "remarks": a.remarks or "-",
            "returned": "Yes" if a.returned else "No",
            "asset_photo": _asset_document_url(a, "asset_photo"),
            "receipt": _asset_document_url(a, "receipt"),
        })

    notice_days = (off.date_of_relieving - off.date_of_resignation).days if off.date_of_resignation and off.date_of_relieving else None

    data = {
        # Employee
        "employee_code": emp.employee_code or "-",
        "employee_name": f"{emp.first_name or ''} {emp.last_name or ''}".strip() or str(emp),
        "designation": emp.designation or "-",
        "department": emp.department or "-",
        "email": emp.personal_email or "-",
        "phone": emp.personal_mobile or "-",

        # Offboarding
        "resignation_date": off.date_of_resignation.strftime("%b %d, %Y") if off.date_of_resignation else "-",
        "relieving_date": off.date_of_relieving.strftime("%b %d, %Y") if off.date_of_relieving else "-",
        "notice_period_days": notice_days,

        # Documents. Gated URLs, never the raw /media/ path -- see
        # _offboarding_document_url.
        "experience_certificate": _offboarding_document_url(off, "experience_certificate"),
        "relieving_letter": _offboarding_document_url(off, "relieving_letter"),
        "other_documents": _offboarding_document_url(off, "other_documents"),
        "fnf_documents": _offboarding_document_url(off, "fnf_documents"),

        # Assets
        "assets": asset_data
    }

    return JsonResponse(data)

@login_required
@feature_required("offboarding", action="view")
def offboarding_edit_data(request, id):
    """Return JSON data for edit modal"""
    off = get_object_or_404(Offboarding, id=id)
    assets = AssetHandover.objects.filter(offboarding=off)

    return JsonResponse({
        "offboarding": {
            "employee": off.employee_id,
            "date_of_resignation": off.date_of_resignation.strftime("%Y-%m-%d") if off.date_of_resignation else "",
            "date_of_relieving": off.date_of_relieving.strftime("%Y-%m-%d") if off.date_of_relieving else "",

            # File info (name + url)
            "experience_certificate": {
                "name": off.experience_certificate.name.split("/")[-1] if off.experience_certificate else "",
                "url": _offboarding_document_url(off, "experience_certificate") or ""
            },
            "relieving_letter": {
                "name": off.relieving_letter.name.split("/")[-1] if off.relieving_letter else "",
                "url": _offboarding_document_url(off, "relieving_letter") or ""
            },
            "other_documents": {
                "name": off.other_documents.name.split("/")[-1] if off.other_documents else "",
                "url": _offboarding_document_url(off, "other_documents") or ""
            },
            "fnf_documents": {
                "name": off.fnf_documents.name.split("/")[-1] if off.fnf_documents else "",
                "url": _offboarding_document_url(off, "fnf_documents") or ""
            },
        },

        "assets": [
            {
                "id": a.id,
                "asset_type": a.asset_type,
                "quantity": a.quantity,
                "condition": a.condition_on_return,
                "remarks": a.remarks or "",
                "returned": a.returned,

                # Asset files
                "asset_photo": {
                    "name": a.asset_photo.name.split("/")[-1] if a.asset_photo else "",
                    "url": _asset_document_url(a, "asset_photo") or ""
                },
                "receipt": {
                    "name": a.receipt.name.split("/")[-1] if a.receipt else "",
                    "url": _asset_document_url(a, "receipt") or ""
                },
            }
            for a in assets
        ]
    })

@login_required
@feature_required("offboarding", action="edit")
@feature_required("archive_records", action="edit")
def offboarding_delete(request, pk):
    """Archive offboarding via AJAX (soft delete -- offboarding records are
    part of an employee's exit history and must never be permanently lost)."""
    if request.method == 'POST':
        offboarding = get_object_or_404(Offboarding, pk=pk)
        offboarding.is_active = False
        offboarding.save(update_fields=["is_active"])
        log_audit(request.user, AuditLog.Action.OFFBOARDING_ARCHIVED, offboarding,
                   summary=f"Archived offboarding for {offboarding.employee}")
        return JsonResponse({'success': True, 'message': 'Offboarding archived successfully!'})
    return JsonResponse({'success': False, 'message': 'Invalid request.'})

# def create_branch(request):
#     if request.method == 'POST':
#         form = BranchForm(request.POST)
#         if form.is_valid():
#             form.save()
#             return redirect('admin-dashboard')  # Redirect after successful save
#         else:
#             print(form.errors)  # Debugging validation errors
#     else:
#         form = BranchForm()

#     context = {
#         'form': form,
#     }
#     return render(request, 'branch/create-branch.html', context)

@login_required
@feature_required("branch_management", action="create")
def create_branchs(request):
    form = BranchForm(request.POST if request.method == "POST" else None, auto_id="new_%s")
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Branch added successfully!")
        return redirect("create-branch")

    return _render_branch_directory(request, form)


def _render_branch_directory(request, form, edit_form=None):
    show = _archive_show(request)
    branches = Branch.objects.all()
    if show == "active":
        branches = branches.filter(is_active=True)
    elif show == "archived":
        branches = branches.filter(is_active=False)
    return render(request, "branch/create-branch.html", {
        "branches": branches, "show": show, "branch_form": form,
        "edit_form": edit_form,
    })


@login_required
@feature_required("branch_management", action="view")
def branch_export_excel(request):
    """Export the Branches listing -- its Export as PDF/Excel dropdown links
    were both href="javascript:void(0);" placeholders that did nothing."""
    show = _archive_show(request)
    branches = Branch.objects.all()
    if show == "active":
        branches = branches.filter(is_active=True)
    elif show == "archived":
        branches = branches.filter(is_active=False)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Branches"
    ws.append(["Branch Name", "Branch Address", "Status"])
    for branch in branches:
        ws.append([
            branch.branch_name,
            branch.branch_address or "",
            "Active" if branch.is_active else "Archived",
        ])

    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    resp = HttpResponse(f.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="branches.xlsx"'
    return resp


@login_required
def my_approvals(request):
    from .views_requests import approvals
    return approvals(request)


@login_required
@feature_required("department_management", action="view")
def department_list(request):
    """Departments and who signs off for each: a reporting person for
    day-to-day approvals and a manager above them (often the same person).
    Employees inherit both unless individually overridden."""
    show = _archive_show(request)
    departments = Department.objects.select_related("reporting_person", "manager")
    if show == "active":
        departments = departments.filter(is_active=True)
    elif show == "archived":
        departments = departments.filter(is_active=False)

    query = request.GET.get("q", "").strip()
    if query:
        departments = departments.filter(name__icontains=query)

    # Who currently sits in each department (listed when the count is
    # clicked), so it's obvious who a change to the reporting person will
    # affect. Employee.department is free text, matched case-insensitively.
    departments = list(departments)
    members_by_name = {}
    active = (
        Employee.objects.filter(status="Active")
        .select_related("company", "reporting_person")
        .order_by("first_name", "last_name")
    )
    for emp in active:
        members_by_name.setdefault((emp.department or "").strip().lower(), []).append(emp)
    for dept in departments:
        dept.members = members_by_name.get(dept.name.strip().lower(), [])
        dept.employee_count = len(dept.members)

    return render(request, "department/department_list.html", {
        "query": query,
        "departments": departments,
        "show": show,
        "employees": Employee.objects.filter(status="Active").order_by("first_name", "last_name"),
        "can_open_employee": has_feature_permission(request.user, "employee_records", "view")
                             or request.user.is_superuser or request.user.is_staff,
    })


@login_required
@create_or_edit_required(
    "department_management",
    lambda request, department_id=None, **kw: "edit" if department_id else "create",
)
@require_http_methods(["POST"])
def save_department(request, department_id=None):
    """Create or update a department. One endpoint for both so the add form
    and the edit modal post to the same place."""
    name = (request.POST.get("name") or "").strip()
    if not name:
        messages.error(request, "Department name is required.")
        return redirect("department-list")

    reporting_person_id = request.POST.get("reporting_person") or None
    manager_id = request.POST.get("manager") or None

    clash = Department.objects.filter(name__iexact=name, is_active=True)
    if department_id:
        clash = clash.exclude(id=department_id)
    if clash.exists():
        messages.error(request, f"A department named “{name}” already exists.")
        return redirect("department-list")

    if department_id:
        department = get_object_or_404(Department, id=department_id)
        action = AuditLog.Action.RECORD_UPDATED
        verb = "Updated"
    else:
        department = Department()
        action = AuditLog.Action.RECORD_CREATED
        verb = "Created"

    department.name = name
    department.reporting_person_id = reporting_person_id
    department.manager_id = manager_id
    verifier_id = request.POST.get("compoff_verifier") or None
    if verifier_id:
        try:
            verifier_id = int(verifier_id)
        except (ValueError, TypeError):
            messages.error(request, "Choose a valid comp-off verifier.")
            return redirect("department-list")
    if verifier_id and not Employee.objects.filter(pk=verifier_id, status="Active", user__is_active=True).exists():
        messages.error(request, "Choose an active verifier with a login account.")
        return redirect("department-list")
    department.compoff_verifier_id = verifier_id
    department.save()  # also re-syncs employees following this department

    log_audit(request.user, action, department,
              summary=f"{verb} department {department.name}")
    messages.success(request, f"Department “{department.name}” saved.")
    return redirect("department-list")


@login_required
@feature_required("department_management", action="edit")
@require_http_methods(["POST"])
@feature_required("archive_records", action="edit")
def delete_department(request, department_id):
    department = get_object_or_404(Department, id=department_id)
    department.is_active = False
    department.save(update_fields=["is_active"])
    log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, department,
              summary=f"Archived department {department.name}")
    messages.success(request, f"Department “{department.name}” archived.")
    return redirect("department-list")


@login_required
def department_defaults_api(request):
    """Reporting person + manager defined for a department, so the employee
    form can fill those fields in the moment 'Use department's reporting
    person & manager' is ticked."""
    name = (request.GET.get("name") or "").strip()
    department = Department.objects.filter(name__iexact=name, is_active=True).select_related(
        "reporting_person", "manager"
    ).first()
    if department is None:
        return JsonResponse({"found": False, "reporting_person": None, "manager": None})

    def as_option(employee):
        if employee is None:
            return None
        return {"id": employee.id, "name": f"{employee.first_name} {employee.last_name}".strip()}

    return JsonResponse({
        "found": True,
        "reporting_person": as_option(department.reporting_person),
        "manager": as_option(department.manager),
    })


@login_required
@feature_required("branch_management", action="create")
def download_branch_upload_template(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Branches"
    ws.append(["Branch Name", "Branch Address"])
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="branch_upload_template.xlsx"'
    wb.save(response)
    return response


@login_required
@feature_required("branch_management", action="create")
@require_http_methods(["POST"])
def upload_branch_excel(request):
    """Bulk-create Branches from an uploaded Excel file. Synchronous (not
    chunked like the attendance upload) -- branch lists are realistically
    tens of rows, not thousands, so a single request is the right amount
    of complexity here."""
    excel_file = request.FILES.get("excel_file")
    if not excel_file:
        return JsonResponse({"success": False, "error": "No file uploaded."}, status=400)

    file_path = default_storage.save(f"temp/{excel_file.name}", excel_file)
    created = 0
    errors = []
    try:
        df = pd.read_excel(default_storage.path(file_path))
        df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]

        for idx, row in df.iterrows():
            row_num = idx + 2  # header is row 1, data starts at row 2
            try:
                branch_name = str(row.get("branch_name", "") or "").strip()
                if not branch_name or branch_name.lower() == "nan":
                    errors.append(f"Row {row_num}: Branch Name is required.")
                    continue

                branch_address = row.get("branch_address", "")
                branch_address = "" if pd.isna(branch_address) else str(branch_address).strip()

                Branch.objects.create(branch_name=branch_name, branch_address=branch_address)
                created += 1
            except Exception as e:
                errors.append(f"Row {row_num}: {e}")
    except Exception as e:
        return JsonResponse({"success": False, "error": f"Could not read file: {e}"}, status=400)
    finally:
        default_storage.delete(file_path)

    return JsonResponse({
        "success": True,
        "created": created,
        "skipped": len(errors),
        "errors": errors[:100],
    })


@login_required
@feature_required("branch_management", action="edit")
def edit_branch(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)

    if request.method == "POST":
        form = BranchForm(request.POST, instance=branch)
        if form.is_valid():
            form.save()
            messages.success(request, "Branch Updated successfully!")
            return redirect("create-branch")
        return _render_branch_directory(request, BranchForm(auto_id="new_%s"), edit_form=form)
    else:
        form = BranchForm(instance=branch)

    return render(request, "branch/_edit_branch_form.html", {"form": form, "branch": branch})


@login_required
@feature_required("branch_management", action="view")
def get_branch(request, branch_id):
    branch = Branch.objects.get(id=branch_id)
    return JsonResponse({
        "branch_name": branch.branch_name,
        "branch_address": branch.branch_address,
        # "tan_number": company.tan_number,
        # "pan_number": company.pan_number,
        # "employer_pf": company.employer_pf,
        # "ptrc_number": company.ptrc_number,
        # "ptec_number": company.ptec_number,
        # "esic_number": company.esic_number,
        # "status": company.status,
    })

@login_required
@feature_required("branch_management", action="edit")
@feature_required("archive_records", action="edit")
def delete_branch(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)

    if request.method == "POST":
        branch.is_active = False
        branch.save(update_fields=["is_active"])
        log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, branch,
                   summary=f"Archived branch {branch.branch_name}")
        messages.success(request, "Branch archived successfully.")
        return redirect("create-branch")

    messages.error(request, "Invalid request.")
    return redirect("create-branch")

# def create_company(request):
#     if request.method == 'POST':
#         form = CompanyForm(request.POST)
#         if form.is_valid():
#             form.save()
#             return redirect('admin-dashboard')  # Redirect after successful save
#         else:
#             print(form.errors)  # Debugging validation errors
#     else:
#         form = CompanyForm()

#     context = {
#         'form': form,
#     }
#     return render(request, 'company/home2.html', context)
@login_required
@feature_required("company_management", action="view")
def create_company(request):
    """The company list, which also handles adding one. Viewing is open to
    anyone with company_management:view (Admin reads companies); actually
    creating one needs :edit, which only Super Admin holds."""
    form = CompanyForm(auto_id="new_company_%s")
    if request.method == "POST":
        if not has_feature_permission(request.user, "company_management", "create")                 and not (request.user.is_superuser or request.user.is_staff):
            raise PermissionDenied
        form = CompanyForm(request.POST, request.FILES, auto_id="new_company_%s")
        if form.is_valid():
            form.save()
            messages.success(request, "Company added successfully!")
            return redirect("create-company")

    return _render_company_directory(request, form)


def _render_company_directory(request, form, edit_form=None):
    show = _archive_show(request)
    companies = Company.objects.all()
    if show == "active":
        companies = companies.filter(status="active")
    elif show == "archived":
        companies = companies.filter(status="inactive")
    return render(request, "company/home2.html", {
        "companies": companies, "show": show, "company_form": form,
        "edit_form": edit_form,
    })


@login_required
@feature_required("company_management", action="view")
def company_export_excel(request):
    """Export the Companies listing -- its Export as PDF/Excel dropdown links
    were both href="javascript:void(0);" placeholders that did nothing."""
    show = _archive_show(request)
    companies = Company.objects.all()
    if show == "active":
        companies = companies.filter(status="active")
    elif show == "archived":
        companies = companies.filter(status="inactive")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Companies"
    headers = [
        "Short Name", "Company Name", "Phone", "Email", "Address",
        "TAN Number", "PAN Number", "Employer PF", "PTRC Number",
        "PTEC Number", "ESIC Number", "Status",
    ]
    ws.append(headers)
    for company in companies:
        ws.append([
            company.short_name, company.name, company.phone, company.email, company.address,
            company.tan_number, company.pan_number, company.employer_pf, company.ptrc_number,
            company.ptec_number, company.esic_number, company.status,
        ])

    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    resp = HttpResponse(f.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="companies.xlsx"'
    return resp


@login_required
@feature_required("company_management", action="create")
def download_company_upload_template(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Companies"
    ws.append([
        "Short Name", "Company Name", "Phone Number", "Email", "Company Address",
        "TAN Number", "PAN Number", "Employer PF Number", "PTRC Number", "PTEC Number", "ESIC Number",
    ])
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="company_upload_template.xlsx"'
    wb.save(response)
    return response


@login_required
@feature_required("company_management", action="create")
@require_http_methods(["POST"])
def upload_company_excel(request):
    """Bulk-create Companies from an uploaded Excel file. Synchronous (not
    chunked like the attendance upload) -- company lists are realistically
    tens of rows, not thousands, so a single request is the right amount
    of complexity here."""
    excel_file = request.FILES.get("excel_file")
    if not excel_file:
        return JsonResponse({"success": False, "error": "No file uploaded."}, status=400)

    file_path = default_storage.save(f"temp/{excel_file.name}", excel_file)
    created = 0
    errors = []
    # Tracks short_names created earlier in this same file so an
    # in-batch duplicate is caught too, not just one already in the DB.
    seen_short_names = set()
    try:
        df = pd.read_excel(default_storage.path(file_path))
        df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]

        def clean(value):
            return "" if pd.isna(value) else str(value).strip()

        for idx, row in df.iterrows():
            row_num = idx + 2  # header is row 1, data starts at row 2
            try:
                short_name = clean(row.get("short_name"))
                name = clean(row.get("company_name"))
                phone = clean(row.get("phone_number"))
                email = clean(row.get("email"))
                address = clean(row.get("company_address"))

                missing = [
                    label for value, label in [
                        (short_name, "Short Name"), (name, "Company Name"), (phone, "Phone Number"),
                        (email, "Email"), (address, "Company Address"),
                    ] if not value
                ]
                if missing:
                    errors.append(f"Row {row_num}: {', '.join(missing)} required.")
                    continue

                if short_name.lower() in seen_short_names or Company.objects.filter(short_name__iexact=short_name).exists():
                    errors.append(f"Row {row_num}: short_name '{short_name}' already exists.")
                    continue

                Company.objects.create(
                    short_name=short_name, name=name, phone=phone, email=email, address=address,
                    tan_number=clean(row.get("tan_number")), pan_number=clean(row.get("pan_number")),
                    employer_pf=clean(row.get("employer_pf_number")), ptrc_number=clean(row.get("ptrc_number")),
                    ptec_number=clean(row.get("ptec_number")), esic_number=clean(row.get("esic_number")),
                    status="active",
                )
                seen_short_names.add(short_name.lower())
                created += 1
            except Exception as e:
                errors.append(f"Row {row_num}: {e}")
    except Exception as e:
        return JsonResponse({"success": False, "error": f"Could not read file: {e}"}, status=400)
    finally:
        default_storage.delete(file_path)

    return JsonResponse({
        "success": True,
        "created": created,
        "skipped": len(errors),
        "errors": errors[:100],
    })


@login_required
@feature_required("company_management", action="edit")
def edit_company(request, company_id):
    company = get_object_or_404(Company, id=company_id)

    if request.method == "POST":
        form = CompanyForm(request.POST, request.FILES, instance=company)   # ← IMPORTANT
        if form.is_valid():
            form.save()
            messages.success(request, "Company updated successfully.")
            return redirect("create-company")   # your listing page
        return _render_company_directory(request, CompanyForm(auto_id="new_company_%s"), edit_form=form)
    else:
        form = CompanyForm(instance=company)   # ← IMPORTANT

    return render(request, "company/_edit_company_form.html", {"form": form, "company": company})


@login_required
@feature_required("company_management", action="view")
def get_company(request, company_id):
    company = Company.objects.get(id=company_id)
    return JsonResponse({
        "short_name": company.short_name,
        "name": company.name,
        "address": company.address,
        "tan_number": company.tan_number,
        "pan_number": company.pan_number,
        "employer_pf": company.employer_pf,
        "ptrc_number": company.ptrc_number,
        "ptec_number": company.ptec_number,
        "esic_number": company.esic_number,
        "status": company.status,
    })



@login_required
@feature_required("company_management", action="edit")
@feature_required("archive_records", action="edit")
def delete_company(request, company_id):
    company = get_object_or_404(Company, id=company_id)

    if request.method == "POST":
        company.status = "inactive"
        company.save(update_fields=["status"])
        log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, company,
                   summary=f"Archived company {company.name}")
        messages.success(request, "Company archived successfully.")
        return redirect("create-company")

    messages.error(request, "Invalid request.")
    return redirect("create-company")


# def create_salary(request):
#     form = SalaryMasterForm()
#     return render(request,'employee/create_employee.html',{'form':form})




# def leave_balance_view(request):
#     employees = LeaveBalance.objects.all()  # Get all leave balances

#     if request.method == "POST":
#         employee_id = request.POST.get("employee_id")
#         from_date = request.POST.get("from_date")
#         to_date = request.POST.get("to_date")

#         # Convert input dates to datetime objects
#         from_date = datetime.strptime(from_date, "%Y-%m-%d").date()
#         to_date = datetime.strptime(to_date, "%Y-%m-%d").date()

#         # Get employee's leave balance record
#         leave_balance = get_object_or_404(LeaveBalance, employee_id=employee_id)

#         # Calculate leave details
#         leave_balance.calculate_leave_data(from_date, to_date)

#         return JsonResponse({
#             "status": "success",
#             "leave_balance": leave_balance.leave_balance,
#             "leave_taken": leave_balance.leave_taken,
#             "lwp": leave_balance.leave_without_pay,
#             "closing_balance": leave_balance.closing_balance
#         })

#     return render(request, "leave_balance/leave_balance.html", {"employees": employees})



# def leave_balance_view(request):
#     """
#     Display leave balance with month filter
#     Shows current month by default, with option to view history
#     """
#     # Get selected month from query params
#     month_filter = request.GET.get("month")
    
#     # Get all unique months from history for the dropdown
#     available_months = (
#         LeaveBalanceHistory.objects
#         .values_list("month", flat=True)
#         .distinct()
#         .order_by("-month")
#     )
    
#     # Filter by company if user has company association
#     company_filter = {}
#     if hasattr(request.user, 'employee_profile'):
#         company_filter['employee__company'] = request.user.employee_profile.company
    
#     if month_filter:
#         # Show historical data for selected month
#         try:
#             selected_month = date.fromisoformat(month_filter)
#             leave_balances = LeaveBalanceHistory.objects.filter(
#                 month=selected_month,
#                 **company_filter
#             ).select_related('employee', 'employee__company', 'employee__branch')
            
#             display_month = selected_month.strftime("%B %Y")
#             is_current = False
            
#         except (ValueError, TypeError):
#             # Invalid date format, fallback to current
#             leave_balances = LeaveBalance.objects.filter(
#                 **company_filter
#             ).select_related('employee', 'employee__company', 'employee__branch')
            
#             display_month = "Current Month"
#             is_current = True
#     else:
#         # Show current leave balances
#         leave_balances = LeaveBalance.objects.filter(
#             **company_filter
#         ).select_related('employee', 'employee__company', 'employee__branch')
        
#         display_month = "Current Month"
#         is_current = True
    
#     # Order by employee code
#     leave_balances = leave_balances.order_by('employee__employee_code')
    
#     context = {
#         "leave_balances": leave_balances,
#         "available_months": available_months,
#         "selected_month": month_filter,
#         "display_month": display_month,
#         "is_current": is_current,
#     }
    
#     return render(request, "leave_balance/leave_balance.html", context)




@login_required
def employee_leave_history(request, employee_id):
    """Return HTML for the employee’s month-by-month leave history.

    Ordered by "-month": LeaveBalanceHistory has no "recorded_on" field, so
    the old ordering raised FieldError and the endpoint had no working path.
    `month` is the first-of-month date each snapshot is keyed on, which is
    what the model’s own Meta.ordering sorts on."""
    employee = get_object_or_404(Employee, pk=employee_id)
    if not can_access_employee_record(request.user, employee, "leave_management", "view"):
        raise PermissionDenied
    history = LeaveBalanceHistory.objects.filter(employee=employee).order_by("-month")
    html = render_to_string("leave_balance/_leave_history_table.html", {"history": history})
    return JsonResponse({"html": html})

# from website.signals import update_leave_balance_on_attendance
from django.views.decorators.http import require_POST

# @require_POST
# def recalculate_leave_balances(request):
#     """
#     Manually triggers recalculation of all leave balances.
#     Uses the SAME attendance-based logic as the signal.
#     """
#     from website.models import LeaveBalance, Attendance

#     records = LeaveBalance.objects.select_related("employee")

#     for record in records:
#         employee = record.employee
#         last_att = Attendance.objects.filter(employee=employee).order_by("-date").first()

#         if last_att:
#             # call your existing signal method
#             update_leave_balance_on_attendance(Attendance, last_att, created=False)

#     return JsonResponse({"status": "ok", "message": "Leave balances recalculated successfully!"})


# def leave_credit_policy_view(request):
#     """Display the current company's leave credit policy."""
#     # Assuming HR is logged in and linked to a company
#     company = getattr(request.user, "company", None)
#     if not company:
#         return render(request, "leave_policy/leave_credit_policy.html", {"error": "No company found for user."})

#     policy, _ = LeaveCreditPolicy.objects.get_or_create(company=company)

#     return render(request, "leave_policy/leave_credit_policy.html", {
#         "policy": policy
#     })



from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db.models import Sum, Min, Max
from datetime import date, timedelta
from decimal import Decimal
from website.models import LeaveBalance, Employee, PayrollSettings, Attendance, CompOffRequest, Company, MonthlyEarnedLeaves
from django.db import transaction


PAGE_SIZE_CHOICES = (10, 15, 25, 50, 100)


def get_page_size(request, default=15, param='per_page'):
    """Read a "Show N entries" page-size choice from the querystring for a
    server-paginated (non-DataTables) table -- Django's own Paginator has
    to actually change how many rows it queries, unlike a client-side
    DataTables length menu which just re-slices rows already in the DOM.
    Falls back to `default` for anything missing or not one of
    PAGE_SIZE_CHOICES, so a hand-edited URL can't request an unbounded
    page size."""
    try:
        size = int(request.GET.get(param, default))
    except (TypeError, ValueError):
        return default
    return size if size in PAGE_SIZE_CHOICES else default


def get_user_company(user):
    """Get the company linked to this user via their employee profile.
    Returns None for global users (superuser/staff) without an employee profile
    — callers must handle None and resolve company via URL param or selection."""
    try:
        employee = Employee.objects.get(user=user)
        return employee.company
    except Employee.DoesNotExist:
        return None


def user_has_global_access(user):
    """
    Admin, HR, and Manager groups can view and manage data across ALL companies.
    Only Employee group is restricted to their own company.
    """
    if user.is_superuser or user.is_staff:
        return True
    return user.groups.filter(name__in=GLOBAL_ACCESS_ROLES).exists()


def role_based_dashboard_url(user):
    """Which dashboard URL name a just-authenticated (or just-updated) user
    should land on. Admin/HR/Manager -> admin-dashboard. Employee, or any
    user still linked to an Employee record but with no recognized group
    (e.g. a login provisioned before a role was explicitly assigned) ->
    employee-dashboard, since that's the one page they're guaranteed to
    have access to. Anyone else (a bare superuser/staff account with no
    Employee link) falls back to admin-dashboard, which they can always
    reach via the superuser/staff bypass. Shared by login_view and
    change_password so the "route by role" logic can't drift apart."""
    if has_feature_permission(user, "executive_dashboard", "view") and not (
        user.is_staff or user.is_superuser or has_feature_permission(user, "admin_dashboard", "view")
    ):
        return "executive-dashboard"
    if user.groups.filter(name__in=GLOBAL_ACCESS_ROLES).exists():
        return "admin-dashboard"
    if user.groups.filter(name__in=SELF_SERVICE_ROLES).exists() or hasattr(user, "employee_profile"):
        return "employee-dashboard"
    return "admin-dashboard"


def get_company_filter(user):
    """
    Returns the company to scope data queries to.
    Returns None for Admin/HR/Manager (global access — no company filter).
    Returns the user's own company for Employee group.
    """
    if user_has_global_access(user):
        return None
    return get_user_company(user)


def get_payroll_period_for_date(payroll_settings, target_date):
    """
    Determine which payroll period a date falls into.
    If from_date and to_date (day numbers) are explicitly configured, they always
    take priority over the is_auto flag.  is_auto is only used as a fallback when
    neither day number is set.
    """
    from_day = payroll_settings.from_date
    to_day = payroll_settings.to_date

    # Use custom period when day numbers are configured
    if from_day and to_day:
        if from_day <= to_day:
            # Same-month period (e.g. 1 → 31)
            if target_date.day >= from_day:
                from_d = day_in_month(target_date.year, target_date.month, from_day)
                to_d = day_in_month(target_date.year, target_date.month, to_day)
            else:
                prev_month = target_date.month - 1
                prev_year = target_date.year
                if prev_month == 0:
                    prev_month = 12
                    prev_year -= 1
                from_d = day_in_month(prev_year, prev_month, from_day)
                to_d = day_in_month(prev_year, prev_month, to_day)
        else:
            # Cross-month period (e.g. 27 → 26)
            if target_date.day >= from_day:
                from_d = day_in_month(target_date.year, target_date.month, from_day)
                next_month = target_date.month + 1
                next_year = target_date.year
                if next_month > 12:
                    next_month = 1
                    next_year += 1
                to_d = day_in_month(next_year, next_month, to_day)
            else:
                prev_month = target_date.month - 1
                prev_year = target_date.year
                if prev_month == 0:
                    prev_month = 12
                    prev_year -= 1
                from_d = day_in_month(prev_year, prev_month, from_day)
                to_d = day_in_month(target_date.year, target_date.month, to_day)
        return from_d, to_d

    # Fallback: calendar month (is_auto behaviour)
    first_day = target_date.replace(day=1)
    if target_date.month == 12:
        last_day = date(target_date.year + 1, 1, 1) - timedelta(days=1)
    else:
        last_day = date(target_date.year, target_date.month + 1, 1) - timedelta(days=1)
    return first_day, last_day

def get_all_payroll_periods_from_attendance(company, payroll_settings):
    """
    Return all payroll periods (derived from PayrollSettings.from_date / to_date)
    that contain at least one attendance record for the company.

    Steps period-by-period rather than day-by-day, so it is O(months) not O(days).
    """
    from website.models import _rule_lookup
    # Same answer for every employee of the company, so a bulk run (upload,
    # recalculation) asks once instead of once per employee.
    attendance_stats = _rule_lookup(("attendance-range", company.pk if company else None), lambda: Attendance.objects.filter(
        employee__company=company
    ).aggregate(min_date=Min('date'), max_date=Max('date')))

    min_date = attendance_stats.get('min_date')
    max_date = attendance_stats.get('max_date')

    if not min_date or not max_date:
        return []

    # Checking every period for attendance is one query per period (~13 a
    # year per company, on every report load), so the answer is cached
    # briefly. The key carries the attendance date range and the payroll
    # cycle, so a new month or a changed cycle shows up straight away.
    from django.core.cache import cache
    from django.db import connection as _conn
    cache_key = "payroll-periods:%s:%s:%s:%s:%s:%s:%s" % (
        _conn.settings_dict.get("NAME"), company.pk if company else "none", min_date, max_date,
        payroll_settings.is_auto, payroll_settings.from_date, payroll_settings.to_date,
    )
    try:
        cached = cache.get(cache_key)
    except Exception:
        cached = None
    if cached is not None:
        return [dict(p) for p in cached]

    periods = []

    # Start at the payroll period that contains the earliest attendance date
    from_d, to_d = get_payroll_period_for_date(payroll_settings, min_date)

    while from_d <= max_date:
        has_attendance = Attendance.objects.filter(
            employee__company=company,
            date__gte=from_d,
            date__lte=to_d,
        ).exists()

        if has_attendance:
            label = f"{from_d.strftime('%d %b %Y')} - {to_d.strftime('%d %b %Y')}"
            periods.append({
                'label': label,
                'from_date': from_d,
                'to_date': to_d,
                'display_date': to_d,
            })

        # Advance one full period forward (day after current period ends)
        from_d, to_d = get_payroll_period_for_date(payroll_settings, to_d + timedelta(days=1))

    periods.sort(key=lambda x: x['to_date'], reverse=True)
    try:
        cache.set(cache_key, periods, 600)
    except Exception:
        pass
    return periods


def _payroll_run_ranges(company):
    """(start_date, end_date) of every payroll run, draft or finalized, for
    the company."""
    return list(PayrollRun.objects.filter(company=company).values_list("start_date", "end_date"))


def _period_has_payroll_run(run_ranges, from_date, to_date):
    return any(start <= to_date and end >= from_date for start, end in run_ranges)


def leave_periods_visible_to(user, company, periods):
    """Which payroll periods' leave balances the user may see.

    - Nobody sees a period that hasn't started yet. Those only appear when
      some attendance carries a future date (a wrong date in an upload or on
      the biometric device), and a "current" period months ahead of today
      confuses everyone.
    - Employees (anyone without company-wide access) see a period only once
      payroll has been run for it: until then its balance is still moving.
      Admin/HR keep seeing the current period, since they review and
      override LWP on this page before running payroll.
    """
    from django.utils.timezone import localdate
    today = localdate()
    periods = [p for p in periods if p["from_date"] <= today]
    if user.is_superuser or user.is_staff or user_has_global_access(user):
        return periods
    runs = _payroll_run_ranges(company)
    return [p for p in periods if _period_has_payroll_run(runs, p["from_date"], p["to_date"])]


def get_merged_payroll_periods_for_active_companies():
    """Union of every active company's payroll periods, deduplicated by
    exact date range (companies sharing a payroll cycle collapse to one
    entry). For report pages that show every company's attendance together
    and need one payroll-period dropdown -- see attendance_register_view's
    "All Companies" mode and attendance_list's "Payroll Month" filter."""
    from website.models import Company

    companies = list(Company.objects.filter(status='active'))
    ps_by_company = {ps.company_id: ps for ps in PayrollSettings.objects.filter(company__in=companies)}
    periods_by_range = {}
    for comp in companies:
        ps = ps_by_company.get(comp.id)
        if not ps:
            continue
        for period in get_all_payroll_periods_from_attendance(comp, ps):
            periods_by_range[(period['from_date'], period['to_date'])] = period
    return sorted(periods_by_range.values(), key=lambda p: p['to_date'], reverse=True)


def get_monthly_earned_leaves(payroll_settings, month, year):
    """Get earned leaves for a specific month, falling back to earned_leaves_per_year / 12."""
    try:
        monthly_leave = MonthlyEarnedLeaves.objects.get(
            payroll_settings=payroll_settings,
            month=month,
            year=year
        )
        return Decimal(str(monthly_leave.earned_leaves))
    except MonthlyEarnedLeaves.DoesNotExist:
        return (Decimal(str(payroll_settings.earned_leaves_per_year)) / Decimal('12')).quantize(Decimal('0.01'))

def unrecorded_approved_leave_days(employee, from_date, to_date, sunday_only,
                                   recorded_dates):
    """Approved-leave amount in the window that nothing else has counted.

    Approving a LeaveApplication does not create an Attendance row (see
    _approve_leave_item), so leave granted before the day arrived leaves no
    trace in the attendance pool. These are those days. The return value is
    a Decimal so an approved half-day contributes 0.50.

    Two things this must not do:

      Count a day twice. A leave day that DOES have an attendance row is
      skipped -- whatever that row failed to pay is already counted by the
      caller, and adding it again would double it. `recorded_dates` is that
      set of already-counted dates.

      Spend a day that was free anyway. A leave running Friday to Monday
      does not consume the weekend, and nor does one over a holiday;
      neither is a working day to be absent from.
    """
    leave_dates = {}
    for leave in LeaveApplication.objects.filter(
        employee=employee, status="Approved",
        start_date__lte=to_date, end_date__gte=from_date,
        ).only("start_date", "end_date", "is_half_day", "half_day_period"):
        day = max(leave.start_date, from_date)
        last = min(leave.end_date, to_date)
        while day <= last:
            # Keep the smallest amount for a date if overlapping records
            # exist; overlapping approvals must never consume more than one
            # day, and a half-day should remain 0.5.
            amount = Decimal("0.50") if leave.is_half_day else Decimal("1.00")
            leave_dates[day] = min(leave_dates.get(day, amount), amount)
            day += timedelta(days=1)

    if not leave_dates:
        return Decimal("0.00")

    holiday_dates = set()
    for holiday in Holiday.objects.filter(
        holiday_date__in=leave_dates, is_active=True,
    ).select_related("holiday_calendar__branch").prefetch_related("branches"):
        if (holiday.is_applicable_to_branch(employee.branch)
                and holiday.is_applicable_to_employee(employee)):
            holiday_dates.add(holiday.holiday_date)

    # Which days are this employee's weekly off is decided per day, not per
    # weekday: a shift roster entry can move the off day for part of the
    # range. is_week_off() is the same resolver attendance and payroll use.
    from .models import week_off_dates_in_range

    off_dates = week_off_dates_in_range(
        employee, min(leave_dates), max(leave_dates), sunday_only)
    return sum(
        (leave_dates[day] for day in sorted(leave_dates)
         if day not in recorded_dates and day not in holiday_dates and day not in off_dates),
        Decimal("0.00"),
    )


def count_leave_days_in_range(employee, from_date, to_date, payroll_settings=None):
    """Leave days taken between two dates, weekends and holidays excluded.

    Leave reaches the system two ways, and counting only one of them is why
    this used to read 0:

      A day the employee was not paid for -- an Absent row, or the unpaid
      half of a Half Day. In practice this is how most leave is recorded:
      the attendance upload marks the day and no application is ever
      raised.

      An approved LeaveApplication covering a day with no attendance row,
      which is the opposite case -- the leave was granted before the day
      came round, so nothing marked it.

    A day that is both is counted once. This is the same rule
    calculate_leave_balance_for_period applies, so the figure here agrees
    with the attendance register and the leave balance report.
    """
    if not from_date or not to_date or from_date > to_date:
        return Decimal("0.00")

    if employee.date_of_joining and employee.date_of_joining > to_date:
        return Decimal("0.00")
    if employee.date_of_joining and employee.date_of_joining > from_date:
        from_date = employee.date_of_joining

    # Which days are weekends is the employee's own company's rule. The
    # settings handed in come from _payroll_settings_with_cycle, which falls
    # back to whichever company has a cycle configured when this one has
    # none -- fine for picking period boundaries, wrong for deciding whether
    # Saturday is a working day here.
    own_settings = (
        PayrollSettings.objects.filter(company=employee.company).first()
        if employee.company_id else None
    )
    settings_for_weekends = own_settings or payroll_settings
    sunday_only = getattr(settings_for_weekends, "weekend_days", "sat_sun") == "sun"
    weekend_exclude = [1] if sunday_only else [1, 7]

    # The same pool calculate_leave_balance_for_period works from: holidays
    # out, weekends out unless this specific date was deliberately
    # overridden in the register.
    pool = Attendance.objects.filter(
        employee=employee, date__gte=from_date, date__lte=to_date, is_holiday=False,
    ).filter(Q(status_overridden=True) | ~Q(date__week_day__in=weekend_exclude))

    totals = pool.aggregate(days=Count("id"), paid=Sum("count"))
    leave = (Decimal(str(totals["days"] or 0))
             - (totals["paid"] or Decimal("0.00")))

    leave += unrecorded_approved_leave_days(
        employee, from_date, to_date, sunday_only,
        set(pool.values_list("date", flat=True)),
    )

    return leave if leave > 0 else Decimal("0.00")


def calculate_leave_balance_for_period(employee, payroll_settings, from_date, to_date):
    """
    ✅ UPDATED: Calculate leave balance for a specific payroll period
    Now reads monthly credit from MonthlyEarnedLeaves table

    date_of_joining awareness: an employee who hasn't joined yet as of
    to_date gets no LeaveBalance row at all for this period (returns None
    without touching the DB) -- nothing is owed or deducted for someone not
    yet employed.

    An employee who joined partway through the period gets Total Days as
    the FULL period (matching standard pro-rata payroll convention -- see
    website.services.get_attendance_summary, which this mirrors), with the
    entire pre-joining stretch (weekdays AND weekends alike -- a day you
    weren't employed for isn't "yours" to get a free weekend credit for
    either) folded into Leave Taken as a fixed gap. Everything from the
    joining date onward still uses the normal day-by-day attendance maths
    below, including its usual tolerance for a day that simply has no
    Attendance row yet (e.g. a not-yet-elapsed day later in an ongoing
    period) -- only the pre-joining stretch is unconditionally "taken",
    nothing else changes. The row itself still keys off the real
    period_from_date/period_to_date (from_date/to_date) so it lines up with
    the payroll-period dropdowns elsewhere.
    """
    if employee.date_of_joining and employee.date_of_joining > to_date:
        # Self-heals a row that was wrongly created for this employee/period
        # before date_of_joining was set/corrected, or before this check
        # existed -- e.g. attendance uploaded for a future joiner.
        LeaveBalance.objects.filter(
            employee=employee, period_from_date=from_date, period_to_date=to_date,
        ).delete()
        return None

    effective_from_date = from_date
    if employee.date_of_joining and employee.date_of_joining > from_date:
        effective_from_date = employee.date_of_joining
    # Every day (weekday or weekend) from the period's real start up to the
    # day before they joined -- added to Leave Taken as a flat gap below.
    pre_joining_gap_days = (effective_from_date - from_date).days

    # ============================================
    # STEP 1: Opening Balance
    # Get PREVIOUS PERIOD's final balance (by period dates!)
    # ============================================
    prev_period_end = from_date - timedelta(days=1)
    prev_from, prev_to = get_payroll_period_for_date(payroll_settings, prev_period_end)
    
    previous_record = (
        LeaveBalance.objects
        .filter(
            employee=employee,
            period_from_date=prev_from,
            period_to_date=prev_to
        )
        .first()
    )
    
    opening_balance = (
        previous_record.final_leave_balance 
        if previous_record 
        else Decimal("0.00")
    )
    
    # Handle reset logic
    if not getattr(payroll_settings, 'carry_forward', True):
        reset_month = getattr(payroll_settings, 'reset_month', None)
        if reset_month and reset_month == to_date.month:
            opening_balance = Decimal("0.00")
    
    # ============================================
    # STEP 2: Attendance for THIS period
    # Exclude holidays (is_holiday=False)
    # ============================================
    # Determine weekend exclusion based on PayrollSettings (Django week_day: 1=Sunday, 7=Saturday)
    if getattr(payroll_settings, 'weekend_days', 'sat_sun') == 'sun':
        weekend_exclude = [1]       # Sunday only
    else:
        weekend_exclude = [1, 7]    # Saturday & Sunday
    sunday_only = getattr(payroll_settings, 'weekend_days', 'sat_sun') == 'sun'

    # A weekend day is normally excluded here entirely (same as a holiday)
    # -- it isn't a "working day" that could be absent from -- UNLESS the
    # register was used to manually override that specific Sunday/Saturday
    # (e.g. Absent because the employee took a day off in lieu of it, or
    # Present because they actually came in). An overridden weekend then
    # joins this exact same pool a normal weekday attendance row would, so
    # it moves Leave Taken / LWP the same way a weekday absence does, not
    # just the Days Present total. calculate_status() never lets a weekend
    # Attendance row hold anything but Weekend/0.00 on its own, so a row
    # only carries real content here when status_overridden is set.
    attendance_records = Attendance.objects.filter(
        employee=employee,
        date__gte=effective_from_date,
        date__lte=to_date,
        is_holiday=False,
    ).filter(Q(status_overridden=True) | ~Q(date__week_day__in=weekend_exclude))

    # Total days = the full period's calendar days, regardless of joining
    # date -- matches payroll's pro-rata denominator (see docstring above).
    total_days = (to_date - from_date).days + 1

    # Working days (weekdays, plus any overridden weekend), paid days and
    # late marks, in one pass over the period's rows.
    period_totals = attendance_records.aggregate(
        working_days=Count("id"),
        paid=Sum("count"),
        late=Count("id", filter=Q(status="Late Present")),
    )
    working_days = period_totals["working_days"]

    # ============================================
    # STEP 3: Paid Days
    # ============================================
    paid_days = period_totals["paid"] if period_totals["paid"] else Decimal("0.00")

    # Weekend days that were NOT overridden still get their normal free
    # present-day credit -- this is the only place they're counted at all;
    # an overridden one is already inside attendance_records/paid_days above.
    overridden_dates = set(
        Attendance.objects.filter(
            employee=employee, date__gte=effective_from_date, date__lte=to_date, status_overridden=True,
        ).values_list('date', flat=True)
    )
    free_weekend_days = 0
    d = effective_from_date
    while d <= to_date:
        is_weekend = (d.weekday() == 6) if sunday_only else (d.weekday() >= 5)
        if is_weekend and d not in overridden_dates:
            free_weekend_days += 1
        d += timedelta(days=1)

    # Days present = actual paid working days (including any overridden
    # weekend) + every still-free weekend day in the period.
    days_present = paid_days + Decimal(free_weekend_days)

    # ============================================
    # STEP 4: Leave Taken
    # working_days/paid_days already fold in any overridden weekend (an
    # un-overridden one never counts here, it's not in that pool at all).
    # The flat pre-joining gap (both weekdays and weekends) is added on top
    # -- see docstring above.
    # ============================================
    leave_taken = Decimal(str(working_days)) - paid_days + Decimal(pre_joining_gap_days)

    # Everything above infers leave purely from attendance rows. Leave that
    # was approved before the day came round leaves no row at all, so those
    # days are added on -- see unrecorded_approved_leave_days for why a day
    # with a row, a weekend or a holiday is not among them.
    leave_taken += unrecorded_approved_leave_days(
        employee, effective_from_date, to_date, sunday_only,
        set(attendance_records.values_list("date", flat=True)),
    )

    if leave_taken < 0:
        leave_taken = Decimal("0.00")
    
    # ============================================
    # STEP 5: Late
    # Count "Late Present" records directly rather than summing
    # Attendance.late (minutes short of the flexible 9-hour duty).
    # ============================================
    late_count = period_totals["late"]
    if getattr(payroll_settings, 'late_marks_affect_lwp', True):
        # Grace: first 5 late marks are free. Every 3 marks after that = 1 day deducted.
        late_days = Decimal(str((late_count - 5) // 3)) if late_count > 5 else Decimal("0")
    else:
        late_days = Decimal("0")

    # ============================================
    # STEP 6: Comp-Off
    # Check if this record has a manual Comp Off override — preserve it if so.
    # ============================================
    existing_lb = LeaveBalance.objects.filter(
        employee=employee,
        period_from_date=from_date,
        period_to_date=to_date,
    ).first()

    if existing_lb and existing_lb.compoff_overridden:
        compoff_total = existing_lb.compoff
    else:
        compoff_total = (
            CompOffRequest.objects
            .filter(
                employee=employee,
                status="Approved",
                from_date__gte=from_date,
                to_date__lte=to_date
            )
            .aggregate(total=Sum("count"))["total"]
            or Decimal("0.00")
        )

    # ============================================
    # STEP 7: LWP
    # Check if this record has a manual LWP override — preserve it if so.
    # ============================================
    if existing_lb and existing_lb.lwp_overridden:
        leave_without_pay = existing_lb.leave_without_pay
        leave_balance = max(Decimal("0.00"), opening_balance + compoff_total - leave_taken - late_days - leave_without_pay)
        if leave_balance < 0:
            leave_balance = Decimal("0.00")
    else:
        balance_before_credit = opening_balance + compoff_total - leave_taken - late_days
        if balance_before_credit < 0:
            leave_without_pay = abs(balance_before_credit)
            leave_balance = Decimal("0.00")
        else:
            leave_without_pay = Decimal("0.00")
            leave_balance = balance_before_credit
    
    # ============================================
    # STEP 8: Monthly Leave Credit via LeaveCreditPolicy
    # Credit depends on how many days the employee was present this period.
    # ============================================
    try:
        policy = employee.company.leave_credit_policy
        present_for_credit = int(days_present)
        if present_for_credit <= policy.credit_1_limit:
            monthly_credit = Decimal(str(policy.credit_low))
        elif present_for_credit <= policy.credit_2_limit:
            monthly_credit = Decimal(str(policy.credit_mid))
        else:
            monthly_credit = Decimal(str(policy.credit_high))
        monthly_cap = Decimal(str(payroll_settings.earned_leaves_per_year)) / Decimal('12')
        monthly_credit = min(monthly_credit, monthly_cap)
    except Exception:
        monthly_credit = Decimal("1.00")
    
    # ============================================
    # STEP 9: Closing Balance
    # ============================================
    closing_balance = leave_balance + monthly_credit
    
    final_leave_balance = min(
        closing_balance,
        Decimal(str(payroll_settings.max_leave_balance))
    )
    
    # ============================================
    # STEP 10: Save Record (with period dates)
    # Never overwrite lwp_overridden/compoff_overridden — they are managed
    # only by override_lwp_view/override_compoff_view.
    # ============================================
    LeaveBalance.objects.update_or_create(
        employee=employee,
        period_from_date=from_date,
        period_to_date=to_date,
        defaults={
            'opening_balance': opening_balance,
            'leave_taken': leave_taken,
            'number_of_days_present': days_present,
            'total_number_of_days': total_days,
            'late': late_count,
            'compoff': compoff_total,
            'leave_without_pay': leave_without_pay,
            'leave_balance': leave_balance,
            'closing_balance': closing_balance,
            'final_leave_balance': final_leave_balance,
        }
    )

    return final_leave_balance



def generate_leave_balances_for_all_periods(company, payroll_settings):
    """Generate leave balance records for ALL periods"""

    periods = get_all_payroll_periods_from_attendance(company, payroll_settings)

    if not periods:
        return 0

    employees = Employee.objects.filter(company=company, status='Active')
    employee_ids = list(employees.values_list('id', flat=True))

    # Delete stale records whose period_to_date does NOT match any valid payroll
    # period — these are old calendar-month records (e.g. Apr 1-30) that were
    # created before the payroll cycle was configured, and would otherwise shadow
    # the correct payroll-cycle records in the report.
    valid_to_dates = [p['to_date'] for p in periods]
    if employee_ids:
        LeaveBalance.objects.filter(
            employee_id__in=employee_ids,
            period_to_date__isnull=False,
        ).exclude(
            period_to_date__in=valid_to_dates
        ).delete()

    total_calculated = 0

    # Oldest first: each period opens with the previous one's final balance,
    # so the previous one must already be up to date. (The periods list
    # comes newest-first for the dropdowns; walking it in that order made
    # every month open with the month before's OLD closing balance.)
    for period_info in sorted(periods, key=lambda p: p['from_date']):
        from_date = period_info['from_date']
        to_date = period_info['to_date']

        # A finalized payroll run makes its period historical: the leave
        # balance is what the payslips were computed from, so recalculating
        # it would move numbers behind pay that has already gone out.
        if get_locking_run_for_period(company, from_date, to_date):
            continue

        for employee in employees:
            try:
                with transaction.atomic():
                    result = calculate_leave_balance_for_period(
                        employee,
                        payroll_settings,
                        from_date,
                        to_date
                    )
                    if result is not None:  # None = not joined yet as of this period
                        total_calculated += 1
            except Exception as e:
                logging.getLogger(__name__).exception("Leave balance failed for %s %s-%s", employee.employee_code, from_date, to_date)
                continue

    return total_calculated


@login_required
def leave_balance_view(request):
    """
    Leave balance report.
    - Global users (Admin/HR/Manager): see ALL companies by default.
      ?company_id=X filters to a single company and enables period selection.
    - Employee group: sees only their own company with period selection.
    """
    from website.models import Company
    user = request.user
    user_own_company = get_user_company(user)
    is_global = user_has_global_access(user)
    all_companies = Company.objects.all().order_by('name') if is_global else None

    # Resolve which company we're scoping to (None = all)
    company_id_param = request.GET.get('company_id', '').strip()
    if is_global and company_id_param:
        try:
            scoped_company = Company.objects.get(id=company_id_param)
        except Company.DoesNotExist:
            scoped_company = None
    elif is_global:
        scoped_company = None          # all companies
    else:
        scoped_company = user_own_company

    # ── Base context ──────────────────────────────────────────────────────────
    context = {
        'is_global': is_global,
        'all_companies': all_companies,
        'selected_company_id': scoped_company.id if scoped_company else None,
        'user_company_id': scoped_company.id if scoped_company else (user_own_company.id if user_own_company else None),
        # Global users can always recalculate (all companies or one specific)
        'can_recalculate': is_global or bool(scoped_company),
        'show_company_col': is_global and scoped_company is None,
        # LWP directly affects pay -- only Admin/HR (leave_management edit)
        # or staff/superuser may override it, never a plain Employee viewing
        # their own (or, before the earlier scoping fix, a colleague's) row.
        'can_edit_lwp': (
            user.is_superuser or user.is_staff or has_feature_permission(user, "leave_management", "edit")
        ),
    }

    # ── Non-global with no company — error ────────────────────────────────────
    if not is_global and not scoped_company:
        context.update({'leave_balances': [], 'display_month': date.today().strftime("%B %Y"), 'available_periods': [], 'available_months': [], 'period_month_str': ''})
        return render(request, 'leave_balance/leave_balance_report.html', context)

    search_query = request.GET.get('q', '').strip()
    company_filter_q = request.GET.get('company_filter', '').strip()  # text filter for all-company view

    # ── ALL-COMPANIES MODE (global user, no specific company selected) ─────────
    if scoped_company is None:
        from django.db.models import OuterRef, Subquery, Max

        # Build available periods from actual attendance + payroll settings.
        # Only use the dominant explicit cycle (most companies sharing the same
        # from_day / to_day). Companies still on calendar-month defaults (no
        # explicit from_date / to_date) are excluded so they don't pollute the
        # dropdown with Apr 1-30 / Mar 1-31 entries.
        from collections import Counter as _Counter

        _ps_map = {}  # company_pk -> (company, payroll_settings)
        for _company in Company.objects.filter(status='active'):
            try:
                _ps = PayrollSettings.objects.get(company=_company)
                _ps_map[_company.pk] = (_company, _ps)
            except PayrollSettings.DoesNotExist:
                pass

        # Count explicitly configured cycles only
        _cycle_counts = _Counter()
        for _, (_c, _ps) in _ps_map.items():
            if _ps.from_date and _ps.to_date:
                _cycle_counts[(_ps.from_date, _ps.to_date)] += 1

        dominant_cycle = _cycle_counts.most_common(1)[0][0] if _cycle_counts else None

        period_map = {}  # str(to_date) -> dict
        for _company_pk, (_company, _ps) in _ps_map.items():
            ps_cycle = (_ps.from_date, _ps.to_date) if (_ps.from_date and _ps.to_date) else None
            # Skip companies not on the dominant cycle (includes calendar-month defaults)
            if dominant_cycle and ps_cycle != dominant_cycle:
                continue
            for _p in leave_periods_visible_to(user, _company, get_all_payroll_periods_from_attendance(_company, _ps)):
                key = str(_p['to_date'])
                if key not in period_map:
                    period_map[key] = {
                        'value': key,
                        'label': f"{_p['from_date'].strftime('%d %b %Y')} - {_p['to_date'].strftime('%d %b %Y')}",
                        'to_date': _p['to_date'],
                    }

        available_months = sorted(period_map.values(), key=lambda x: x['to_date'], reverse=True)

        # Parse ?period_month=YYYY-MM-DD (exact to_date of the selected period)
        period_month_str = request.GET.get('period_month', '').strip()
        sel_to_date = None
        if period_month_str:
            try:
                sel_to_date = date.fromisoformat(period_month_str)
            except ValueError:
                period_month_str = ''

        # Subquery: get the relevant LB id per employee.
        # Restrict to records whose period_to_date is a valid payroll-cycle period
        # so that old calendar-month records (e.g. Apr 1-30) don't shadow newer
        # payroll-cycle records (e.g. Mar 27 - Apr 26) just because Apr 30 > Apr 26.
        valid_to_dates = [m['to_date'] for m in available_months]

        if sel_to_date:
            latest_lb_id = (
                LeaveBalance.objects
                .filter(
                    employee=OuterRef('pk'),
                    period_to_date=sel_to_date,
                )
                .order_by('-id')
                .values('id')[:1]
            )
        elif valid_to_dates:
            latest_lb_id = (
                LeaveBalance.objects
                .filter(
                    employee=OuterRef('pk'),
                    period_to_date__in=valid_to_dates,
                )
                .order_by('-period_to_date', '-id')
                .values('id')[:1]
            )
        else:
            latest_lb_id = (
                LeaveBalance.objects
                .filter(employee=OuterRef('pk'))
                .order_by('-period_to_date', '-id')
                .values('id')[:1]
            )

        employees_qs = (
            Employee.objects
            .filter(status='Active')
            .select_related('company')
            .annotate(latest_lb_id=Subquery(latest_lb_id))
            .order_by('company__name', 'first_name', 'last_name')
        )

        # Text search
        if search_query:
            employees_qs = apply_employee_search(
                employees_qs, search_query, prefix=""
            ).order_by('company__name', 'first_name', 'last_name')

        # Company text filter
        if company_filter_q:
            employees_qs = employees_qs.filter(company__name__icontains=company_filter_q)

        employees_list = list(employees_qs)

        # Build leave balance lookup by id
        lb_ids = [emp.latest_lb_id for emp in employees_list if emp.latest_lb_id]
        lb_map = {lb.id: lb for lb in LeaveBalance.objects.filter(id__in=lb_ids).select_related('employee')}

        rows = [{'employee': emp, 'lb': lb_map.get(emp.latest_lb_id)} for emp in employees_list]

        total_employees = len(rows)
        lb_with_data = [r['lb'] for r in rows if r['lb']]
        total_lwp = sum(lb.leave_without_pay for lb in lb_with_data) if lb_with_data else Decimal("0.00")
        total_leaves_taken = sum(lb.leave_taken for lb in lb_with_data) if lb_with_data else Decimal("0.00")
        avg_balance = (sum(lb.final_leave_balance for lb in lb_with_data) / len(lb_with_data)) if lb_with_data else Decimal("0.00")

        if sel_to_date and period_month_str in period_map:
            display_month = period_map[period_month_str]['label'] + ' (All Companies)'
        else:
            display_month = 'Latest Period (All Companies)'

        paginator = Paginator(rows, 25)
        page_obj = paginator.get_page(request.GET.get('page', 1))

        context.update({
            'leave_balances': page_obj,
            'page_obj': page_obj,
            'paginator': paginator,
            'search_query': search_query,
            'company_filter_q': company_filter_q,
            'display_month': display_month,
            'available_periods': [],
            'available_months': available_months,
            'selected_period': None,
            'period_month_str': period_month_str,
            'total_employees': total_employees,
            'total_lwp': float(total_lwp),
            'total_leaves_taken': float(total_leaves_taken),
            'avg_balance': float(avg_balance),
        })
        return render(request, 'leave_balance/leave_balance_report.html', context)

    # ── SINGLE-COMPANY MODE ───────────────────────────────────────────────────
    user_company = scoped_company
    context['user_company_id'] = user_company.id
    context['user_company_name'] = getattr(user_company, 'name', 'Your Company')

    try:
        payroll_settings = PayrollSettings.objects.get(company=user_company)
    except PayrollSettings.DoesNotExist:
        context.update({'leave_balances': [], 'error': 'Payroll settings not configured.', 'available_periods': [], 'available_months': [], 'period_month_str': ''})
        return render(request, 'leave_balance/leave_balance_report.html', context)

    available_periods = leave_periods_visible_to(
        user, user_company, get_all_payroll_periods_from_attendance(user_company, payroll_settings)
    )
    if not available_periods and not is_global:
        context['info'] = "Your leave balance will appear here once payroll has been run for the current period."

    selected_period_str = request.GET.get('period')
    selected_period = None
    if selected_period_str and available_periods:
        for period in available_periods:
            if str(period['to_date']) == selected_period_str:
                selected_period = period
                break
    if not selected_period and available_periods:
        selected_period = available_periods[0]

    all_employees = list(
        Employee.objects.filter(company=user_company, status='Active')
        .order_by('first_name', 'last_name')
    )

    if not is_global:
        # A plain Employee-role user should only ever see their own leave
        # balance, not their whole company's -- this used to list every
        # active employee in the company for anyone without Admin/HR/Manager
        # access, which is what let one employee see everyone else's balance.
        my_employee = getattr(request.user, 'employee_profile', None)
        all_employees = [emp for emp in all_employees if my_employee and emp.id == my_employee.id]

    lb_lookup = {}
    if selected_period:
        for lb in LeaveBalance.objects.filter(
            employee__company=user_company,
            period_from_date=selected_period['from_date'],
            period_to_date=selected_period['to_date'],
        ).select_related('employee'):
            lb_lookup[lb.employee_id] = lb

    if search_query:
        sq = search_query.lower()
        all_employees = [
            emp for emp in all_employees
            if sq in (emp.first_name or '').lower()
            or sq in (emp.last_name or '').lower()
            or sq in (emp.employee_code or '').lower()
        ]

    rows = [{'employee': emp, 'lb': lb_lookup.get(emp.id)} for emp in all_employees]

    display_month = selected_period['label'] if selected_period else date.today().strftime("%b %d - %b %d, %Y")

    total_employees = len(rows)
    lb_with_data = [r['lb'] for r in rows if r['lb']]
    total_lwp = sum(lb.leave_without_pay for lb in lb_with_data) if lb_with_data else Decimal("0.00")
    total_leaves_taken = sum(lb.leave_taken for lb in lb_with_data) if lb_with_data else Decimal("0.00")
    avg_balance = (sum(lb.final_leave_balance for lb in lb_with_data) / len(lb_with_data)) if lb_with_data else Decimal("0.00")

    paginator = Paginator(rows, 25)
    page_obj = paginator.get_page(request.GET.get('page', 1))

    context.update({
        'leave_balances': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'search_query': search_query,
        'display_month': display_month,
        'available_periods': available_periods,
        'available_months': [],
        'period_month_str': '',
        'selected_period': str(selected_period['to_date']) if selected_period else None,
        'can_recalculate': True,
        'total_employees': total_employees,
        'total_lwp': float(total_lwp),
        'total_leaves_taken': float(total_leaves_taken),
        'avg_balance': float(avg_balance),
    })
    return render(request, 'leave_balance/leave_balance_report.html', context)


def _resolve_attendance_register_scope(request):
    """Resolve company scope, payroll period, day columns and the full
    (unpaginated) employee list for the Attendance Register -- shared by
    the HTML view and the Excel export so the two can never disagree about
    what a given set of filters means.

    Returns a dict. If scope['early_context'] is not None, there's nothing
    to show (no company selected / no payroll settings / no period yet):
    the caller should render attendance_register.html with
    {**scope['early_context']} directly rather than trying to build rows."""
    from website.models import Company

    user = request.user
    is_global = user_has_global_access(user)
    user_own_company = get_user_company(user)

    company_id_param = request.GET.get('company_id', '').strip()
    is_all_companies = is_global and company_id_param == 'all'
    if is_all_companies:
        company = None
    elif is_global and company_id_param:
        company = Company.objects.filter(id=company_id_param).first()
    elif is_global:
        company = None
    else:
        company = user_own_company

    base_context = {
        'is_global': is_global,
        'all_companies': Company.objects.filter(status='active').order_by('name') if is_global else None,
        'selected_company_id': 'all' if is_all_companies else (company.id if company else None),
        'can_download_attendance': user.is_superuser or user.is_staff or has_feature_permission(user, 'attendance_register', 'download'),
        'all_branches': Branch.objects.filter(is_active=True).order_by('branch_name'),
        'departments': list(Employee.objects.values_list('department', flat=True).exclude(department__isnull=True).exclude(department='').distinct().order_by('department')),
        # Comp Off directly feeds into LWP/pay, same gate as override_lwp_view.
        # Set here rather than only on the fully-populated path so every
        # early return still carries the key the template reads.
        'can_edit_compoff': (
            user.is_superuser or user.is_staff or has_feature_permission(user, "leave_management", "edit")
        ),
        # The per-day cells post to override_attendance_status, which needs
        # attendance_review:edit. Without it the register is a read-only
        # report rather than a page of cells that 403 when clicked.
        'can_edit_attendance': (
            _can_edit_attendance_days(user)
        ),
    }

    if not is_all_companies and not company:
        return {'early_context': {**base_context, 'rows': [], 'day_columns': [], 'available_periods': []}}

    if is_all_companies:
        ps_by_company = {
            ps.company_id: ps
            for ps in PayrollSettings.objects.filter(company__status='active')
        }
        available_periods = get_merged_payroll_periods_for_active_companies()
        payroll_settings = None
    else:
        try:
            payroll_settings = PayrollSettings.objects.get(company=company)
        except PayrollSettings.DoesNotExist:
            return {'early_context': {
                **base_context, 'rows': [], 'day_columns': [], 'available_periods': [],
                'error': 'Payroll settings not configured for this company.',
            }}
        available_periods = get_all_payroll_periods_from_attendance(company, payroll_settings)
        ps_by_company = None

    selected_period_str = request.GET.get('period')
    selected_period = None
    if selected_period_str and available_periods:
        for period in available_periods:
            if str(period['to_date']) == selected_period_str:
                selected_period = period
                break
    if not selected_period and available_periods:
        selected_period = available_periods[0]

    if not selected_period:
        return {'early_context': {
            **base_context, 'rows': [], 'day_columns': [], 'available_periods': [],
            'user_company_id': company.id if company else None,
        }}

    from_date, to_date = selected_period['from_date'], selected_period['to_date']

    # Day columns for the selected period. In All Companies mode, companies
    # can disagree on their weekend rule (Sat+Sun vs Sun-only) -- rather
    # than a per-employee override, this uses Sun-only only if every
    # company in scope agrees on it, and falls back to the ordinary
    # Sat+Sun default otherwise (the common case).
    if is_all_companies:
        weekend_days_seen = {ps.weekend_days for ps in ps_by_company.values()}
        sunday_only = weekend_days_seen == {'sun'}
    else:
        sunday_only = getattr(payroll_settings, 'weekend_days', 'sat_sun') == 'sun'
    day_columns = []
    d = from_date
    while d <= to_date:
        is_weekend = (d.weekday() == 6) if sunday_only else (d.weekday() >= 5)
        day_columns.append({'date': d, 'weekday': d.strftime('%a'), 'is_weekend': is_weekend})
        d += timedelta(days=1)

    if is_all_companies:
        employees_qs = (
            Employee.objects.filter(company__status='active', status='Active')
            .select_related('branch', 'company')
            .order_by('first_name', 'last_name')
        )
    else:
        employees_qs = (
            Employee.objects.filter(company=company, status='Active')
            .select_related('branch')
            .order_by('first_name', 'last_name')
        )

    branch_id = request.GET.get('branch_id', '').strip()
    department = request.GET.get('department', '').strip()
    if branch_id:
        employees_qs = employees_qs.filter(branch_id=branch_id)
    if department:
        employees_qs = employees_qs.filter(department__iexact=department)

    # Names match partially; an employee code must match exactly, so
    # searching "2" finds employee 2, not 2, 20, 222, 245...
    search_query = request.GET.get('q', '').strip()
    if search_query:
        sq = search_query.lower()
        employees_list = [
            emp for emp in employees_qs
            if sq in (emp.first_name or '').lower()
            or sq in (emp.last_name or '').lower()
            or sq == (emp.employee_code or '').strip().lower()
        ]
    else:
        employees_list = list(employees_qs)

    # Optional Emp Code sort (numeric codes in number order, so 9 < 10).
    sort = request.GET.get('sort', '')
    if sort in ('code_asc', 'code_desc'):
        def _code_key(emp):
            code = (emp.employee_code or '').strip()
            return (0, int(code), '') if code.isdigit() else (1, 0, code.lower())
        employees_list.sort(key=_code_key, reverse=(sort == 'code_desc'))
    else:
        sort = ''

    # Same simplification as the weekend rule above: use each company's own
    # setting in single-company mode, and the ordinary default when
    # companies in scope might disagree.
    late_marks_affect_lwp = True if is_all_companies else getattr(payroll_settings, 'late_marks_affect_lwp', True)

    return {
        'early_context': None,
        'base_context': base_context,
        'is_all_companies': is_all_companies,
        'company': company,
        'day_columns': day_columns,
        'from_date': from_date,
        'to_date': to_date,
        'available_periods': available_periods,
        'selected_period': selected_period,
        'employees_list': employees_list,
        'search_query': search_query,
        'sort': sort,
        'selected_branch_id': branch_id,
        'selected_department': department,
        'late_marks_affect_lwp': late_marks_affect_lwp,
    }


def _format_attendance_register_count(count):
    """What a day's cell shows. A zero-count day is an absence, marked "A"
    -- distinct from a blank cell, which means no attendance was ever
    recorded for that day."""
    if count == 0:
        return 'A'
    if count == 1:
        return '1'
    if count == Decimal('0.5'):
        return '0.5'
    return str(count)


def _build_attendance_register_rows(employees, day_columns, from_date, to_date, late_marks_affect_lwp):
    """Build one register row per employee (their LeaveBalance summary plus
    a day-by-day attendance cell for every column) -- used both for the
    page of employees the HTML view displays and for the full,
    unpaginated set the Excel export writes out."""
    employee_ids = [e.id for e in employees]

    lb_lookup = {
        lb.employee_id: lb
        for lb in LeaveBalance.objects.filter(
            employee_id__in=employee_ids, period_from_date=from_date, period_to_date=to_date,
        )
    }

    # Bulk-fetch every relevant Attendance row in one query, grouped by
    # (employee_id, date) -- avoids an N+1 across employees x days that a
    # naive per-cell lookup would cause.
    att_lookup = {}
    for a in Attendance.objects.filter(
        employee_id__in=employee_ids, date__gte=from_date, date__lte=to_date,
    ).values('id', 'employee_id', 'date', 'status', 'count', 'status_overridden'):
        att_lookup[(a['employee_id'], a['date'])] = a

    rows = []
    for emp in employees:
        lb = lb_lookup.get(emp.id)
        # Late Deduction: derived on the fly from the stored late count,
        # using the exact same grace-period formula already used inside
        # calculate_leave_balance_for_period -- not a new stored field.
        late_count = lb.late if lb else 0
        if late_marks_affect_lwp and late_count > 5:
            late_deduction = (late_count - 5) // 3
        else:
            late_deduction = 0

        days = []
        for col in day_columns:
            if col['is_weekend']:
                # Weekends are auto-credited as a full free day UNLESS
                # someone has deliberately overridden this specific date --
                # calculate_status() never lets a weekend Attendance row
                # keep anything but Weekend/0.00 on its own, so a row only
                # exists here with real content when it's status_overridden.
                att = att_lookup.get((emp.id, col['date']))
                if att and att['status_overridden']:
                    days.append({
                        'date': col['date'],
                        'is_weekend': True,
                        'display': _format_attendance_register_count(att['count'] or Decimal('0.00')),
                        'attendance_id': att['id'],
                        'status': att['status'],
                        'employee_id': emp.id,
                    })
                else:
                    days.append({
                        'date': col['date'], 'is_weekend': True, 'display': '1',
                        'attendance_id': None, 'status': 'Weekend', 'employee_id': emp.id,
                    })
                continue
            att = att_lookup.get((emp.id, col['date']))
            if not att:
                days.append({
                    'date': col['date'], 'is_weekend': False, 'display': '',
                    'attendance_id': None, 'status': 'Absent', 'employee_id': emp.id,
                })
                continue
            days.append({
                'date': col['date'],
                'is_weekend': False,
                'display': _format_attendance_register_count(att['count'] or Decimal('0.00')),
                'attendance_id': att['id'],
                'status': att['status'],
                'employee_id': emp.id,
            })

        rows.append({'employee': emp, 'lb': lb, 'late_deduction': late_deduction, 'days': days})
    return rows


def _compute_attendance_register_totals(employees_list, day_columns, from_date, to_date, late_marks_affect_lwp):
    """Totals row: summed across every employee matching the current
    filter, not just one page of them -- a payroll-time register is only
    as useful as its grand total, and that shouldn't depend on which rows
    happen to be on screen (or in this export)."""
    all_employee_ids = [e.id for e in employees_list]
    lb_qs = LeaveBalance.objects.filter(
        employee_id__in=all_employee_ids,
        period_from_date=from_date,
        period_to_date=to_date,
    )
    lb_totals = lb_qs.aggregate(
        opening_balance=Sum('opening_balance'),
        leave_taken=Sum('leave_taken'),
        late=Sum('late'),
        compoff=Sum('compoff'),
        leave_without_pay=Sum('leave_without_pay'),
        number_of_days_present=Sum('number_of_days_present'),
        total_number_of_days=Sum('total_number_of_days'),
        closing_balance=Sum('closing_balance'),
        final_leave_balance=Sum('final_leave_balance'),
    )
    # Late Deduction isn't a stored field (see the per-row comment above),
    # and its grace-period formula isn't linear, so the total has to be
    # summed from each employee's own deduction, not derived from the
    # summed late count.
    late_deduction_total = 0
    for late_count in lb_qs.values_list('late', flat=True):
        if late_marks_affect_lwp and late_count and late_count > 5:
            late_deduction_total += (late_count - 5) // 3

    day_totals_lookup = dict(
        Attendance.objects.filter(
            employee_id__in=all_employee_ids, date__gte=from_date, date__lte=to_date,
        ).values('date').annotate(total=Sum('count')).values_list('date', 'total')
    )
    # Weekend overrides, keyed by date -> {employee_id: count} -- everyone
    # else on that weekend still gets the normal +1 free-day credit, same
    # as the per-row rendering above.
    weekend_overrides_by_date = {}
    for a in Attendance.objects.filter(
        employee_id__in=all_employee_ids, date__gte=from_date, date__lte=to_date, status_overridden=True,
    ).values('employee_id', 'date', 'count'):
        weekend_overrides_by_date.setdefault(a['date'], {})[a['employee_id']] = a['count']

    total_employee_count = len(all_employee_ids)
    day_totals = []
    for col in day_columns:
        if col['is_weekend']:
            overrides_today = weekend_overrides_by_date.get(col['date'], {})
            total = sum(overrides_today.values(), Decimal('0.00'))
            total += Decimal(total_employee_count - len(overrides_today))
            day_totals.append(total)
        else:
            day_totals.append(day_totals_lookup.get(col['date']) or Decimal('0.00'))

    return {
        'employee_count': total_employee_count,
        'opening_balance': lb_totals['opening_balance'] or Decimal('0.00'),
        'leave_taken': lb_totals['leave_taken'] or Decimal('0.00'),
        'late': lb_totals['late'] or 0,
        'compoff': lb_totals['compoff'] or Decimal('0.00'),
        'leave_without_pay': lb_totals['leave_without_pay'] or Decimal('0.00'),
        'number_of_days_present': lb_totals['number_of_days_present'] or Decimal('0.00'),
        'total_number_of_days': lb_totals['total_number_of_days'] or 0,
        'closing_balance': lb_totals['closing_balance'] or Decimal('0.00'),
        'final_leave_balance': lb_totals['final_leave_balance'] or Decimal('0.00'),
        'late_deduction': late_deduction_total,
        'days': day_totals,
    }


@login_required
@feature_required("attendance_register", action="view")
def attendance_register_view(request):
    """Day-by-day attendance register (muster roll): one row per employee
    with the same Leave Balance summary columns (Opening/Leave Taken/Late/
    Comp Off/LWP/Paid Days/Total Days/Closing/Balance) plus one column per
    calendar day in the selected payroll period. Per-day cells are edited
    via the existing override_attendance_status endpoint (same one used on
    the Late Attendance Review page) -- no new override mechanism needed.

    company_id=all lists every active company's employees together in the
    exact same layout, rather than a separate view -- the payroll-period
    dropdown is the union of every company's periods (deduplicated by exact
    date range), and each employee's own company still supplies their
    weekend days / late-deduction rule and LeaveBalance row for whichever
    period is selected."""
    scope = _resolve_attendance_register_scope(request)
    if scope['early_context'] is not None:
        return render(request, 'attendance/attendance_register.html', scope['early_context'])

    day_columns = scope['day_columns']
    from_date, to_date = scope['from_date'], scope['to_date']
    employees_list = scope['employees_list']
    late_marks_affect_lwp = scope['late_marks_affect_lwp']

    page_size = get_page_size(request)
    paginator = Paginator(employees_list, page_size)
    page_obj = paginator.get_page(request.GET.get('page', 1))
    page_employees = list(page_obj)

    rows = _build_attendance_register_rows(page_employees, day_columns, from_date, to_date, late_marks_affect_lwp)
    totals = _compute_attendance_register_totals(employees_list, day_columns, from_date, to_date, late_marks_affect_lwp)

    context = dict(scope['base_context'])
    context.update({
        'rows': rows,
        'day_columns': day_columns,
        'available_periods': scope['available_periods'],
        'selected_period': str(scope['selected_period']['to_date']),
        'display_period': scope['selected_period']['label'],
        'search_query': scope['search_query'],
        'sort': scope['sort'],
        'page_obj': page_obj,
        'paginator': paginator,
        'user_company_id': scope['company'].id if scope['company'] else None,
        'total_employees': len(employees_list),
        'totals': totals,
        'page_size': page_size,
        'page_size_choices': PAGE_SIZE_CHOICES,
    })
    return render(request, 'attendance/attendance_register.html', context)


@login_required
@feature_required("attendance_register", action="download")
def attendance_register_export_excel(request):
    """Export the Attendance Register exactly as currently filtered
    (company/all-companies, payroll period, employee search) -- every
    matching employee, not just the page on screen. The workbook contains
    employee identity columns followed by one compact attendance cell for
    every day in the selected payroll period."""
    import datetime as datetime_module

    scope = _resolve_attendance_register_scope(request)
    if scope['early_context'] is not None:
        return HttpResponse("Nothing to export for the current filters.", status=400)

    day_columns = scope['day_columns']
    from_date, to_date = scope['from_date'], scope['to_date']
    employees_list = scope['employees_list']
    late_marks_affect_lwp = scope['late_marks_affect_lwp']

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Attendance Register"

    from openpyxl.styles import Font, PatternFill
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1F4E79")
    fixed_headers = [
        "Emp Code", "Employee Name", "Opening", "Leave Taken", "Late", "Comp Off", "LWP",
        "Paid Days", "Total Days", "Closing Balance", "Leave Balance", "Branch", "Department",
    ]
    day_headers = [col['date'].strftime("%d %b") for col in day_columns]
    headers = fixed_headers + day_headers + ["Late Deduction"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill

    attendance_lookup = {(a.employee_id, a.date): a for a in Attendance.objects.filter(
        employee_id__in=[e.id for e in employees_list], date__gte=from_date, date__lte=to_date
    )}
    lb_lookup = {
        lb.employee_id: lb
        for lb in LeaveBalance.objects.filter(
            employee_id__in=[e.id for e in employees_list],
            period_from_date=from_date, period_to_date=to_date,
        )
    }
    for employee in employees_list:
        lb = lb_lookup.get(employee.id)
        late_count = lb.late if lb else 0
        late_deduction = (late_count - 5) // 3 if late_marks_affect_lwp and late_count > 5 else 0
        line = [
            employee.employee_code or "",
            f"{employee.first_name} {employee.last_name}".strip(),
            lb.opening_balance if lb else Decimal("0.00"),
            lb.leave_taken if lb else Decimal("0.00"),
            lb.late if lb else 0,
            lb.compoff if lb else Decimal("0.00"),
            lb.leave_without_pay if lb else Decimal("0.00"),
            lb.number_of_days_present if lb else Decimal("0.00"),
            lb.total_number_of_days if lb else 0,
            lb.closing_balance if lb else Decimal("0.00"),
            lb.final_leave_balance if lb else Decimal("0.00"),
            employee.branch.branch_name if employee.branch else "",
            employee.department or "",
        ]
        for col in day_columns:
            att = attendance_lookup.get((employee.id, col['date']))
            in_time = att.in_time.strftime('%I:%M %p').lstrip('0') if att and att.in_time else "-"
            out_time = att.out_time.strftime('%I:%M %p').lstrip('0') if att and att.out_time else "-"
            hours = "-"
            if att and att.in_time and att.out_time:
                start = datetime_module.datetime.combine(col['date'], att.in_time)
                end = datetime_module.datetime.combine(col['date'], att.out_time)
                if end <= start:
                    end += datetime_module.timedelta(days=1)
                total_minutes = int((end - start).total_seconds() // 60)
                hours_value, minutes_value = divmod(total_minutes, 60)
                hours = f"{hours_value} hrs" if not minutes_value else f"{hours_value} hrs {minutes_value} mins"
            line.append(f"In: {in_time}\nOut: {out_time}\nWorking: {hours}")
        line.append(late_deduction)
        ws.append(line)

    fixed_count = len(fixed_headers)
    for col_idx, header in enumerate(headers, start=1):
        letter = ws.cell(row=1, column=col_idx).column_letter
        ws.column_dimensions[letter].width = 24 if col_idx > fixed_count else (28 if col_idx == 2 else 14)
    from openpyxl.styles import Alignment
    for row in ws.iter_rows(min_row=2, min_col=fixed_count + 1, max_col=fixed_count + len(day_headers)):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")

    period_label = f"{from_date:%Y-%m-%d}_to_{to_date:%Y-%m-%d}"
    company_slug = "all_companies" if scope['is_all_companies'] else (scope['company'].short_name or scope['company'].name)
    filename = f"attendance_register_{company_slug}_{period_label}.xlsx".replace(" ", "_")

    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    resp = HttpResponse(f.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


@login_required
def recalculate_leave_balances_view(request):
    """Recalculate leave balances for all periods and employees"""

    if request.method != 'POST':
        return JsonResponse({
            'success': False,
            'message': 'Invalid request method.'
        }, status=405)

    from website.models import Company
    company_id_param = request.POST.get('company_id') or request.GET.get('company_id')

    # Global user with no company selected → recalculate ALL companies
    if user_has_global_access(request.user) and not company_id_param:
        companies = Company.objects.all()
        total_count = 0
        errors = []
        for company in companies:
            try:
                ps = PayrollSettings.objects.get(company=company)
                total_count += generate_leave_balances_for_all_periods(company, ps)
            except PayrollSettings.DoesNotExist:
                errors.append(f"{company.name}: no payroll settings")
            except Exception as e:
                errors.append(f"{company.name}: {e}")

        msg = f'✓ Calculated {total_count} leave balance(s) across {companies.count()} company(ies).'
        if errors:
            msg += f' Skipped ({len(errors)} company(ies) with no settings — use Settings Hub to broadcast): {"; ".join(errors)}'
        return JsonResponse({'success': True, 'message': msg, 'recalculated_count': total_count, 'skipped': errors})

    # Specific company
    if company_id_param and user_has_global_access(request.user):
        try:
            target_company = Company.objects.get(id=company_id_param)
        except Company.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'Company not found.'}, status=400)
    else:
        target_company = get_user_company(request.user)

    if not target_company:
        return JsonResponse({'success': False, 'message': 'No company associated.'}, status=400)

    try:
        payroll_settings = PayrollSettings.objects.get(company=target_company)
        calculated_count = generate_leave_balances_for_all_periods(target_company, payroll_settings)
        return JsonResponse({
            'success': True,
            'message': f'✓ Successfully calculated {calculated_count} leave balance(s) for {target_company.name}.',
            'recalculated_count': calculated_count
        })
    except PayrollSettings.DoesNotExist:
        return JsonResponse({'success': False, 'message': f'Payroll settings not configured for {target_company.name}.'}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'message': f'Error: {str(e)}'}, status=500)


@login_required
def recalc_employee_leave_balance(request, employee_id):
    """Recalculate for single employee"""
    if not (request.user.is_staff or user_has_global_access(request.user)):
        messages.error(request, "Permission denied.")
        return redirect("leave_balance")

    try:
        employee = Employee.objects.select_related('company').get(id=employee_id)

        company_filter = get_company_filter(request.user)
        if company_filter and company_filter.id != employee.company_id:
            messages.error(request, "Company mismatch.")
            return redirect("leave_balance")
        
        payroll_settings = PayrollSettings.objects.get(company=employee.company)
        
        periods = get_all_payroll_periods_from_attendance(employee.company, payroll_settings)
        count = 0

        # Oldest first, so each period opens with the freshly recalculated
        # previous one; finalized payroll periods are left as paid.
        for period in sorted(periods, key=lambda p: p['from_date']):
            if get_locking_run_for_period(employee.company, period['from_date'], period['to_date']):
                continue
            calculate_leave_balance_for_period(
                employee,
                payroll_settings,
                period['from_date'],
                period['to_date']
            )
            count += 1
        
        messages.success(request, f"✓ Recalculated {count} periods for {employee.first_name}")
    except Exception as e:
        messages.error(request, f"Error: {str(e)}")
    
    return redirect("leave_balance")



def _carry_override_forward(lb):
    """A Comp Off / LWP edit changes this period's closing balance, which is
    the next period's opening -- so refresh every later period that already
    has a balance (finalized payroll periods are left alone, as everywhere)."""
    from website.signals import recalculate_leave_balance_for_employee
    next_lb = (LeaveBalance.objects.filter(employee=lb.employee, period_from_date__gt=lb.period_from_date)
               .order_by("period_from_date").first())
    if next_lb:
        recalculate_leave_balance_for_employee(lb.employee, next_lb.period_from_date)


@login_required
@feature_required("leave_management", action="edit")
@require_http_methods(["POST"])
def override_lwp_view(request):
    """Manually override the LWP value for a single LeaveBalance record.
    LWP directly determines pay, so this is Admin/HR only -- the old
    same-company check let any Employee-role user in that company override
    LWP, including their own."""
    lb_id = request.POST.get('lb_id')
    lwp_raw = request.POST.get('lwp_value', '0')

    try:
        lb = LeaveBalance.objects.select_related('employee__company').get(id=lb_id)

        company_filter = get_company_filter(request.user)
        if company_filter and lb.employee.company_id != company_filter.id:
            return JsonResponse({'success': False, 'message': 'Permission denied.'}, status=403)

        # Block override if the leave balance period overlaps a finalized payroll run
        locking_run = get_locking_run_for_period(
            lb.employee.company, lb.period_from_date, lb.period_to_date
        )
        if locking_run:
            return lock_response(locking_run, action="override LWP")

        new_lwp = Decimal(str(lwp_raw))
        if new_lwp < 0:
            return JsonResponse({'success': False, 'message': 'LWP cannot be negative.'}, status=400)

        # Derive the monthly credit that was applied (credit = closing - leave_balance)
        monthly_credit = lb.closing_balance - lb.leave_balance

        try:
            payroll = PayrollSettings.objects.get(company=lb.employee.company)
            max_cap = Decimal(str(payroll.max_leave_balance))
            affect_lwp = getattr(payroll, 'late_marks_affect_lwp', True)
        except PayrollSettings.DoesNotExist:
            max_cap = Decimal('30')
            affect_lwp = True

        # Recalculate leave_balance under the new LWP
        if affect_lwp:
            late_days = Decimal(str((lb.late - 5) // 3)) if lb.late > 5 else Decimal('0')
        else:
            late_days = Decimal('0')

        balance_before_credit = lb.opening_balance + lb.compoff - lb.leave_taken - late_days - new_lwp
        leave_balance = max(Decimal('0.00'), balance_before_credit)

        closing_balance = leave_balance + monthly_credit
        final_leave_balance = min(closing_balance, max_cap)

        lb.leave_without_pay = new_lwp
        lb.leave_balance = leave_balance
        lb.closing_balance = closing_balance
        lb.final_leave_balance = final_leave_balance
        lb.lwp_overridden = True
        lb.save(update_fields=['leave_without_pay', 'leave_balance', 'closing_balance', 'final_leave_balance', 'lwp_overridden'])
        _carry_override_forward(lb)

        return JsonResponse({
            'success': True,
            'lwp': f'{new_lwp:.2f}',
            'leave_balance': f'{leave_balance:.2f}',
            'closing_balance': f'{closing_balance:.2f}',
            'final_leave_balance': f'{final_leave_balance:.2f}',
        })

    except LeaveBalance.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Record not found.'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)


@login_required
@feature_required("leave_management", action="edit")
@require_http_methods(["POST"])
def override_compoff_view(request):
    """Manually override the Comp Off value for a single LeaveBalance
    record -- same pattern as override_lwp_view, used by the Attendance
    Register's Comp Off cell. Comp Off feeds into the same balance formula
    as LWP, so unless LWP was itself manually overridden, LWP is also
    recomputed here (exactly like calculate_leave_balance_for_period's STEP
    7) so a Comp Off adjustment can raise or lower an auto-derived LWP too."""
    lb_id = request.POST.get('lb_id')
    compoff_raw = request.POST.get('compoff_value', '0')

    try:
        lb = LeaveBalance.objects.select_related('employee__company').get(id=lb_id)

        company_filter = get_company_filter(request.user)
        if company_filter and lb.employee.company_id != company_filter.id:
            return JsonResponse({'success': False, 'message': 'Permission denied.'}, status=403)

        locking_run = get_locking_run_for_period(
            lb.employee.company, lb.period_from_date, lb.period_to_date
        )
        if locking_run:
            return lock_response(locking_run, action="override Comp Off")

        new_compoff = Decimal(str(compoff_raw))
        if new_compoff < 0:
            return JsonResponse({'success': False, 'message': 'Comp Off cannot be negative.'}, status=400)

        monthly_credit = lb.closing_balance - lb.leave_balance

        try:
            payroll = PayrollSettings.objects.get(company=lb.employee.company)
            max_cap = Decimal(str(payroll.max_leave_balance))
            affect_lwp = getattr(payroll, 'late_marks_affect_lwp', True)
        except PayrollSettings.DoesNotExist:
            max_cap = Decimal('30')
            affect_lwp = True

        if affect_lwp:
            late_days = Decimal(str((lb.late - 5) // 3)) if lb.late > 5 else Decimal('0')
        else:
            late_days = Decimal('0')

        if lb.lwp_overridden:
            leave_without_pay = lb.leave_without_pay
            leave_balance = max(Decimal('0.00'), lb.opening_balance + new_compoff - lb.leave_taken - late_days - leave_without_pay)
        else:
            balance_before_credit = lb.opening_balance + new_compoff - lb.leave_taken - late_days
            if balance_before_credit < 0:
                leave_without_pay = abs(balance_before_credit)
                leave_balance = Decimal('0.00')
            else:
                leave_without_pay = Decimal('0.00')
                leave_balance = balance_before_credit

        closing_balance = leave_balance + monthly_credit
        final_leave_balance = min(closing_balance, max_cap)

        lb.compoff = new_compoff
        lb.leave_without_pay = leave_without_pay
        lb.leave_balance = leave_balance
        lb.closing_balance = closing_balance
        lb.final_leave_balance = final_leave_balance
        lb.compoff_overridden = True
        lb.save(update_fields=[
            'compoff', 'leave_without_pay', 'leave_balance', 'closing_balance',
            'final_leave_balance', 'compoff_overridden',
        ])
        _carry_override_forward(lb)

        return JsonResponse({
            'success': True,
            'compoff': f'{new_compoff:.2f}',
            'lwp': f'{leave_without_pay:.2f}',
            'leave_balance': f'{leave_balance:.2f}',
            'closing_balance': f'{closing_balance:.2f}',
            'final_leave_balance': f'{final_leave_balance:.2f}',
        })

    except LeaveBalance.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'Record not found.'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)


@login_required
def recalc_all_employees(request):
    """Recalculate for all employees"""
    if not (request.user.is_staff or user_has_global_access(request.user)):
        messages.error(request, "Permission denied.")
        return redirect("leave_balance")

    user_company = get_user_company(request.user)

    if not user_company:
        messages.error(request, "No company.")
        return redirect("leave_balance")
    
    try:
        payroll_settings = PayrollSettings.objects.get(company=user_company)
        count = generate_leave_balances_for_all_periods(user_company, payroll_settings)
        messages.success(request, f"✓ Generated leave balances for {count} combinations.")
    except PayrollSettings.DoesNotExist:
        messages.error(request, "Payroll settings not found.")
    except Exception as e:
        messages.error(request, f"Error: {str(e)}")
    
    return redirect("leave_balance")



        

@login_required
@feature_required("leave_management", action="edit")
def update_leave_credit_policy(request):
    """Handle policy updates from the HR UI (AJAX or form submit)."""
    if request.method == "POST":
        company = getattr(request.user, "company", None)
        if not company:
            return JsonResponse({"status": "error", "message": "No company found for user."})

        policy, _ = LeaveCreditPolicy.objects.get_or_create(company=company)

        policy.credit_1_limit = int(request.POST.get("credit_1_limit", 15))
        policy.credit_2_limit = int(request.POST.get("credit_2_limit", 25))
        policy.credit_low = Decimal(request.POST.get("credit_low", 0))
        policy.credit_mid = Decimal(request.POST.get("credit_mid", 1))
        policy.credit_high = Decimal(request.POST.get("credit_high", 2))
        policy.save()

        return JsonResponse({
            "status": "success",
            "message": "Leave Credit Policy updated successfully!"
        })

    return JsonResponse({"status": "error", "message": "Invalid request."})


# def recalc_leave_balances_view(request):
#     recalculate_all_leave_balances()
#     messages.success(request, "Leave balances recalculated successfully!")
#     return redirect("leave_balance")






# Which permission lets someone raise a request on another employee's
# behalf. Raising one for yourself needs no grant at all.
_RAISE_FOR_OTHERS = {
    "leave_management": "create",
    "attendance_corrections": "create",
    "comp_off": "edit",          # comp_off:create is the Excel import
}


def _can_raise_for_others(user, feature_key):
    """May `user` raise a leave / comp-off / attendance-correction request
    for someone other than themselves? A separate, tickable right on Roles
    & Permissions (HR doesn't have it unless an admin ticks it)."""
    return user.is_superuser or user.is_staff or has_feature_permission(user, feature_key, _RAISE_FOR_OTHERS[feature_key])


def _can_see_all_leave_applications(user):
    """The Leave Apply list shows everyone's applications to people who
    manage leave, and only your own otherwise."""
    return (user.is_superuser or user.is_staff or has_feature_permission(user, "leave_management", "edit")
            or has_feature_permission(user, "leave_management", "approve"))


@login_required
def leave_apply_view(request):
    for_others = _can_raise_for_others(request.user, "leave_management")
    own_employee = getattr(request.user, "employee_profile", None)

    leaves = LeaveApplication.objects.select_related("employee").order_by("-id")
    show_applicants = for_others or _can_see_all_leave_applications(request.user)
    if not show_applicants:
        # Your own applications only -- this list used to show everyone's.
        leaves = leaves.filter(employee=own_employee) if own_employee else leaves.none()

    # ================== Filters ==================
    status = request.GET.get("status")
    search = request.GET.get("search", "").strip()

    if status and status != "All":
        leaves = leaves.filter(status=status)

    if search:
        # One box, three things people type into it: a name, an employee code
        # or a leave type. A multi-word term is a name, so each word has to
        # land somewhere in it -- "john doe" used to find nobody.
        words = search.split()
        type_codes = [code for code, label in LeaveApplication.LEAVE_TYPES if search.casefold() in label.casefold()]
        if len(words) == 1:
            leaves = leaves.filter(
                Q(employee__first_name__icontains=search) |
                Q(employee__middle_name__icontains=search) |
                Q(employee__last_name__icontains=search) |
                Q(employee__employee_code__icontains=search) |
                Q(leave_type__icontains=search) | Q(leave_type__in=type_codes)
            )
        else:
            leaves = apply_employee_search(leaves, search) | leaves.filter(leave_type__in=type_codes)

    # Pagination
    paginator = Paginator(leaves, 8)  # 8 rows per page
    page = request.GET.get("page")
    leaves = paginator.get_page(page)

    # ================== POST Submit ==================
    def _leave_form(*args):
        form = LeaveApplicationForm(*args)
        if not for_others:
            # The applicant is always you; a posted employee id is ignored.
            del form.fields["employee"]
            form.instance.employee = own_employee
            if own_employee:
                form.fields["work_handover_to"].queryset = (
                    form.fields["work_handover_to"].queryset
                    .filter(department__iexact=(own_employee.department or "").strip())
                    .exclude(pk=own_employee.pk)
                )
            # A handover is mandatory whenever there is another active
            # employee available to receive it. A one-person installation
            # has no valid recipient, so retain the legacy ability to apply
            # leave there and let the request proceed without one.
            form.fields["work_handover_to"].required = form.fields["work_handover_to"].queryset.exists()
        return form

    if request.method == "POST":
        if not for_others and own_employee is None:
            messages.error(request, "Your login isn't linked to an employee record, so you can't apply for leave.")
            return redirect("leave_apply")
        form = _leave_form(request.POST)
        if form.is_valid():
            leave_obj = form.save(commit=False)
            # Block applying for leave that overlaps a finalized payroll period
            locking_run = get_locking_run_for_period(
                leave_obj.employee.company, leave_obj.start_date, leave_obj.end_date
            )
            if locking_run:
                form.add_error(
                    None,
                    f"Cannot apply for leave: {leave_obj.start_date:%d %b %Y}–{leave_obj.end_date:%d %b %Y} "
                    f"overlaps the finalized payroll run "
                    f"({locking_run.start_date:%d %b %Y}–{locking_run.end_date:%d %b %Y}).",
                )
            else:
                # Only working days are leave: weekly offs and holidays in the
                # range don't count, and a range that is nothing but those
                # isn't a leave at all.
                working_days = leave_obj.total_days()
                if working_days == 0:
                    messages.error(
                        request,
                        f"{leave_obj.start_date:%d %b %Y}–{leave_obj.end_date:%d %b %Y} has no working days "
                        f"(only weekly offs or holidays), so there is nothing to apply leave for.",
                    )
                    return redirect("leave_apply")
                leave_obj.save()
                skipped = leave_obj.calendar_days() - working_days
                note = f" ({skipped} weekly off / holiday day(s) in the range not counted)" if skipped else ""
                messages.success(request, f"Leave applied for {working_days} working day(s){note}.")
                return redirect("leave_apply")
        messages.error(request,"Please fix the errors.")
    else:
        form = _leave_form()

    balance_periods = []
    holidays = []
    if own_employee:
        today = timezone.localdate()
        next_month = today.replace(day=1) + relativedelta(months=1)
        balance_periods = list(
            LeaveBalance.objects.filter(
                Q(period_to_date__lt=next_month)
                | Q(period_to_date__isnull=True, period_from_date__lt=next_month)
                | Q(period_to_date__isnull=True, period_from_date__isnull=True),
                employee=own_employee,
            ).order_by(F("period_to_date").desc(nulls_last=True), "-pk")
        )
        visible = leave_periods_visible_to(request.user, own_employee.company, [
            {"from_date": b.period_from_date, "to_date": b.period_to_date, "balance": b}
            for b in balance_periods if b.period_from_date and b.period_to_date
        ])
        balance_periods = [p["balance"] for p in visible]
        holidays = _upcoming_employee_holidays(own_employee, today)

    return render(request,"leave_balance/leave_apply.html",{
        "balance": next(iter(balance_periods), None), "balance_periods": balance_periods,
        "holidays": holidays, "show_applicants": show_applicants,
        "form":form,
        "leaves":leaves,
        "status":status,
        "status_choices": ("Pending", "Approved", "Rejected"),
        "search":search,
        "applying_for_self": not for_others,
        "own_employee": own_employee,
    })


def _respond_leave_handover(request, leave_id, decision):
    """Accept or decline a work handover named on someone's leave.

    Not a route itself -- accept_leave_handover and decline_leave_handover
    below are, and they carry the decorators. Two URLs rather than one taking
    the decision as a parameter, so a template can post to a plain action with
    no hidden field and the two can never be confused in a log.

    No `status` filter on the lookup any more: the handover is answered while
    the leave is still Pending, which is the point -- the approver needs to
    know whether cover is in place before they decide, and the colleague
    should not learn they are covering only after the fact. See
    website/services/handover.py.
    """
    from .services.handover import HandoverError, respond

    employee = getattr(request.user, "employee_profile", None)
    if employee is None:
        raise PermissionDenied
    leave = get_object_or_404(
        LeaveApplication.objects.select_related("employee"),
        pk=leave_id, work_handover_to=employee,
    )
    try:
        respond(leave, decision, request.user)
    except HandoverError as exc:
        messages.info(request, str(exc))
        return redirect("employee-dashboard")

    if decision == "accept":
        messages.success(request, f"You accepted the work handover for {leave.employee}.")
    else:
        messages.success(
            request,
            f"You declined the work handover for {leave.employee}. "
            f"Their approver can see this and will still decide the leave.",
        )
    return redirect("employee-dashboard")


@login_required
@require_POST
def accept_leave_handover(request, leave_id):
    return _respond_leave_handover(request, leave_id, "accept")


@login_required
@require_POST
def decline_leave_handover(request, leave_id):
    return _respond_leave_handover(request, leave_id, "decline")


def _approve_leave_item(leave, actor=None, remark=""):
    """Approve a single LeaveApplication. Returns an error message string on
    failure (e.g. payroll lock, not this approver's reportee), or None on
    success."""
    if actor is not None and not can_approve_for_employee(actor, leave.employee, "leave_management"):
        return "You aren't authorised to approve this employee's request."

    locking_run = get_locking_run_for_period(
        leave.employee.company, leave.start_date, leave.end_date
    )
    if locking_run:
        return _lock_message(locking_run, action="approve this leave")

    leave.status = "Approved"
    leave.save()

    log_audit(actor, AuditLog.Action.LEAVE_APPROVED, leave,
               changes={"remark": {"old": None, "new": remark}} if remark else None,
               summary=f"Approved leave for {leave.employee} ({leave.start_date} - {leave.end_date})")
    from .services.push_notifications import send_request_status_notification
    send_request_status_notification(leave.employee, category="leave", request_label="leave", status="Approved", remark=remark, url="/my-dashboard/requests/leave/")
    return None


@login_required
@approval_required("leave_management")
@require_POST
def approve_leave(request, leave_id):
    try:
        leave = LeaveApplication.objects.get(id=leave_id)
    except LeaveApplication.DoesNotExist:
        return JsonResponse({"message": "Leave not found"}, status=404)

    error = _approve_leave_item(leave, actor=request.user, remark=request.POST.get("remark", "").strip())
    if error:
        return JsonResponse({"success": False, "error": error}, status=400)
    return JsonResponse({"message": "Leave Approved Successfully!"})


@login_required
@approval_required("leave_management")
@require_POST
def bulk_approve_leave(request):
    ids = _extract_bulk_ids(request)
    approved, failed = [], []
    for leave_id in ids:
        try:
            leave = LeaveApplication.objects.get(id=leave_id)
        except LeaveApplication.DoesNotExist:
            failed.append({"id": leave_id, "error": "Leave not found."})
            continue
        error = _approve_leave_item(leave, actor=request.user)
        if error:
            failed.append({"id": leave_id, "error": error})
        else:
            approved.append(leave_id)
    return JsonResponse({"success": True, "approved": approved, "failed": failed})


@login_required
@approval_required("leave_management")
@require_POST
def reject_leave(request, leave_id):
    try:
        data = json.loads(request.body) if request.content_type == "application/json" else request.POST
        reason = data.get("reason") or data.get("remark")

        if not reason:
            return JsonResponse({"message": "Reason required"}, status=400)

        leave = LeaveApplication.objects.get(id=leave_id)
        if not can_approve_for_employee(request.user, leave.employee, "leave_management"):
            return JsonResponse({"message": "You aren't authorised to reject this employee's request."}, status=403)
        leave.status = "Rejected"
        leave.rejection_reason = reason
        leave.save(update_fields=["status", "rejection_reason"])

        log_audit(request.user, AuditLog.Action.LEAVE_REJECTED, leave,
                   summary=f"Rejected leave for {leave.employee} ({leave.start_date} - {leave.end_date})")
        from .services.push_notifications import send_request_status_notification
        send_request_status_notification(leave.employee, category="leave", request_label="leave", status="Rejected", remark=reason, url="/my-dashboard/requests/leave/")

        return JsonResponse({"message": "Leave Rejected Successfully!"})
    except:
        return JsonResponse({"message": "Error while rejecting"}, status=404)


@login_required
@feature_required("leave_management", action="edit")
def leave_credit_policy_view(request):
    if user_has_global_access(request.user):
        return redirect('company-settings-hub')

    company = get_user_company(request.user)
    if not company:
        messages.error(request, "No company linked to your account.")
        return redirect('admin-dashboard')

    policy, created = LeaveCreditPolicy.objects.get_or_create(company=company)

    if request.method == "POST":
        form = LeaveCreditPolicyForm(request.POST, instance=policy)
        if form.is_valid():
            form.save()
            messages.success(request, "Leave Credit Policy updated successfully!")
            return redirect("admin-dashboard")
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = LeaveCreditPolicyForm(instance=policy)

    return render(request, "leave_policy/leave_credit_policy.html", {
        "form": form,
        "company": company
    })


# def leave_balance_view(request):
#     month_filter = request.GET.get("month")

#     if month_filter:
#         # If a month is selected, load history for that month
#         leave_balances = LeaveBalanceHistory.objects.select_related("employee").filter(month=month_filter)
#     else:
#         # Default: show current month live balances
#         leave_balances = LeaveBalance.objects.select_related("employee").all()

#     # List of all months available for dropdown
#     months = LeaveBalanceHistory.objects.values_list("month", flat=True).distinct()

#     return render(request, "leave_balance/leave_balance2.html", {
#         "leave_balances": leave_balances,
#         "months": months,
#         "selected_month": month_filter or "Current Month"
#     })



@login_required
def employee_compoff_details(request, employee_id):
    """Return comp-off details for a given employee (for modal)."""
    today = date.today()
    employee_obj = get_object_or_404(Employee, pk=employee_id)
    if not can_access_employee_record(request.user, employee_obj, "leave_management", "view"):
        raise PermissionDenied
    payroll_settings = PayrollSettings.objects.filter(company=employee_obj.company).first()
    if payroll_settings:
        from_date, to_date = payroll_settings.get_payroll_period()
    else:
        from_date = today.replace(day=1)
        to_date = (today.replace(day=1) + relativedelta(months=1)) - timedelta(days=1)

    compoffs = CompOffRequest.objects.filter(
        employee_id=employee_id,
        status="Approved",
        from_date__gte=from_date,
        to_date__lte=to_date
    )

    total_days = Decimal("0.00")  # Initialize total counter

    # Use the stored count (not a recompute from dates) so a half-day
    # request contributes 0.5, not a full day.
    for c in compoffs:
        c.days = c.count or Decimal("0.00")
        total_days += c.days

    html = render_to_string(
        "leave_balance/_compoff_modal_table.html", 
        {
            "compoffs": compoffs, 
            "total_compoff_days": total_days # Pass the total
        }
    )
    # The JsonResponse is usually for the modal itself, not the main page number.
    # It seems your issue is with the number on the *main* page.
    # If the main page number needs to be updated after this call, you'll need to modify the JS.
    return JsonResponse({"html": html, "total_days": total_days})


# @csrf_exempt
# def submit_comp_off_request(request):
#     if request.method == "POST":
#         data = json.loads(request.body)
#         employee_id = data.get("employee_id")
#         from_date = data.get("from_date")
#         to_date = data.get("to_date")
#         reason = data.get("reason")

#         employee = Employee.objects.get(id=employee_id)
#         comp_off = CompOff.objects.create(
#             employee=employee, 
#             from_date=from_date, 
#             to_date=to_date, 
#             reason=reason
#         )
#         return JsonResponse({"message": "Comp-Off request submitted successfully!"})
#     return JsonResponse({"error": "Invalid request"}, status=400)




from datetime import datetime



@login_required
def submit_comp_off_request(request):
    if request.method == "POST":
        try:
            employee_id = request.POST.get("employee_id")
            from_date = request.POST.get("from_date")
            to_date = request.POST.get("to_date")
            reason = request.POST.get("reason")
            half_day = request.POST.get("half_day") in ("on", "true", "1", "yes")

            if not all([employee_id, from_date, to_date, reason]):
                return JsonResponse({"message": "Missing required fields"}, status=400)

            # Convert to date objects
            from_date_obj = datetime.strptime(from_date, "%Y-%m-%d").date()
            to_date_obj = datetime.strptime(to_date, "%Y-%m-%d").date()
            start = request.POST.get("start_time")
            end = request.POST.get("end_time")
            if bool(start) != bool(end):
                return JsonResponse({"message": "Enter both start and end times."}, status=400)
            start_time = datetime.strptime(start, "%H:%M").time() if start else None
            end_time = datetime.strptime(end, "%H:%M").time() if end else None
            if to_date_obj < from_date_obj or (start and to_date_obj == from_date_obj and end_time <= start_time):
                return JsonResponse({"message": "End date and time must be after start date and time."}, status=400)

            if half_day and from_date_obj != to_date_obj:
                return JsonResponse({"message": "Half Day only applies to a single day — From Date and To Date must match."}, status=400)

            employee = Employee.objects.get(id=employee_id)
            own = getattr(request.user, "employee_profile", None)
            raising_for_others = _can_raise_for_others(request.user, "comp_off")
            if not raising_for_others and (own is None or own.pk != employee.pk):
                return JsonResponse({"message": "You can only raise a comp-off request for yourself."}, status=403)

            # Block raising a comp-off whose date range falls in a finalized payroll period
            locking_run = get_locking_run_for_period(employee.company, from_date_obj, to_date_obj)
            if locking_run:
                return lock_response(locking_run, action="raise a comp-off request")

            # The deadline runs from the LAST day worked, not the first: the
            # work finished then, so a stretch of overtime ending on the 6th
            # gets its full window from the 6th rather than losing days to
            # when it started. HR raising on somebody's behalf is exempt.
            if not raising_for_others:
                from .services.request_window import window_error
                closed = window_error(employee.company, to_date_obj,
                                      action="raise a comp-off request")
                if closed:
                    return JsonResponse({"message": closed, "window_closed": True}, status=400)

            uploaded_files = request.FILES.getlist("attachments")
            if any(uploaded.size > 10 * 1024 * 1024 for uploaded in uploaded_files):
                return JsonResponse({"message": "Each attachment must be 10 MB or smaller."}, status=400)

            comp_off = CompOffRequest.objects.create(
                employee=employee,
                from_date=from_date_obj,
                to_date=to_date_obj,
                start_time=start_time,
                end_time=end_time,
                reason=reason,
                is_half_day=half_day,
            )
            for uploaded in uploaded_files:
                CompOffRequestAttachment.objects.create(
                    request=comp_off, file=uploaded, original_name=uploaded.name[:255], uploaded_by=request.user,
                )

            return JsonResponse({"message": "Comp-Off request submitted successfully!"})

        except Exception as e:
            return JsonResponse({"message": f"Error: {str(e)}"}, status=400)
    return JsonResponse({"message": "Invalid request"}, status=400)


@login_required
@require_http_methods(["POST"])
def submit_compoff_clarification(request, compoff_id):
    compoff = get_object_or_404(CompOffRequest, pk=compoff_id)
    employee = getattr(request.user, "employee_profile", None)
    if employee is None or compoff.employee_id != employee.pk:
        raise PermissionDenied
    if compoff.status != "Pending" or compoff.verification_status != "returned":
        return JsonResponse({"message": "This request is not awaiting clarification."}, status=400)
    note = (request.POST.get("clarification_note") or "").strip()
    files = request.FILES.getlist("attachments")
    if not note and not files:
        return JsonResponse({"message": "Add a clarification or at least one attachment."}, status=400)
    if any(file.size > 10 * 1024 * 1024 for file in files):
        return JsonResponse({"message": "Each attachment must be 10 MB or smaller."}, status=400)
    compoff.clarification_note = note
    compoff.clarification_submitted_at = now()
    compoff.verification_status = "pending"
    compoff.verified_by = None
    compoff.verified_at = None
    compoff.save(update_fields=["clarification_note", "clarification_submitted_at", "verification_status", "verified_by", "verified_at"])
    for uploaded in files:
        CompOffRequestAttachment.objects.create(
            request=compoff, file=uploaded, original_name=uploaded.name[:255], kind="clarification", uploaded_by=request.user,
        )
    return JsonResponse({"message": "Clarification submitted for verification."})


@login_required
def download_compoff_attachment(request, attachment_id):
    attachment = get_object_or_404(CompOffRequestAttachment.objects.select_related("request__employee"), pk=attachment_id)
    record = attachment.request
    employee = getattr(request.user, "employee_profile", None)
    allowed = employee and employee.pk == record.employee_id
    if not allowed:
        from .services.compoff_verification import verification_requests
        allowed = verification_requests(request.user).filter(pk=record.pk).exists() or request.user.is_staff or request.user.is_superuser
    if not allowed:
        raise PermissionDenied
    response = FileResponse(attachment.file.open("rb"), content_type="application/octet-stream")
    response["Content-Disposition"] = f'attachment; filename="{attachment.original_name or attachment.file.name.rsplit("/", 1)[-1]}"'
    return response


@login_required
@feature_required("comp_off", action="create")
def download_compoff_import_template(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Comp-Off"

    headers = [
        "Employee Code*",
        "From Date (YYYY-MM-DD)*",
        "To Date (YYYY-MM-DD)*",
        "Half Day (yes/no)",
        "Reason*",
    ]

    from openpyxl.styles import Font, PatternFill
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1F4E79")

    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        ws.column_dimensions[cell.column_letter].width = max(len(header) + 4, 24)

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = 'attachment; filename="compoff_import_template.xlsx"'
    wb.save(response)
    return response


@login_required
@feature_required("comp_off", action="create")
def import_compoff_excel(request):
    if request.method != "POST":
        return JsonResponse({"success": False, "error": "POST required"}, status=405)

    uploaded_file = request.FILES.get("compoff_file")
    if not uploaded_file:
        return JsonResponse({"success": False, "error": "No file uploaded."})

    try:
        df = pd.read_excel(io.BytesIO(uploaded_file.read()), dtype=str)
    except Exception as e:
        return JsonResponse({"success": False, "error": f"Cannot read file: {e}"})

    df.columns = df.columns.str.strip()

    created_count = 0
    duplicate_count = 0
    skipped_count = 0
    errors = []

    for row_idx, row in df.iterrows():
        row_num = row_idx + 2
        row_errors = []

        def get(col):
            return str(row.get(col, "")).strip()

        emp_code = get("Employee Code*")
        if not emp_code or emp_code in ("nan", ""):
            row_errors.append("Employee Code: required")

        reason = get("Reason*")
        if not reason or reason in ("nan", ""):
            row_errors.append("Reason: required")

        from_date_obj = None
        from_raw = get("From Date (YYYY-MM-DD)*")
        if not from_raw or from_raw in ("nan", ""):
            row_errors.append("From Date: required")
        else:
            try:
                from_date_obj = pd.to_datetime(from_raw).date()
            except Exception:
                row_errors.append("From Date: invalid date format")

        to_date_obj = None
        to_raw = get("To Date (YYYY-MM-DD)*")
        if not to_raw or to_raw in ("nan", ""):
            row_errors.append("To Date: required")
        else:
            try:
                to_date_obj = pd.to_datetime(to_raw).date()
            except Exception:
                row_errors.append("To Date: invalid date format")

        if from_date_obj and to_date_obj and to_date_obj < from_date_obj:
            row_errors.append("To Date: cannot be before From Date")

        half_day = get("Half Day (yes/no)").lower() == "yes"
        if half_day and from_date_obj and to_date_obj and from_date_obj != to_date_obj:
            row_errors.append("Half Day: only valid when From Date and To Date are the same")

        if row_errors:
            errors.append({"row": row_num, "errors": row_errors})
            skipped_count += 1
            continue

        try:
            employee = Employee.objects.get(employee_code=emp_code)
        except Employee.DoesNotExist:
            errors.append({"row": row_num, "errors": [f"Employee '{emp_code}' not found"]})
            skipped_count += 1
            continue

        # Same employee + same date range already raised (any status) --
        # skip rather than raise a second, identical request.
        if CompOffRequest.objects.filter(
            employee=employee, from_date=from_date_obj, to_date=to_date_obj
        ).exists():
            duplicate_count += 1
            continue

        locking_run = get_locking_run_for_period(employee.company, from_date_obj, to_date_obj)
        if locking_run:
            errors.append({"row": row_num, "errors": [_lock_message(locking_run, action="raise a comp-off request")]})
            skipped_count += 1
            continue

        try:
            CompOffRequest.objects.create(
                employee=employee,
                from_date=from_date_obj,
                to_date=to_date_obj,
                reason=reason,
                is_half_day=half_day,
            )
            created_count += 1
        except Exception as e:
            errors.append({"row": row_num, "errors": [str(e)]})
            skipped_count += 1

    return JsonResponse({
        "success": True,
        "created": created_count,
        "duplicates": duplicate_count,
        "skipped": skipped_count,
        "errors": errors,
    })






# def create_salary(request):
#     """A view to create a new SalaryMaster record with calculations in the view."""
#     if request.method == 'POST':
#         # 1. Parse form data (from request.POST)
#         employee_id = request.POST.get('employee')
#         pf_deducted = request.POST.get('pf_deducted') == 'on'  # checkbox
#         gratuity_applicable = request.POST.get('gratuity_applicable') == 'on'
#         esic_applicable = request.POST.get('esic_applicable') == 'on'

#         # Convert numeric inputs to Decimal safely
#         gross_ctc_pm = Decimal(request.POST.get('gross_ctc_pm') or '0')
#         basic_pm = Decimal(request.POST.get('basic_pm') or '0')
#         hra_pm = Decimal(request.POST.get('hra_pm') or '0')
#         guaranteed_cash_pm = Decimal(request.POST.get('guaranteed_cash_pm') or '0')

#         # 2. Perform calculations
#         # -- PF (Employer Contribution) --
#         # If PF is deducted: minimum of 1800 or 12% of basic
#         if pf_deducted:
#             pf_er_cont_pm = min(Decimal('1800'), basic_pm * Decimal('0.12'))
#         else:
#             pf_er_cont_pm = Decimal('0')

#         # -- Gratuity --
#         # 4.81% of Basic if applicable
#         gratuity_pm = Decimal('0')
#         if gratuity_applicable:
#             gratuity_pm = basic_pm * Decimal('0.0481')

#         # -- ESIC (Employer) --
#         # If guaranteed_cash <= 21000, 3.75% of guaranteed_cash
#         esic_er_cont_pm = Decimal('0')
#         if esic_applicable and guaranteed_cash_pm <= Decimal('21000'):
#             esic_er_cont_pm = guaranteed_cash_pm * Decimal('0.0375')

#         # -- ESIC (Employee) --
#         # If guaranteed_cash <= 21000, 0.25% (example from your sheet)
#         esic_ee_cont_pm = Decimal('0')
#         if esic_applicable and guaranteed_cash_pm <= Decimal('21000'):
#             esic_ee_cont_pm = guaranteed_cash_pm * Decimal('0.0025')

#         # -- Profession Tax (example logic) --
#         profession_tax_pm = Decimal('0')
#         if guaranteed_cash_pm > Decimal('10000'):
#             profession_tax_pm = Decimal('200')  # example threshold

#         # -- Net Salary PM --
#         # net_salary_pm = guaranteed_cash_pm - (PF(EE) + ESIC(EE) + profession tax)
#         # Suppose PF(EE) = same as PF(ER) or 12%? You can define your logic:
#         pf_ee_cont_pm = min(Decimal('1800'), basic_pm * Decimal('0.12')) if pf_deducted else Decimal('0')
#         net_salary_pm = guaranteed_cash_pm - (pf_ee_cont_pm + esic_ee_cont_pm + profession_tax_pm)

#         # 3. Create the SalaryMaster object
#         salary = SalaryMaster(
#             employee_id=employee_id,
#             pf_deducted=pf_deducted,
#             gratuity_applicable=gratuity_applicable,
#             esic_applicable=esic_applicable,

#             gross_ctc_pm=gross_ctc_pm,
#             gross_ctc_pa=gross_ctc_pm * Decimal('12'),
#             basic_pm=basic_pm,
#             basic_pa=basic_pm * Decimal('12'),
#             hra_pm=hra_pm,
#             hra_pa=hra_pm * Decimal('12'),
#             guaranteed_cash_pm=guaranteed_cash_pm,
#             guaranteed_cash_pa=guaranteed_cash_pm * Decimal('12'),

#             pf_er_cont_pm=pf_er_cont_pm,
#             pf_er_cont_pa=pf_er_cont_pm * Decimal('12'),
#             esic_er_cont_pm=esic_er_cont_pm,
#             esic_er_cont_pa=esic_er_cont_pm * Decimal('12'),
#             pf_ee_cont_pm=pf_ee_cont_pm,
#             pf_ee_cont_pa=pf_ee_cont_pm * Decimal('12'),
#             esic_ee_cont_pm=esic_ee_cont_pm,
#             esic_ee_cont_pa=esic_ee_cont_pm * Decimal('12'),
#             profession_tax_pm=profession_tax_pm,
#             profession_tax_pa=profession_tax_pm * Decimal('12'),

#             net_salary_pm=net_salary_pm,
#             net_salary_pa=net_salary_pm * Decimal('12'),
#         )
#         salary.save()

#         messages.success(request, f"Salary created for employee {salary.employee}!")
#         # return redirect('salary_list')  # or wherever you want

#     # If GET request, render a form
#     employees = Employee.objects.all()
#     context = {
#         'employees': employees
#     }
#     return render(request, 'salary/create_salary.html', context)

from django.conf import settings
from decimal import Decimal

# def create_salary(request):
#     if request.method == "POST":
#         employee_id = request.POST.get('employee')
#         employee = Employee.objects.get(pk=employee_id) if employee_id else None

#         # ✅ These come as 'yes'/'no' strings
#         pf_deducted = request.POST.get('pf_deducted', '').lower() == 'yes'
#         gratuity_applicable = request.POST.get('gratuity_applicable', '').lower() == 'yes'
#         esic_applicable = request.POST.get('esic_applicable', '').lower() == 'yes'

#         def get_decimal(field_name):
#             try:
#                 return Decimal(request.POST.get(field_name, '0') or '0')
#             except:
#                 return Decimal('0')

#         # ✅ Match the actual POST keys
#         gross_ctc_pm = get_decimal('gross_ctc_pm')
#         basic_pm = get_decimal('basic_pm')
#         hra_pm = get_decimal('hra_pm')
#         stat_bonus_pm = get_decimal('stat_bonus_pm')
#         allowance1_pm = get_decimal('allowance1_pm')
#         allowance2_pm = get_decimal('allowance2_pm')
#         special_allowance_pm = get_decimal('sp_allowance_pm')
#         guaranteed_cash_pm = get_decimal('guaranteed_cash_pm')
#         prof_tax_pm = get_decimal('profession_tax_pm')

#         pf_er_cont_pm = get_decimal('pf_er_cont_pm')
#         pf_ee_cont_pm = get_decimal('pf_ee_cont_pm')
#         esic_er_cont_pm = get_decimal('esic_er_cont_pm')
#         esic_ee_cont_pm = get_decimal('esic_ee_cont_pm')
#         gratuity_pm = get_decimal('gratuity_pm')
#         net_salary_pm = get_decimal('net_salary_pm')
#         cost_to_company_pm = get_decimal('ctc_pm')

#         instance = SalaryMaster(
#             employee=employee,
#             pf_deducted=pf_deducted,
#             gratuity_applicable=gratuity_applicable,
#             esic_applicable=esic_applicable,
#             gross_ctc_pm=gross_ctc_pm,
#             gross_ctc_pa=gross_ctc_pm * 12,
#             basic_pm=basic_pm,
#             basic_pa=basic_pm * 12,
#             hra_pm=hra_pm,
#             hra_pa=hra_pm * 12,
#             stat_bonus_pm=stat_bonus_pm,
#             stat_bonus_pa=stat_bonus_pm * 12,
#             sp_allowance_pm=special_allowance_pm,
#             sp_allowance_pa=special_allowance_pm * 12,
#             allowance1_pm=allowance1_pm,
#             allowance1_pa=allowance1_pm * 12,
#             allowance2_pm=allowance2_pm,
#             allowance2_pa=allowance2_pm * 12,
#             guaranteed_cash_pm=guaranteed_cash_pm,
#             guaranteed_cash_pa=guaranteed_cash_pm * 12,
#             gratuity_pm=gratuity_pm,
#             gratuity_pa=gratuity_pm * 12,
#             ctc_pm=cost_to_company_pm,
#             ctc_pa=cost_to_company_pm * 12,
#             pf_er_cont_pm=pf_er_cont_pm,
#             pf_er_cont_pa=pf_er_cont_pm * 12,
#             pf_ee_cont_pm=pf_ee_cont_pm,
#             pf_ee_cont_pa=pf_ee_cont_pm * 12,
#             esic_er_cont_pm=esic_er_cont_pm,
#             esic_er_cont_pa=esic_er_cont_pm * 12,
#             esic_ee_cont_pm=esic_ee_cont_pm,
#             esic_ee_cont_pa=esic_ee_cont_pm * 12,
#             profession_tax_pm=prof_tax_pm,
#             profession_tax_pa=prof_tax_pm * 12,
#             net_salary_pm=net_salary_pm,
#             net_salary_pa=net_salary_pm * 12,
#         )
#         instance.save()

#         return redirect('create-salary')

#     employees = Employee.objects.all()
#     salary = SalaryMaster.objects.all()
#     return render(request, 'salary/create_salary4.html', {'employees': employees, 'salary': salary})

def extract_decimal(request, key):
    """Safe decimal extraction helper. Salary structure amounts are rounded
    to the nearest whole rupee (business decision), so this rounds
    regardless of what the frontend actually submitted -- covers a stray
    decimal from manual typing or a direct API call, not just the JS-rounded
    happy path."""
    try:
        return Decimal(request.POST.get(key, "0") or "0").quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except:
        return Decimal("0")


@login_required
@create_or_edit_required(
    "salary_structure",
    # This is the structure form itself, not a read-only list, so opening it
    # needs create rights; a salary_id in the POST means an existing
    # structure is being changed.
    resolve_action=lambda request, *a, **kw: (
        "edit" if (request.method == "POST" and request.POST.get("salary_id")) else "create"
    ),
)
def create_salary(request):
    if request.method == "POST":
        salary_id = request.POST.get("salary_id")
        employee_id = request.POST.get("employee")

        employee = Employee.objects.get(pk=employee_id)

        pf_deducted = request.POST.get("pf_deducted", "").lower() == "yes"
        gratuity_applicable = request.POST.get("gratuity_applicable", "").lower() == "yes"
        esic_applicable = request.POST.get("esic_applicable", "").lower() == "yes"

        data = {
            "gross_ctc_pm": extract_decimal(request, "gross_ctc_pm"),
            "gross_ctc_pa": extract_decimal(request, "gross_ctc_pa"),
            "basic_pm": extract_decimal(request, "basic_pm"),
            "basic_pa": extract_decimal(request, "basic_pa"),
            "hra_pm": extract_decimal(request, "hra_pm"),
            "hra_pa": extract_decimal(request, "hra_pa"),
            "stat_bonus_pm": extract_decimal(request, "stat_bonus_pm"),
            "stat_bonus_pa": extract_decimal(request, "stat_bonus_pa"),
            "allowance1_pm": extract_decimal(request, "allowance1_pm"),
            "allowance1_pa": extract_decimal(request, "allowance1_pa"),
            "allowance2_pm": extract_decimal(request, "allowance2_pm"),
            "allowance2_pa": extract_decimal(request, "allowance2_pa"),
            "sp_allowance_pm": extract_decimal(request, "sp_allowance_pm"),
            "sp_allowance_pa": extract_decimal(request, "sp_allowance_pa"),
            "guaranteed_cash_pm": extract_decimal(request, "guaranteed_cash_pm"),
            "guaranteed_cash_pa": extract_decimal(request, "guaranteed_cash_pa"),
            "profession_tax_pm": extract_decimal(request, "profession_tax_pm"),
            "profession_tax_pa": extract_decimal(request, "profession_tax_pa"),
            "pf_er_cont_pm": extract_decimal(request, "pf_er_cont_pm"),
            "pf_er_cont_pa": extract_decimal(request, "pf_er_cont_pa"),
            "pf_ee_cont_pm": extract_decimal(request, "pf_ee_cont_pm"),
            "pf_ee_cont_pa": extract_decimal(request, "pf_ee_cont_pa"),
            "esic_er_cont_pm": extract_decimal(request, "esic_er_cont_pm"),
            "esic_er_cont_pa": extract_decimal(request, "esic_er_cont_pa"),
            "esic_ee_cont_pm": extract_decimal(request, "esic_ee_cont_pm"),
            "esic_ee_cont_pa": extract_decimal(request, "esic_ee_cont_pa"),
            "gratuity_pm": extract_decimal(request, "gratuity_pm"),
            "gratuity_pa": extract_decimal(request, "gratuity_pa"),
            "net_salary_pm": extract_decimal(request, "net_salary_pm"),
            "net_salary_pa": extract_decimal(request, "net_salary_pa"),
            "ctc_pm": extract_decimal(request, "ctc_pm"),
            "ctc_pa": extract_decimal(request, "ctc_pa"),
        }

        salary_audit_fields = list(data.keys()) + ["pf_deducted", "gratuity_applicable", "esic_applicable"]

        if salary_id:
            sm = SalaryMaster.objects.get(pk=salary_id)
            sm_before = snapshot(sm, salary_audit_fields)
            message = "Salary updated successfully."
        else:
            sm = SalaryMaster(employee=employee)
            sm_before = None
            message = "Salary created successfully."

        sm.employee = employee
        sm.pf_deducted = pf_deducted
        sm.gratuity_applicable = gratuity_applicable
        sm.esic_applicable = esic_applicable

        for field, value in data.items():  # ✅ simple, no redundant logic
            setattr(sm, field, value)

        sm.save()

        if sm_before is not None:
            log_audit(request.user, AuditLog.Action.SALARY_UPDATED, sm,
                       summary=f"Updated salary structure for {employee}",
                       changes=diff(sm_before, sm, salary_audit_fields))
        else:
            log_audit(request.user, AuditLog.Action.SALARY_CREATED, sm,
                       summary=f"Created salary structure for {employee}")

        messages.success(request, message)
        return redirect("create-salary")

    # GET
    employees = Employee.objects.all()
    salaries = SalaryMaster.objects.all()
    salary_id = request.GET.get("edit")
    salary_obj = SalaryMaster.objects.filter(pk=salary_id).first() if salary_id else None

    missing_only = request.GET.get("missing") == "1" and salary_obj is None
    if missing_only:
        employees = _without_salary_structure(employees.filter(status="Active"))
        company_id = request.GET.get("company")
        if company_id:
            if not company_id.isascii() or not company_id.isdecimal() or len(company_id) > 19:
                raise Http404("Unknown company")
            employees = employees.filter(company_id=int(company_id))
        employees = employees.order_by("first_name", "last_name", "pk")

    return render(request, "salary/create_salary4.html", {
        "employees": employees,
        "salary": salaries,
        "missing_only": missing_only,
        "salary_obj": salary_obj,
        "is_edit": bool(salary_obj),
        # HR drafts new structures but cannot change an existing one, so the
        # Edit affordance has to disappear for them rather than 403 on save.
        "can_edit_salary": (
            request.user.is_superuser or request.user.is_staff
            or has_feature_permission(request.user, "salary_structure", "edit")
        ),
    })


@login_required
@feature_required("salary_structure", action="view")
def salary_master_export_excel(request):
    """Export the Salary Master listing -- previously the page's Export
    button called the shared downloadEmployees() helper (defined once in
    base2.html for the Employee list page) and had no override of its own,
    so it silently downloaded the employee list instead of salary data."""
    salaries = SalaryMaster.objects.select_related("employee").order_by(
        "employee__first_name", "employee__last_name"
    )

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Salary Master"

    headers = [
        "Employee Code", "Employee Name", "Status",
        "Gross CTC (PM)", "Gross CTC (PA)",
        "Basic (PM)", "Basic (PA)",
        "HRA (PM)", "HRA (PA)",
        "Statutory Bonus (PM)", "Statutory Bonus (PA)",
        "Allowance 1 (PM)", "Allowance 1 (PA)",
        "Allowance 2 (PM)", "Allowance 2 (PA)",
        "Special Allowance (PM)", "Special Allowance (PA)",
        "Guaranteed Cash (PM)", "Guaranteed Cash (PA)",
        "Profession Tax (PM)", "Profession Tax (PA)",
        "PF Employer Cont. (PM)", "PF Employer Cont. (PA)",
        "PF Employee Cont. (PM)", "PF Employee Cont. (PA)",
        "ESIC Employer Cont. (PM)", "ESIC Employer Cont. (PA)",
        "ESIC Employee Cont. (PM)", "ESIC Employee Cont. (PA)",
        "Gratuity (PM)", "Gratuity (PA)",
        "Net Salary (PM)", "Net Salary (PA)",
        "CTC (PM)", "CTC (PA)",
        "PF Deducted", "Gratuity Applicable", "ESIC Applicable",
    ]
    ws.append(headers)

    for sm in salaries:
        emp = sm.employee
        ws.append([
            getattr(emp, "employee_code", ""),
            f"{getattr(emp, 'first_name', '') or ''} {getattr(emp, 'last_name', '') or ''}".strip(),
            getattr(emp, "status", ""),
            sm.gross_ctc_pm, sm.gross_ctc_pa,
            sm.basic_pm, sm.basic_pa,
            sm.hra_pm, sm.hra_pa,
            sm.stat_bonus_pm, sm.stat_bonus_pa,
            sm.allowance1_pm, sm.allowance1_pa,
            sm.allowance2_pm, sm.allowance2_pa,
            sm.sp_allowance_pm, sm.sp_allowance_pa,
            sm.guaranteed_cash_pm, sm.guaranteed_cash_pa,
            sm.profession_tax_pm, sm.profession_tax_pa,
            sm.pf_er_cont_pm, sm.pf_er_cont_pa,
            sm.pf_ee_cont_pm, sm.pf_ee_cont_pa,
            sm.esic_er_cont_pm, sm.esic_er_cont_pa,
            sm.esic_ee_cont_pm, sm.esic_ee_cont_pa,
            sm.gratuity_pm, sm.gratuity_pa,
            sm.net_salary_pm, sm.net_salary_pa,
            sm.ctc_pm, sm.ctc_pa,
            "Yes" if sm.pf_deducted else "No",
            "Yes" if sm.gratuity_applicable else "No",
            "Yes" if sm.esic_applicable else "No",
        ])

    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    resp = HttpResponse(f.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="salary_master.xlsx"'
    return resp


# salary detail view

@login_required
@feature_required("salary_structure", action="view")
def salary_details(request, pk):
    try:
        salary = SalaryMaster.objects.select_related('employee').get(pk=pk)
        data = {
            "employee_name": str(salary.employee),
            "gross_ctc_pm": float(salary.gross_ctc_pm),
            "gross_ctc_pa": float(salary.gross_ctc_pa),
            "basic_pm": float(salary.basic_pm),
            "hra_pm": float(salary.hra_pm),
            "stat_bonus_pm": float(salary.stat_bonus_pm),
            "sp_allowance_pm": float(salary.sp_allowance_pm),
            "guaranteed_cash_pm": float(salary.guaranteed_cash_pm),
            "pf_er_cont_pm": float(salary.pf_er_cont_pm),
            "pf_ee_cont_pm": float(salary.pf_ee_cont_pm),
            "esic_er_cont_pm": float(salary.esic_er_cont_pm),
            "esic_ee_cont_pm": float(salary.esic_ee_cont_pm),
            "gratuity_pm": float(salary.gratuity_pm),
            "profession_tax_pm": float(salary.profession_tax_pm),
            "net_salary_pm": float(salary.net_salary_pm),
            "net_salary_pa": float(salary.net_salary_pa),
            "ctc_pm": float(salary.ctc_pm),
            "ctc_pa": float(salary.ctc_pa),
            "pf_deducted": salary.pf_deducted,
            "esic_applicable": salary.esic_applicable,
            "gratuity_applicable": salary.gratuity_applicable,
        }
        return JsonResponse(data)
    except SalaryMaster.DoesNotExist:
        raise Http404("Salary not found")




# employee advance





# def advances_list(request):
#     advances = AdvanceMaster.objects.all().order_by('-created_on')
#     employees = Employee.objects.all()
#     return render(request, 'advance/advance_list.html', {'advances': advances, 'employees': employees})


# @csrf_exempt
# def create_advance(request):
#     if request.method == "POST":
#         emp_id = request.POST.get("employee")
#         total_amount = request.POST.get("total_amount")
#         start_month = request.POST.get("start_month")
#         remarks = request.POST.get("remarks", "")

#         employee = get_object_or_404(Employee, id=emp_id)
#         adv = AdvanceMaster.objects.create(
#             employee=employee,
#             total_amount=total_amount,
#             start_month=start_month + "-01",  # convert YYYY-MM to full date
#             remarks=remarks
#         )
#         return JsonResponse({"status": "success", "message": "Advance created successfully!"})


# @csrf_exempt
# def add_installment(request, advance_id):
#     advance = get_object_or_404(AdvanceMaster, id=advance_id)

#     month = request.POST.get("month")
#     amount = float(request.POST.get("amount"))
#     remarks = request.POST.get("remarks", "")
#     is_paid = request.POST.get("is_paid") == "on"

#     AdvanceInstallment.objects.create(
#         advance=advance,
#         month=month + "-01",
#         amount=amount,
#         is_paid=is_paid,
#         paid_on=timezone.now().date() if is_paid else None,
#         remarks=remarks
#     )

#     if advance.remaining_amount_db <= 0:
#         advance.is_closed = True
#         advance.save()

#     return JsonResponse({"status": "success", "message": "Installment recorded successfully!"})


# def view_installments(request, advance_id):
#     advance = get_object_or_404(AdvanceMaster, id=advance_id)
#     installments = advance.installments.order_by('month')
#     html = render_to_string("partials/installments_table.html", {"installments": installments})
#     return JsonResponse({"html": html})


# @csrf_exempt
# def mark_paid(request, installment_id):
#     inst = get_object_or_404(AdvanceInstallment, id=installment_id)
#     inst.is_paid = True
#     inst.is_skipped = False
#     inst.paid_on = timezone.now().date()
#     inst.save()

#     advance = inst.advance
#     if advance.remaining_amount_db <= 0:
#         advance.is_closed = True
#         advance.save()

#     return JsonResponse({"message": "Installment marked as paid!"})


# @csrf_exempt
# def undo_paid(request, installment_id):
#     inst = get_object_or_404(AdvanceInstallment, id=installment_id)
#     inst.is_paid = False
#     inst.paid_on = None
#     inst.save()

#     inst.advance.is_closed = False
#     inst.advance.save()

#     return JsonResponse({"message": "Installment reverted to pending!"})


# @csrf_exempt
# def skip_installment(request, installment_id):
#     """✅ Mark this month's installment as skipped."""
#     inst = get_object_or_404(AdvanceInstallment, id=installment_id)
#     inst.is_skipped = True
#     inst.is_paid = False
#     inst.paid_on = None
#     inst.save()
#     return JsonResponse({"message": "Installment skipped for this month!"})



# Salary Increment****************




def D(request, key):
    try:
        return Decimal(request.POST.get(key, "0") or "0")
    except:
        return Decimal("0")

def to_float(v):
    try:
        return float(v)
    except:
        return 0.0

# Add these to your views.py
@login_required
@feature_required("salary_structure", action="edit")
def create_salary_increment(request):
    if request.method == "POST":
        try:
            employee = Employee.objects.get(id=request.POST.get("employee"))
            effective_date = datetime.strptime(
                request.POST.get("effective_date"), "%Y-%m-%d"
            ).date()

            # Flags
            pf = request.POST.get("pf_deducted") == "yes"
            esic = request.POST.get("esic_applicable") == "yes"
            gratuity = request.POST.get("gratuity_applicable") == "yes"

            # Monthly values
            m = {
                "gross_ctc": to_float(D(request, "gross_ctc_pm")),
                "basic": to_float(D(request, "basic_pm")),
                "hra": to_float(D(request, "hra_pm")),
                "stat_bonus": to_float(D(request, "stat_bonus_pm")),
                "allowance1": to_float(D(request, "allowance1_pm")),
                "allowance2": to_float(D(request, "allowance2_pm")),
                "special_allowance": to_float(D(request, "sp_allowance_pm")),
                "guaranteed_cash": to_float(D(request, "guaranteed_cash_pm")),
                "professional_tax": to_float(D(request, "profession_tax_pm")),
                "pf_er": to_float(D(request, "pf_er_cont_pm")),
                "pf_ee": to_float(D(request, "pf_ee_cont_pm")),
                "esic_er": to_float(D(request, "esic_er_cont_pm")),
                "esic_ee": to_float(D(request, "esic_ee_cont_pm")),
                "gratuity": to_float(D(request, "gratuity_pm")),
                "net_salary": to_float(D(request, "net_salary_pm")),
                "ctc": to_float(D(request, "ctc_pm")),
            }

            # Annual
            a = {k: float(v * 12) for k, v in m.items()}

            SalaryIncrement.objects.create(
                employee=employee,
                effective_date=effective_date,
                change_set={
                    "reason": request.POST.get("reason", ""),
                    "flags": {
                        "pf_deducted": pf,
                        "esic_applicable": esic,
                        "gratuity_applicable": gratuity,
                    },
                    "monthly": m,
                    "annual": a,
                }
            )

            messages.success(request, "Increment created successfully.")
            return redirect("salary_increment")  # ✅ redirect to list

        except Exception as e:
            logging.getLogger(__name__).exception("Create failed")
            messages.error(request, "Failed to create increment.")

    show = _archive_show(request)
    status = request.GET.get("status", "all")
    increments = _increment_queryset(show, status)

    return render(request, "salary_increment/create_increment.html", {
        "employees": Employee.objects.all(),
        "increments": increments,
        "active_tab": status if status in ("pending", "applied") else "all",
        "processing_statuses": (("all", "All"), ("pending", "Pending"), ("applied", "Applied")),
        "show": show,
    })


def _increment_queryset(show, status):
    qs = SalaryIncrement.objects.select_related("employee").order_by("-effective_date", "-pk")
    if show in ("active", "archived"):
        qs = qs.filter(is_active=show == "active")
    if status in ("pending", "applied"):
        qs = qs.filter(is_processed=status == "applied")
    return qs


@login_required
@feature_required("salary_structure", action="view")
def salary_increment_export_excel(request):
    """Export the Salary Increments listing -- its Export button called a
    JS function (exportIncrements()) that was never actually defined
    anywhere, so clicking it did nothing. Respects the same ?show= filter
    (active/archived/all) as the page itself, so exporting matches whatever
    tab is currently open."""
    show = _archive_show(request)
    increments = _increment_queryset(show, request.GET.get("status"))
    words = request.GET.get("q", "").casefold().split()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Salary Increments"

    headers = [
        "Employee Code", "Employee Name", "Effective Date", "Status", "Reason",
        "Gross CTC (PM)", "Gross CTC (PA)", "Basic (PM)", "Basic (PA)",
        "HRA (PM)", "HRA (PA)", "Net Salary (PM)", "Net Salary (PA)",
        "CTC (PM)", "CTC (PA)",
        "PF Deducted", "ESIC Applicable", "Gratuity Applicable",
    ]
    ws.append(headers)

    for inc in increments:
        emp = inc.employee
        if words:
            text = " ".join(filter(None, (
                emp.first_name, emp.middle_name, emp.last_name, emp.employee_code,
                inc.effective_date.isoformat(), date_format(inc.effective_date, "DATE_FORMAT"),
                (inc.change_set or {}).get("reason"),
            ))).casefold()
            if not all(word in text for word in words):
                continue
        monthly = (inc.change_set or {}).get("monthly", {})
        annual = (inc.change_set or {}).get("annual", {})
        flags = (inc.change_set or {}).get("flags", {})
        ws.append([
            getattr(emp, "employee_code", ""),
            f"{getattr(emp, 'first_name', '') or ''} {getattr(emp, 'last_name', '') or ''}".strip(),
            inc.effective_date.isoformat() if inc.effective_date else "",
            "Applied" if inc.is_processed else "Pending",
            (inc.change_set or {}).get("reason", ""),
            monthly.get("gross_ctc", ""), annual.get("gross_ctc", ""),
            monthly.get("basic", ""), annual.get("basic", ""),
            monthly.get("hra", ""), annual.get("hra", ""),
            monthly.get("net_salary", ""), annual.get("net_salary", ""),
            monthly.get("ctc", ""), annual.get("ctc", ""),
            "Yes" if flags.get("pf_deducted") else "No",
            "Yes" if flags.get("esic_applicable") else "No",
            "Yes" if flags.get("gratuity_applicable") else "No",
        ])

    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    resp = HttpResponse(f.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="salary_increments.xlsx"'
    return resp


@login_required
@feature_required("salary_structure", action="edit")
def edit_increment(request, pk):
    """Return increment data as JSON for editing"""
    try:
        inc = SalaryIncrement.objects.get(id=pk)
        
        monthly = inc.change_set.get("monthly", {})
        flags = inc.change_set.get("flags", {})
        
        data = {
            "id": inc.id,
            "employee_id": inc.employee.id,
            "effective_date": inc.effective_date.strftime("%Y-%m-%d"),
            "reason": inc.change_set.get("reason", ""),
            
            # Flags
            "pf_deducted": flags.get("pf_deducted", False),
            "esic_applicable": flags.get("esic_applicable", False),
            "gratuity_applicable": flags.get("gratuity_applicable", False),
            
            # Monthly values
            "gross_ctc": monthly.get("gross_ctc", 0),
            "basic": monthly.get("basic", 0),
            "hra": monthly.get("hra", 0),
            "stat_bonus": monthly.get("stat_bonus", 0),
            "allowance1": monthly.get("allowance1", 0),
            "allowance2": monthly.get("allowance2", 0),
            "special_allowance": monthly.get("special_allowance", 0),
            "guaranteed_cash": monthly.get("guaranteed_cash", 0),
            "professional_tax": monthly.get("professional_tax", 0),
            "pf_er": monthly.get("pf_er", 0),
            "pf_ee": monthly.get("pf_ee", 0),
            "esic_er": monthly.get("esic_er", 0),
            "esic_ee": monthly.get("esic_ee", 0),
            "gratuity": monthly.get("gratuity", 0),
            "net_salary": monthly.get("net_salary", 0),
            "ctc": monthly.get("ctc", 0),
        }
        
        return JsonResponse(data)
        
    except SalaryIncrement.DoesNotExist:
        return JsonResponse({"error": "Increment not found"}, status=404)


@login_required
@feature_required("salary_structure", action="edit")
def update_salary_increment(request, pk):
    """Update existing increment"""
    if request.method == "POST":
        try:
            inc = SalaryIncrement.objects.get(id=pk)
            
            # Update employee and date
            inc.employee = Employee.objects.get(id=request.POST.get("employee"))
            inc.effective_date = datetime.strptime(request.POST.get("effective_date"), "%Y-%m-%d").date()
            
            # Flags
            pf = request.POST.get("pf_deducted") == "yes"
            esic = request.POST.get("esic_applicable") == "yes"
            gratuity = request.POST.get("gratuity_applicable") == "yes"
            
            # Monthly Values
            m = {
                "gross_ctc": to_float(D(request, "gross_ctc_pm")),
                "basic": to_float(D(request, "basic_pm")),
                "hra": to_float(D(request, "hra_pm")),
                "stat_bonus": to_float(D(request, "stat_bonus_pm")),
                "allowance1": to_float(D(request, "allowance1_pm")),
                "allowance2": to_float(D(request, "allowance2_pm")),
                "special_allowance": to_float(D(request, "sp_allowance_pm")),
                "guaranteed_cash": to_float(D(request, "guaranteed_cash_pm")),
                "professional_tax": to_float(D(request, "profession_tax_pm")),
                "pf_er": to_float(D(request, "pf_er_cont_pm")),
                "pf_ee": to_float(D(request, "pf_ee_cont_pm")),
                "esic_er": to_float(D(request, "esic_er_cont_pm")),
                "esic_ee": to_float(D(request, "esic_ee_cont_pm")),
                "gratuity": to_float(D(request, "gratuity_pm")),
                "net_salary": to_float(D(request, "net_salary_pm")),
                "ctc": to_float(D(request, "ctc_pm")),
            }
            
            # Annual Values
            a = {k: float(v * 12) for k, v in m.items()}
            
            # Update change_set
            inc.change_set = {
                "reason": request.POST.get("reason", ""),
                "flags": {
                    "pf_deducted": pf,
                    "esic_applicable": esic,
                    "gratuity_applicable": gratuity,
                },
                "monthly": m,
                "annual": a,
            }
            
            inc.save()
            messages.success(request, "Increment updated successfully.")
            return redirect("salary_increment")
            
        except SalaryIncrement.DoesNotExist:
            return JsonResponse({"error": "Increment not found"}, status=404)
    
    return JsonResponse({"error": "Invalid request"}, status=400)


@login_required
@feature_required("salary_structure", action="view")
def increment_details(request, pk):
    inc = get_object_or_404(SalaryIncrement, id=pk)

    return JsonResponse({
        "employee_code": inc.employee.employee_code,
        "employee_name": str(inc.employee),
        "effective_date": inc.effective_date.strftime("%d %b, %Y"),
        "reason": inc.change_set.get("reason", "-"),

        "monthly": inc.change_set.get("monthly", {}),
        "flags": inc.change_set.get("flags", {}),

        "status": "Applied" if inc.is_processed else "Pending"
    })




@login_required
@feature_required("salary_structure", action="edit")
@feature_required("archive_records", action="edit")
def delete_salary_increment(request, pk):
    """Archive increment"""
    if request.method == "POST":
        try:
            inc = SalaryIncrement.objects.get(id=pk)

            # Check if already processed
            if inc.is_processed:
                return JsonResponse({
                    "error": "Cannot delete processed increment"
                }, status=400)

            inc.is_active = False
            inc.save(update_fields=["is_active"])
            log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, inc,
                       summary=f"Archived salary increment for {inc.employee}")
            messages.success(request, "Increment archived successfully.")
            return JsonResponse({"success": True})

        except SalaryIncrement.DoesNotExist:
            return JsonResponse({"error": "Increment not found"}, status=404)

    return JsonResponse({"error": "Invalid request"}, status=400)

@login_required
def employee_salary_ajax(request):
    employee_id = request.GET.get("employee_id")

    if not employee_id:
        return JsonResponse({"error": "Employee ID required"}, status=400)

    employee = get_object_or_404(Employee, pk=employee_id)
    # Used by Salary Increment (salary_structure:edit); otherwise only your own.
    if not can_access_employee_record(request.user, employee, "salary_structure", "edit"):
        raise PermissionDenied

    salary = (
        SalaryMaster.objects
        .filter(employee=employee, is_active=True)
        .order_by("-effective_date")
        .first()
    )

    if not salary:
        return JsonResponse({"salary_exists": False})

    return JsonResponse({
        "salary_exists": True,

        # Flags
        "pf_deducted": salary.pf_deducted,
        "esic_applicable": salary.esic_applicable,
        "gratuity_applicable": salary.gratuity_applicable,

        # Monthly values
        "grossCTC": salary.gross_ctc_pm,
        "basic": salary.basic_pm,
        "hra": salary.hra_pm,
        "statBonus": salary.stat_bonus_pm,
        "specialAllowance": salary.sp_allowance_pm,
        "allowance1": salary.allowance1_pm,
        "allowance2": salary.allowance2_pm,
        "guaranteedCash": salary.guaranteed_cash_pm,
        "pfEr": salary.pf_er_cont_pm,
        "pfEe": salary.pf_ee_cont_pm,
        "esicEr": salary.esic_er_cont_pm,
        "esicEe": salary.esic_ee_cont_pm,
        "gratuity": salary.gratuity_pm,
        "professionTax": salary.profession_tax_pm,
        "ctc": salary.ctc_pm,
        "netSalary": salary.net_salary_pm,
    })



# -------------------------
# Salary History list view
# -------------------------
def _salary_history_scope(request, qs):
    """Holders of salary_history:view see everyone's history; anyone else
    who reaches these pages (HR) sees only their own."""
    user = request.user
    if user.is_superuser or user.is_staff or has_feature_permission(user, "salary_history", "view"):
        return qs, True
    own = getattr(user, "employee_profile", None)
    return (qs.filter(employee=own) if own else qs.none()), False


def _can_see_salary_history_of(user, employee):
    return can_access_employee_record(user, employee, "salary_history", "view")


def _filter_salary_history(qs, params):
    for name in ("q", "employee_code", "employee"):
        term = params.get(name, "").strip()
        if term:
            qs = apply_employee_search(qs, term)

    # Report dates select overlapping periods. Older list URLs used from/to
    # for fully contained periods, so retain their original comparisons.
    for key, lookup in (("date_from", "end_date__gte"), ("date_to", "start_date__lte"),
                        ("from", "start_date__gte"), ("to", "end_date__lte")):
        raw = params.get(key)
        if raw:
            try:
                boundary = datetime.strptime(raw, "%Y-%m-%d").date()
            except ValueError:
                continue
            qs = qs.filter(**{lookup: boundary})
    return qs


@login_required
@feature_required("salary_structure", action="view")
def salary_history(request):
    qs = SalaryHistory.objects.select_related("employee").order_by("-end_date")
    qs, can_see_all = _salary_history_scope(request, qs)

    qs = _filter_salary_history(qs, request.GET)
    page = Paginator(qs.order_by("-end_date", "-pk"), 50).get_page(request.GET.get("page"))

    employees = Employee.objects.all().order_by("employee_code")
    if not can_see_all:
        own = getattr(request.user, "employee_profile", None)
        employees = employees.filter(pk=own.pk) if own else employees.none()

    return render(request, "salary_increment/salary_history_list.html", {
        "history": page.object_list,
        "page": page,
        "employees": employees,
        "get": request.GET,
        "can_see_all_history": can_see_all,
    })


# -------------------------
# AJAX: SalaryHistory detail (used by modal)
# -------------------------
@login_required
@feature_required("salary_structure", action="view")
def salary_history_detail(request, pk):
    entry = get_object_or_404(SalaryHistory, pk=pk)
    if not _can_see_salary_history_of(request.user, entry.employee):
        raise PermissionDenied
    html = render_to_string("partials/salary_history_detail.html", {"entry": entry})
    return JsonResponse({"html": html})

# -------------------------
# Export to Excel
# -------------------------
@login_required
@feature_required("salary_structure", action="view")
def salary_history_export_excel(request):
    qs = SalaryHistory.objects.select_related("employee").order_by("-end_date")
    qs, _ = _salary_history_scope(request, qs)
    qs = _filter_salary_history(qs, request.GET)

    # Create workbook
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Salary History"

    headers = [
        "Employee Code", "Employee Name", "Start Date", "End Date",
        "Gross CTC (PM)", "Basic (PM)", "HRA (PM)", "Net Salary (PM)",
        "PF Deducted", "ESIC Applicable", "Gratuity Applicable", "Raw JSON"
    ]
    ws.append(headers)

    for e in qs:
        emp = e.employee
        salary = (e.data or {}).get("salary", {})
        row = [
            getattr(emp, "employee_code", ""),
            f"{getattr(emp,'first_name','') or ''} {getattr(emp,'last_name','') or ''}".strip(),
            e.start_date.isoformat() if e.start_date else "",
            e.end_date.isoformat() if e.end_date else "",
            salary.get("gross_ctc_pm", ""),
            salary.get("basic_pm", ""),
            salary.get("hra_pm", ""),
            salary.get("net_salary_pm", ""),
            e.data.get("pf_deducted", "") if e.data else "",
            e.data.get("esic_applicable", "") if e.data else "",
            e.data.get("gratuity_applicable", "") if e.data else "",
            str(e.data) if e.data else "",
        ]
        ws.append(row)

    # Prepare response
    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    filename = "salary_history.xlsx"
    resp = HttpResponse(f.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


# -------------------------
# Export to PDF (WeasyPrint)
# -------------------------
# from xhtml2pdf import pisa

# def salary_history_export_pdf(request):
#     qs = SalaryHistory.objects.select_related("employee").order_by("-end_date")

#     # Apply same filters used in list page
#     q = request.GET.get("q", "").strip()
#     emp_code = request.GET.get("employee_code", "").strip()
#     date_from = request.GET.get("date_from", "").strip()
#     date_to = request.GET.get("date_to", "").strip()

#     if q:
#         qs = qs.filter(
#             Q(employee__first_name__icontains=q) |
#             Q(employee__last_name__icontains=q) |
#             Q(employee__employee_code__icontains=q)
#         )

#     if emp_code:
#         qs = qs.filter(
#             Q(employee__employee_code__icontains=emp_code) |
#             Q(employee__first_name__icontains=emp_code) |
#             Q(employee__last_name__icontains=emp_code)
#         )

#     if date_from:
#         try:
#             d1 = datetime.strptime(date_from, "%Y-%m-%d").date()
#             qs = qs.filter(end_date__gte=d1)
#         except ValueError:
#             pass

#     if date_to:
#         try:
#             d2 = datetime.strptime(date_to, "%Y-%m-%d").date()
#             qs = qs.filter(start_date__lte=d2)
#         except ValueError:
#             pass

#     # Render HTML
#     html_string = render(request,"website/salary_history_pdf.html", {
#         "history": qs
#     })

#     # Generate PDF
#     response = HttpResponse(content_type="application/pdf")
#     response['Content-Disposition'] = 'attachment; filename="salary_history.pdf"'

#     pisa_status = pisa.CreatePDF(
#         html_string,
#         dest=response
#     )

#     if pisa_status.err:
#         return HttpResponse("Error creating PDF", status=500)

#     return response


# -------------------------
# Compare: return JSON of compare table (modal)
# -------------------------
@login_required
@feature_required("salary_structure", action="view")
def salary_compare(request, history_id, employee_id):
    history = get_object_or_404(SalaryHistory, id=history_id)
    employee = get_object_or_404(Employee, id=employee_id)
    if history.employee_id != employee.pk or not _can_see_salary_history_of(request.user, employee):
        raise PermissionDenied
    current = SalaryMaster.objects.filter(employee=employee).first()

    # Convert SalaryMaster model → dict like history.data["salary"]
    current_salary = {}
    if current:
        for field in [
            "gross_ctc_pm", "basic_pm", "hra_pm", "stat_bonus_pm",
            "sp_allowance_pm", "allowance1_pm", "allowance2_pm",
            "guaranteed_cash_pm", "ctc_pm",
            "pf_er_cont_pm", "pf_ee_cont_pm",
            "esic_er_cont_pm", "esic_ee_cont_pm",
            "profession_tax_pm", "net_salary_pm"
        ]:
            current_salary[field] = str(getattr(current, field, 0) or 0)

    components = {
        "gross_ctc_pm": "Gross CTC",
        "basic_pm": "Basic",
        "hra_pm": "HRA",
        "stat_bonus_pm": "Stat Bonus",
        "sp_allowance_pm": "Special Allowance",
        "allowance1_pm": "Allowance 1",
        "allowance2_pm": "Allowance 2",
        "guaranteed_cash_pm": "Guaranteed Cash",
        "ctc_pm": "CTC",
        "pf_er_cont_pm": "PF Employer",
        "pf_ee_cont_pm": "PF Employee",
        "esic_er_cont_pm": "ESIC Employer",
        "esic_ee_cont_pm": "ESIC Employee",
        "profession_tax_pm": "Profession Tax",
        "net_salary_pm": "Net Salary",
    }

    html = render_to_string("partials/salary_compare.html", {
        "employee": employee,
        "old": history.data["salary"],
        "current": current_salary,      # 👉 FIXED
        "components": components
    })

    return JsonResponse({"html": html})

# -------------------------
# Chart data endpoint for timeline
@login_required
# -------------------------
def salary_timeline_data(request, employee_id):
    # Return JSON data: labels = list of end_date, data = net_salary_pm values
    if not _can_see_salary_history_of(request.user, get_object_or_404(Employee, pk=employee_id)):
        raise PermissionDenied
    entries = SalaryHistory.objects.filter(employee_id=employee_id).order_by("end_date")
    labels = [e.end_date.isoformat() if e.end_date else "" for e in entries]
    data_points = [float((e.data or {}).get("salary", {}).get("net_salary_pm") or 0) for e in entries]
    return JsonResponse({"labels": labels, "data": data_points})


from django.core.files.storage import default_storage




# ── helpers ──────────────────────────────────────────────────────────────────


# ── views ────────────────────────────────────────────────────────────────────

@login_required
def get_payroll_settings(request):
    # If an employee_id is provided (global users creating salaries for other companies),
    # use that employee's company settings instead of the user's own company.
    employee_id = request.GET.get('employee_id')
    if employee_id and user_has_global_access(request.user):
        try:
            emp = Employee.objects.select_related('company').get(id=employee_id)
            company = emp.company
        except Employee.DoesNotExist:
            company = get_user_company(request.user)
    else:
        company = get_user_company(request.user)

    if company is None:
        return JsonResponse(
            {'error': 'No company linked to your account.'},
            status=400
        )

    settings, _ = PayrollSettings.objects.get_or_create(company=company)

    return JsonResponse({
        'pf_percentage':        float(settings.pf_percentage),
        'esic_percentage':      float(settings.esic_percentage),
        'gratuity_percentage':  float(settings.gratuity_percentage),
        'professional_tax':     float(settings.professional_tax),
        'bonus_percentage':     float(settings.bonus_percentage),
        'basic_percentage':     float(settings.basic_percentage),
        'hra_percentage':       float(settings.hra_percentage),
        'basic_cap':            float(settings.basic_cap),
        'pf_wage_ceiling':      float(settings.pf_wage_ceiling),
    })


@login_required
@feature_required("company_settings", action="view")
def settings_page(request):
    return redirect('company-settings-hub')
    company = get_user_company(request.user)
    if company is None:
        # You can redirect to an error page or show a message instead
        return render(request, 'settings/no_company.html', {
            'error': 'Your account is not linked to any company.'
        })

    payroll_settings, _ = PayrollSettings.objects.get_or_create(company=company)

    # ✅ FIX: LeaveSettings must also be scoped to company
    # Your LeaveSettings model needs a company FK — see note below
    leave_settings, _ = LeaveSettings.objects.get_or_create(company=company)

    context = {
        'company':          company,
        'payroll_settings': payroll_settings,
        'leave_settings':   leave_settings,
    }
    return render(request, 'settings/settings_page.html', context)


@login_required
@require_http_methods(["POST"])
@feature_required("company_settings", action="edit")
def save_payroll_settings(request):
    company_id_param = request.POST.get('company_id')
    if user_has_global_access(request.user) and company_id_param:
        try:
            company = Company.objects.get(pk=company_id_param)
        except Company.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Company not found.'}, status=400)
    else:
        company = get_user_company(request.user)
        if company is None:
            return JsonResponse({'success': False, 'error': 'No company linked to your account.'}, status=400)

    try:
        settings, _ = PayrollSettings.objects.get_or_create(company=company)

        # Capture which leave-affecting flags changed before overwriting them
        old_late_marks_affect_lwp = settings.late_marks_affect_lwp
        old_weekend_days = settings.weekend_days
        old_earned_leaves_per_year = settings.earned_leaves_per_year

        # Boolean
        settings.is_auto = request.POST.get("is_auto") == "on"

        # Integers
        settings.from_date             = int(request.POST.get("from_date")) if request.POST.get("from_date") else None
        settings.to_date               = int(request.POST.get("to_date"))   if request.POST.get("to_date")   else None
        settings.grace_period_minutes  = int(request.POST.get("grace_period_minutes", 15))
        settings.max_leave_balance     = int(request.POST.get("max_leave_balance", 30))
        settings.earned_leaves_per_year = int(request.POST.get("earned_leaves_per_year", 12))

        # Only touched when the field was actually submitted: this endpoint
        # is posted by two different pages, and a blank sent by one of them
        # would otherwise clear the deadline the other had just set. An
        # empty string IS meaningful here ("no deadline"), so the test is
        # presence in POST, not truthiness.
        if "request_window_days" in request.POST:
            window_raw = (request.POST.get("request_window_days") or "").strip()
            try:
                settings.request_window_days = max(1, int(window_raw)) if window_raw else None
            except ValueError:
                return JsonResponse({'success': False,
                                     'error': 'Correction / comp-off window must be a whole number of days, or empty for no deadline.'},
                                    status=400)

        # Floats / Decimals
        settings.basic_percentage    = float(request.POST.get("basic_percentage",    50))
        settings.hra_percentage      = float(request.POST.get("hra_percentage",      60))
        settings.basic_cap           = float(request.POST.get("basic_cap",        21000))
        settings.pf_wage_ceiling     = float(request.POST.get("pf_wage_ceiling",   15000))
        settings.pf_percentage       = float(request.POST.get("pf_percentage",       12))
        settings.esic_percentage     = float(request.POST.get("esic_percentage",   3.67))
        settings.gratuity_percentage = float(request.POST.get("gratuity_percentage", 4.61))
        settings.bonus_percentage    = float(request.POST.get("bonus_percentage",   8.33))
        settings.professional_tax    = float(request.POST.get("professional_tax",    200))

        # Financial year + branch-specific holidays
        fy_month = request.POST.get("financial_year_start_month")
        if fy_month:
            old_fy = settings.financial_year_start_month
            new_fy = int(fy_month)
            settings.financial_year_start_month = new_fy

            if old_fy != new_fy:
                MonthlyEarnedLeaves.objects.filter(
                    payroll_settings=settings,
                    is_auto_generated=True
                ).delete()
                MonthlyEarnedLeaves.generate_for_payroll_settings(settings)

        branch_specific = request.POST.get("branch_specific_holidays")
        if branch_specific is not None:
            settings.branch_specific_holidays = branch_specific == "true"

        weekend_days = request.POST.get("weekend_days")
        if weekend_days in ('sat_sun', 'sun'):
            settings.weekend_days = weekend_days

        settings.late_marks_affect_lwp = request.POST.get("late_marks_affect_lwp") == "on"

        # Attendance status thresholds. Only touched when the form actually
        # posts them, so a partial save from another settings tab can't
        # reset a company's attendance policy to the defaults.
        for field in ("full_day_hours", "late_present_min_hours", "half_day_min_hours", "half_day_count"):
            raw = request.POST.get(field)
            if raw not in (None, ""):
                try:
                    setattr(settings, field, Decimal(str(raw)))
                except (InvalidOperation, TypeError):
                    return JsonResponse(
                        {'success': False, 'error': f'“{raw}” isn\'t a valid number for {field.replace("_", " ")}.'},
                        status=400,
                    )

        # Thresholds must stay a descending ladder, otherwise a rule becomes
        # unreachable and everyone's attendance quietly recalculates wrong.
        try:
            settings.clean()
        except ValidationError as exc:
            return JsonResponse({'success': False, 'error': '; '.join(
                msg for messages_ in exc.message_dict.values() for msg in messages_
            )}, status=400)

        settings.save()  # the PayrollSettings signal regenerates the monthly earned leaves

        # A new weekend rule applies to every day already recorded, except
        # days inside a finalized payroll run (those payslips are final).
        weekend_msg = ''
        if settings.weekend_days != old_weekend_days:
            try:
                result = reapply_weekend_rule(company)
                weekend_msg = f' Weekend change applied to {result["updated"]} attendance day(s)'
                if result["runs"]:
                    weekend_msg += f' and {result["runs"]} draft payroll run(s)'
                weekend_msg += '.'
                if result["locked"]:
                    weekend_msg += (f' {result["locked"]} day(s) in finalized payroll were left unchanged.')
            except Exception:
                weekend_msg = ' (Attendance could not be updated for the new weekend — use Recalculate Attendance.)'

        # If a leave-affecting setting changed (earned leaves per year caps the
        # monthly credit), auto-recalculate leave balances so the report
        # reflects the new rules immediately without a manual recalculate step.
        recalc_msg = ''
        if (settings.late_marks_affect_lwp != old_late_marks_affect_lwp
                or settings.weekend_days != old_weekend_days
                or settings.earned_leaves_per_year != old_earned_leaves_per_year):
            try:
                recalc_count = generate_leave_balances_for_all_periods(company, settings)
                recalc_msg = f' Leave balances auto-recalculated ({recalc_count} record(s) updated).'
            except Exception:
                recalc_msg = ' (Leave balance recalculation failed — use Recalculate button manually.)'

        return JsonResponse({'success': True, 'message': f'Settings saved successfully!{weekend_msg}{recalc_msg}'})

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)

        
@login_required
@require_http_methods(["POST"])
@feature_required("company_settings", action="edit")
def save_leave_settings(request):
    company_id_param = request.POST.get('company_id')
    if user_has_global_access(request.user) and company_id_param:
        try:
            company = Company.objects.get(pk=company_id_param)
        except Company.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Company not found.'}, status=400)
    else:
        company = get_user_company(request.user)
        if company is None:
            return JsonResponse({'success': False, 'error': 'No company linked to your account.'}, status=400)

    try:
        settings, _ = LeaveSettings.objects.get_or_create(company=company)

        settings.carry_forward = request.POST.get("carry_forward") == "on"
        reset_month = request.POST.get("reset_month")
        settings.reset_month = int(reset_month) if reset_month else None

        settings.save()

        return JsonResponse({"success": True, "message": "Leave settings saved successfully!"})

    except Exception as e:
        return JsonResponse({"success": False, "error": str(e)}, status=400)


@login_required
@require_http_methods(["POST"])
@feature_required("company_settings", action="edit")
def save_leave_credit_policy(request):
    company_id_param = request.POST.get('company_id')
    if user_has_global_access(request.user) and company_id_param:
        try:
            company = Company.objects.get(pk=company_id_param)
        except Company.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Company not found.'}, status=400)
    else:
        company = get_user_company(request.user)
        if company is None:
            return JsonResponse({'success': False, 'error': 'No company linked to your account.'}, status=400)

    try:
        policy, _ = LeaveCreditPolicy.objects.get_or_create(company=company)
        policy.credit_1_limit = int(request.POST.get("credit_1_limit", 15))
        policy.credit_2_limit = int(request.POST.get("credit_2_limit", 25))
        policy.credit_low = Decimal(request.POST.get("credit_low", 0))
        policy.credit_mid = Decimal(request.POST.get("credit_mid", 1))
        policy.credit_high = Decimal(request.POST.get("credit_high", 2))
        policy.save()
        return JsonResponse({"success": True, "message": "Leave Credit Policy saved successfully!"})
    except Exception as e:
        return JsonResponse({"success": False, "error": str(e)}, status=400)


@login_required
@feature_required("company_settings", action="view")
def company_settings_hub(request):
    if not user_has_global_access(request.user):
        messages.error(request, "You don't have permission to access the company settings hub.")
        return redirect('settings-page')

    companies = Company.objects.filter(status='active').order_by('name')

    # Which companies already have payroll settings saved
    companies_with_payroll = set(
        PayrollSettings.objects.filter(company__status='active').values_list('company_id', flat=True)
    )

    company_id = request.GET.get('company_id')
    selected_company = None
    payroll_settings = None
    leave_settings = None
    credit_policy = None

    if company_id:
        try:
            selected_company = Company.objects.get(pk=company_id, status='active')
        except Company.DoesNotExist:
            messages.error(request, "Company not found.")

    if selected_company is None and companies.exists():
        selected_company = companies.first()

    if selected_company:
        payroll_settings, _ = PayrollSettings.objects.get_or_create(company=selected_company)
        leave_settings, _ = LeaveSettings.objects.get_or_create(company=selected_company)
        credit_policy, _ = LeaveCreditPolicy.objects.get_or_create(company=selected_company)

    missing_count = companies.exclude(pk__in=companies_with_payroll).count()
    if selected_company:
        missing_count = companies.exclude(pk=selected_company.pk).exclude(pk__in=companies_with_payroll).count()

    return render(request, 'settings/company_settings_hub.html', {
        'companies': companies,
        'selected_company': selected_company,
        'payroll_settings': payroll_settings,
        'leave_settings': leave_settings,
        'credit_policy': credit_policy,
        'companies_with_payroll': companies_with_payroll,
        'missing_settings_count': missing_count,
        'total_other_companies': companies.exclude(pk=selected_company.pk).count() if selected_company else 0,
    })


@login_required
@group_required("Super Admin", "Admin")
def roles_permissions_hub(request):
    """Settings page for managing roles (Django Groups) and the
    per-feature View/Edit/Approve permission matrix that drives
    @feature_required(...) across the app. Deliberately gated with the
    plain hardcoded group_required("Super Admin", "Admin"), never
    feature_required(...) -- if this page were matrix-driven, an admin
    could accidentally revoke their own access to the one page that could
    fix it."""
    from .permissions_registry import SYSTEM_ROLES

    roles = Group.objects.all().order_by("name")

    role_id = request.GET.get("role_id")
    selected_role = None
    if role_id:
        selected_role = roles.filter(pk=role_id).first()
    if selected_role is None:
        selected_role = roles.first()

    features_by_category = {}
    permissions_by_feature_id = {}
    if selected_role:
        permissions_by_feature_id = {
            rfp.feature_id: rfp
            for rfp in RoleFeaturePermission.objects.filter(role=selected_role).select_related("feature")
        }
        for feature in Feature.objects.filter(is_active=True):
            features_by_category.setdefault(feature.category, []).append({
                "feature": feature,
                "permission": permissions_by_feature_id.get(feature.id),
            })

    users = (
        Employee.objects.select_related("user")
        .filter(user__isnull=False)
        .order_by("first_name", "last_name")
    )

    role_history = None
    if selected_role:
        role_history = AuditLog.objects.filter(
            target_type="Group", target_id=selected_role.pk
        ).select_related("actor")[:50]

    return render(request, "settings/roles_permissions_hub.html", {
        "roles": roles,
        "selected_role": selected_role,
        "features_by_category": features_by_category,
        "system_roles": SYSTEM_ROLES,
        "users": users,
        "role_history": role_history,
    })


@login_required
@group_required("Super Admin", "Admin")
@require_http_methods(["POST"])
def create_role(request):
    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse({"success": False, "error": "Role name is required."}, status=400)
    if Group.objects.filter(name__iexact=name).exists():
        return JsonResponse({"success": False, "error": f'A role named "{name}" already exists.'}, status=400)

    group = Group.objects.create(name=name)
    for feature in Feature.objects.filter(is_active=True):
        RoleFeaturePermission.objects.get_or_create(role=group, feature=feature)

    log_audit(request.user, AuditLog.Action.ROLE_CREATED, group, summary=f'Created role "{group.name}"')
    return JsonResponse({"success": True, "role_id": group.id, "name": group.name})


@login_required
@group_required("Super Admin", "Admin")
@require_http_methods(["POST"])
def rename_role(request, role_id):
    from .permissions_registry import SYSTEM_ROLES
    group = get_object_or_404(Group, pk=role_id)
    if group.name in SYSTEM_ROLES:
        return JsonResponse({"success": False, "error": f'"{group.name}" is a system role and cannot be renamed.'}, status=400)

    new_name = (request.POST.get("name") or "").strip()
    if not new_name:
        return JsonResponse({"success": False, "error": "Role name is required."}, status=400)
    if Group.objects.exclude(pk=group.pk).filter(name__iexact=new_name).exists():
        return JsonResponse({"success": False, "error": f'A role named "{new_name}" already exists.'}, status=400)

    old_name = group.name
    group.name = new_name
    group.save(update_fields=["name"])
    log_audit(request.user, AuditLog.Action.ROLE_RENAMED, group,
               summary=f'Renamed role "{old_name}" to "{new_name}"',
               changes={"name": {"old": old_name, "new": new_name}})
    return JsonResponse({"success": True})


@login_required
@group_required("Super Admin", "Admin")
@require_http_methods(["POST"])
def delete_role(request, role_id):
    from .permissions_registry import SYSTEM_ROLES
    group = get_object_or_404(Group, pk=role_id)
    if group.name in SYSTEM_ROLES:
        return JsonResponse({"success": False, "error": f'"{group.name}" is a system role and cannot be deleted.'}, status=400)
    if group.user_set.exists():
        return JsonResponse({
            "success": False,
            "error": f'"{group.name}" still has {group.user_set.count()} user(s) assigned. Reassign them first.',
        }, status=400)

    # Logged before delete() so the target still has a pk/repr at write time.
    log_audit(request.user, AuditLog.Action.ROLE_DELETED, group, summary=f'Deleted role "{group.name}"')
    group.delete()
    return JsonResponse({"success": True})


@login_required
@group_required("Super Admin", "Admin")
@require_http_methods(["POST"])
def save_role_permissions(request):
    role_id = request.POST.get("role_id")
    group = get_object_or_404(Group, pk=role_id)

    # One audit row per save (aggregated across every feature's checkboxes),
    # not one per checkbox -- a single admin action shouldn't produce ~18 rows.
    permission_changes = {}
    with transaction.atomic():
        for feature in Feature.objects.filter(is_active=True):
            rfp, _ = RoleFeaturePermission.objects.get_or_create(role=group, feature=feature)
            before = snapshot(rfp, ("can_view", "can_create", "can_edit", "can_approve", "can_download"))
            # Every box on the matrix can be ticked -- the Super Admin decides.
            # See utils.permissions._load_feature_permissions for what a tick
            # on an action without its own function does.
            rfp.can_view = request.POST.get(f"can_view_{feature.id}") == "on"
            rfp.can_create = request.POST.get(f"can_create_{feature.id}") == "on"
            rfp.can_edit = request.POST.get(f"can_edit_{feature.id}") == "on"
            rfp.can_approve = request.POST.get(f"can_approve_{feature.id}") == "on"
            rfp.can_download = request.POST.get(f"can_download_{feature.id}") == "on"
            rfp.updated_by = request.user
            rfp.save()
            feature_changes = diff(before, rfp, ("can_view", "can_create", "can_edit", "can_approve", "can_download"))
            if feature_changes:
                permission_changes[feature.key] = feature_changes

    if permission_changes:
        log_audit(request.user, AuditLog.Action.ROLE_PERMISSIONS_UPDATED, group,
                   summary=f'Updated permissions for role "{group.name}"',
                   changes=permission_changes)

    return JsonResponse({"success": True, "message": f'Permissions saved for "{group.name}".'})


@login_required
@group_required("Super Admin", "Admin")
@require_http_methods(["POST"])
def reassign_user_role(request):
    employee_id = request.POST.get("employee_id")
    role_id = request.POST.get("role_id")
    employee = get_object_or_404(Employee, pk=employee_id)
    group = get_object_or_404(Group, pk=role_id)

    if not employee.user:
        return JsonResponse({"success": False, "error": "This employee has no login account to assign a role to."}, status=400)

    assign_employee_role(employee, group, actor=request.user)
    return JsonResponse({"success": True, "role_name": group.name})


def _visible_announcements_for_user(user):
    """Active announcements this user should see: their own company's, plus
    any 'all companies' ones. A global user (Admin/HR/Manager, or
    superuser/staff) with no linked Employee sees everything active;
    anyone else with no company link sees nothing. Does NOT yet filter by
    the start/expiry date window -- callers should also check
    announcement.is_visible_now() per row."""
    user_company = get_user_company(user)
    qs = Announcement.objects.filter(is_active=True).select_related("company")
    if user_company:
        return qs.filter(Q(company=user_company) | Q(company__isnull=True))
    if user_has_global_access(user):
        return qs
    return qs.none()


def _current_announcements(user, current):
    receipts = AnnouncementRead.objects.filter(user=user, announcement_id=OuterRef("pk"))
    return (_visible_announcements_for_user(user)
            .filter(starts_at__lte=current)
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gte=current))
            .annotate(was_read=Exists(receipts))
            .order_by("-starts_at", "-pk"))


@login_required
@require_http_methods(["GET", "POST"])
def announcement_feed(request):
    notices = _current_announcements(request.user, timezone.now())
    if request.method == "POST":
        notice = get_object_or_404(notices, pk=request.POST.get("announcement_id"))
        AnnouncementRead.objects.get_or_create(announcement=notice, user=request.user)
        return redirect(request.get_full_path())

    unread_only = request.GET.get("show") == "unread"
    unread = notices.filter(was_read=False)
    page = Paginator(unread if unread_only else notices, 12).get_page(request.GET.get("page"))
    return render(request, "announcements/feed.html", {
        "page": page, "unread_count": unread.count(), "unread_only": unread_only,
    })


@login_required
@feature_required("announcements", action="view")
def announcements_hub(request):
    """Admin/HR management page: create, edit, and deactivate/delete
    announcements. Reading announcements themselves (the notification bell,
    dashboard banners) is open to every role -- only managing them is
    gated."""
    companies = Company.objects.filter(status="active").order_by("name")
    company_id = request.GET.get("company_id")
    selected_company = companies.filter(id=company_id).first() if company_id else None

    qs = Announcement.objects.select_related("company", "created_by")
    if selected_company:
        qs = qs.filter(Q(company=selected_company) | Q(company__isnull=True))

    page = Paginator(qs.order_by("-created_at", "-pk"), 20).get_page(request.GET.get("page"))
    return render(request, "announcements/hub.html", {
        "companies": companies,
        "selected_company": selected_company,
        "page": page,
        "current_time": timezone.now(),
        "priority_choices": Announcement.PRIORITY_CHOICES,
    })


@login_required
@create_or_edit_required(
    "announcements",
    lambda request, **kw: "edit" if request.POST.get("announcement_id") else "create",
)
@require_http_methods(["POST"])
def save_announcement(request):
    announcement_id = request.POST.get("announcement_id")
    company_id = request.POST.get("company_id")  # blank = all companies
    title = (request.POST.get("title") or "").strip()
    body = (request.POST.get("body") or "").strip()
    priority = request.POST.get("priority") or Announcement.PRIORITY_NORMAL
    is_active = request.POST.get("is_active") == "on"
    expires_at_raw = (request.POST.get("expires_at") or "").strip()

    if not title or not body:
        return JsonResponse({"success": False, "error": "Title and message are required."}, status=400)
    if priority not in dict(Announcement.PRIORITY_CHOICES):
        return JsonResponse({"success": False, "error": "Invalid priority."}, status=400)

    from django.utils.dateparse import parse_datetime
    expires_at = parse_datetime(expires_at_raw) if expires_at_raw else None
    if expires_at_raw and expires_at is None:
        return JsonResponse({"success": False, "error": "Invalid expiry date/time."}, status=400)

    if announcement_id:
        announcement = get_object_or_404(Announcement, pk=announcement_id)
    else:
        announcement = Announcement(created_by=request.user)

    announcement.company = Company.objects.filter(id=company_id).first() if company_id else None
    announcement.title = title
    announcement.body = body
    announcement.priority = priority
    announcement.is_active = is_active
    announcement.expires_at = expires_at
    announcement.save()

    # Browser push is opt-in and best-effort. The announcement remains fully
    # available in the in-app bell even when VAPID is not configured.
    if not announcement_id:
        from .services.push_notifications import send_push_notification
        recipients = User.objects.filter(is_active=True)
        if announcement.company_id:
            recipients = recipients.filter(employee_profile__company_id=announcement.company_id)
        for recipient in recipients.iterator():
            send_push_notification(
                recipient,
                category="announcements",
                title=announcement.title,
                body=announcement.body[:240],
                url=request.build_absolute_uri(reverse("announcement-feed")),
            )

    return JsonResponse({"success": True, "announcement_id": announcement.id})


@login_required
@feature_required("announcements", action="edit")
@require_http_methods(["POST"])
@feature_required("archive_records", action="edit")
def delete_announcement(request, pk):
    announcement = get_object_or_404(Announcement, pk=pk)
    announcement.is_active = False
    announcement.save(update_fields=["is_active"])
    return JsonResponse({"success": True})


@login_required
def announcements_api(request):
    """Currently-visible announcements for the logged-in user, each flagged
    is_read, for the notification bell dropdown. Open to every role --
    reading announcements isn't a managed permission, only creating them is."""
    visible = [a for a in _visible_announcements_for_user(request.user) if a.is_visible_now()]
    read_ids = set(
        AnnouncementRead.objects.filter(user=request.user, announcement__in=visible)
        .values_list("announcement_id", flat=True)
    )
    data = [{
        "id": a.id,
        "title": a.title,
        "body": a.body,
        "priority": a.priority,
        "created_at": a.created_at.strftime("%d %b %Y, %I:%M %p"),
        "is_read": a.id in read_ids,
    } for a in visible]
    return JsonResponse({"announcements": data, "unread_count": sum(1 for d in data if not d["is_read"])})


@login_required
@require_http_methods(["POST"])
def mark_announcement_read(request):
    """Mark one announcement (announcement_id in POST) read, or every
    currently-visible one if announcement_id is omitted (bell's 'Mark all
    as read')."""
    announcement_id = request.POST.get("announcement_id")
    if announcement_id:
        get_object_or_404(Announcement, pk=announcement_id)
        AnnouncementRead.objects.get_or_create(announcement_id=announcement_id, user=request.user)
    else:
        visible = [a for a in _visible_announcements_for_user(request.user) if a.is_visible_now()]
        for a in visible:
            AnnouncementRead.objects.get_or_create(announcement=a, user=request.user)
    return JsonResponse({"success": True})


# Config-driven restore for every model whose "Delete" button was converted
# to a soft delete (archive). Restore has no per-model business logic beyond
# "flip the field back and log it" -- unlike archiving, which keeps its
# divergent guards (SalaryIncrement.is_processed, HolidayType in-use check,
# etc.) in each model's own delete_* view, so those stay separate functions.
ARCHIVABLE = {
    "branch":          dict(model=Branch, field="is_active", restore_value=True,
                             feature=("branch_management", "edit"), list_url="create-branch"),
    "company":         dict(model=Company, field="status", restore_value="active",
                             feature=("company_management", "edit"), list_url="create-company"),
    "employee":        dict(model=Employee, field="status", restore_value="Active",
                             feature=("employee_records", "edit"), list_url="employee_create"),
    "holiday":         dict(model=Holiday, field="is_active", restore_value=True,
                             feature=("holiday_calendar", "edit"), list_url="holiday-calendar"),
    "holidaytype":     dict(model=HolidayType, field="is_active", restore_value=True,
                             feature=("holiday_calendar", "edit"), list_url="holiday-dashboard"),
    "halfdayscenario": dict(model=HalfDayScenario, field="is_active", restore_value=True,
                             feature=("holiday_calendar", "edit"), list_url="holiday-calendar"),
    "shiftassignment": dict(model=ShiftAssignment, field="is_active", restore_value=True,
                             feature=("shift_roster", "edit"), list_url=None),
    "salaryincrement": dict(model=SalaryIncrement, field="is_active", restore_value=True,
                             feature=("salary_structure", "edit"), list_url=None),
    "offboarding":     dict(model=Offboarding, field="is_active", restore_value=True,
                             feature=("offboarding", "edit"), list_url=None),  # AJAX, matches offboarding_delete's JSON response
}

_RESTORE_ACTIONS = {
    "employee": AuditLog.Action.EMPLOYEE_RESTORED,
    "offboarding": AuditLog.Action.OFFBOARDING_RESTORED,
}


@login_required
@require_http_methods(["POST"])
def restore_record(request, model_type, pk):
    cfg = ARCHIVABLE.get(model_type)
    if cfg is None:
        raise Http404
    if not (request.user.is_superuser or request.user.is_staff
            or (has_feature_permission(request.user, *cfg["feature"])
                and has_feature_permission(request.user, "archive_records", "edit"))):
        raise PermissionDenied

    obj = get_object_or_404(cfg["model"], pk=pk)
    setattr(obj, cfg["field"], cfg["restore_value"])
    obj.save(update_fields=[cfg["field"]])

    action = _RESTORE_ACTIONS.get(model_type, AuditLog.Action.RECORD_RESTORED)
    log_audit(request.user, action, obj, summary=f"Restored {cfg['model'].__name__} #{obj.pk}")

    if cfg["list_url"]:
        messages.success(request, f"{cfg['model'].__name__} restored.")
        return redirect(cfg["list_url"])
    return JsonResponse({"success": True})


@login_required
@feature_required("audit_log", action="view")
def audit_log_view(request):
    """Filterable, paginated list of curated sensitive-action audit rows.
    Company-scoped for non-global users, same as _visible_announcements_for_user."""
    qs = AuditLog.objects.select_related("actor", "employee", "company").all()

    user_company = get_user_company(request.user)
    if user_company:
        qs = qs.filter(company=user_company)
    elif not user_has_global_access(request.user):
        qs = qs.none()

    actor_id = request.GET.get("actor_id")
    if actor_id:
        qs = qs.filter(actor_id=actor_id)

    action = request.GET.get("action")
    if action:
        qs = qs.filter(action=action)

    date_from = request.GET.get("date_from")
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)

    date_to = request.GET.get("date_to")
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)

    search = (request.GET.get("q") or "").strip()
    if search:
        qs = qs.filter(Q(summary__icontains=search) | Q(target_repr__icontains=search))

    paginator = Paginator(qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    actors = User.objects.filter(audit_logs__isnull=False).distinct().order_by("username")

    return render(request, "audit/audit_log.html", {
        "page_obj": page_obj,
        "actors": actors,
        "action_choices": AuditLog.Action.choices,
        "selected_actor_id": actor_id,
        "selected_action": action,
        "date_from": date_from,
        "date_to": date_to,
        "search": search,
    })


@login_required
@feature_required("company_settings_broadcast", action="edit")
@require_http_methods(["POST"])
def broadcast_settings_to_all_companies(request):
    """Copy all settings from one company to all other active companies."""
    source_company_id = request.POST.get('source_company_id')
    if not source_company_id:
        return JsonResponse({'success': False, 'error': 'Source company ID is required.'}, status=400)

    try:
        source_company = Company.objects.get(pk=source_company_id, status='active')
    except Company.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Company not found.'}, status=400)

    try:
        source_payroll = PayrollSettings.objects.get(company=source_company)
    except PayrollSettings.DoesNotExist:
        return JsonResponse({
            'success': False,
            'error': f'No payroll settings found for "{source_company.name}". Please save settings first, then broadcast.'
        }, status=400)

    source_leave, _ = LeaveSettings.objects.get_or_create(company=source_company)
    source_policy, _ = LeaveCreditPolicy.objects.get_or_create(company=source_company)

    EXCLUDE = {'id', 'company', 'company_id', 'created_at', 'updated_at'}

    payroll_fields = {f.name: getattr(source_payroll, f.name) for f in PayrollSettings._meta.fields if f.name not in EXCLUDE}
    leave_fields   = {f.name: getattr(source_leave,   f.name) for f in LeaveSettings._meta.fields   if f.name not in EXCLUDE}
    policy_fields  = {f.name: getattr(source_policy,  f.name) for f in LeaveCreditPolicy._meta.fields if f.name not in EXCLUDE}

    target_companies = Company.objects.filter(status='active').exclude(pk=source_company_id)
    updated = 0
    errors = []

    for company in target_companies:
        try:
            with transaction.atomic():
                # PayrollSettings
                ps, _ = PayrollSettings.objects.get_or_create(company=company)
                old_fy = ps.financial_year_start_month
                for field, value in payroll_fields.items():
                    setattr(ps, field, value)
                ps.save()
                # Regenerate earned leaves
                if old_fy != ps.financial_year_start_month:
                    MonthlyEarnedLeaves.objects.filter(payroll_settings=ps, is_auto_generated=True).delete()
                MonthlyEarnedLeaves.generate_for_payroll_settings(ps)
                MonthlyEarnedLeaves.sync_with_payroll_settings(ps)

                # LeaveSettings
                ls, _ = LeaveSettings.objects.get_or_create(company=company)
                for field, value in leave_fields.items():
                    setattr(ls, field, value)
                ls.save()

                # LeaveCreditPolicy
                lcp, _ = LeaveCreditPolicy.objects.get_or_create(company=company)
                for field, value in policy_fields.items():
                    setattr(lcp, field, value)
                lcp.save()

                updated += 1
        except Exception as e:
            errors.append(f"{company.name}: {str(e)}")

    msg = f'Settings from "{source_company.name}" applied to {updated} company(ies).'
    if errors:
        msg += f' Errors: {"; ".join(errors)}'

    return JsonResponse({
        'success': updated > 0 or len(errors) == 0,
        'message': msg,
        'updated_count': updated,
        'errors': errors,
    })


@login_required
def advance_list(request):
    """Advances. Anyone holding advances:view sees the whole company's;
    everyone else sees only their own, which is what makes "I can check my
    own advance" work without handing out a company-wide grant."""
    can_see_all = (
        request.user.is_superuser or request.user.is_staff
        or has_feature_permission(request.user, "advances", "view")
    )
    own_employee = getattr(request.user, "employee_profile", None)
    if not can_see_all and own_employee is None:
        raise PermissionDenied

    status_filter = request.GET.get('status', '').strip()
    search = request.GET.get('q', '').strip()

    qs = AdvanceMaster.objects.select_related('employee').annotate(
        schedules_paid=Count('schedules', filter=Q(schedules__status='paid'))
    ).order_by('-created_at', '-pk')
    if not can_see_all:
        qs = qs.filter(employee=own_employee)

    if status_filter in ('active', 'completed', 'awaiting_approval', 'rejected'):
        qs = qs.filter(status=status_filter)

    if search:
        qs = apply_employee_search(qs, search)

    all_qs = AdvanceMaster.objects.all() if can_see_all else AdvanceMaster.objects.filter(employee=own_employee)
    stats = all_qs.aggregate(
        total=Count("pk"), active=Count("pk", filter=Q(status="active")),
        completed=Count("pk", filter=Q(status="completed")),
        outstanding=Sum("outstanding_amount", filter=Q(status="active"), default=0),
    )
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    advances = page.object_list
    for adv in advances:
        paid = adv.advance_amount - adv.outstanding_amount
        adv.paid_amount = paid
        adv.progress = round((paid / adv.advance_amount) * 100) if adv.advance_amount else 0

    return render(request, 'advances/advance_list.html', {
        'advances': advances,
        'page': page,
        'stats': stats,
        'status_filter': status_filter,
        'search': search,
        'can_see_all_advances': can_see_all,
        'can_manage_advances': (
            request.user.is_superuser or request.user.is_staff
            or has_feature_permission(request.user, "advances", "edit")
        ),
        'can_manage_advance_records': _can_manage_advance_records(request.user),
        'can_create_advances': (
            request.user.is_superuser or request.user.is_staff
            or has_feature_permission(request.user, "advances", "create")
        ),
    })


@login_required
@feature_required("advances", action="create")
def advance_create(request):
    """Admin/HR creates an advance."""
    # if not request.user.is_staff:
    #     return HttpResponseBadRequest("Not allowed")

    if request.method == 'POST':
        form = AdvanceCreateForm(request.POST)
        if form.is_valid():
            # Use service create_advance so schedules auto-created
            data = form.cleaned_data
            employee = data['employee']
            amount = data['advance_amount']
            months = data['default_months']
            start_date = data.get('start_date') or None
            adv = create_advance(employee, amount, months, start_date=start_date)
            if _can_approve_advances(request.user):
                messages.success(request, f"Advance created for {employee} - ₹{amount}")
            else:
                adv.status = AdvanceMaster.STATUS_AWAITING_APPROVAL
                adv.save(update_fields=["status"])
                messages.success(request, f"Advance for {employee} - ₹{amount} sent for approval. "
                                          "Nothing is deducted from salary until it is approved.")
            return redirect('advances-list')
    else:
        form = AdvanceCreateForm(initial={'start_date': date.today().replace(day=1)})
    return render(request, 'advances/advance_create.html', {'form': form})


def _can_manage_advance_records(user):
    """Editing or deleting an advance record itself (not just paying or
    skipping an EMI on one) is Admin/Super Admin only -- stricter than the
    ordinary advances:edit grant used elsewhere in this module, which also
    covers the Payroll Officer role."""
    return (
        user.is_superuser or user.is_staff
        or is_admin(user) or is_super_admin(user)
    )


@login_required
def advance_edit(request, pk):
    """Admin/Super Admin only: correct an advance's amount, term or start
    date after the fact. If no EMI has been paid yet, the whole schedule is
    safely rebuilt from scratch. Once a payment exists, the paid/skipped
    EMIs are left alone as history and only the still-pending tail is
    resized to match the new amount/months -- the start date can no longer
    move, since it's already baked into due dates real payments were
    recorded against."""
    adv = get_object_or_404(AdvanceMaster, pk=pk)
    if not _can_manage_advance_records(request.user):
        raise PermissionDenied

    has_payments = adv.payments.exists()
    # Captured before the form touches `adv` -- ModelForm.is_valid() calls
    # construct_instance() internally and mutates the bound instance's
    # fields from cleaned_data even before .save(), so reading "old" values
    # off `adv` after is_valid() would already see the new ones.
    old_amount = adv.advance_amount
    old_months = adv.default_months
    paid_so_far = old_amount - adv.outstanding_amount

    form = AdvanceEditForm(request.POST or None, instance=adv)
    if has_payments:
        form.fields['start_date'].disabled = True

    if request.method == 'POST' and form.is_valid():
        new_amount = form.cleaned_data['advance_amount']
        new_months = form.cleaned_data['default_months']

        if new_amount < paid_so_far:
            form.add_error('advance_amount', f"Can't be less than what's already been paid (₹{paid_so_far}).")
        else:
            with transaction.atomic():
                if not has_payments:
                    # Nothing paid yet -- safe to rebuild the schedule from
                    # scratch with the new numbers, same as a fresh create.
                    adv.schedules.all().delete()
                    adv.advance_amount = new_amount
                    adv.default_months = new_months
                    adv.outstanding_amount = new_amount
                    adv.start_date = form.cleaned_data['start_date']
                    adv.save()
                    parts = distribute_integer_rupees(new_amount, new_months)
                    for i, amt in enumerate(parts):
                        AdvanceSchedule.objects.create(
                            advance=adv, due_month=add_months(adv.start_date, i), scheduled_amount=amt,
                        )
                else:
                    # Payments exist -- keep settled EMIs as history, resize
                    # only the pending tail to match the new total months.
                    adv.advance_amount = new_amount
                    adv.default_months = new_months
                    adv.outstanding_amount = new_amount - paid_so_far
                    adv.save()

                    settled_count = adv.schedules.exclude(status=AdvanceSchedule.STATUS_PENDING).count()
                    target_pending = max(0, new_months - settled_count)
                    pending = list(adv.schedules.filter(status=AdvanceSchedule.STATUS_PENDING).order_by('due_month'))

                    if len(pending) > target_pending:
                        for s in pending[target_pending:]:
                            s.delete()
                    elif len(pending) < target_pending:
                        last = adv.schedules.order_by('due_month').last()
                        next_due = add_months(last.due_month, 1) if last else adv.start_date
                        for _ in range(target_pending - len(pending)):
                            AdvanceSchedule.objects.create(advance=adv, due_month=next_due, scheduled_amount=0)
                            next_due = add_months(next_due, 1)

                    recompute_future_schedule(adv)

                log_audit(
                    request.user, AuditLog.Action.ADVANCE_UPDATED, adv,
                    summary=(
                        f"Updated advance for {adv.employee}: amount ₹{old_amount}→₹{new_amount}, "
                        f"months {old_months}→{new_months}"
                    ),
                )

            messages.success(request, "Advance updated.")
            return redirect('advance-detail', pk=adv.pk)

    return render(request, 'advances/advance_edit.html', {
        'form': form,
        'advance': adv,
        'has_payments': has_payments,
    })


@login_required
@require_POST
def advance_delete(request, pk):
    """Admin/Super Admin only: permanently delete an advance and its whole
    schedule/payment history (cascade). No soft-delete/archive for this
    model, so this is irreversible -- the confirmation lives client-side
    (see advance_list.html / advance_detail.html)."""
    adv = get_object_or_404(AdvanceMaster, pk=pk)
    if not _can_manage_advance_records(request.user):
        raise PermissionDenied

    log_audit(
        request.user, AuditLog.Action.ADVANCE_DELETED, adv,
        summary=f"Deleted advance for {adv.employee} (₹{adv.advance_amount}, outstanding ₹{adv.outstanding_amount})",
    )
    adv.delete()
    messages.success(request, "Advance deleted.")
    return redirect('advances-list')



@login_required
def advance_detail(request, pk):
    """Show schedule, payments, actions (pay/skip). Readable by anyone with
    advances:view, or by the employee the advance belongs to."""
    adv = get_object_or_404(AdvanceMaster, pk=pk)
    if not can_access_employee_record(request.user, adv.employee, "advances", "view"):
        raise PermissionDenied
    # security: if non-staff, ensure this belongs to user
    # if not request.user.is_staff:
    #     try:
    #         if request.user.employee != adv.employee:
    #             return HttpResponseBadRequest("Not allowed")
    #     except:
    #         return HttpResponseBadRequest("Not allowed")

    schedules = adv.schedules.order_by('due_month')
    payments = adv.payments.order_by('-date')
    payment_form = PaymentForm()
    skip_form = SkipMonthForm()
    adv.paid_amount = adv.advance_amount - adv.outstanding_amount
    adv.progress = round((adv.paid_amount / adv.advance_amount) * 100) if adv.advance_amount else 0
    adv.schedules_paid = schedules.filter(status='paid').count()
    adv.schedules_total = schedules.count()
    return render(request, 'advances/advance_detail.html', {
        'advance': adv,
        'next_instalment': schedules.filter(status='pending').first(),
        'schedules': schedules,
        'payments': payments,
        'payment_form': payment_form,
        'skip_form': skip_form,
        # An employee reading their own advance can see the schedule but
        # not pay or skip an instalment -- those endpoints need
        # advances:edit and would only 403 them.
        'can_manage_advances': (
            (request.user.is_superuser or request.user.is_staff
             or has_feature_permission(request.user, "advances", "edit"))
            and adv.status == AdvanceMaster.STATUS_ACTIVE
        ),
        'can_manage_advance_records': _can_manage_advance_records(request.user),
        'can_approve_advance': (
            _can_approve_advances(request.user)
            and adv.status == AdvanceMaster.STATUS_AWAITING_APPROVAL
        ),
    })


def _can_approve_advances(user):
    return user.is_superuser or user.is_staff or has_feature_permission(user, "advances", "approve")


@login_required
@feature_required("advances", action="approve")
@require_POST
def advance_decide(request, pk):
    """Approve or reject an advance awaiting approval. Approved, it starts
    deducting from salary on its schedule; rejected, it never does."""
    adv = get_object_or_404(AdvanceMaster, pk=pk)
    if adv.status != AdvanceMaster.STATUS_AWAITING_APPROVAL:
        messages.error(request, "This advance has already been decided.")
        return redirect('advance-detail', pk=adv.pk)
    decision = request.POST.get("decision")
    if decision == "approve":
        adv.status = AdvanceMaster.STATUS_ACTIVE
        messages.success(request, f"Advance for {adv.employee} approved.")
    elif decision == "reject":
        adv.status = AdvanceMaster.STATUS_REJECTED
        messages.info(request, f"Advance for {adv.employee} rejected.")
    else:
        messages.error(request, "Choose approve or reject.")
        return redirect('advance-detail', pk=adv.pk)
    adv.save(update_fields=["status"])
    return redirect('advance-detail', pk=adv.pk)


@login_required
@feature_required("advances", action="edit")
@require_POST
@transaction.atomic
def pay_advance(request, pk):
    """AJAX / form POST to apply payment."""
    adv = get_object_or_404(AdvanceMaster, pk=pk)
    if adv.status != AdvanceMaster.STATUS_ACTIVE:
        return JsonResponse({'success': False, 'error': f"This advance is {adv.get_status_display().lower()}, so no instalment can be paid or skipped."}, status=400)
    # authorization check
    # if not request.user.is_staff:
    #     try:
    #         if request.user.employee != adv.employee:
    #             return JsonResponse({'error': 'Not allowed'}, status=403)
    #     except:
    #         return JsonResponse({'error': 'Not allowed'}, status=403)

    form = PaymentForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'error': 'Invalid data', 'errors': form.errors}, status=400)
    amount = form.cleaned_data['amount']
    note = form.cleaned_data.get('note', '')

    # Use service to apply payment
    try:
        apply_payment(adv, amount, note=note)
    except Exception as exc:
        return report_unexpected(request, exc, "loading that data", as_json=True)

    schedules = [
        {
            'due_month': s.due_month.strftime('%b %Y'),
            'due_month_iso': s.due_month.strftime('%Y-%m-%d'),
            'scheduled_amount': s.scheduled_amount,
            'paid_amount': s.paid_amount,
            'status': s.status,
        }
        for s in adv.schedules.order_by('due_month')
    ]
    return JsonResponse({
        'success': True,
        'outstanding': adv.outstanding_amount,
        'advance_status': adv.status,
        'schedules': schedules,
    })

@login_required
@feature_required("advances", action="edit")
@require_POST
@transaction.atomic
def skip_advance_month(request, pk):
    """Mark a schedule month as skipped (AJAX). Expects due_month in POST (YYYY-MM-DD)."""
    adv = get_object_or_404(AdvanceMaster, pk=pk)
    if adv.status != AdvanceMaster.STATUS_ACTIVE:
        return JsonResponse({'success': False, 'error': f"This advance is {adv.get_status_display().lower()}, so no instalment can be paid or skipped."}, status=400)
    # if not request.user.is_staff:
    #     try:
    #         if request.user.employee != adv.employee:
    #             return JsonResponse({'error': 'Not allowed'}, status=403)
    #     except:
    #         return JsonResponse({'error': 'Not allowed'}, status=403)

    form = SkipMonthForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'error': 'Invalid data', 'errors': form.errors}, status=400)

    due_month = form.cleaned_data['due_month']
    try:
        skip_month(adv, due_month)
    except ValueError as e:
        return JsonResponse({'error': str(e)}, status=400)
    except Exception as exc:
        return report_unexpected(request, exc, "loading that data", as_json=True)

    schedules = [
        {
            'due_month': s.due_month.strftime('%b %Y'),
            'due_month_iso': s.due_month.strftime('%Y-%m-%d'),
            'scheduled_amount': s.scheduled_amount,
            'paid_amount': s.paid_amount,
            'status': s.status,
        }
        for s in adv.schedules.order_by('due_month')
    ]
    return JsonResponse({
        'success': True,
        'outstanding': adv.outstanding_amount,
        'advance_status': adv.status,
        'schedules': schedules,
    })


@login_required
@feature_required("advances", action="edit")
@require_POST
def revert_skip_view(request, pk):
    adv = get_object_or_404(AdvanceMaster, pk=pk)
    if adv.status != AdvanceMaster.STATUS_ACTIVE:
        return JsonResponse({'success': False, 'error': f"This advance is {adv.get_status_display().lower()}, so no instalment can be paid or skipped."}, status=400)
    due_month = request.POST.get("due_month")

    try:
        due_month = date.fromisoformat(due_month)
        revert_skip(adv, due_month)
    except Exception as e:
        return JsonResponse({"success": False, "error": str(e)}, status=400)

    updated = [
        {
            "due_month": s.due_month.strftime("%b %Y"),
            "due_month_iso": s.due_month.strftime("%Y-%m-%d"),
            "scheduled_amount": s.scheduled_amount,
            "paid_amount": s.paid_amount,
            "status": s.status,
        }
        for s in adv.schedules.order_by("due_month")
    ]
    return JsonResponse({"success": True, "schedules": updated, "advance_status": adv.status})




@login_required
@feature_required("payroll", action="view")
def payroll_run_list(request):
    companies = Company.objects.filter(status="active").order_by("name")
    company_id = request.GET.get("company")
    status_filter = request.GET.get("status")

    runs = PayrollRun.objects.select_related("company").order_by("-month", "-pk")

    if company_id:
        try:
            runs = runs.filter(company_id=int(company_id))
        except ValueError:
            runs = runs.none()
    counts = runs.values("status").annotate(total=Count("pk")).order_by()
    totals = {row["status"]: row["total"] for row in counts}
    if status_filter:
        runs = runs.filter(status=status_filter)
    page = Paginator(runs.annotate(employee_count=Count("records")), 25).get_page(request.GET.get("page"))

    return render(request, "payroll/run_list.html", {
        "runs": page.object_list,
        "page": page,
        "total_runs": sum(totals.values()),
        "companies": companies,
        "selected_company_id": company_id or "",
        "status_filter": status_filter or "",
        "draft_count": totals.get(PayrollRun.STATUS_DRAFT, 0),
        "finalized_count": totals.get(PayrollRun.STATUS_FINALIZED, 0),
        "can_create_payroll_run": (
            request.user.is_superuser or request.user.is_staff
            or has_feature_permission(request.user, "payroll", "create")
        ),
        # Admin can read a payroll run but not create, recalculate or
        # finalize one, so the pages have to render read-only rather than
        # offering controls that 403.
        "can_run_payroll": (
            request.user.is_superuser or request.user.is_staff
            or has_feature_permission(request.user, "payroll", "edit")
        ),
    })


def _compute_payroll_dates(ps, year, m):
    """Return (month_start, month_end) for the given year/month using company's payroll cycle."""
    if ps and ps.from_date and ps.to_date:
        from_day, to_day = ps.from_date, ps.to_date
        if from_day <= to_day:
            # Same-month cycle (e.g. 1 → 30)
            month_start = day_in_month(year, m, from_day)
            month_end = day_in_month(year, m, to_day)
        else:
            # Cross-month cycle (e.g. 27 → 26): month m is the ending month
            month_end = day_in_month(year, m, to_day)
            prev_m = m - 1 if m > 1 else 12
            prev_y = year if m > 1 else year - 1
            month_start = day_in_month(prev_y, prev_m, from_day)
    else:
        # Calendar month fallback
        month_start = date(year, m, 1)
        nxt = month_start.replace(day=28) + timedelta(days=4)
        month_end = nxt - timedelta(days=nxt.day)
    return month_start, month_end


@login_required
@feature_required("payroll", action="create")
def payroll_run_create(request):
    companies = Company.objects.filter(status="active").order_by("name")
    if request.method == "POST":
        company_id = request.POST.get("company")
        month = request.POST.get("month")  # "YYYY-MM"
        if not company_id or not month:
            messages.error(request, "Company and month are required.")
            return render(request, "payroll/run_create.html", {"companies": companies})

        try:
            year, m = map(int, month.split("-"))
        except ValueError:
            messages.error(request, "Invalid month format.")
            return render(request, "payroll/run_create.html", {"companies": companies})

        if company_id == "all":
            created, skipped, blocked, failed = [], [], [], []
            for company in companies:
                ps = PayrollSettings.objects.filter(company=company).first()
                month_start, month_end = _compute_payroll_dates(ps, year, m)
                if PayrollRun.objects.filter(company=company, start_date=month_start, end_date=month_end).exists():
                    skipped.append(company.name)
                    continue
                pending = pending_approvals_for_payroll(company, month_start, month_end)
                if pending:
                    blocked.append(pending_approvals_message(company, month_start, month_end, pending))
                    continue
                # create_payroll_run is atomic per company, so a company that
                # fails leaves no half-built run of its own. What was missing
                # was saying so: the exception propagated as a 500 and the
                # companies already created went unreported, so the operator
                # had no idea which half of the batch had happened.
                try:
                    create_payroll_run(company, month_start, month_end)
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Payroll run creation failed for %s", company)
                    failed.append(company.name)
                    continue
                created.append(company.name)
            for message in blocked:
                messages.error(request, message)
            if failed:
                messages.error(
                    request,
                    f"Payroll run could not be created for {len(failed)} "
                    f"compan{'y' if len(failed) == 1 else 'ies'}: {', '.join(failed)}. "
                    f"The others below were created; re-run for these once the "
                    f"cause is fixed."
                )

            if created:
                messages.success(
                    request,
                    f"Payroll runs created for {len(created)} compan{'y' if len(created) == 1 else 'ies'}: "
                    f"{', '.join(created)}."
                )
            if skipped:
                messages.warning(
                    request,
                    f"Skipped {len(skipped)} compan{'y' if len(skipped) == 1 else 'ies'} that already had a run "
                    f"for this period: {', '.join(skipped)}."
                )
            if not created and not skipped and not blocked and not failed:
                messages.error(request, "No active companies found.")
            return redirect("payroll-run-list")

        company = get_object_or_404(Company, id=company_id)
        ps = PayrollSettings.objects.filter(company=company).first()
        month_start, month_end = _compute_payroll_dates(ps, year, m)

        if PayrollRun.objects.filter(company=company, start_date=month_start, end_date=month_end).exists():
            messages.error(
                request,
                f"A payroll run already exists for {month_start:%d %b %Y} – {month_end:%d %b %Y}."
            )
            return render(request, "payroll/run_create.html", {"companies": companies})

        pending = pending_approvals_for_payroll(company, month_start, month_end)
        if pending:
            messages.error(request, pending_approvals_message(company, month_start, month_end, pending))
            return render(request, "payroll/run_create.html", {"companies": companies, "pending_approvals": pending})

        run = create_payroll_run(company, month_start, month_end)
        messages.success(request, f"Payroll run created: {month_start:%d %b %Y} – {month_end:%d %b %Y}")
        return redirect("payroll-run-detail", run_id=run.id)

    return render(request, "payroll/run_create.html", {"companies": companies})


@login_required
@feature_required("payroll", action="view")
def payroll_period_preview(request):
    """AJAX: return payroll period dates for a given company + month."""
    company_id = request.GET.get("company_id")
    month = request.GET.get("month")  # "YYYY-MM"
    if not company_id or not month:
        return JsonResponse({"error": "Missing params"}, status=400)
    try:
        year, m = map(int, month.split("-"))
        company = Company.objects.get(id=company_id)
    except Exception:
        return JsonResponse({"error": "Invalid params"}, status=400)

    ps = PayrollSettings.objects.filter(company=company).first()
    start, end = _compute_payroll_dates(ps, year, m)

    existing = PayrollRun.objects.filter(company=company, start_date=start, end_date=end).first()
    return JsonResponse({
        "start": start.strftime("%d %b %Y"),
        "end": end.strftime("%d %b %Y"),
        "days": (end - start).days + 1,
        "existing_id": existing.id if existing else None,
    })

@login_required
@feature_required("payroll", action="view")
def payroll_run_detail(request, run_id):
    run = get_object_or_404(PayrollRun, id=run_id)
    records = run.records.select_related("employee").all()
    settings = PayrollSettings.objects.filter(company=run.company).first()
    pending = (pending_approvals_for_payroll(run.company, run.start_date, run.end_date)
               if run.status != PayrollRun.STATUS_FINALIZED and run.company else [])
    return render(request, "payroll/run_detail.html", {
        "run": run, "records": records, "settings": settings,
        "pending_approvals": pending,
        # Finalizing (locking the month) is its own right: Payroll -> Approve.
        "can_finalize_payroll": (
            request.user.is_superuser or request.user.is_staff
            or has_feature_permission(request.user, "payroll", "approve")
        ),
        # Admin can read a payroll run but not create, recalculate or
        # finalize one, so the pages have to render read-only rather than
        # offering controls that 403.
        "can_run_payroll": (
            request.user.is_superuser or request.user.is_staff
            or has_feature_permission(request.user, "payroll", "edit")
        ),
    })

@login_required
@feature_required("payroll", action="edit")
@require_POST
def record_payment_date(request, record_id):
    records = PayrollRecord.objects.select_related("payroll", "employee")
    if not user_has_global_access(request.user):
        company = get_user_company(request.user)
        if company is None:
            raise PermissionDenied
        records = records.filter(payroll__company=company)
    record = get_object_or_404(records, pk=record_id)
    run = record.payroll
    if run.status != PayrollRun.STATUS_FINALIZED or record.net_salary <= 0:
        return HttpResponseBadRequest("Payment dates require a finalized payslip with positive net pay.")
    try:
        paid_on = date.fromisoformat(request.POST.get("payment_date", ""))
    except ValueError:
        return HttpResponseBadRequest("Enter a valid payment date.")
    if paid_on > timezone.localdate():
        return HttpResponseBadRequest("Enter today or an earlier payment date.")
    previous = record.payment_date.isoformat() if record.payment_date else ""
    if paid_on != record.payment_date:
        if request.POST.get("previous") != previous:
            return HttpResponse("The payment date changed. Reload the payroll run to review it.", status=409)
        with transaction.atomic():
            updated = records.filter(pk=record.pk, payment_date=record.payment_date).update(payment_date=paid_on)
            if not updated:
                return HttpResponse("The payment date changed. Reload the payroll run to review it.", status=409)
            log_audit(request.user, AuditLog.Action.PAYROLL_PAYMENT_RECORDED, record, company=run.company,
                      summary=f"Recorded salary payment date for {run.month:%B %Y}",
                      changes={"payment_date": {"old": previous or None, "new": paid_on.isoformat()}})
    messages.success(request, "Salary payment date recorded.")
    return redirect("payroll-run-detail", run_id=run.pk)


@login_required
@feature_required("payroll", action="edit")
@require_POST
def payroll_record_update(request, record_id):
    record = get_object_or_404(PayrollRecord, id=record_id)
    if record.payroll.status == PayrollRun.STATUS_FINALIZED:
        return JsonResponse({"success": False, "error": "Payroll finalized"}, status=400)
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception:
        return HttpResponseBadRequest("Invalid JSON")

    # apply edits to record fields
    editable = ["total_days", "present_days", "leave_without_pay", "professional_tax", "advance", "tds", "other_deductions"]
    manual = {}
    for k in editable:
        if k in payload:
            try:
                val = Decimal(payload[k])
            except Exception:
                val = Decimal(0)
            if k == "total_days":
                val = int(val)
            setattr(record, k, val)
            manual[k] = float(val)

    # PF/ESIC auto-calculate from Basic/LWP unless the frontend says the
    # user actually typed into that field (see the *_manual flags from
    # run_detail.html). Only then do we lock it in as a manual override —
    # and if a field was manually set on some earlier save but isn't this
    # time, clear that stale override so it goes back to auto-calculating
    # instead of silently resurrecting on the next Recalculate/Finalize.
    for auto_field in ("pf_employee", "esic_employee"):
        if payload.get(f"{auto_field}_manual"):
            try:
                val = Decimal(payload.get(auto_field, 0))
            except Exception:
                val = Decimal(0)
            setattr(record, auto_field, val)
            manual[auto_field] = float(val)
        elif auto_field in (record.manual_override or {}):
            del record.manual_override[auto_field]

    # save then recalc authoritative
    record.save()
    recalc_and_save_record(record, manual_overrides=manual)

    # Push Total Days / Present Days / LWP overrides back into the matching
    # LeaveBalance row so Payroll and Leave Balance never show conflicting
    # numbers for the same employee/period. LWP is marked overridden so a
    # later leave-balance recalculation preserves it instead of silently
    # reverting this edit (same protection the Leave Balance screen's own
    # manual LWP edit already gets).
    if any(k in manual for k in ("total_days", "present_days", "leave_without_pay")):
        run = record.payroll
        lb = (
            LeaveBalance.objects.filter(employee=record.employee, period_to_date=run.end_date).first()
            or LeaveBalance.objects.filter(
                employee=record.employee,
                period_from_date__lte=run.end_date,
                period_to_date__gte=run.start_date,
                period_to_date__isnull=False,
            ).order_by('-period_to_date').first()
        )
        if lb:
            if "total_days" in manual:
                lb.total_number_of_days = int(record.total_days)
            if "present_days" in manual:
                lb.number_of_days_present = record.present_days
            if "leave_without_pay" in manual:
                lb.leave_without_pay = record.leave_without_pay
                lb.lwp_overridden = True
            lb.save()

    return JsonResponse({
        "success": True,
        "record": {
            "id": record.id,
            "net_salary": float(record.net_salary),
            "total_deductions": float(record.total_deductions),
            "calculation_breakdown": record.calculation_breakdown
        }
    })

@login_required
@feature_required("payroll", action="edit")
@require_POST
def payroll_run_recalculate(request, run_id):
    run = get_object_or_404(PayrollRun, id=run_id)
    if run.status == PayrollRun.STATUS_FINALIZED:
        return JsonResponse({"success": False, "error": "This payroll run is already finalized."}, status=400)
    result = recalculate_payroll_run(run)
    return JsonResponse({"success": True, **result})


@login_required
@feature_required("payroll", action="approve")
@require_POST
def payroll_run_finalize(request, run_id):
    run = get_object_or_404(PayrollRun, id=run_id)
    if run.status == PayrollRun.STATUS_FINALIZED:
        return JsonResponse({"success": False, "error": "This payroll run is already finalized."}, status=400)
    pending = pending_approvals_for_payroll(run.company, run.start_date, run.end_date) if run.company else []
    if pending:
        return JsonResponse({"success": False,
                             "error": pending_approvals_message(run.company, run.start_date, run.end_date, pending)},
                            status=400)
    record_count = run.records.count()
    # One transaction for the whole run: recalculating every record and
    # then marking the run finalized is a single operation on pay data.
    # Without this, a failure on one employee left the records before it
    # rewritten, the records after it stale, and the run still in draft.
    with transaction.atomic():
        for rec in run.records.all():
            recalc_and_save_record(rec, manual_overrides=rec.manual_override or {})
        run.status = PayrollRun.STATUS_FINALIZED
        run.save()

    log_audit(request.user, AuditLog.Action.PAYROLL_FINALIZED, run, company=run.company,
               summary=f"Finalized payroll for {run.month:%b %Y} ({run.company}) — {record_count} record(s)")

    return JsonResponse({"success": True})




from openpyxl import Workbook
from django.http import HttpResponse
from .models import PayrollRun, PayrollRecord

@login_required
@feature_required("payroll", action="view")
def payroll_export_excel(request, run_id):
    run = PayrollRun.objects.get(id=run_id)
    records = PayrollRecord.objects.filter(payroll=run)   # ✅ FIXED FIELD NAME

    wb = Workbook()
    ws = wb.active
    ws.title = f"Payroll {run.month.strftime('%b %Y')}"

    headers = [
        "Employee Code", "Name", "Designation", "Branch",
        "Gross CTC", "Basic (PM)", "HRA (PM)", "Sp Allow (PM)", "Stat Bonus (PM)",
        "Allowance1", "Allowance2",
        "Total Days", "Present Days", "Leave Taken", "Leave Without Pay",  # LWP included
        "Basic Processed", "HRA Processed", "Sp Allow Processed", "Stat Bonus Processed",
        "Allowance1 Processed", "Allowance2 Processed", "Gross Processed",
        "PF (EE)", "Professional Tax", "Advance", "ESIC (EE)", "TDS", "Other Deductions",
        "Total Deductions", "Net Pay"
    ]

    ws.append(headers)

    for r in records:
        ws.append([
            r.employee_code, r.employee_name, r.designation, r.branch_name,
            float(r.gross_ctc), float(r.basic_pm), float(r.hra_pm), float(r.sp_allowance_pm), float(r.stat_bonus_pm),
            float(r.allowance1_pm), float(r.allowance2_pm),
            r.total_days, float(r.present_days), float(r.leave_taken), float(r.leave_without_pay),
            float(r.basic_processed), float(r.hra_processed), float(r.sp_allowance_processed), float(r.stat_bonus_processed),
            float(r.allowance1_processed), float(r.allowance2_processed), float(r.gross_processed),
            float(r.pf_employee), float(r.professional_tax), float(r.advance), float(r.esic_employee), float(r.tds), float(r.other_deductions),
            float(r.total_deductions), float(r.net_salary)
        ])

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    filename = f"Payroll_{run.month.strftime('%b_%Y')}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'

    wb.save(response)
    return response




from django.template.loader import get_template
from xhtml2pdf import pisa
from django.http import HttpResponse
from io import BytesIO

@login_required
@feature_required("payroll", action="view")
def payroll_export_pdf(request, run_id):
    run = PayrollRun.objects.get(id=run_id)
    records = PayrollRecord.objects.filter(payroll=run)   # ✅ FIXED FIELD NAME

    template = get_template("payroll/payroll_pdf_template.html")
    html = template.render({"run": run, "records": records})

    pdf_file = BytesIO()
    pisa_status = pisa.CreatePDF(html, dest=pdf_file)

    if pisa_status.err:
        return HttpResponse("PDF generation failed", status=500)

    response = HttpResponse(pdf_file.getvalue(), content_type="application/pdf")
    response['Content-Disposition'] = f'attachment; filename="Payroll_{run.month.strftime("%b_%Y")}.pdf"'

    return response


# ---------------------------------------------------------------------------
# SALARY SLIP
# ---------------------------------------------------------------------------

def _slip_amount(value):
    """Whole rupees with Indian digit grouping (1,23,456); zero shows as "-"."""
    n = int(Decimal(value or 0).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if n == 0:
        return "-"
    sign, s = ("-" if n < 0 else ""), str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return sign + s


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
         "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _words_below_1000(n):
    words = []
    if n >= 100:
        words += [_ONES[n // 100], "Hundred"]
        n %= 100
    if n >= 20:
        words.append(_TENS[n // 10])
        n %= 10
    if n:
        words.append(_ONES[n])
    return words


def _amount_in_words(value):
    """Whole rupees in words, Indian style: 1,23,456 -> "Rupees One Lakh
    Twenty Three Thousand Four Hundred Fifty Six Only"."""
    n = int(Decimal(value or 0).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if n == 0:
        return "Rupees Zero Only"
    sign = "Minus " if n < 0 else ""
    n = abs(n)
    words = []
    for size, name in ((10 ** 7, "Crore"), (10 ** 5, "Lakh"), (10 ** 3, "Thousand")):
        if n >= size:
            # Above 99 crore the crore count itself is spelled out the same way.
            count = n // size
            words += (_amount_in_words(count)[len("Rupees "):-len(" Only")].split() if count >= 1000
                      else _words_below_1000(count)) + [name]
            n %= size
    words += _words_below_1000(n)
    return f"Rupees {sign}{' '.join(words)} Only"


def _slip_days(value):
    """Day counts without a pointless ".00" (27, not 27.00) but keeping half days (26.5)."""
    d = Decimal(value or 0).normalize()
    return f"{d:f}"


def _slip_days_paid(record):
    return max(Decimal(record.total_days or 0) - Decimal(record.leave_without_pay or 0), Decimal(0))


def _can_view_all_salary_slips(user):
    """Payroll officers/admins see anyone's slips (the same grant
    salary_slip_view has always required for other people's slips);
    everyone else sees only their own."""
    return user.is_superuser or user.is_staff or has_feature_permission(user, "payroll", "edit")


def _pdf_media_path(uri, rel):
    """xhtml2pdf link_callback: map /media/... URLs (the company logo) to
    files on disk; leave anything else alone."""
    if uri.startswith(settings.MEDIA_URL):
        path = os.path.normpath(os.path.join(settings.MEDIA_ROOT, uri[len(settings.MEDIA_URL):]))
        if path.startswith(os.path.normpath(settings.MEDIA_ROOT)) and os.path.isfile(path):
            return path
    return uri


def _pdf_response(template_name, context, filename):
    html = get_template(template_name).render(context)
    buf = BytesIO()
    if pisa.CreatePDF(html, dest=buf, link_callback=_pdf_media_path).err:
        return HttpResponse('PDF generation failed', status=500)
    resp = HttpResponse(buf.getvalue(), content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    return resp


def _slip_components(record):
    earnings = [
        ("Basic Salary", record.basic_pm, record.basic_processed),
        ("H.R.A", record.hra_pm, record.hra_processed),
        ("Statutory Bonus", record.stat_bonus_pm, record.stat_bonus_processed),
        ("Special Allowance", record.sp_allowance_pm, record.sp_allowance_processed),
        ("Allowance 1", record.allowance1_pm, record.allowance1_processed),
        ("Allowance 2", record.allowance2_pm, record.allowance2_processed),
    ]
    earnings = [e for e in earnings if _slip_amount(e[1]) != "-" or _slip_amount(e[2]) != "-"]
    deductions = [
        ("Employee Provident Fund", record.pf_employee),
        ("ESIC", record.esic_employee),
        ("Professional Tax", record.professional_tax),
        ("T D S", record.tds),
        ("Staff Advance", record.advance),
        ("Other Deductions", record.other_deductions),
    ]
    deductions = [d for d in deductions if _slip_amount(d[1]) != "-"]

    return earnings, deductions


@login_required
def salary_slip_view(request, record_id):
    record = get_object_or_404(
        PayrollRecord.objects.select_related('payroll', 'payroll__company', 'employee'),
        id=record_id,
    )
    employee = record.employee
    if not can_access_employee_record(request.user, employee, "payroll", "edit"):
        raise PermissionDenied
    # A draft run's numbers can still change, so employees only ever see
    # slips from finalized runs (matching what their dashboard lists).
    if record.payroll.status != PayrollRun.STATUS_FINALIZED and not _can_view_all_salary_slips(request.user):
        raise Http404
    company  = record.payroll.company

    # Only components with a value appear on the slip.
    earnings, deductions = _slip_components(record)

    # Pad to a fixed body height so the slip keeps the same shape whatever
    # the employee's component mix.
    body_rows = max(8, len(earnings), len(deductions))
    rows = []
    for i in range(body_rows):
        e = earnings[i] if i < len(earnings) else None
        d = deductions[i] if i < len(deductions) else None
        rows.append({
            "earning": e[0] if e else "",
            "gross": _slip_amount(e[1]) if e else "",
            "payable": _slip_amount(e[2]) if e else "",
            "deduction": d[0] if d else "",
            "amount": _slip_amount(d[1]) if d else "",
        })

    context = {
        'record':       record,
        'run':          record.payroll,
        'employee':     employee,
        'company':      company,
        'rows':         rows,
        'days_paid':    _slip_days(_slip_days_paid(record)),
        'lwp':          _slip_days(record.leave_without_pay),
        'total_gross':  _slip_amount(sum(Decimal(e[1] or 0) for e in earnings)),
        'total_payable': _slip_amount(sum(Decimal(e[2] or 0) for e in earnings)),
        'total_deductions': _slip_amount(record.total_deductions),
        'net_pay':      _slip_amount(record.net_salary),
        'net_pay_words': _amount_in_words(record.net_salary),
        'is_pdf':       request.GET.get('format') == 'pdf',
    }

    if context['is_pdf']:
        return _pdf_response(
            'payroll/salary_slip.html', context,
            f"SalarySlip_{employee.employee_code or employee.id}_{record.payroll.month.strftime('%b_%Y')}.pdf",
        )

    return render(request, 'payroll/salary_slip.html', context)


def _natural_key(text):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text or "")]


@login_required
def salary_slips_list(request):
    """Every salary slip for one employee, across all months/years, with
    per-month view/download and a "combine selected months" action.
    Employees get their own finalized slips; payroll officers/admins can
    pick any employee and also see draft-run slips (marked as such)."""
    can_view_all = _can_view_all_salary_slips(request.user)
    own_employee = getattr(request.user, "employee_profile", None)
    if not can_view_all and own_employee is None:
        raise PermissionDenied

    employee = own_employee
    employee_choices = []
    if can_view_all:
        employee_choices = sorted(
            Employee.objects.filter(payrollrecord__isnull=False).distinct(),
            key=lambda e: _natural_key(e.employee_code),
        )
        # A non-numeric ?employee= -- a hand-edited or stale URL -- used to
        # raise ValueError out of the ORM and return a 500 rather than a 404.
        emp_id = request.GET.get("employee", "").strip()
        if emp_id:
            if not emp_id.isdigit():
                raise Http404("No employee matches the given query.")
            employee = get_object_or_404(Employee, pk=emp_id)

    records, years = [], []
    selected_year = request.GET.get("year", "")
    if employee is not None:
        qs = (
            PayrollRecord.objects.filter(employee=employee)
            .select_related("payroll")
            .order_by("-payroll__month", "-payroll__start_date")
        )
        if not can_view_all:
            qs = qs.filter(payroll__status=PayrollRun.STATUS_FINALIZED)
        years = sorted({r.payroll.month.year for r in qs}, reverse=True)
        if selected_year.isdigit():
            qs = qs.filter(payroll__month__year=int(selected_year))
        records = list(qs)
        for r in records:
            r.days_paid_display = _slip_days(_slip_days_paid(r))

    selected_id = request.GET.get("slip")
    selected = next((r for r in records if str(r.pk) == selected_id), records[0] if records else None)
    overview = {}
    if selected:
        earnings, deductions = _slip_components(selected)
        account = (employee.salary_account_number or "").strip()
        overview = {
            "account_suffix": account[-4:] if len(account) > 4 and account[-4:].isdigit() else "",
            "earnings": [(label, _slip_amount(amount)) for label, _, amount in earnings if _slip_amount(amount) != "-"],
            "deductions": [(label, _slip_amount(amount)) for label, amount in deductions],
            "gross": _slip_amount(selected.gross_processed) if selected.gross_processed else "0",
            "net": _slip_amount(selected.net_salary) if selected.net_salary else "0",
            "deducted": _slip_amount(selected.total_deductions) if selected.total_deductions else "0",
        }
        if (selected.gross_processed > 0 and selected.net_salary >= 0 and selected.total_deductions >= 0
                and selected.net_salary + selected.total_deductions == selected.gross_processed):
            overview["take_home_pct"] = round(100 * selected.net_salary / selected.gross_processed)
            overview["deduction_pct"] = 100 - overview["take_home_pct"]

    return render(request, "payroll/salary_slips_list.html", {
        "selected": selected, "overview": overview,
        "employee": employee,
        "employee_choices": employee_choices,
        "can_view_all": can_view_all,
        "records": records,
        "years": years,
        "selected_year": selected_year,
    })


@login_required
def salary_slip_statement(request):
    """One combined slip for several months of a single employee: each
    month is a row (days, earnings, deductions, net pay) with a totals row."""
    ids = [i for i in request.GET.getlist("ids") if i.isdigit()]
    if not ids:
        return HttpResponseBadRequest("Select at least one month.")

    records = list(
        PayrollRecord.objects.filter(id__in=ids)
        .select_related("payroll", "payroll__company", "employee")
        .order_by("payroll__month", "payroll__start_date")
    )
    if not records:
        raise Http404
    employees = {r.employee_id for r in records}
    if len(employees) != 1:
        return HttpResponseBadRequest("A combined slip can only cover one employee.")

    employee = records[0].employee
    if not can_access_employee_record(request.user, employee, "payroll", "edit"):
        raise PermissionDenied
    if not _can_view_all_salary_slips(request.user) and any(
        r.payroll.status != PayrollRun.STATUS_FINALIZED for r in records
    ):
        raise Http404

    # A column appears only if some selected month has a value in it; Net
    # Pay always does.
    amount_cols = [
        ("Basic", "basic_processed", False),
        ("H.R.A", "hra_processed", False),
        ("Stat. Bonus", "stat_bonus_processed", False),
        ("Spl. Allow.", "sp_allowance_processed", False),
        ("Allow. 1", "allowance1_processed", False),
        ("Allow. 2", "allowance2_processed", False),
        ("Gross Payable", "gross_processed", False),
        ("EPF", "pf_employee", False),
        ("ESIC", "esic_employee", False),
        ("Prof. Tax", "professional_tax", False),
        ("TDS", "tds", False),
        ("Staff Adv.", "advance", False),
        ("Other Ded.", "other_deductions", False),
        ("Total Ded.", "total_deductions", False),
        ("Net Pay", "net_salary", True),
    ]
    amount_cols = [
        (label, field) for label, field, always in amount_cols
        if always or any(_slip_amount(getattr(r, field)) != "-" for r in records)
    ]
    bold_fields = {"gross_processed", "total_deductions", "net_salary"}
    show_lwp = any(Decimal(r.leave_without_pay or 0) for r in records)

    # Month/Days/LWP take a fixed share; amounts split the rest evenly.
    # Whole-number widths only -- xhtml2pdf ignores fractional percentages.
    fixed = [("Month", 9), ("Days Paid", 6)] + ([("LWP", 5)] if show_lwp else [])
    remaining = 100 - sum(w for _, w in fixed)
    each, extra = divmod(remaining, len(amount_cols))
    widths = [each + (1 if i >= len(amount_cols) - extra else 0) for i in range(len(amount_cols))]
    columns = [{"label": l, "width": w, "num": False} for l, w in fixed] + [
        {"label": label, "width": w, "num": True} for (label, _), w in zip(amount_cols, widths)
    ]

    rows, totals = [], {field: Decimal(0) for _, field in amount_cols}
    total_days_paid = total_lwp = Decimal(0)
    for r in records:
        days_paid = _slip_days_paid(r)
        total_days_paid += days_paid
        total_lwp += Decimal(r.leave_without_pay or 0)
        cells = [
            {"value": r.payroll.month.strftime("%b-%y")
                      + ("" if r.payroll.status == PayrollRun.STATUS_FINALIZED else " (Draft)")},
            {"value": _slip_days(days_paid), "num": True},
        ]
        if show_lwp:
            cells.append({"value": _slip_days(r.leave_without_pay), "num": True})
        for _, field in amount_cols:
            value = Decimal(getattr(r, field) or 0)
            totals[field] += value
            cells.append({"value": _slip_amount(value), "num": True, "bold": field in bold_fields})
        rows.append(cells)

    total_cells = [
        {"value": "Total", "bold": True},
        {"value": _slip_days(total_days_paid), "num": True, "bold": True},
    ] + ([{"value": _slip_days(total_lwp), "num": True, "bold": True}] if show_lwp else []) + [
        {"value": _slip_amount(totals[field]), "num": True, "bold": True} for _, field in amount_cols
    ]

    first, last = records[0].payroll, records[-1].payroll
    context = {
        "employee": employee,
        "latest": records[-1],
        "company": last.company,
        "columns": columns,
        "rows": rows,
        "total_cells": total_cells,
        # Bound the landscape PDF table height so long statements retain legible type.
        "row_groups": [rows[i:i + 16] for i in range(0, len(rows), 16)]
                      if request.GET.get("format") == "pdf" else [rows],
        "net_total": _slip_amount(totals["net_salary"]),
        "net_total_words": _amount_in_words(totals["net_salary"]),
        "month_count": len(records),
        "period_label": first.month.strftime("%b-%y") if first.month == last.month
                        else f"{first.month:%b-%y} to {last.month:%b-%y}",
        "pdf_query": request.GET.urlencode() + "&format=pdf",
        "is_pdf": request.GET.get("format") == "pdf",
    }
    if context["is_pdf"]:
        return _pdf_response(
            "payroll/salary_statement.html", context,
            f"SalaryStatement_{employee.employee_code or employee.id}_{first.month:%b_%Y}_to_{last.month:%b_%Y}.pdf",
        )
    return render(request, "payroll/salary_statement.html", context)


@login_required
def download_empty_excel(request):
    # Create a new Excel workbook
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "attendance_file"

    # (Optional) Add headers only
    headers = [
        "Employee Code",
        "In Time",
        "Out Time",
        "AttendanceDate",
    ]

    ws.append(headers)  # comment this line if you want 100% empty

    # Prepare HTTP response
    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = 'attachment; filename="attendance_file.xlsx"'

    wb.save(response)
    return response





from django.contrib.auth import authenticate, login
from django.shortcuts import render, redirect
from django.contrib import messages

def login_view(request):
    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")

        user = authenticate(request, username=username, password=password)

        if user:
            login(request, user)
            return redirect(role_based_dashboard_url(user))

        else:
            messages.error(request, "Invalid username or password")

    return render(request, "auth/login.html")


from django.contrib.auth import logout

def logout_view(request):
    logout(request)
    return redirect("login")



from django.contrib.auth.models import User, Group

@login_required
@feature_required("user_accounts", action="create")
def create_user_view(request):
    if request.method == "POST":
        employee_id = request.POST.get("employee_id")
        role = request.POST.get("role")

        employee = Employee.objects.get(id=employee_id)

        if employee.user:
            messages.error(request, "User already exists for this employee.")
            return redirect("create-user")

        user = User.objects.create_user(
            username=employee.employee_code,
            email=employee.personal_email,
            password="Temp@123"
        )

        group = Group.objects.get(name=role)
        user.groups.add(group)

        employee.user = user
        employee.force_password_change = True   # 🔥 REQUIRED
        employee.save()

        # Do not put the temp password in the audit summary/changes -- audit
        # rows are visible to every Admin/HR user, no reason to persist a
        # credential there even a temporary one.
        log_audit(request.user, AuditLog.Action.USER_ACCOUNT_CREATED, user, employee=employee,
                   summary=f"Created login for {employee} (username: {user.username}, role: {role})")

        messages.success(
            request,
            f"User created. Username: {user.username}, Password: Temp@123"
        )

        return redirect("create-user")

    employees = Employee.objects.filter(user__isnull=True)
    # Roles come from the actual Group rows in registry order, so adding or
    # renaming a role never leaves this dropdown behind.
    groups_by_name = {g.name: g for g in Group.objects.all()}
    roles = [groups_by_name[name] for name in SYSTEM_ROLES if name in groups_by_name]
    return render(request, "auth/create_user.html", {"employees": employees, "roles": roles})



# views.py
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth import update_session_auth_hash
from django.contrib import messages

from website.utils.password_rules import password_rules

@login_required
def change_password(request):
    if request.method == "POST":
        form = PasswordChangeForm(request.user, request.POST)

        # The demo's logins are shared and published, so a new password
        # here locks out the next visitor. Checked before is_valid() so the
        # refusal does not depend on whether the proposed password was any
        # good -- it is refused either way, and saying "too short" first
        # would be a lie about why. See website/utils/demo_guard.py.
        from .utils.demo_guard import demo_json_refusal, demo_refuses_credential_change
        refusal = demo_json_refusal(request)
        if refusal is not None:
            return refusal
        if demo_refuses_credential_change(request):
            return render(request, "auth/change_password.html", {
                "form": PasswordChangeForm(request.user),
                "password_rules": password_rules(),
            })

        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)

            if hasattr(request.user, "employee_profile"):
                employee = request.user.employee_profile
                employee.force_password_change = False
                employee.save()

            messages.success(request, "✅ Password updated successfully.")

            # Route by role, same as login_view -- redirecting everyone to
            # admin-dashboard unconditionally 403'd an Employee doing their
            # required first-time password change immediately afterward.
            return redirect(role_based_dashboard_url(user))

        else:
            # 🔴 IMPORTANT: show WHY it failed
            messages.error(request, "❌ Password update failed. Please fix the errors below.")
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field}: {error}")

    else:
        form = PasswordChangeForm(request.user)

    # The on-screen checklist is built from the validators actually
    # configured (website/utils/password_rules.py), so switching one off or
    # changing PASSWORD_MIN_LENGTH cannot leave the page promising a rule
    # the server no longer enforces -- or hiding one it does.
    return render(request, "auth/change_password.html", {
        "form": form,
        "password_rules": password_rules(),
    })



# holiday calendar views


# website/views.py - COMPLETE HOLIDAY CALENDAR VIEWS

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from datetime import timedelta, date
import json

from .models import Holiday, HolidayType, MonthlyEarnedLeaves, PayrollSettings, Branch, Company
from .forms import HolidayForm, MonthlyEarnedLeavesForm

# ============================================================================
# HOLIDAY CALENDAR DASHBOARD VIEW
# ============================================================================

@login_required
@require_POST
def calendar_entry_update(request):
    from website.models import CalendarEntry
    from urllib.parse import urlencode
    action = request.POST.get("action")
    text = request.POST.get("text", "").strip()
    if action in {"add", "edit"} and not 1 <= len(text) <= 240:
        return HttpResponseBadRequest("Enter 1 to 240 characters.")
    if action == "add":
        try:
            day = date.fromisoformat(request.POST.get("day", ""))
        except ValueError:
            return HttpResponseBadRequest("Choose a valid day.")
        kind = request.POST.get("kind")
        if kind not in {"note", "task"} or not 2 <= day.year <= 9998:
            return HttpResponseBadRequest("Invalid calendar entry.")
        CalendarEntry.objects.create(owner=request.user, day=day, text=text, kind=kind)
    else:
        key = request.POST.get("entry", "")
        if not key.isascii() or not key.isdigit() or len(key) > 18:
            raise Http404
        entry = get_object_or_404(CalendarEntry, pk=int(key), owner=request.user)
        day = entry.day
        if action == "edit":
            entry.text = text
            entry.save(update_fields=["text"])
        elif action in {"complete", "reopen"} and entry.kind == "task":
            entry.completed = action == "complete"
            entry.save(update_fields=["completed"])
        elif action == "remove":
            entry.delete()
        else:
            return HttpResponseBadRequest("Invalid calendar action.")
    query = {"year": day.year, "month": day.month, "day": day.day}
    company = request.POST.get("company_id")
    if company and company.isascii() and company.isdigit() and len(company) <= 18:
        query["company_id"] = company
    return redirect(reverse("holiday-calendar") + "?" + urlencode(query) + "#day-planner")


@login_required
@require_http_methods(["GET"])
def holiday_calendar_dashboard(request):
    """
    Main Holiday Calendar Dashboard View
    """

    # ----------------------------------------------------
    # 1️⃣ Year & Month handling
    # ----------------------------------------------------
    from website.calendar_observances import month_observances
    from website.models import CalendarEntry
    today = timezone.localdate()
    try:
        year = int(request.GET.get("year", today.year))
        month = int(request.GET.get("month", today.month))
        if not 2 <= year <= 9998 or not 1 <= month <= 12:
            raise ValueError
        default_day = today.day if (year, month) == (today.year, today.month) else 1
        selected_day = date(year, month, int(request.GET.get("day", default_day)))
    except ValueError:
        raise Http404("Invalid calendar date.")
    entries = CalendarEntry.objects.filter(owner=request.user, day__year=year, day__month=month)
    month_name = calendar.month_name[month]

    # ----------------------------------------------------
    # 2️⃣ Company & Payroll Settings resolution
    # ----------------------------------------------------
    _company = get_user_company(request.user)
    # Users not tied to one company pick which company's earned leaves to
    # see; without a choice this used to silently show the first company,
    # so changes made for any other company looked like they hadn't saved.
    settings_companies = []
    if _company is None and user_has_global_access(request.user):
        settings_companies = list(Company.objects.filter(payrollsettings__isnull=False).order_by("name"))
        _cid = request.GET.get('company_id')
        if _cid:
            _company = Company.objects.filter(pk=_cid).first()
        else:
            _company = settings_companies[0] if settings_companies else None
    payroll_settings = PayrollSettings.objects.filter(company=_company).first() if _company else None

    # ----------------------------------------------------
    # 3️⃣ Auto-create Monthly Earned Leaves (CRITICAL FIX)
    # ----------------------------------------------------
    monthly_leaves = []

# In holiday_calendar_dashboard view, replace the monthly_leaves section:

    if payroll_settings:
        annual_leaves = payroll_settings.earned_leaves_per_year or 24
        monthly_default = (
            Decimal(str(annual_leaves)) / Decimal('12')
        ).quantize(Decimal('0.01'))
        
        fy_start = payroll_settings.financial_year_start_month or 4  # April default
        
        # Determine FY year range based on selected year
        # If FY starts April 2025 → months Apr2025 to Mar2026
        # Current year shown in dashboard determines which FY
        if month >= fy_start:
            fy_start_year = year
        else:
            fy_start_year = year - 1
        
        monthly_leaves = []
        for i in range(12):
            m = fy_start + i
            y = fy_start_year
            if m > 12:
                m -= 12
                y += 1
            
            leave, _ = MonthlyEarnedLeaves.objects.get_or_create(
                payroll_settings=payroll_settings,
                month=m,
                year=y,
                defaults={
                    'earned_leaves': monthly_default,
                    'is_auto_generated': True,
                }
            )
            monthly_leaves.append(leave)
        
        # Sort by year then month
        monthly_leaves = sorted(monthly_leaves, key=lambda x: (x.year, x.month))
    # Active/Archived/All toggle for the Holidays List / Holiday Types /
    # Half-Day Scenarios tabs. The calendar view, its JSON feed, and the
    # stats cards below always stay active-only regardless of this toggle
    # -- an archived (cancelled) holiday/scenario has no business appearing
    # on the live calendar or in headline counts.
    show = _archive_show(request)

    # ----------------------------------------------------
    # 4️⃣ Holidays for calendar (month-based)
    # ----------------------------------------------------
    all_holidays_month = Holiday.objects.filter(
        is_active=True,
        holiday_date__year=year,
        holiday_date__month=month
    ).order_by('holiday_date')

    # ----------------------------------------------------
    # 5️⃣ Holidays JSON for calendar UI
    # ----------------------------------------------------
    holidays_json = json_for_script([
        {
            'id': h.id,
            'holiday_date': h.holiday_date.isoformat(),
            'name': h.name,
            'status': h.status,
            'is_national': h.is_national,
        }
        for h in Holiday.objects.filter(is_active=True)
    ])

    # ----------------------------------------------------
    # 6️⃣ Upcoming Holidays (next 7 days)
    # ----------------------------------------------------
    today = date.today()
    upcoming_holidays = Holiday.objects.filter(
        is_active=True,
        holiday_date__gte=today,
        holiday_date__lte=today + timedelta(days=7)
    ).order_by('holiday_date')[:10]

    # ----------------------------------------------------
    # 7️⃣ Statistics (year-based)
    # ----------------------------------------------------
    all_holidays_year = Holiday.objects.filter(is_active=True, holiday_date__year=year)

    total_holidays = all_holidays_year.count()
    national_holidays = all_holidays_year.filter(is_national=True).count()
    regional_holidays = all_holidays_year.filter(is_national=False).count()
    emergency_closures = all_holidays_year.filter(status='emergency').count()

    # ----------------------------------------------------
    # 8️⃣ Holiday Types (dropdowns + Holiday Types tab table)
    # ----------------------------------------------------
    holiday_types = HolidayType.objects.all()
    if show == 'active':
        holiday_types = holiday_types.filter(is_active=True)
    elif show == 'archived':
        holiday_types = holiday_types.filter(is_active=False)
    branches = Branch.objects.all()

    all_half_day_scenarios = HalfDayScenario.objects.all().order_by('scenario_date')
    if show == 'active':
        all_half_day_scenarios = all_half_day_scenarios.filter(is_active=True)
    elif show == 'archived':
        all_half_day_scenarios = all_half_day_scenarios.filter(is_active=False)

    active_half_day_scenarios = HalfDayScenario.objects.filter(is_active=True)
    half_day_json = json_for_script([
        {
            'id': s.id,
            'scenario_date': s.scenario_date.isoformat(),
            'description': s.description,    # ✅ correct field name
            'scenario_type': s.scenario_type,
            'is_approved': s.is_approved,
            'branch': s.branch.branch_name if s.branch else 'All',
            'credit_count': str(s.credit_count),
        }
        for s in active_half_day_scenarios.order_by('scenario_date')
    ])

    # ----------------------------------------------------
    # 9️⃣ FINAL CONTEXT (⚠️ NOTHING REMOVED)
    # ----------------------------------------------------
    all_holidays = Holiday.objects.prefetch_related('branches').order_by('holiday_date')
    if show == 'active':
        all_holidays = all_holidays.filter(is_active=True)
    elif show == 'archived':
        all_holidays = all_holidays.filter(is_active=False)

    context = {
        'year': year,
        'month': month,
        "selected_day": selected_day,
        "planner_entries": entries,
        "observances": month_observances(year, month),
        'month_name': month_name,
        'show': show,
        'settings_companies': settings_companies,
        'selected_company': _company,

        # Holidays
        'all_holidays': all_holidays,
        'upcoming_holidays': upcoming_holidays,
        'holidays_json': holidays_json,

        # Stats
        'total_holidays': total_holidays,
        'national_holidays': national_holidays,
        'regional_holidays': regional_holidays,
        'emergency_closures': emergency_closures,

        # Earned Leaves
        'monthly_leaves': monthly_leaves,
        'payroll_settings': payroll_settings,

        # Dropdowns
        'holiday_types': holiday_types,

        'branches': branches,
        'holiday_branches': Branch.objects.order_by('-is_active', 'branch_name'),
        # Calendar weekend shading follows the company's Weekend Days setting
        # (JS getDay(): 0 = Sunday, 6 = Saturday) -- it used to always shade
        # Saturday too.
        'calendar_weekend_days': (
            [0] if (payroll_settings.weekend_days == 'sun' if payroll_settings
                    else set(PayrollSettings.objects.values_list('weekend_days', flat=True)) == {'sun'})
            else [0, 6]
        ),
        'all_half_day_scenarios': all_half_day_scenarios,
        'half_day_json': half_day_json,
        'total_half_days': active_half_day_scenarios.filter(
            scenario_date__year=year, is_approved=True
        ).count(),

    }

    return render(request, 'holiday_calendar/dashboard.html', context)







@login_required
@feature_required("holiday_calendar", action="edit")
@require_http_methods(["POST"])
def save_holiday_settings(request):
    try:
        company_id_param = request.POST.get('company_id')
        if user_has_global_access(request.user) and company_id_param:
            company = Company.objects.filter(pk=company_id_param).first()
        else:
            company = get_user_company(request.user)
        if not company:
            messages.error(request, 'No company found.')
            return redirect('holiday-calendar')
        settings, _ = PayrollSettings.objects.get_or_create(company=company)
        
        financial_year_start = request.POST.get('financial_year_start_month')
        branch_specific_holidays = request.POST.get('branch_specific_holidays') == 'true'
        
        if financial_year_start:
            fy_month = int(financial_year_start)
            if 1 <= fy_month <= 12:
                old_fy = settings.financial_year_start_month
                settings.financial_year_start_month = fy_month
                
                # If FY start month changed, regenerate earned leaves
                if old_fy != fy_month:
                    # Delete old auto-generated leaves for future years
                    MonthlyEarnedLeaves.objects.filter(
                        payroll_settings=settings,
                        is_auto_generated=True
                    ).delete()
                    # Regenerate for current FY
                    MonthlyEarnedLeaves.generate_for_payroll_settings(settings)
                    messages.success(
                        request,
                        f'✓ Financial year updated to start from month {fy_month}. '
                        f'Earned leaves regenerated.'
                    )
        
        settings.branch_specific_holidays = branch_specific_holidays
        settings.save()
        
        messages.success(request, '✓ Holiday settings saved successfully!')
        
    except Exception as exc:
        report_unexpected(request, exc, "saving the holiday settings")
    
    return redirect('holiday-calendar')


# ============================================================================
# ADD HOLIDAY VIEW
# ============================================================================

def _holiday_branch_choice(request):
    """("all", []) or ("selected", [branch ids]) from the holiday form.
    Raises ValueError when "selected" comes with no branch ticked."""
    if request.POST.get("branch_scope") == "selected":
        ids = [int(i) for i in request.POST.getlist("branches") if i.isdigit()]
        if not ids:
            raise ValueError("Select at least one branch, or choose All branches.")
        return "selected", ids
    return "all", []


def _apply_holiday_branches(holiday, scope, branch_ids):
    if scope == "selected" and not (holiday.holiday_type and holiday.holiday_type.type_category == "national"):
        holiday.is_national = False
        holiday.save(update_fields=["is_national"])
        holiday.branches.set(Branch.objects.filter(pk__in=branch_ids))
    else:
        holiday.is_national = True
        holiday.save(update_fields=["is_national"])
        holiday.branches.clear()


def _recalculate_attendance_on(day):
    """Re-apply the attendance rules to everyone's record on `day` (so a
    holiday added, moved or limited to some branches shows straight away),
    except days inside finalized payroll."""
    from .services.attendance_rules import exclude_finalized
    from .signals import suspend_leave_balance_auto_recalc, recalculate_leave_balance_for_employee
    rows = list(exclude_finalized(
        Attendance.objects.filter(date=day).select_related("employee", "employee__company", "employee__branch")
    ))
    with suspend_leave_balance_auto_recalc(), transaction.atomic():
        for attendance in rows:
            attendance.save()
    for attendance in rows:
        recalculate_leave_balance_for_employee(attendance.employee, day)


@login_required
@feature_required("holiday_calendar", action="create")
@require_http_methods(["GET", "POST"])
def add_holiday(request):
    """
    Add New Holiday View
    
    GET: Shows form (but in modal, so redirects)
    POST: Creates new Holiday object
    
    Form Fields:
    - holiday_date (DateField): Date of holiday
    - name (CharField): Name of holiday
    - holiday_type (ForeignKey): Type of holiday
    - status (CharField): Status (declared/optional/emergency)
    - is_national (BooleanField): Apply to all branches?
    - description (TextField): Optional description
    
    Redirects back to dashboard with success/error message
    """
    
    if request.method == 'POST':
        # Instantiate form with POST data
        form = HolidayForm(request.POST)
        try:
            scope, branch_ids = _holiday_branch_choice(request)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect('holiday-calendar')

        if form.is_valid():
            holiday = form.save(commit=False)
            holiday.created_by = request.user
            # Auto-flag national holidays
            if holiday.holiday_type and holiday.holiday_type.type_category == "national":
                holiday.is_national = True
            holiday.save()
            _apply_holiday_branches(holiday, scope, branch_ids)

            # Religious/optional holidays scoped to specific employees only
            # (e.g. Eid for Muslim employees) — not part of the ModelForm
            # since it's driven by a searchable picker, not a plain field.
            if not holiday.applies_to_all_employees:
                employee_ids = request.POST.getlist('specific_employees')
                holiday.specific_employees.set(employee_ids)
            else:
                holiday.specific_employees.clear()

            # Auto-generate 'Holiday' attendance for anyone who doesn't
            # already have a record on this date — covers the case where
            # nobody uploads attendance for a day everyone knows is a holiday.
            backfilled = holiday.backfill_attendance()
            _recalculate_attendance_on(holiday.holiday_date)

            # Show success message
            success_msg = (
                f'✓ Holiday "{holiday.name}" ({holiday.holiday_date.strftime("%b %d, %Y")}) '
                f'added successfully!'
            )
            if backfilled:
                success_msg += f' Auto-generated attendance for {backfilled} employee(s).'
            messages.success(request, success_msg)

            return redirect('holiday-calendar')
        else:
            # Form has errors - show them
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f'{field.title()}: {error}')
            
            return redirect('holiday-calendar')
    
    # GET request - show form (in modal, so just redirect)
    return redirect('holiday-calendar')

# ============================================================================
# EDIT HOLIDAY VIEW
# ============================================================================

@login_required
@feature_required("holiday_calendar", action="edit")
@require_http_methods(["GET", "POST"])
def edit_holiday(request, holiday_id):
    """
    Edit Existing Holiday View
    
    GET: Loads holiday data via AJAX (see api_get_holiday)
    POST: Updates existing Holiday object
    
    Parameters:
    - holiday_id: ID of holiday to edit
    
    Redirects back to dashboard with success/error message
    """
    
    # Get the holiday or 404
    holiday = get_object_or_404(Holiday, id=holiday_id)
    
    if request.method == 'POST':
        # Instantiate form with existing instance
        old_date = holiday.holiday_date
        form = HolidayForm(request.POST, instance=holiday)
        try:
            scope, branch_ids = _holiday_branch_choice(request)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect('holiday-calendar')

        if form.is_valid():
            # Save updates
            holiday = form.save()
            _apply_holiday_branches(holiday, scope, branch_ids)

            if not holiday.applies_to_all_employees:
                employee_ids = request.POST.getlist('specific_employees')
                holiday.specific_employees.set(employee_ids)
            else:
                holiday.specific_employees.clear()

            backfilled = holiday.backfill_attendance()
            # Branches that lost the holiday (or a moved date) go back to
            # their normal attendance status.
            _recalculate_attendance_on(holiday.holiday_date)
            if old_date != holiday.holiday_date:
                _recalculate_attendance_on(old_date)

            # Show success message
            success_msg = f'✓ Holiday "{holiday.name}" updated successfully!'
            if backfilled:
                success_msg += f' Auto-generated attendance for {backfilled} employee(s).'
            messages.success(request, success_msg)

            return redirect('holiday-calendar')
        else:
            # Form has errors
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f'{field.title()}: {error}')
    
    return redirect('holiday-calendar')


# ============================================================================
# DELETE HOLIDAY VIEW
# ============================================================================

@login_required
@feature_required("holiday_calendar", action="edit")
@require_http_methods(["POST"])
@feature_required("archive_records", action="edit")
def delete_holiday(request, holiday_id):
    """
    Archive Holiday View

    POST only (with confirmation from frontend)

    Parameters:
    - holiday_id: ID of holiday to archive

    Archives the holiday (soft delete) and redirects with message
    """

    # Get the holiday
    holiday = get_object_or_404(Holiday, id=holiday_id)
    holiday_name = holiday.name
    holiday_date = holiday.holiday_date.strftime("%b %d, %Y")

    # Archive it -- keeps it in the calendar's history instead of
    # permanently destroying it, and frees up its date for a new holiday
    # via the unique_active_holiday_date constraint.
    holiday.is_active = False
    holiday.save(update_fields=["is_active"])
    log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, holiday,
               summary=f'Archived holiday "{holiday_name}" ({holiday_date})')

    # Show success message
    messages.success(
        request,
        f'✓ Holiday "{holiday_name}" ({holiday_date}) archived successfully!'
    )

    return redirect('holiday-calendar')


# ============================================================================
# HOLIDAY LIST VIEW
# ============================================================================

@login_required
@require_http_methods(["GET"])
def holiday_list(request):
    """
    Holiday List View (List Tab)
    
    Shows all holidays in table format
    Can filter by type, status, branch
    
    Query Parameters:
    - type: Filter by holiday type
    - status: Filter by status
    - branch: Filter by branch
    
    Returns: Redirects to dashboard (list is shown in tab)
    """
    
    return redirect('holiday-calendar')


# ============================================================================
# EARNED LEAVES CONFIGURATION VIEW
# ============================================================================

@login_required
@require_http_methods(["GET"])
def earned_leaves_config(request):
    """
    Display Monthly Earned Leaves for a selected financial year.
    Auto-generation is handled via signals.
    """

    try:
        year = int(request.GET.get('year', timezone.now().year))

        _company = get_user_company(request.user)
        if _company is None and user_has_global_access(request.user):
            _cid = request.GET.get('company_id')
            _company = Company.objects.filter(pk=_cid).first() if _cid else Company.objects.filter(payrollsettings__isnull=False).first()
        payroll_settings = PayrollSettings.objects.filter(company=_company).first() if _company else None

        if not payroll_settings:
            messages.error(request, "❌ Payroll Settings not configured!")
            return render(request, 'holiday_calendar/dashboard.html', {
                'monthly_leaves': [],
                'year': year,
                'error': 'No payroll settings'
            })

        # ✅ JUST FETCH – do NOT create here
        monthly_leaves = MonthlyEarnedLeaves.objects.filter(
            payroll_settings=payroll_settings,
            year=year
        ).order_by('month')

        # Safety check (optional but good)
        if not monthly_leaves.exists():
            messages.warning(
                request,
                "⚠️ Earned leaves not found for this year. Please check Payroll Settings."
            )

        # Statistics
        total_earned_leaves = sum(
            float(leave.earned_leaves) for leave in monthly_leaves
        )
        auto_count = monthly_leaves.filter(is_auto_generated=True).count()
        manual_count = monthly_leaves.count() - auto_count

        context = {
            'monthly_leaves': monthly_leaves,
            'year': year,
            'payroll_settings': payroll_settings,
            'total_earned_leaves': round(total_earned_leaves, 2),
            'auto_generated_count': auto_count,
            'manual_count': manual_count,
        }

        return render(request, 'holiday_calendar/dashboard.html', context)

    except Exception as exc:
        report_unexpected(request, exc, "loading the earned leaves")
        return render(request, 'holiday_calendar/dashboard.html', {
            'monthly_leaves': [],
            'year': timezone.now().year,
        })


@login_required
@feature_required("holiday_calendar", action="edit")
@require_http_methods(["POST"])
def edit_earned_leave(request, leave_id):
    """
    ✅ Edit Monthly Earned Leave Value
    
    Updates the earned_leaves field for a specific month.
    
    Example:
    POST /holiday/earned-leave/1/edit/
    Data: {
        'earned_leaves': '3.5',
        'is_auto_generated': 'on'
    }
    """
    
    try:
        # Get the leave record
        leave = MonthlyEarnedLeaves.objects.get(id=leave_id)
        
        # Get form data
        earned_leaves_value = request.POST.get('earned_leaves', '').strip()
        is_auto_generated = request.POST.get('is_auto_generated', 'off') == 'on'
        
        # Validate input
        if not earned_leaves_value:
            messages.error(request, '❌ Earned leaves value is required!')
            return redirect('holiday-calendar')
        
        # Try to convert to Decimal
        try:
            earned_leaves_decimal = Decimal(earned_leaves_value)
        except (InvalidOperation, ValueError, TypeError):
            messages.error(
                request,
                f'❌ Invalid value "{earned_leaves_value}". Use decimal numbers like 2.5 or 3.75'
            )
            return redirect('holiday-calendar')
        
        # Validate range (0-31 days)
        if earned_leaves_decimal < 0 or earned_leaves_decimal > 31:
            messages.error(request, '❌ Earned leaves must be between 0 and 31 days!')
            return redirect('holiday-calendar')
        
        # Update the record
        leave.earned_leaves = earned_leaves_decimal
        leave.is_auto_generated = is_auto_generated
        leave.save()
        
        # Get month name
        month_names = {
            1: 'January', 2: 'February', 3: 'March', 4: 'April',
            5: 'May', 6: 'June', 7: 'July', 8: 'August',
            9: 'September', 10: 'October', 11: 'November', 12: 'December'
        }
        month_name = month_names.get(leave.month, 'Month')
        status_text = "Manual" if not is_auto_generated else "Auto"
        
        messages.success(
            request,
            f'✓ {month_name} {leave.year}: Updated to {earned_leaves_decimal} days ({status_text})'
        )
    
    except MonthlyEarnedLeaves.DoesNotExist:
        messages.error(request, '❌ Earned leave record not found!')
    except ValueError:
        # Raised by the Decimal conversion above for something like "2,5".
        messages.error(request, '❌ Enter a number of days, e.g. 2.5.')
    except Exception as exc:
        report_unexpected(request, exc, "updating the earned leaves")
    
    return redirect('holiday-calendar')


@login_required
@require_http_methods(["GET"])
def api_earned_leaves(request):
    """
    ✅ API Endpoint - Get Earned Leaves as JSON
    
    Used by JavaScript to fetch earned leaves data.
    
    Example:
    GET /api/earned-leaves/?year=2025
    
    Response:
    [
        {
            'id': 1,
            'month': 1,
            'month_name': 'January',
            'year': 2025,
            'earned_leaves': '3.50',
            'is_auto_generated': False
        },
        ...
    ]
    """
    
    try:
        year = request.GET.get('year', timezone.now().year)
        _company = get_user_company(request.user)
        if _company is None and user_has_global_access(request.user):
            _cid = request.GET.get('company_id')
            _company = Company.objects.filter(pk=_cid).first() if _cid else Company.objects.filter(payrollsettings__isnull=False).first()
        payroll_settings = PayrollSettings.objects.filter(company=_company).first() if _company else None

        if not payroll_settings:
            return JsonResponse({'error': 'No payroll settings'}, status=400)

        leaves = MonthlyEarnedLeaves.objects.filter(
            payroll_settings=payroll_settings,
            year=year
        ).order_by('month')
        
        month_names = {
            1: 'January', 2: 'February', 3: 'March', 4: 'April',
            5: 'May', 6: 'June', 7: 'July', 8: 'August',
            9: 'September', 10: 'October', 11: 'November', 12: 'December'
        }
        
        data = [
            {
                'id': leave.id,
                'month': leave.month,
                'month_name': month_names.get(leave.month, 'Unknown'),
                'year': leave.year,
                'earned_leaves': str(leave.earned_leaves),
                'is_auto_generated': leave.is_auto_generated,
            }
            for leave in leaves
        ]
        
        return JsonResponse(data, safe=False)
    
    except Exception as exc:
        return report_unexpected(request, exc, "loading that data", as_json=True)


@login_required
@feature_required("holiday_calendar", action="create")
@require_http_methods(["GET", "POST"])
def add_half_day_scenario(request):
    if request.method == 'POST':
        scenario_date = request.POST.get('scenario_date')
        description = request.POST.get('description', '')
        scenario_type = request.POST.get('scenario_type', 'other')
        is_approved = request.POST.get('is_approved') == 'on'
        branch_id = request.POST.get('branch')
        credit_count = request.POST.get('credit_count', '0.50')

        if not scenario_date or not description:
            messages.error(request, '❌ Date and description are required.')
            return redirect('holiday-calendar')

        try:
            from datetime import date as date_cls
            parsed_date = date_cls.fromisoformat(scenario_date)

            # branch_id == 'all' or empty → applies to all branches (branch=None)
            if branch_id == 'all' or not branch_id:
                branch = None
                if HalfDayScenario.objects.filter(scenario_date=parsed_date, branch__isnull=True, is_active=True).exists():
                    messages.error(request, f'❌ An all-branches half-day scenario already exists for {parsed_date}.')
                    return redirect('holiday-calendar')
                branch_label = 'All Branches'
            else:
                branch = get_object_or_404(Branch, id=branch_id)
                if HalfDayScenario.objects.filter(scenario_date=parsed_date, branch=branch, is_active=True).exists():
                    messages.error(
                        request,
                        f'❌ A half-day scenario already exists for '
                        f'{branch.branch_name} on {parsed_date}.'
                    )
                    return redirect('holiday-calendar')
                branch_label = branch.branch_name

            HalfDayScenario.objects.create(
                scenario_date=parsed_date,
                description=description,
                scenario_type=scenario_type,
                is_approved=is_approved,
                branch=branch,
                credit_count=Decimal(credit_count),
                created_by=request.user,
            )

            messages.success(
                request,
                f'✓ Half-day scenario added for {branch_label} on {parsed_date.strftime("%b %d, %Y")}!'
            )
        except (ValueError, InvalidOperation):
            # date.fromisoformat raises ValueError; Decimal("half") raises
            # InvalidOperation, which is an ArithmeticError and not a
            # ValueError, so both have to be named.
            messages.error(
                request,
                '❌ Check the date and the credit value: the date must be '
                'YYYY-MM-DD and the credit a number like 0.50.')
        except Exception as exc:
            report_unexpected(request, exc, "adding the half-day scenario")

    return redirect('holiday-calendar')


@login_required
@feature_required("holiday_calendar", action="edit")
@require_http_methods(["POST"])
def edit_half_day_scenario(request, scenario_id):
    scenario = get_object_or_404(HalfDayScenario, id=scenario_id)

    try:
        from datetime import date as date_cls
        scenario_date = request.POST.get('scenario_date')
        description = request.POST.get('description', '')
        scenario_type = request.POST.get('scenario_type', 'other')
        is_approved = request.POST.get('is_approved') == 'on'
        branch_id = request.POST.get('branch')
        credit_count = request.POST.get('credit_count', '0.50')

        scenario.scenario_date = date_cls.fromisoformat(scenario_date)
        scenario.description = description
        scenario.scenario_type = scenario_type
        scenario.is_approved = is_approved
        scenario.branch = None if (branch_id == 'all' or not branch_id) else get_object_or_404(Branch, id=branch_id)
        scenario.credit_count = Decimal(credit_count)

        # Set approved_by if being approved
        if is_approved and not scenario.approved_by:
            scenario.approved_by = request.user

        scenario.save()
        messages.success(request, '✓ Half-day scenario updated!')
    except (ValueError, InvalidOperation):
        messages.error(
            request,
            '❌ Check the date and the credit value: the date must be '
            'YYYY-MM-DD and the credit a number like 0.50.')
    except Exception as exc:
        report_unexpected(request, exc, "updating the half-day scenario")

    return redirect('holiday-calendar')


@login_required
@feature_required("holiday_calendar", action="edit")
@require_http_methods(["POST"])
@feature_required("archive_records", action="edit")
def delete_half_day_scenario(request, scenario_id):
    scenario = get_object_or_404(HalfDayScenario, id=scenario_id)
    branch_name = scenario.branch.branch_name if scenario.branch else 'All Branches'
    date_str = scenario.scenario_date.strftime("%b %d, %Y")
    scenario.is_active = False
    scenario.save(update_fields=["is_active"])
    log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, scenario,
               summary=f"Archived half-day scenario for {branch_name} on {date_str}")
    messages.success(request, f'✓ Half-day scenario for {branch_name} on {date_str} archived!')
    return redirect('holiday-calendar')


@login_required
@require_http_methods(["GET"])
def api_get_half_day_scenario(request, scenario_id):
    try:
        s = HalfDayScenario.objects.get(id=scenario_id)
        return JsonResponse({
            'id': s.id,
            'scenario_date': s.scenario_date.isoformat(),
            'description': s.description,
            'scenario_type': s.scenario_type,
            'is_approved': s.is_approved,
            'branch': s.branch.id if s.branch else None,
            'credit_count': str(s.credit_count),
        })
    except HalfDayScenario.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)
# ============================================================================
# API ENDPOINTS - JSON RESPONSES FOR AJAX
# ============================================================================

@login_required
@require_http_methods(["GET"])
def api_get_holiday(request, holiday_id):
    """
    API: Get Single Holiday Data
    
    Used by AJAX to populate edit modal
    
    Returns: JSON object with holiday data
    
    Example Response:
    {
        'id': 1,
        'holiday_date': '2025-01-26',
        'name': 'Republic Day',
        'holiday_type': 1,
        'status': 'declared',
        'description': 'National holiday',
        'is_national': true
    }
    """
    
    try:
        # Get the holiday
        holiday = Holiday.objects.get(id=holiday_id)
        
        # Build response data
        data = {
            'id': holiday.id,
            'holiday_date': holiday.holiday_date.isoformat(),
            'name': holiday.name,
            'holiday_type': holiday.holiday_type.id,
            'status': holiday.status,
            'description': holiday.description or '',
            'is_national': holiday.is_national,
            'branch_ids': [b.pk for b in holiday.branches.all()],
            'applies_to_all_employees': holiday.applies_to_all_employees,
            'specific_employees': [
                {
                    'id': emp.id,
                    'name': f'{emp.first_name} {emp.last_name}',
                    'code': emp.employee_code,
                }
                for emp in holiday.specific_employees.all()
            ],
        }

        return JsonResponse(data)
    
    except Holiday.DoesNotExist:
        # Holiday not found
        return JsonResponse({'error': 'Holiday not found'}, status=404)
    except Exception as e:
        # Other error
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_holidays_json(request):
    """
    API: Get All Holidays
    
    Returns JSON array of all holidays
    Used to populate holiday list table
    
    Query Parameters:
    - type: Filter by holiday type
    - status: Filter by status
    - year: Filter by year
    
    Example Response:
    [
        {
            'id': 1,
            'holiday_date': '2025-01-26',
            'name': 'Republic Day',
            'holiday_type': 'National',
            'status': 'declared',
            'is_national': true
        },
        ...
    ]
    """
    
    # Start with all holidays
    holidays = Holiday.objects.all().order_by('holiday_date')
    
    # Apply filters if provided
    holiday_type = request.GET.get('type')
    if holiday_type:
        holidays = holidays.filter(holiday_type__type_category=holiday_type)
    
    status = request.GET.get('status')
    if status:
        holidays = holidays.filter(status=status)
    
    year = request.GET.get('year')
    if year:
        holidays = holidays.filter(holiday_date__year=year)
    
    # Build response data
    data = [
        {
            'id': h.id,
            'holiday_date': h.holiday_date.isoformat(),
            'name': h.name,
            'holiday_type': h.holiday_type.name,
            'status': h.status,
            'is_national': h.is_national,
        }
        for h in holidays
    ]
    
    return JsonResponse(data, safe=False)


@login_required
@require_http_methods(["GET"])
def api_earned_leaves_json(request):
    """
    API: Get Earned Leaves Data
    
    Returns monthly earned leaves for calendar calculations
    
    Query Parameters:
    - year: Filter by year (default: current year)
    
    Example Response:
    [
        {
            'id': 1,
            'month': 1,
            'year': 2025,
            'earned_leaves': '2.0',
            'is_auto_generated': true
        },
        ...
    ]
    """
    
    # Get year from query params or use current
    year = request.GET.get('year', timezone.now().year)
    
    # Get earned leaves
    leaves = MonthlyEarnedLeaves.objects.filter(year=year).order_by('month')
    
    # Build response data
    data = [
        {
            'id': l.id,
            'month': l.month,
            'year': l.year,
            'earned_leaves': str(l.earned_leaves),
            'is_auto_generated': l.is_auto_generated,
        }
        for l in leaves
    ]
    
    return JsonResponse(data, safe=False)


# ============================================================================
# HOLIDAY TYPE MANAGEMENT
# ============================================================================

@login_required
@feature_required("holiday_calendar", action="create")
@require_POST
def create_holiday_type(request):
    name = request.POST.get("name", "").strip()
    type_category = request.POST.get("type_category", "national")
    description = request.POST.get("description", "").strip()
    color_code = request.POST.get("color_code", "#2196F3").strip() or "#2196F3"

    if not name:
        messages.error(request, "Holiday type name is required.")
        return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")

    if HolidayType.objects.filter(name__iexact=name).exists():
        messages.error(request, f"A holiday type named '{name}' already exists.")
        return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")

    ht = HolidayType.objects.create(
        name=name,
        type_category=type_category,
        description=description,
        color_code=color_code,
    )
    messages.success(request, f"Holiday type '{ht.name}' created successfully.")
    return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")


@login_required
@feature_required("holiday_calendar", action="edit")
@require_POST
def edit_holiday_type(request, type_id):
    ht = get_object_or_404(HolidayType, id=type_id)
    name = request.POST.get("name", "").strip()
    type_category = request.POST.get("type_category", ht.type_category)
    description = request.POST.get("description", "").strip()
    color_code = request.POST.get("color_code", ht.color_code).strip() or "#2196F3"

    if not name:
        messages.error(request, "Holiday type name is required.")
        return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")

    if HolidayType.objects.filter(name__iexact=name).exclude(id=type_id).exists():
        messages.error(request, f"A holiday type named '{name}' already exists.")
        return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")

    ht.name = name
    ht.type_category = type_category
    ht.description = description
    ht.color_code = color_code
    ht.save()
    messages.success(request, f"Holiday type '{ht.name}' updated successfully.")
    return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")


@login_required
@feature_required("holiday_calendar", action="edit")
@require_POST
@feature_required("archive_records", action="edit")
def delete_holiday_type(request, type_id):
    ht = get_object_or_404(HolidayType, id=type_id)
    if Holiday.objects.filter(holiday_type=ht).exists():
        messages.error(request, f"Cannot archive '{ht.name}': it is used by existing holidays.")
        return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")
    name = ht.name
    ht.is_active = False
    ht.save(update_fields=["is_active"])
    log_audit(request.user, AuditLog.Action.RECORD_ARCHIVED, ht, summary=f"Archived holiday type '{name}'")
    messages.success(request, f"Holiday type '{name}' archived.")
    return redirect(f"{reverse('holiday-dashboard')}?tab=holiday-types")


@login_required
def api_get_holiday_type(request, type_id):
    ht = get_object_or_404(HolidayType, id=type_id)
    return JsonResponse({
        "id": ht.id,
        "name": ht.name,
        "type_category": ht.type_category,
        "description": ht.description,
        "color_code": ht.color_code,
    })


# ============================================================================
# UTILITY VIEWS (Optional but helpful)
# ============================================================================

@login_required
@require_http_methods(["GET"])
def api_holiday_types(request):
    """
    API: Get Holiday Types
    
    Returns all available holiday types
    Used to populate type filter and form dropdowns
    """
    
    types = HolidayType.objects.all()
    
    data = [
        {
            'id': t.id,
            'name': t.name,
            'type_category': t.type_category,
        }
        for t in types
    ]
    
    return JsonResponse(data, safe=False)


@login_required
@require_http_methods(["GET"])
def api_payroll_settings(request):
    """
    API: Get Payroll Settings
    
    Returns company-wide holiday and leave settings
    """
    
    try:
        _company = get_user_company(request.user)
        if _company is None and user_has_global_access(request.user):
            _cid = request.GET.get('company_id')
            _company = Company.objects.filter(pk=_cid).first() if _cid else Company.objects.filter(payrollsettings__isnull=False).first()
        settings = PayrollSettings.objects.filter(company=_company).first() if _company else None

        if not settings:
            return JsonResponse({'error': 'Settings not configured'}, status=404)

        data = {
            'id': settings.id,
            'earned_leaves_per_year': str(settings.earned_leaves_per_year),
            'financial_year_start_month': settings.financial_year_start_month,
        }
        
        return JsonResponse(data)
    
    except Exception as exc:
        return report_unexpected(request, exc, "loading that data", as_json=True)


# ============================================================================
# HELPER FUNCTIONS (Not views, but useful)
# ============================================================================

def get_holidays_for_month(year, month):
    """
    Helper: Get all holidays for a specific month
    
    Parameters:
    - year: Year
    - month: Month (1-12)
    
    Returns: QuerySet of Holiday objects
    """
    
    return Holiday.objects.filter(
        holiday_date__year=year,
        holiday_date__month=month
    ).order_by('holiday_date')


def get_upcoming_holidays(days=7):
    """
    Helper: Get upcoming holidays
    
    Parameters:
    - days: Number of days to look ahead (default: 7)
    
    Returns: QuerySet of Holiday objects
    """
    
    today = date.today()
    end_date = today + timedelta(days=days)
    
    return Holiday.objects.filter(
        holiday_date__gte=today,
        holiday_date__lte=end_date
    ).order_by('holiday_date')


def calculate_working_days(start_date, end_date, payroll_settings=None):
    """
    Helper: Calculate working days (excluding holidays and weekends)

    Parameters:
    - start_date: Start date
    - end_date: End date
    - payroll_settings: PayrollSettings instance (used for weekend_days config)

    Returns: Number of working days
    """

    working_days = 0
    current = start_date

    sunday_only = payroll_settings is not None and getattr(payroll_settings, 'weekend_days', 'sat_sun') == 'sun'

    # Get all holidays in date range
    holidays = Holiday.objects.filter(
        holiday_date__gte=start_date,
        holiday_date__lte=end_date
    )
    holiday_dates = set(h.holiday_date for h in holidays)

    # Count working days
    while current <= end_date:
        # Skip weekends based on setting (Python weekday: 5=Saturday, 6=Sunday)
        is_weekend = (current.weekday() == 6) if sunday_only else (current.weekday() >= 5)
        if not is_weekend:
            # Skip holidays
            if current not in holiday_dates:
                working_days += 1
        
        current += timedelta(days=1)


# ─── Employee Excel Import ────────────────────────────────────────────────────

import re
import pandas as pd
from decimal import Decimal
from datetime import date as date_cls, timedelta

from django.http import JsonResponse
from django.db import transaction
from django.contrib.auth.models import User

# ─── Helpers ──────────────────────────────────────────────────────────────────

def normalize_blood_group(val):
    """
    Convert Excel variants → model choices.
    'B (+ve)', 'A (+ ve)', 'O (- ve)', 'AB (+ ve)' → 'B+', 'A+', 'O-', 'AB+'
    Already-correct formats like 'B+', 'AB-' are passed through unchanged.
    """
    if not val or str(val).strip().lower() in ("", "nan", "na", "n/a"):
        return ""
    v = str(val).strip().upper()
    m = re.match(r'^(AB|A|B|O)\s*[\(\[]?\s*([+\-])\s*V?E?\s*[\)\]]?', v)
    if m:
        return m.group(1) + m.group(2)
    # already in correct format (A+, B-, AB+, O-)
    m2 = re.match(r'^(AB|A|B|O)[+\-]$', v)
    if m2:
        return m2.group(0)
    return ""   # unrecognised → blank (field is nullable)


def normalize_relation(val):
    """
    Fix typos/variants in emergency contact relation so they match model choices.
    Model choices: Spouse, Father, Mother, Brother, Sister, Son, Daughter, Other
    """
    if not val or str(val).strip().lower() in ("", "nan", "0"):
        return ""
    mapping = {
        "spouse": "Spouse",
        "wife": "Spouse",
        "husband": "Spouse",
        "father": "Father",
        "fathar": "Father",
        "dad": "Father",
        "mother": "Mother",
        "mather": "Mother",        # typo in actual data
        "mom": "Mother",
        "brother": "Brother",
        "bro": "Brother",
        "sister": "Sister",
        "sis": "Sister",
        "son": "Son",
        "daughter": "Daughter",
        "other": "Other",
    }
    return mapping.get(str(val).strip().lower(), "Other")


def parse_excel_date(val):
    """
    Robustly parse a date value that may be:
    - Already a datetime / date object (pandas already parsed it)
    - A string in YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY etc.
    - An Excel serial number integer stored as string e.g. "31664"
    Returns a date object or None.
    """
    if val is None:
        return None
    # guard against pandas NaT (NaTType.date() raises an error)
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    # already a date/datetime from pandas
    if hasattr(val, "date"):
        try:
            return val.date()
        except Exception:
            return None
    if isinstance(val, date_cls):
        return val

    s = str(val).strip()
    if s in ("", "nan", "NaT", "0", "None"):
        return None

    # try standard pandas parsing first (handles most string formats).
    # dayfirst only applies to ambiguous DD-MM-YYYY / DD/MM/YYYY strings --
    # an ISO-style YYYY-MM-DD string has an unambiguous 4-digit year first,
    # but pandas' dayfirst still swaps the remaining two parts if told to
    # (e.g. "2026-03-04" -> April 3rd instead of March 4th), so it must be
    # switched off for those.
    iso_leading_year = bool(re.match(r"^\d{4}[-/]", s))
    try:
        parsed = pd.to_datetime(s, dayfirst=not iso_leading_year, errors="coerce")
        if parsed is not None and not pd.isna(parsed):
            return parsed.date()
    except Exception:
        pass

    # try as Excel serial number
    try:
        serial = int(float(s))
        if 1000 < serial < 60000:          # sanity range for real dates
            return (date_cls(1899, 12, 30) + timedelta(days=serial))
    except Exception:
        pass

    return None


def parse_excel_shift_time(val):
    """
    Parse a Shift Start/End Time cell. The template header asks for "HH:MM",
    but in practice a lot of real files have the hour and minute separated
    by a period instead of a colon -- typed via a numpad, or because the
    cell wasn't formatted as text so Excel/pandas silently turned "10:00"
    into the number 10 (or "10.00") -- and that shape was previously not
    recognised at all: pd.to_datetime(..., format="%H:%M") only matches an
    actual colon, its flexible fallback doesn't understand a bare "10.00"
    either, so both returned NaT and the shift time was dropped with no
    indication anything had gone wrong.

    Understands, in order:
      - an already-parsed time/datetime (Excel time-formatted cell)
      - "HH:MM" text -- the documented format
      - "H.MM" / "H.M" text or number -- hour and minute separated by a
        period, e.g. "10.00" -> 10:00, "9.30" -> 09:30
      - a plain decimal-hour number as a last resort, e.g. 10.5 -> 10:30

    Returns (time_or_None, note_or_None). `note` is set only when a
    non-blank value could not be understood at all, so that case can be
    surfaced to the user instead of silently leaving the field blank.
    """
    if val is None:
        return None, None
    try:
        if isinstance(val, float) and pd.isna(val):
            return None, None
    except (TypeError, ValueError):
        pass

    # Already a datetime.time / datetime.datetime (openpyxl read an
    # actual Excel time-formatted cell).
    if hasattr(val, "hour") and hasattr(val, "minute"):
        return (val.time() if hasattr(val, "date") else val), None

    s = str(val).strip()
    if s in ("", "nan", "NaT", "None"):
        return None, None

    # "HH:MM" -- the documented, unambiguous format.
    t = pd.to_datetime(s, format="%H:%M", errors="coerce")
    if t is not None and not pd.isna(t):
        return t.time(), None

    # "H.MM" -- period used in place of a colon. A 2-digit fraction is read
    # as minutes directly (matches the HH:MM shape the template asks for);
    # anything else falls through to being treated as a true decimal
    # fraction of an hour just below.
    m = re.match(r'^(\d{1,2})\.(\d{1,2})$', s)
    if m:
        hour = int(m.group(1))
        frac = m.group(2)
        minute = int(frac) if len(frac) == 2 else int(round(float("0." + frac) * 60))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return time(hour, minute), None

    # Plain decimal-hour number, e.g. 10.5 meaning 10:30.
    try:
        f = float(s)
        hour = int(f)
        minute = int(round((f - hour) * 60))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return time(hour, minute), None
    except (TypeError, ValueError):
        pass

    return None, f'"{s}" was not understood as a time and was left blank.'


def safe_str(val):
    """Return clean string or empty string for NaN/None/0."""
    if val is None:
        return ""
    s = str(val).strip()
    return "" if s.lower() in ("nan", "nat", "none") else s


# ─── Template download ────────────────────────────────────────────────────────

@login_required
@feature_required("employee_records", action="view")
def download_employee_import_template(request):
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from django.http import HttpResponse

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Employees"

    headers = [
        "Employee Code*", "Salutation*", "First Name*", "Middle Name", "Last Name*",
        "Father Name*", "Gender* (Male/Female)", "Blood Group*", "Date of Birth* (YYYY-MM-DD)",
        "Place of Birth*", "Personal Email*", "Personal Mobile*",
        "Present Address*", "Permanent Address*", "Date of Marriage (YYYY-MM-DD)",
        "Company Name*", "Branch Name*", "Designation*", "Department*",
        "Date of Joining* (YYYY-MM-DD)", "Date of Confirmation (YYYY-MM-DD)",
        "Location*", "On Payroll Of",
        "Shift Start Time (HH:MM)", "Shift End Time (HH:MM)",
        "PAN No*", "Aadhar No*", "Voter ID", "Passport", "UAN No", "PF No", "ESIC No",
        "Name As Per Bank*", "Salary Account Number*", "IFSC Code*",
        "Emergency Contact Name 1*", "Emergency Contact Relation 1*", "Emergency Contact Mobile 1*",
        "Emergency Contact Name 2", "Emergency Contact Relation 2", "Emergency Contact Mobile 2",
        "Status (Active/Pending/Left)",
    ]

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1F4E79")

    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        ws.column_dimensions[cell.column_letter].width = max(len(header) + 4, 18)

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = 'attachment; filename="employee_import_template.xlsx"'
    wb.save(response)
    return response


# ─── Main import view ─────────────────────────────────────────────────────────
#
# Chunked the same way attendance upload is (see upload_attendance_init /
# upload_attendance_chunk above): step 1 parses+validates the file and
# creates an EmployeeImportUpload record; step 2 is called repeatedly by the
# frontend to process the file a slice at a time, so a large file never sits
# inside one long-running request and the progress bar can show the real
# processed/total percentage instead of an indeterminate spinner.
#
# Every row is wrapped in its OWN try/except -- including the column
# parsing, not just the final .save() -- which used to be the actual cause
# of "Server error" on import: a single unparsable cell anywhere in the
# file raised an exception in the row-building code, outside any
# try/except, which aborted the entire request (whatever had already been
# created stayed created; nothing else was attempted) and surfaced as one
# opaque message with no row number.

EMPLOYEE_IMPORT_CHUNK_SIZE = 100

EMPLOYEE_IMPORT_COL_MAP = {
    "Employee Code*":                          "employee_code",
    "Salutation*":                             "salutation",
    "First Name*":                             "first_name",
    "Middle Name":                             "middle_name",
    "Last Name*":                              "last_name",
    "Father Name*":                            "father_name",
    "Gender* (Male/Female)":                   "gender",
    "Blood Group*":                            "blood_group",
    "Date of Birth* (YYYY-MM-DD)":             "date_of_birth",
    "Place of Birth*":                         "place_of_birth",
    "Personal Email*":                         "personal_email",
    "Personal Mobile*":                        "personal_mobile",
    "Present Address*":                        "present_address",
    "Permanent Address*":                      "permanent_address",
    "Date of Marriage (YYYY-MM-DD)":           "date_of_marriage",
    "Company Name*":                           "_company_name",
    "Branch Name*":                            "_branch_name",
    "Designation*":                            "designation",
    "Department*":                             "department",
    "Date of Joining* (YYYY-MM-DD)":           "date_of_joining",
    "Date of Confirmation (YYYY-MM-DD)":       "date_of_confirmation",
    "Location*":                               "location",
    "On Payroll Of":                           "_skip_on_payroll",   # not in model
    "Shift Start Time (HH:MM)":                "shift_start_time",
    "Shift End Time (HH:MM)":                  "shift_end_time",
    "PAN No*":                                 "pan_no",
    "Aadhar No*":                              "aadhar_no",
    "Voter ID":                                "voter_id",
    "Passport":                                "passport",
    "UAN No":                                  "uan_no",
    "PF No":                                   "pf_no",
    "ESIC No":                                 "esic_no",
    "Name As Per Bank*":                       "name_as_per_bank",
    "Salary Account Number*":                  "salary_account_number",
    "IFSC Code*":                              "ifsc_code",
    "Emergency Contact Name 1*":               "emergency_contact_name1",
    "Emergency Contact Relation 1*":           "emergency_contact_relation1",
    "Emergency Contact Mobile 1*":             "emergency_contact_mobile1",
    "Emergency Contact Name 2":                "emergency_contact_name2",
    "Emergency Contact Relation 2":            "emergency_contact_relation2",
    "Emergency Contact Mobile 2":              "emergency_contact_mobile2",
    "Status (Active/Pending/Left)":            "status",
}

EMPLOYEE_IMPORT_DATE_FIELDS = {"date_of_birth", "date_of_joining", "date_of_confirmation", "date_of_marriage"}
EMPLOYEE_IMPORT_TIME_FIELDS = {"shift_start_time", "shift_end_time"}


def _read_employee_import_excel(uploaded_file):
    """Parse an uploaded employee-import file into a DataFrame. Raises
    ValueError with a message that is safe to show the user directly."""
    try:
        df = pd.read_excel(uploaded_file, engine="openpyxl")
    except Exception as e:
        raise ValueError(f"Cannot read this file as an Excel (.xlsx) file: {e}")

    df.columns = df.columns.str.strip()

    # A duplicated header (a stray extra "Employee Code*" column, or a
    # trailing-space variant that .strip() collapsed into an existing one)
    # makes row.get(col) return more than one value further down, which
    # then fails with a confusing pandas error deep inside date/text
    # parsing. Catching it here up front gives a message that actually
    # says what is wrong and how to fix it.
    dupes = df.columns[df.columns.duplicated()].unique().tolist()
    if dupes:
        raise ValueError(
            "This file has duplicate column headers: " + ", ".join(dupes) +
            ". Please remove the duplicate column(s) and re-upload."
        )

    if not any(c in EMPLOYEE_IMPORT_COL_MAP for c in df.columns):
        raise ValueError(
            'None of the columns in this file match the expected template. '
            'Please use the "Download Excel Template" button and fill that file in.'
        )
    return df


def _process_employee_import_rows(df_chunk):
    """Create employees for a slice of the import DataFrame. Returns
    (created_count, skipped_count, errors, warnings). errors is a list of
    {"row": <1-based Excel row>, "errors": [<message>]} for rows that were
    skipped entirely; warnings is the same shape for rows that WERE created
    but had a field (currently: shift start/end time) that couldn't be
    understood and was left blank -- worth telling the user about without
    implying anything was skipped."""
    from .models import Employee, Company, Branch

    created_count = 0
    skipped_count = 0
    errors = []
    warnings = []

    for row_idx, row in df_chunk.iterrows():
        row_num = row_idx + 2  # +1 for 0-index, +1 for the header row
        row_warnings = []
        try:
            row_data = {}
            for excel_col, field in EMPLOYEE_IMPORT_COL_MAP.items():
                if excel_col not in df_chunk.columns:
                    continue
                raw = row.get(excel_col)

                if field.startswith("_skip"):
                    continue
                if field in EMPLOYEE_IMPORT_DATE_FIELDS:
                    row_data[field] = parse_excel_date(raw)
                    continue
                if field in EMPLOYEE_IMPORT_TIME_FIELDS:
                    parsed_time, note = parse_excel_shift_time(raw)
                    row_data[field] = parsed_time
                    if note:
                        label = "Shift Start Time" if field == "shift_start_time" else "Shift End Time"
                        row_warnings.append(f"{label}: {note}")
                    continue
                if field in ("_company_name", "_branch_name"):
                    row_data[field] = safe_str(raw)
                    continue
                if field == "blood_group":
                    row_data[field] = normalize_blood_group(raw)
                    continue
                if field in ("emergency_contact_relation1", "emergency_contact_relation2"):
                    row_data[field] = normalize_relation(raw)
                    continue
                if field == "gender":
                    val = safe_str(raw)
                    row_data[field] = "Male" if val.lower() == "male" else ("Female" if val.lower() == "female" else "")
                    continue
                if field == "status":
                    val = safe_str(raw)
                    if val.lower() in ("left", "resigned"):
                        row_data[field] = "Left"
                    elif val.lower() == "pending":
                        row_data[field] = "Pending"
                    else:
                        row_data[field] = "Active"
                    continue

                val = safe_str(raw)
                row_data[field] = "" if val == "0" else val

            # Store employee_code as None when blank to avoid a unique
            # constraint clash between multiple blank-code rows.
            emp_code = str(row_data.get("employee_code", "")).strip() or None
            row_data["employee_code"] = emp_code

            if not emp_code:
                errors.append({"row": row_num, "errors": ["Employee Code is required."]})
                skipped_count += 1
                continue
            if Employee.objects.filter(employee_code__iexact=emp_code).exists():
                errors.append({"row": row_num, "errors": [f'Employee Code "{emp_code}" already exists.']})
                skipped_count += 1
                continue

            company_name = row_data.pop("_company_name", "")
            branch_name = row_data.pop("_branch_name", "")

            company = None
            if company_name:
                company = Company.objects.filter(name__iexact=company_name).first()
                if not company:
                    # try partial match
                    company = Company.objects.filter(name__icontains=company_name.split()[0]).first()

            branch = None
            if branch_name:
                branch = Branch.objects.filter(branch_name__iexact=branch_name).first()

            status_val = row_data.pop("status", "Active") or "Active"

            emp = Employee(
                company=company,
                branch=branch,
                status=status_val,
                **{k: v for k, v in row_data.items() if not k.startswith("_")},
            )
            emp.save()
            # emp.save() above already triggers the sync_user signal
            # (website/signals.py), which auto-provisions the linked login
            # for a brand-new employee -- creating a second one here raced
            # it and produced duplicate/mismatched-case accounts.

            created_count += 1
            if row_warnings:
                warnings.append({"row": row_num, "errors": row_warnings})

        except Exception as e:
            errors.append({"row": row_num, "errors": [str(e)]})
            skipped_count += 1

    return created_count, skipped_count, errors, warnings


@login_required
@feature_required("employee_records", action="edit")
@require_http_methods(["POST"])
def import_employees_init(request):
    """Step 1 of the chunked employee-import flow: save the file and report
    how many rows it has, without creating any employees yet."""
    uploaded_file = request.FILES.get("employee_file")
    if not uploaded_file:
        return JsonResponse({"success": False, "error": "No file uploaded."})

    try:
        df = _read_employee_import_excel(uploaded_file)
    except ValueError as e:
        return JsonResponse({"success": False, "error": str(e)})

    uploaded_file.seek(0)
    upload = EmployeeImportUpload.objects.create(
        file=uploaded_file,
        total_rows=len(df),
        status="processing" if len(df) else "completed",
    )

    return JsonResponse({
        "success": True,
        "upload_id": upload.id,
        "total_rows": upload.total_rows,
        "chunk_size": EMPLOYEE_IMPORT_CHUNK_SIZE,
    })


@login_required
@feature_required("employee_records", action="edit")
@require_http_methods(["POST"])
def import_employees_chunk(request, upload_id):
    """Step 2 of the chunked employee-import flow: process the next batch
    of rows for a previously-initialized upload and report cumulative
    progress."""
    upload = get_object_or_404(EmployeeImportUpload, id=upload_id)

    if upload.status == "completed":
        return JsonResponse({
            "success": True, "done": True,
            "upload_id": upload.id,
            "processed_rows": upload.processed_rows,
            "total_rows": upload.total_rows,
            "created": upload.created_count,
            "skipped": upload.skipped_count,
            "errors": upload.errors,
            "warnings": upload.warnings,
        })

    try:
        upload.file.open("rb")
        try:
            df = _read_employee_import_excel(upload.file)
        finally:
            upload.file.close()
    except ValueError as e:
        upload.status = "failed"
        upload.save(update_fields=["status"])
        return JsonResponse({"success": False, "error": str(e)})

    offset = upload.processed_rows
    chunk = df.iloc[offset: offset + EMPLOYEE_IMPORT_CHUNK_SIZE]
    created_count, skipped_count, errors, warnings = _process_employee_import_rows(chunk)

    upload.processed_rows = min(offset + len(chunk), upload.total_rows)
    upload.created_count += created_count
    upload.skipped_count += skipped_count
    if errors:
        upload.errors = ((upload.errors or []) + errors)[:200]  # cap so it never grows unbounded
    if warnings:
        upload.warnings = ((upload.warnings or []) + warnings)[:200]
    done = upload.processed_rows >= upload.total_rows
    upload.status = "completed" if done else "processing"
    upload.save(update_fields=["processed_rows", "created_count", "skipped_count", "errors", "warnings", "status"])

    return JsonResponse({
        "success": True,
        "done": done,
        "upload_id": upload.id,
        "processed_rows": upload.processed_rows,
        "total_rows": upload.total_rows,
        "created": upload.created_count,
        "skipped": upload.skipped_count,
        "errors": upload.errors,
        "warnings": upload.warnings,
    })


# ─── Salary Excel Import ──────────────────────────────────────────────────────

@login_required
@feature_required("salary_structure", action="view")
def download_salary_import_template(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Salary"

    headers = [
        "Employee Code*",
        "Gross CTC Monthly*", "Basic Monthly*", "HRA Monthly*",
        "Stat Bonus Monthly", "Allowance 1 Monthly", "Allowance 2 Monthly",
        "Special Allowance Monthly", "Guaranteed Cash Monthly",
        "PF Employer Monthly", "PF Employee Monthly",
        "ESIC Employer Monthly", "ESIC Employee Monthly",
        "Gratuity Monthly", "Profession Tax Monthly",
        "CTC Monthly", "Net Salary Monthly*",
        "Include PF (yes/no)", "Include ESIC (yes/no)", "Include Gratuity (yes/no)",
        "Effective Date (YYYY-MM-DD)",
    ]

    from openpyxl.styles import Font, PatternFill
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1F4E79")

    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        ws.column_dimensions[cell.column_letter].width = max(len(header) + 4, 20)

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = 'attachment; filename="salary_import_template.xlsx"'
    wb.save(response)
    return response


@login_required
@feature_required("salary_structure", action="edit")
def import_salary_excel(request):
    if request.method != "POST":
        return JsonResponse({"success": False, "error": "POST required"}, status=405)

    uploaded_file = request.FILES.get("salary_file")
    if not uploaded_file:
        return JsonResponse({"success": False, "error": "No file uploaded."})

    import hashlib
    content = uploaded_file.read()
    file_hash = hashlib.sha256(content).hexdigest()

    try:
        df = pd.read_excel(io.BytesIO(content), dtype=str)
    except Exception as e:
        return JsonResponse({"success": False, "error": f"Cannot read file: {e}"})

    df.columns = df.columns.str.strip()

    # Resumability: this file's content (byte-identical, hence same hash) may
    # have been uploaded before and died partway through (dropped connection,
    # timeout). employee_codes already recorded as applied are skipped this
    # time -- re-uploading the same file never re-processes (and so never
    # duplicates history for) an employee already done, and only the rows
    # that never got a chance to run (or that errored and can be retried
    # once fixed) are actually touched.
    upload, is_new_upload = SalaryUpload.objects.get_or_create(
        file_hash=file_hash,
        defaults={
            "file_name": uploaded_file.name,
            "created_by": request.user if request.user.is_authenticated else None,
        },
    )
    already_done = set(upload.processed_employee_codes or [])
    already_done_at_start = len(already_done)

    def safe_decimal(val):
        try:
            cleaned = str(val).strip().replace(",", "")
            if cleaned in ("", "nan", "NaT", "None"):
                return Decimal("0.00")
            return Decimal(cleaned)
        except Exception:
            return Decimal("0.00")

    created_count = 0
    skipped_count = 0
    errors = []

    from django.db import transaction

    for row_idx, row in df.iterrows():
        row_num = row_idx + 2
        row_errors = []

        emp_code = str(row.get("Employee Code*", "")).strip()
        if not emp_code or emp_code in ("nan", ""):
            errors.append({"row": row_num, "errors": ["Employee Code: required"]})
            skipped_count += 1
            continue

        if emp_code in already_done:
            continue  # already applied by an earlier attempt on this exact file

        try:
            employee = Employee.objects.get(employee_code=emp_code)
        except Employee.DoesNotExist:
            errors.append({"row": row_num, "errors": [f"Employee '{emp_code}' not found"]})
            skipped_count += 1
            continue

        def get(col):
            return str(row.get(col, "")).strip()

        pf_deducted = get("Include PF (yes/no)").lower() == "yes"
        esic_applicable = get("Include ESIC (yes/no)").lower() == "yes"
        gratuity_applicable = get("Include Gratuity (yes/no)").lower() == "yes"

        effective_date = None
        eff_raw = get("Effective Date (YYYY-MM-DD)")
        if eff_raw and eff_raw not in ("nan", ""):
            try:
                effective_date = pd.to_datetime(eff_raw).date()
            except Exception:
                row_errors.append("Effective Date: invalid date format")

        if row_errors:
            errors.append({"row": row_num, "errors": row_errors})
            skipped_count += 1
            continue

        pm_fields = {
            "gross_ctc_pm": safe_decimal(get("Gross CTC Monthly*")),
            "basic_pm": safe_decimal(get("Basic Monthly*")),
            "hra_pm": safe_decimal(get("HRA Monthly*")),
            "stat_bonus_pm": safe_decimal(get("Stat Bonus Monthly")),
            "allowance1_pm": safe_decimal(get("Allowance 1 Monthly")),
            "allowance2_pm": safe_decimal(get("Allowance 2 Monthly")),
            "sp_allowance_pm": safe_decimal(get("Special Allowance Monthly")),
            "guaranteed_cash_pm": safe_decimal(get("Guaranteed Cash Monthly")),
            "pf_er_cont_pm": safe_decimal(get("PF Employer Monthly")),
            "pf_ee_cont_pm": safe_decimal(get("PF Employee Monthly")),
            "esic_er_cont_pm": safe_decimal(get("ESIC Employer Monthly")),
            "esic_ee_cont_pm": safe_decimal(get("ESIC Employee Monthly")),
            "gratuity_pm": safe_decimal(get("Gratuity Monthly")),
            "profession_tax_pm": safe_decimal(get("Profession Tax Monthly")),
            "ctc_pm": safe_decimal(get("CTC Monthly")),
            "net_salary_pm": safe_decimal(get("Net Salary Monthly*")),
        }

        pa_fields = {k.replace("_pm", "_pa"): v * 12 for k, v in pm_fields.items()}

        try:
            with transaction.atomic():
                SalaryMaster.objects.filter(employee=employee, is_active=True).update(is_active=False)
                sm = SalaryMaster(
                    employee=employee,
                    pf_deducted=pf_deducted,
                    esic_applicable=esic_applicable,
                    gratuity_applicable=gratuity_applicable,
                    effective_date=effective_date,
                    is_active=True,
                )
                for k, v in {**pm_fields, **pa_fields}.items():
                    setattr(sm, k, v)
                sm.save()
            already_done.add(emp_code)
            created_count += 1
            # Persist progress immediately -- if the connection drops on the
            # NEXT row, everything up to this one is already safely recorded
            # as done and won't be re-applied on retry.
            upload.processed_employee_codes = sorted(already_done)
            upload.created_count = len(already_done)
            upload.total_rows = len(df)
            upload.save(update_fields=["processed_employee_codes", "created_count", "total_rows"])
        except Exception as e:
            errors.append({"row": row_num, "errors": [str(e)]})
            skipped_count += 1

    upload.errors = errors[:100]
    upload.status = "completed"
    upload.save(update_fields=["errors", "status"])

    return JsonResponse({
        "success": True,
        "created": created_count,
        "already_done": already_done_at_start,
        "resumed": not is_new_upload,
        "skipped": skipped_count,
        "errors": errors,
    })

    return working_days
