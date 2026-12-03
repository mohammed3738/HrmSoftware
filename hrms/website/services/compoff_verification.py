"""Department verification is separate from final comp-off approval."""
from django.db.models.functions import Lower, Trim
from website.models import Department, CompOffRequest


def assigned_departments(user):
    return Department.objects.filter(
        is_active=True, compoff_verifier__user=user,
        compoff_verifier__status="Active", compoff_verifier__user__is_active=True,
    )


def verification_requests(user):
    names = [name.strip().lower() for name in assigned_departments(user).values_list("name", flat=True)]
    return CompOffRequest.objects.annotate(
        verification_department=Lower(Trim("employee__department")),
    ).filter(verification_department__in=names).exclude(employee__user=user)


def department_verifier(record):
    """Return the active verifier assigned to the request's department.

    Employee.department is intentionally a legacy free-text field, so the
    department assignment is matched case-insensitively and with whitespace
    trimmed. A missing assignment means verification is not part of this
    department's workflow.
    """
    department_name = (getattr(record.employee, "department", "") or "").strip().lower()
    if not department_name:
        return None
    department = Department.objects.annotate(
        normalized_name=Lower(Trim("name")),
    ).select_related("compoff_verifier__user").filter(
        is_active=True, normalized_name=department_name,
        compoff_verifier__status="Active",
        compoff_verifier__user__is_active=True,
    ).first()
    verifier = department.compoff_verifier if department else None
    if verifier and verifier.pk == record.employee_id:
        return None
    return verifier


def verification_required(record):
    return department_verifier(record) is not None


def verification_error(record):
    if record.status != "Pending":
        return "This comp-off request has already been decided."
    if not verification_required(record):
        return None
    if record.verification_status != "verified" or not record.verified_at or not record.verified_by_id:
        return "Department verification is required before approving or rejecting this comp-off request."
    return None
