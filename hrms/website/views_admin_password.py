"""Reset any login's password from inside the app, for Super Admin.

Forgot Password (views_password_reset.py) is self-service and depends on
email: the account's address has to be right, the mail has to be delivered,
and the signed link has to be opened before it expires. In practice that
chain breaks often enough -- a personal_email typo, a mailbox that files
HRMS as spam, an employee with no working email at all -- that someone has
to be able to set a password directly and read it out over the phone.

The shape of that is deliberately narrow:

* Super Admin only, as a plain group check rather than the permission
  matrix. Setting someone's password is taking over their account, so it is
  not something a role should be able to grant itself from the Roles &
  Permissions page -- the same reasoning that keeps roles_permissions_hub
  on group_required.
* The new password is shown to the administrator exactly once, on the
  redirect after the reset, and is held in the session until then rather
  than passed in the URL -- a query string ends up in nginx's access log,
  the browser history and any Referer header. The redirect itself is not
  decoration: rendering the result straight from the POST would make a
  browser refresh repeat the reset. The cost is that the password sits in
  django_session (the default backend is the database) between the POST
  and the next render, and is popped on that render; a query string would
  have been worse and permanent.
* `force_password_change` is set unless it is explicitly unticked, so the
  employee replaces the administrator's password on first use and the
  administrator stops knowing a credential that works. The middleware that
  enforces this already exists (ForcePasswordChangeMiddleware).
* Nothing about the password -- not the value, not its length -- is
  written to the audit trail, which Admin and HR can both read. The row
  records that a reset happened, by whom, to whom.

Django rotates a user's session auth hash when their password changes, so
every other session that account had is signed out by the reset itself.
That is wanted here: if the reason for the reset is that someone else has
been using the account, the reset should end that. The one case needing
care is an administrator resetting their own password, which would
otherwise sign *them* out mid-request -- see update_session_auth_hash
below.
"""
import secrets

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.views.decorators.http import require_http_methods

from website.models import AuditLog
from website.services.audit import log_audit
from website.utils.decorators import group_required
from website.utils.password_rules import password_rules

#: Where the generated password's characters come from. No O/0, l/1/I or
#: similar pairs: this password gets read out on the phone or copied off a
#: sticky note, and "is that a one or an ell" wastes more time than the
#: reset saved. Symbols are limited to ones that survive being typed on a
#: phone keyboard and pasted through a chat window.
_GENERATED_LOWER = "abcdefghijkmnopqrstuvwxyz"
_GENERATED_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_GENERATED_DIGITS = "23456789"
_GENERATED_SYMBOLS = "@#$%&*?"
_GENERATED_LENGTH = 14

#: One-shot session key holding the password to show after the redirect.
_RESULT_KEY = "admin_password_reset_result"


def generate_password():
    """A random password that satisfies the configured validators.

    Built with one character guaranteed from each class rather than drawn
    from a single pooled alphabet, so it cannot come out all-digits and
    fail NumericPasswordValidator -- rare, but a reset that fails for a
    reason the administrator did not cause and cannot see is worse than the
    few extra lines. The result is still checked by validate_password with
    everything else, so this function being wrong fails loudly.
    """
    required = [
        get_random_string(1, _GENERATED_LOWER),
        get_random_string(1, _GENERATED_UPPER),
        get_random_string(1, _GENERATED_DIGITS),
        get_random_string(1, _GENERATED_SYMBOLS),
    ]
    alphabet = _GENERATED_LOWER + _GENERATED_UPPER + _GENERATED_DIGITS + _GENERATED_SYMBOLS
    characters = required + list(get_random_string(_GENERATED_LENGTH - len(required), alphabet))
    # SystemRandom, not random.shuffle: the default Mersenne Twister is
    # seeded predictably and is not meant for anything used as a credential.
    # Shuffling matters -- without it the first four characters would always
    # be lower, upper, digit, symbol in that order.
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def _accounts(search):
    """Login accounts the page lists, newest sign-in first.

    Built from User rather than Employee so the handful of logins with no
    employee record behind them -- the original setup account, a service
    login -- are reachable too. They are the ones most likely to be locked
    out with no HR record to send mail to.
    """
    accounts = User.objects.select_related("employee_profile__company").prefetch_related("groups")
    if search:
        accounts = accounts.filter(
            Q(username__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
            | Q(email__icontains=search)
            | Q(employee_profile__first_name__icontains=search)
            | Q(employee_profile__last_name__icontains=search)
            | Q(employee_profile__employee_code__icontains=search)
        )
    # distinct(): the groups join can duplicate a row once a search matches.
    return accounts.distinct().order_by("-is_active", "username")


def _may_reset(actor, target):
    """Whether `actor` may reset `target`'s password.

    Super Admin resetting another Super Admin is ordinary -- that is the
    role that covers for itself. A Django superuser or staff account is
    different: those bypass every group check in the app and reach
    /admin/, so letting the Super Admin group set their password would make
    the group a route to an access level it was not given. Only another
    superuser can do that.
    """
    if actor.is_superuser:
        return True
    return not (target.is_superuser or target.is_staff)


@login_required
@group_required("Super Admin")
@require_http_methods(["GET", "POST"])
def admin_password_reset(request):
    """Pick a login, set a password for it, read the password out once.

    One view for both steps: `?account=<pk>` focuses a single account above
    the list so the administrator can see exactly whose password they are
    about to replace, which a modal over a long table does not give you.
    """
    search = (request.GET.get("q") or "").strip()

    if request.method == "POST":
        return _perform_reset(request)

    selected = None
    # isdigit() before the lookup: a non-numeric ?account= reaches the database
    # as `pk="abc"` and raises ValueError, which get_object_or_404 does not
    # catch, so a mistyped URL would be a 500 rather than a 404.
    account_id = (request.GET.get("account") or "").strip()
    if account_id.isdigit():
        selected = get_object_or_404(_accounts(""), pk=int(account_id))
        if not _may_reset(request.user, selected):
            messages.error(
                request,
                f"{selected.username} is a Django superuser or staff account. "
                "Only another superuser can reset it.",
            )
            selected = None

    return render(request, "auth/admin_password_reset.html", {
        "accounts": _accounts(search),
        "search": search,
        "selected": selected,
        "password_rules": password_rules(),
        "generated_length": _GENERATED_LENGTH,
        # Popped, not read: showing it a second time on a refresh would leave
        # the password sitting on screen long after it was needed.
        "result": request.session.pop(_RESULT_KEY, None),
    })


def _perform_reset(request):
    # Same reason as change_password: the demo's logins are shared and
    # published, and a Super Admin visitor resetting another role's
    # password locks out everyone who arrives after them. Checked before
    # anything is looked up, so the demo never reports a password as
    # changed when it was not. See website/utils/demo_guard.py.
    from .utils.demo_guard import demo_refuses_credential_change
    if demo_refuses_credential_change(request):
        return redirect(reverse("admin-password-reset"))

    account_id = (request.POST.get("account") or "").strip()
    if not account_id.isdigit():
        raise Http404("No account selected.")
    target = get_object_or_404(User, pk=int(account_id))
    back = reverse("admin-password-reset")

    if not _may_reset(request.user, target):
        messages.error(
            request,
            f"{target.username} is a Django superuser or staff account. "
            "Only another superuser can reset it.",
        )
        return redirect(back)

    focused = f"{back}?account={target.pk}"

    if request.POST.get("mode") == "generate":
        password = generate_password()
    else:
        password = request.POST.get("new_password1") or ""
        if password != (request.POST.get("new_password2") or ""):
            messages.error(request, "The two passwords do not match.")
            return redirect(focused)

    try:
        # user=target, not request.user: the name-similarity validator has to
        # compare against the person who will own the password.
        validate_password(password, user=target)
    except ValidationError as exc:
        for problem in exc.messages:
            messages.error(request, problem)
        return redirect(focused)

    # The checkbox is submitted as a hidden "off" followed by the box's own
    # "on", so an unticked box still sends something -- QueryDict.get returns
    # the last value, which is "on" only when the box was ticked. The default
    # when neither arrives (an API-style post) is on, the safe side.
    require_change = request.POST.get("require_change") != "off"

    is_self = target.pk == request.user.pk
    if is_self:
        # Forcing a change exists so an administrator stops knowing a password
        # that works. Resetting your own password, you *are* the person who
        # chose it, so the flag would only bounce you to the change-password
        # page on the very next request to pick a second password.
        #
        # Note this never *clears* the flag for someone who already has it:
        # ForcePasswordChangeMiddleware redirects every request from such an
        # account, so a Super Admin still on the temporary password cannot
        # reach this page at all. Change Password is their way off it.
        require_change = False

    target.set_password(password)
    target.save(update_fields=["password"])

    employee = getattr(target, "employee_profile", None)
    if employee is not None and employee.force_password_change != require_change:
        employee.force_password_change = require_change
        employee.save(update_fields=["force_password_change"])

    # An administrator resetting their own password: set_password has rotated
    # the session auth hash, so without this the next request fails the
    # AuthenticationMiddleware check and logs them straight back out.
    if is_self:
        update_session_auth_hash(request, target)

    log_audit(
        request.user, AuditLog.Action.USER_PASSWORD_RESET, target,
        employee=employee,
        company=getattr(employee, "company", None),
        summary=(
            f"Reset the login password for {target.username}"
            + (f" ({employee})" if employee is not None else "")
            + ("; must change it at next sign-in" if require_change else "")
        ),
    )

    request.session[_RESULT_KEY] = {
        "username": target.username,
        "name": str(employee) if employee is not None else target.get_full_name(),
        "password": password,
        "require_change": require_change,
        "is_self": is_self,
    }
    return redirect(back)
