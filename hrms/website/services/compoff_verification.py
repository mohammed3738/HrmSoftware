"""Department verification is separate from final comp-off approval."""
from django.db.models.functions import Lower, Trim
from website.models import Department, CompOffRequest


def assigned_departments(user):
    return Department.objects.filter(
        is_active=True, compoff_verifier__user=user, compoff_verifier__status="Active",
    )


def verification_requests(user):
    names = [name.strip().lower() for name in assigned_departments(user).values_list("name", flat=True)]
    return CompOffRequest.objects.annotate(
        verification_department=Lower(Trim("employee__department")),
    ).filter(verification_department__in=names).exclude(employee__user=user)


def verification_error(record):
    if record.status != "Pending":
        return "This comp-off request has already been decided."
    if record.verification_status != "verified" or not record.verified_at or not record.verified_by_id:
        return "Department verification is required before approving or rejecting this comp-off request."
    return None
