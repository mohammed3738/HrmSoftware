import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from .models import PushNotificationPreference, PushSubscription
from .services.push_notifications import PUSH_CATEGORIES, default_categories


def service_worker(request):
    script = """self.addEventListener('push', function(event) {
  var data = event.data ? event.data.json() : {};
  event.waitUntil(self.registration.showNotification(data.title || 'HRMS', {
    body: data.body || 'You have a new HRMS update.',
    icon: '/static/assets/img/branding/favicon.png',
    badge: '/static/assets/img/branding/favicon.png',
    data: { url: data.url || '/' }
  }));
});
self.addEventListener('notificationclick', function(event) {
  event.notification.close();
  var url = event.notification.data && event.notification.data.url || '/';
  event.waitUntil(clients.matchAll({type: 'window', includeUncontrolled: true}).then(function(list) {
    for (var i = 0; i < list.length; i++) {
      if ('focus' in list[i]) { list[i].navigate(url); return list[i].focus(); }
    }
    return clients.openWindow(url);
  }));
});"""
    response = HttpResponse(script, content_type="application/javascript")
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@login_required
def notification_settings(request):
    preference, _ = PushNotificationPreference.objects.get_or_create(
        user=request.user, defaults={"categories": default_categories()}
    )
    selected = {**default_categories(), **(preference.categories or {})}
    category_rows = [{"key": key, "label": label, "selected": selected.get(key, True)}
                     for key, label in PUSH_CATEGORIES.items()]
    return render(request, "settings/notifications.html", {
        "preference": preference,
        "categories": PUSH_CATEGORIES,
        "selected_categories": selected,
        "category_rows": category_rows,
        "has_subscription": PushSubscription.objects.filter(user=request.user, is_active=True).exists(),
        "vapid_public_key": getattr(settings, "PUSH_VAPID_PUBLIC_KEY", ""),
    })


@login_required
@require_http_methods(["POST"])
def save_notification_preferences(request):
    try:
        payload = json.loads(request.body or "{}")
    except (TypeError, ValueError):
        return JsonResponse({"success": False, "error": "Invalid notification preferences."}, status=400)
    preference, _ = PushNotificationPreference.objects.get_or_create(user=request.user)
    categories = payload.get("categories") or {}
    preference.enabled = bool(payload.get("enabled"))
    preference.categories = {key: bool(categories.get(key, True)) for key in PUSH_CATEGORIES}
    preference.save()
    return JsonResponse({"success": True})


@login_required
@require_http_methods(["POST", "DELETE"])
def push_subscription(request):
    try:
        payload = json.loads(request.body or "{}")
    except (TypeError, ValueError):
        payload = {}
    endpoint = payload.get("endpoint")
    if request.method == "DELETE":
        if endpoint:
            PushSubscription.objects.filter(user=request.user, endpoint=endpoint).update(is_active=False)
        return JsonResponse({"success": True})
    try:
        keys = payload["keys"]
        p256dh, auth = keys["p256dh"], keys["auth"]
    except (KeyError, TypeError):
        return JsonResponse({"success": False, "error": "Invalid browser subscription."}, status=400)
    if not endpoint or not endpoint.startswith(("https://", "http://")):
        return JsonResponse({"success": False, "error": "Invalid push endpoint."}, status=400)
    subscription, _ = PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={"user": request.user, "p256dh": p256dh, "auth": auth,
                  "user_agent": request.META.get("HTTP_USER_AGENT", ""), "is_active": True},
    )
    return JsonResponse({"success": True, "subscription_id": subscription.pk})
