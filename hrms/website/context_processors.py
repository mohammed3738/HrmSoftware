"""Template context available on every page.

Only the demo banner lives here so far. It is a context processor rather
than something each view passes because the banner's whole job is to be
unmissable and unconditional: a view that forgot to add it would be a page
that silently looks like production, which is the one failure this feature
exists to prevent.
"""
from django.conf import settings

from .demo import DEMO_ROLE_LOGINS


def demo_mode(request):
    """Whether this instance is the public demo, and the logins it offers.

    The banner doubles as a canary. If it ever appears on the live site,
    that site's .env has DEMO_MODE set, which also means `seed_demo_data`
    would run there -- so the right reaction to seeing it in the wrong
    place is to treat the config as compromised, not to hide the banner.

    `demo_logins` is only populated when the flag is on. The list is static
    (it describes what the seeder creates, not what is in the database), so
    this costs no query on the hot path for either instance.
    """
    if not settings.DEMO_MODE:
        return {"demo_mode": False}
    return {
        "demo_mode": True,
        "demo_password": settings.DEMO_PASSWORD,
        "demo_logins": DEMO_ROLE_LOGINS,
    }
