"""Shared request history, approval inbox, exports and department verification."""
import csv
import json
from calendar import monthrange
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Employee, Branch, CompOffRequest, AuditLog
from .services.audit import log_audit
from .services.compoff_verification import (
    verification_requests, verification_error, verification_required,
)
from .services.employee_changes import (
    can_approve_changes, can_approve_self_changes, can_decide_change_request,
    decidable_self_requests, apply_change_request, reject_change_request, ChangeRequestError,
)
from .utils.permissions import can_approve_for_employee, has_feature_permission

FEATURES = {"leave": "leave_management", "correction": "attendance_corrections", "comp-off": "comp_off"}


def blanket_access(user, kind):
    if kind == "profile":
        return (can_approve_self_changes(user)
                or has_feature_permission(user, "request_history_all", "view"))
    return (user.is_staff or user.is_superuser
            or has_feature_permission(user, FEATURES[kind], "approve")
            or has_feature_permission(user, "request_history_all", "view"))


def can_decide(user, record, kind):
    if record.status.lower() != "pending":
        return False
    if kind == "profile":
        return can_decide_change_request(user, record)
    person = record.attendance.employee if kind == "correction" else record.employee
    return can_approve_for_employee(user, person, FEATURES[kind])


def history(request, kind, pk=None, approval_mode=False, verification_mode=False):
    from .views import _employee_request_groups
    user = request.user
    own = Employee.objects.filter(user=user)
    employee = getattr(user, "employee_profile", None)
    reports = Employee.objects.none()
    if employee:
        reports = Employee.objects.filter(Q(manager=employee) | Q(reporting_person=employee)).exclude(pk=employee.pk)
    groups = _employee_request_groups(Employee.objects.all())
    if kind not in groups:
        raise Http404("Unknown request type.")
    can_all = blanket_access(user, kind)
    default_scope = "all" if can_all else ("team" if approval_mode else "self")
    scope = request.GET.get("scope", default_scope)
    if verification_mode:
        scope = "verification"
    elif scope not in {"self", "team", "all"} or (scope == "all" and not can_all):
        raise PermissionDenied
    status = request.GET.get("status", "" if pk is not None else "pending").lower()
    if status not in {"", "pending", "approved", "rejected"}:
        raise Http404("Unknown request status.")
    month = request.GET.get("month", "")
    first = last = None
    if month:
        try:
            first = date.fromisoformat(month + "-01")
            if first.strftime("%Y-%m") != month:
                raise ValueError
            last = first.replace(day=monthrange(first.year, first.month)[1])
        except ValueError:
            raise Http404("Invalid month.")
    verification = request.GET.get("verification", "pending" if verification_mode else "")
    if verification not in {"", "pending", "verified", "returned", "legacy"}:
        raise Http404("Unknown verification status.")
    # Which person, by name or code. Applied inside records_for, below the
    # scope filter, so it can only ever narrow what this reader may already
    # see -- typing a stranger's name finds nothing rather than finding them.
    search = (request.GET.get("q") or "").strip()
    branch_id = request.GET.get("branch", "").strip()

    def records_for(key, all_statuses=False):
        label, records, day = groups[key]
        person_field = "attendance__employee" if key == "correction" else "employee"
        if verification_mode:
            records = records.filter(pk__in=verification_requests(user).values("pk"))
        elif scope == "all":
            if not blanket_access(user, key):
                return records.none()
            if (key == "profile" and not can_approve_changes(user)
                    and not has_feature_permission(user, "request_history_all", "view")):
                records = decidable_self_requests(user, records)
        else:
            records = records.filter(**{person_field + "__in": reports if scope == "team" else own})
        if status and not all_statuses:
            records = records.filter(status__iexact=status)
        if key == "comp-off" and verification and not all_statuses:
            records = records.filter(verification_status=verification)
        # Each word has to match the same person, so "Rohan Patil" means
        # that one employee rather than everybody called either. The code
        # is in the same box as the name because that is the one thing HR
        # reliably has to hand off a muster or a payslip.
        for term in search.split(maxsplit=7):
            records = records.filter(
                Q(**{person_field + "__first_name__icontains": term})
                | Q(**{person_field + "__middle_name__icontains": term})
                | Q(**{person_field + "__last_name__icontains": term})
                | Q(**{person_field + "__employee_code__icontains": term})
            )
        if branch_id:
            records = records.filter(**{person_field + "__branch_id": branch_id})
        if first:
            if key == "leave":
                records = records.filter(start_date__lte=last, end_date__gte=first)
            elif key == "comp-off":
                records = records.filter(from_date__lte=last).filter(Q(to_date__gte=first) | Q(to_date__isnull=True, from_date__gte=first))
            else:
                records = records.filter(**{("requested_at__date" if key == "profile" else day) + "__range": (first, last)})
        related = [person_field + "__reporting_person", person_field + "__manager", person_field + "__branch"]
        if key == "leave":
            # The row shows who is covering and whether they agreed, so the
            # handover person is fetched with the page rather than one query
            # per row.
            related.append("work_handover_to")
        return records.select_related(*related).order_by("-" + day, "-pk")

    export = request.GET.get("export")
    if export in {"filtered", "all"}:
        keys = [kind] if export == "filtered" or verification_mode else list(groups)
        return export_requests([(key, groups[key][0], records_for(key, export == "all")) for key in keys])
    records = records_for(kind)
    if kind == "profile":
        records = records.prefetch_related("files")
    if kind == "comp-off":
        records = records.prefetch_related("attachments")
    if pk is not None:
        records = [get_object_or_404(records, pk=pk)]
    page = Paginator(records, 20).get_page(request.GET.get("page"))
    visible = {record.pk: record for record in page}
    for record in visible.values():
        record.decisions = []
        record.can_decide = can_decide(user, record, kind) and not verification_mode
        record.can_verify = verification_mode and record.status == "Pending" and record.verification_status != "verified"
        record.verification_required = kind == "comp-off" and verification_required(record)
        record.verification_blocked = kind == "comp-off" and bool(verification_error(record))
    for event in AuditLog.objects.filter(target_type=groups[kind][1].model.__name__, target_id__in=visible).select_related("actor").order_by("created_at", "pk"):
        visible[event.target_id].decisions.append(event)
    return render(request, "employee/request_history.html", {
        "kind": kind, "label": groups[kind][0], "focused": pk is not None,
        "scope": scope, "has_reports": reports.exists(), "can_view_all": can_all,
        "status": status, "month": month, "verification": verification, "search": search,
        "branch_id": branch_id, "branches": Branch.objects.order_by("branch_name"),
        "types": [(key, group[0]) for key, group in groups.items()], "page": page,
        "approval_mode": approval_mode, "verification_mode": verification_mode,
        "page_title": "Comp-off verification" if verification_mode else ("My Approvals" if approval_mode else "Request history"),
    })


def export_requests(groups):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="request-history.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["Type", "ID", "Employee", "Code", "Department", "Reporting to", "Manager", "Start", "End", "Start time", "End time", "Days", "Status", "Reason", "Decision by", "Decision at", "Remarks", "Verification", "Verified by", "Verified at", "Verification remarks", "Branch"])
    def safe(value):
        text = str(value) if value is not None else ""
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text
    for key, label, records in groups:
        for record in records.iterator():
            person = record.attendance.employee if key == "correction" else record.employee
            start = record.attendance.date if key == "correction" else getattr(record, "start_date", getattr(record, "from_date", getattr(record, "requested_at", "")))
            event = AuditLog.objects.filter(target_type=type(record).__name__, target_id=record.pk, action__in=[
                AuditLog.Action.LEAVE_APPROVED, AuditLog.Action.LEAVE_REJECTED,
                AuditLog.Action.COMPOFF_APPROVED, AuditLog.Action.COMPOFF_REJECTED,
                AuditLog.Action.CORRECTION_APPROVED, AuditLog.Action.CORRECTION_REJECTED,
                AuditLog.Action.EMPLOYEE_CHANGE_APPROVED, AuditLog.Action.EMPLOYEE_CHANGE_REJECTED,
            ]).select_related("actor").order_by("-created_at", "-pk").first()
            actor = getattr(record, "decided_by", None) or (event.actor if event else None)
            writer.writerow(map(safe, [label, record.pk, f"{person.first_name} {person.last_name}", person.employee_code, person.department,
                person.reporting_person or "", person.manager or "", start, getattr(record, "end_date", getattr(record, "to_date", "")),
                getattr(record, "start_time", getattr(record, "new_in_time", "")), getattr(record, "end_time", getattr(record, "new_out_time", "")),
                getattr(record, "total_days", getattr(record, "count", "")), record.status, getattr(record, "reason", ""), actor or "",
                getattr(record, "decided_at", None) or (event.created_at if event else ""), getattr(record, "decision_note", "") or getattr(record, "rejection_reason", "") or ((event.changes or {}).get("remark", {}).get("new", "") if event else ""),
                getattr(record, "verification_status", ""), getattr(record, "verified_by", "") or "", getattr(record, "verified_at", ""), getattr(record, "verification_note", ""),
                person.branch or ""]))
    return response


@login_required
def approvals(request, kind="leave"):
    return history(request, kind, approval_mode=True)


@login_required
def verifications(request):
    return history(request, "comp-off", verification_mode=True)


@login_required
@require_POST
@transaction.atomic
def verify(request, pk):
    record = get_object_or_404(verification_requests(request.user).select_for_update(), pk=pk)
    action = request.POST.get("decision")
    note = request.POST.get("remark", "").strip()
    if record.status != "Pending" or record.verification_status == "verified":
        messages.error(request, "This request is no longer awaiting verification.")
    elif action not in {"verify", "return"} or (action == "return" and not note):
        messages.error(request, "Choose a verification decision and add remarks when returning a request.")
    else:
        record.verification_status = "verified" if action == "verify" else "returned"
        record.verified_by = request.user
        record.verified_at = timezone.now()
        record.verification_note = note
        record.save(update_fields=["verification_status", "verified_by", "verified_at", "verification_note"])
        log_audit(request.user, AuditLog.Action.RECORD_UPDATED, record, summary=f"Comp-off {record.get_verification_status_display()}", changes={"verification": {"new": record.verification_status}, "remark": {"new": note}})
        messages.success(request, "Verification recorded. Final approval is a separate step.")
    return redirect("compoff-verification")


@login_required
@require_POST
@transaction.atomic
def decide(request, kind, pk):
    from . import views
    groups = views._employee_request_groups(Employee.objects.all())
    if kind not in groups:
        raise Http404
    record = get_object_or_404(groups[kind][1].model.objects.select_for_update(), pk=pk)
    if not can_decide(request.user, record, kind):
        raise PermissionDenied
    action = request.POST.get("decision")
    note = request.POST.get("remark", "").strip()
    if action not in {"approve", "reject"} or (action == "reject" and not note):
        messages.error(request, "Choose approve or reject. Rejection requires remarks.")
    elif kind == "comp-off" and verification_error(record):
        messages.error(request, verification_error(record))
    elif kind == "profile":
        try:
            (apply_change_request if action == "approve" else reject_change_request)(record, request.user, note)
        except ChangeRequestError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Profile request decision saved.")
    else:
        handlers = {
            "leave": (views.approve_leave, views.reject_leave),
            "correction": (views.approve_correction_request, views.reject_correction_request),
            "comp-off": (views.approve_compoff, views.reject_compoff),
        }
        response = handlers[kind][0 if action == "approve" else 1](request, pk)
        if response.status_code >= 400:
            try:
                payload = json.loads(response.content)
                message = payload.get("error") or payload.get("message") or "Unable to save the decision."
            except ValueError:
                message = "You do not have permission to make this decision."
            messages.error(request, message)
        else:
            messages.success(request, "Request decision saved.")
    return redirect(reverse("my-approvals-kind", args=[kind]))
