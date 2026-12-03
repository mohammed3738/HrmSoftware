from django import template

register = template.Library()


@register.filter
def has_approval_inbox(user):
    from website.utils.permissions import is_reporting_approver
    from website.views_requests import blanket_access
    return user.is_authenticated and (is_reporting_approver(user) or any(blanket_access(user, kind) for kind in ("leave", "correction", "comp-off", "profile")))


@register.inclusion_tag("employee/_verification_card.html")
def compoff_verification_card(user):
    from website.services.compoff_verification import assigned_departments, verification_requests
    if not user.is_authenticated:
        return {}
    assigned = assigned_departments(user).exists()
    return {"is_verifier": assigned, "verification_pending_count": verification_requests(user).filter(status="Pending").exclude(verification_status="verified").count() if assigned else 0}

@register.filter
def get_item(dictionary, key):
    if dictionary and key in dictionary:
        return dictionary.get(key)
    return 0

@register.filter
def to_float(value):
    try:
        return float(value)
    except:
        return 0

@register.filter
def subtract(a, b):
    """Return numeric difference (a - b)"""
    try:
        return float(a) - float(b)
    except:
        return 0




@register.filter
def getattribute(obj, attr_name):
    return getattr(obj, attr_name, "")


@register.filter
def is_employee_role(user):
    """True if this user should land on the Employee Dashboard rather than
    the Admin Dashboard -- mirrors login_view's post-login redirect logic,
    so the "Dashboards" nav link goes somewhere the user can actually open
    instead of 403ing for an Employee-role user."""
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser or user.is_staff:
        return False
    from website.permissions_registry import GLOBAL_ACCESS_ROLES, SELF_SERVICE_ROLES
    if user.groups.filter(name__in=GLOBAL_ACCESS_ROLES).exists():
        return False
    # HOD lands on the self-service dashboard too: they read their own
    # records and approve for their reportees, rather than running the
    # company-wide admin dashboard.
    return user.groups.filter(name__in=SELF_SERVICE_ROLES).exists()


@register.filter
def has_feature(user, feature_key_and_action):
    """General-purpose permission check for templates: does this user's
    role grant them `action` on `feature_key`? Usage:
    {% if request.user|has_feature:"announcements:edit" %}...{% endif %}
    Backed by the same Roles & Permissions matrix as @feature_required."""
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser or user.is_staff:
        return True
    try:
        feature_key, action = feature_key_and_action.split(":", 1)
    except ValueError:
        return False
    from website.utils.permissions import has_feature_permission
    return has_feature_permission(user, feature_key, action)


@register.filter
def has_reportees(user):
    """Does anyone report to this user? Drives the 'My Approvals' nav item,
    which has to appear for plain Employee-role logins who happen to be a
    department's reporting person -- a role-based check can't see that."""
    if not getattr(user, "is_authenticated", False):
        return False
    approver = getattr(user, "employee_profile", None)
    if approver is None:
        return False
    from django.db.models import Q
    from website.models import Employee
    return Employee.objects.filter(
        Q(reporting_person_id=approver.id) | Q(manager_id=approver.id)
    ).exclude(pk=approver.pk).exists()


@register.filter
def in_group(user, names):
    """{% if request.user|in_group:"Super Admin,Admin" %} -- for the few
    pages still gated on role names rather than a feature permission."""
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=[n.strip() for n in names.split(",")]).exists()


@register.filter
def has_employee_profile(user):
    """Is this login linked to an employee record? Gates the self-service
    corners of the nav (own advances, own payslips) that don't need a
    company-wide grant."""
    if not getattr(user, "is_authenticated", False):
        return False
    return getattr(user, "employee_profile", None) is not None


@register.simple_tag
def dashboard_home(user):
    from website.views import role_based_dashboard_url
    from django.urls import reverse
    return reverse(role_based_dashboard_url(user))

@register.simple_tag(takes_context=True)
def hrms_navigation(context):
    from website.navigation import navigation
    return navigation(context["request"])

@register.filter
def can_see_pay(user):
    """TEMPORARY: salary structure, salary slips and advances are for Admin /
    Super Admin only while PAY_ADMIN_ONLY is on -- website/pay_visibility.py."""
    from website.pay_visibility import can_see_pay as _can_see_pay
    return _can_see_pay(user)


@register.filter
def can_see_archived(user):
    """{% if request.user|can_see_archived %}: Archive Records -> View or Edit."""
    if not getattr(user, "is_authenticated", False):
        return False
    from website.views import can_see_archived as _check
    return _check(user)
