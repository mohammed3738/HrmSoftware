"""Refuse credential changes on the public demo.

The demo publishes one shared login per role on its sign-in page. That is
the point -- but it means the first visitor who changes `admin`'s password
locks every later visitor out of that role until the next reseed, and the
demo looks broken to everyone who arrives in between. The visitor who did
it was not doing anything wrong: Change Password is right there in the menu.

So the demo declines, and says why. The page still renders, the form still
appears, and the rules checklist still shows -- a visitor can see that the
feature exists and what it enforces, which is most of what a demo is for.
Only the write is refused.

Off entirely unless settings.DEMO_MODE, so the live site is untouched.
"""
from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse

MESSAGE = (
    "Changing passwords is switched off on the demo. Every role's login is "
    "shared and shown on the sign-in page, so a new password here would lock "
    "out the next visitor. Everything else on this page works as it does on a "
    "real installation."
)


def demo_refuses_credential_change(request):
    """True if this write must not happen, after telling the user why.

    On the live site this is always False and adds no message, so callers
    read as a no-op there.

    An AJAX caller gets JSON instead of a message, for the reason
    ForcePasswordChangeMiddleware documents: a redirect or a re-rendered
    page handed to fetch() arrives as unparseable HTML and is reported as a
    server error, which hides the actual reason. Callers that may be
    reached by AJAX should use `demo_json_refusal` first.
    """
    if not settings.DEMO_MODE:
        return False
    messages.error(request, MESSAGE)
    return True


def demo_json_refusal(request):
    """A JSON 403 for an AJAX caller on the demo, else None."""
    if not settings.DEMO_MODE:
        return None
    accept = request.headers.get("accept", "")
    wants_json = (request.headers.get("x-requested-with") == "XMLHttpRequest"
                  or ("application/json" in accept and "text/html" not in accept))
    if not wants_json:
        return None
    return JsonResponse({"success": False, "error": MESSAGE, "demo_mode": True},
                        status=403)
