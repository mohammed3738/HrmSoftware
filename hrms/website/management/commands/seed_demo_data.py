"""Wipe the business data and rebuild the public demo's dataset.

    python manage.py seed_demo_data

THIS COMMAND DELETES EVERY BUSINESS RECORD IN THE DATABASE IT IS POINTED
AT. That is its job on the demo, and a catastrophe anywhere else, so it
refuses to run unless the instance says it is a demo -- twice, by two
independent measures:

  1. settings.DEMO_MODE, which only a demo instance's .env sets.
  2. The database name, which must contain "demo".

Either one alone would be enough on a good day. Two are here because the
realistic accident is not somebody mis-reading the documentation, it is
somebody running this in the wrong terminal tab or the wrong directory --
and a wrong directory is exactly the case where one check can be satisfied
by the environment while the other is not. `--i-know-what-i-am-doing`
overrides the second, never the first.

The refusal explains which check failed, what it read, and where to change
it, because a bare "refused" sends people looking for a way round the gate.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from website.services.demo_data import DemoBuilder


class Command(BaseCommand):
    help = ("Delete all business data and rebuild a demo dataset. "
            "Refuses unless DEMO_MODE is set (see DEMO_DEPLOYMENT.md).")

    def add_arguments(self, parser):
        parser.add_argument(
            "--seed", type=int, default=20260101,
            help="Random seed. The same seed always produces the same data. "
                 "Change it only if you want a different-looking demo.")
        parser.add_argument(
            "--anchor", default=None,
            help="Anchor date as YYYY-MM-DD, instead of today. Dates are "
                 "generated relative to this, so pinning it makes a run "
                 "reproducible to the day. Mainly for tests.")
        parser.add_argument(
            "--i-know-what-i-am-doing", action="store_true", dest="override_db_name",
            help="Skip the 'database name contains demo' check. DEMO_MODE is "
                 "still required and is not overridable.")

    def handle(self, *args, **options):
        self._refuse_unless_demo(options["override_db_name"])

        anchor = None
        if options["anchor"]:
            from datetime import date
            try:
                anchor = date.fromisoformat(options["anchor"])
            except ValueError:
                raise CommandError(
                    f"--anchor must be YYYY-MM-DD, got {options['anchor']!r}.")

        self.stdout.write(self.style.WARNING(
            f"Rebuilding demo data in database {connection.settings_dict['NAME']!r}. "
            f"Every existing business record will be deleted."))

        builder = DemoBuilder(seed=options["seed"], anchor=anchor,
                              write=self.stdout.write)
        counts = builder.rebuild()

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"Demo data rebuilt: {sum(counts.values())} rows across "
            f"{len(counts)} kinds of record."))
        self.stdout.write(
            f"Sign in at /login/ -- the demo logins are listed on that page. "
            f"Every one uses the password {settings.DEMO_PASSWORD!r}.")

    # ------------------------------------------------------------------

    def _refuse_unless_demo(self, override_db_name):
        if not settings.DEMO_MODE:
            raise CommandError(
                "Refusing to run: this instance is not a demo.\n"
                "\n"
                "DEMO_MODE is not turned on, so settings.DEMO_MODE is False. This "
                "command deletes every employee, attendance row, payslip and "
                "leave record in the database it is pointed at, so it only "
                "runs where that is the intended outcome.\n"
                "\n"
                f"  Database it would have wiped : {connection.settings_dict['NAME']}\n"
                f"  Config file read             : {settings.BASE_DIR / '.env'}\n"
                "\n"
                "If you meant to run this against the demo, you are in the "
                "wrong directory -- change to the demo's folder and try "
                "again. If you are setting a demo up for the first time, add "
                "DEMO_MODE=true to that instance's .env (see "
                "DEMO_DEPLOYMENT.md).\n"
                "\n"
                "Do not add DEMO_MODE to the live site's .env to make this "
                "work. It would also put a 'DEMO SITE' banner on every live "
                "page, which is the other half of how this is meant to be "
                "noticed."
            )

        name = str(connection.settings_dict.get("NAME") or "")
        if "demo" not in name.lower() and not override_db_name:
            raise CommandError(
                "Refusing to run: DEMO_MODE is set, but the database does not "
                "look like a demo database.\n"
                "\n"
                f"  Database : {name}\n"
                "\n"
                "The demo's database is named with a 'demo' in it (see "
                "DEMO_DEPLOYMENT.md). A DEMO_MODE instance pointed at a "
                "database without one usually means the .env was copied from "
                "the live site and its DB_NAME was never changed -- in which "
                "case this command was about to wipe production.\n"
                "\n"
                "Check DB_NAME in this instance's .env. If the name really is "
                "right and you accept what this deletes, re-run with "
                "--i-know-what-i-am-doing."
            )
