"""Web Push delivery and preference helpers."""
import json
import logging

from django.conf import settings

from ..models import PushNotificationPreference, PushSubscription

logger = logging.getLogger(__name__)

PUSH_CATEGORIES = {
    "requests": "Requests and approvals",
    "attendance": "Attendance and regularization",
    "comp_off": "Comp-off requests",
    "leave": "Leave requests",
    "profile": "Profile changes",
    "announcements": "Announcements",
    "system": "System updates",
}


def default_categories():
    return {key: True for key in PUSH_CATEGORIES}


def send_push_notification(user, *, category="system", title="HRMS", body="", url="/"):
    """Best-effort delivery; push must never break an HRMS request."""
    if not user or not getattr(user, "is_active", True):
        return 0
    preference = PushNotificationPreference.objects.filter(user=user).first()
    if not preference or not preference.category_enabled(category):
        return 0
    public_key = getattr(settings, "PUSH_VAPID_PUBLIC_KEY", "")
    private_key = getattr(settings, "PUSH_VAPID_PRIVATE_KEY", "")
    if not public_key or not private_key:
        return 0
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        logger.warning("pywebpush is not installed; browser push is disabled")
        return 0

    payload = json.dumps({"title": title, "body": body, "url": url})
    sent = 0
    for subscription in PushSubscription.objects.filter(user=user, is_active=True):
        try:
            webpush(
                subscription_info={
                    "endpoint": subscription.endpoint,
                    "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
                },
                data=payload,
                vapid_private_key=private_key,
                vapid_claims={"sub": getattr(settings, "PUSH_VAPID_SUBJECT", "mailto:hrms@localhost")},
            )
            sent += 1
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                subscription.is_active = False
                subscription.save(update_fields=["is_active", "updated_at"])
            else:
                logger.warning("Web Push delivery failed for subscription %s: %s", subscription.pk, exc)
        except Exception:
            logger.exception("Unexpected Web Push delivery failure for subscription %s", subscription.pk)
    return sent


def send_request_status_notification(employee, *, category, request_label, status, remark="", url="/"):
    """Notify the requesting employee when an approver changes a request."""
    user = getattr(employee, "user", None)
    if not user:
        return 0
    text = f"Your {request_label} request was {status.lower()}."
    if remark:
        text += f" Remark: {remark[:180]}"
    return send_push_notification(
        user, category=category, title=f"HRMS · {request_label}", body=text, url=url
    )
