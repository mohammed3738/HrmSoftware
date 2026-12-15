"""The work handover attached to a leave application.

When someone applies for leave they name a colleague in their department to
cover the work. That colleague has to say whether they will.

The timing used to be the wrong way round: the handover only appeared on the
colleague's dashboard once the leave had already been *approved*, so the
approver decided without knowing whether the cover was actually in place, and
the colleague found out they were covering after the fact. The handover is
information the approver needs, so it is asked for as soon as the leave is
applied for.

Declining does not decide the leave. The approver sees "cover declined" and
still chooses -- a leave for a hospital appointment does not stop being
necessary because nobody wants the extra work, and letting a decline
auto-reject would hand every colleague a veto over everyone else's leave. It
also deliberately does not block approval: a handover person who is slow,
away, or themselves on leave would otherwise stall a genuine request.
"""
from django.utils import timezone

RESPONSES = {"accept": "accepted", "decline": "declined"}


class HandoverError(Exception):
    """Why a handover response was refused, in words meant for the screen."""


def respond(leave, decision, user):
    """Record `user`'s answer to the handover on `leave`.

    `decision` is "accept" or "decline". Raises HandoverError when the answer
    cannot be recorded, so callers can show one message rather than each
    inventing their own set of checks.
    """
    status = RESPONSES.get(decision)
    if status is None:
        raise HandoverError("That is not a valid response to a handover.")
    if leave.handover_status != "pending":
        raise HandoverError(
            f"You have already {leave.handover_status} this handover."
        )
    # A leave the approver has already rejected has nothing left to hand over,
    # and answering a cancelled request would only be confusing.
    if leave.status == "Rejected":
        raise HandoverError("This leave was rejected, so there is no work to take over.")

    leave.handover_status = status
    leave.handover_accepted_at = timezone.now()
    leave.handover_accepted_by = user
    leave.save(update_fields=["handover_status", "handover_accepted_at", "handover_accepted_by"])
    return status


def pending_for(employee):
    """Handovers waiting on `employee` -- the ones needing an answer now.

    Used for the dashboard badge and for anywhere that counts outstanding
    work, so the number matches the list.
    """
    from website.models import LeaveApplication

    return LeaveApplication.objects.filter(
        work_handover_to=employee, handover_status="pending",
    ).exclude(status="Rejected")


def visible_for(employee, today):
    """Every handover `employee` should currently see on their dashboard.

    Two kinds, which is why this is not just `pending_for`:

    * anything still waiting on them, however far off the leave is -- that is
      the request they have to answer, and it appears the moment the leave is
      applied for rather than after approval;
    * anything they already answered, kept until the leave ends, so the card
      still says who is away and who is covering while it is happening.

    A rejected leave drops off either way: there is nothing to cover.
    """
    from django.db.models import Q

    from website.models import LeaveApplication

    return (LeaveApplication.objects
            .filter(Q(handover_status="pending") | Q(end_date__gte=today),
                    work_handover_to=employee)
            .exclude(status="Rejected")
            .select_related("employee", "handover_accepted_by")
            .order_by("start_date", "pk"))
