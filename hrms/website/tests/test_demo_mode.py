"""The demo flag: its gate, its banner, and what it refuses.

The gate is the part worth being thorough about. `seed_demo_data` deletes
every business record in whatever database it is pointed at, so the test
that matters is not "does it seed" but "does a real record survive being
pointed at by mistake" -- and that one is asserted on the row count after
the refusal, not merely on the exception.

Everything else here is about the banner being unmissable where it should
be and absent where it should not, because it doubles as the signal that an
instance is mis-configured.

Run with: python manage.py test website.tests.test_demo_mode
"""
from datetime import date

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from website.demo import DEMO_LOGIN_CODES, DEMO_ROLE_LOGINS
from website.models import Company, Employee, PayrollSettings
from website.permissions_registry import SYSTEM_ROLES
from .test_reporting_line import make_employee


class SafetyGateTest(TestCase):
    """What stops this command destroying real data."""

    def setUp(self):
        self.company = Company.objects.create(
            name="Real Customer Pvt Ltd", short_name="REAL",
            phone="1", email="real@example.com", address="Addr")
        PayrollSettings.objects.create(company=self.company)
        self.employee = make_employee(self.company, "REAL001", "Genuine")

    def test_it_refuses_when_the_demo_flag_is_absent(self):
        with self.assertRaises(CommandError) as caught:
            call_command("seed_demo_data")
        self.assertIn("not a demo", str(caught.exception))

    def test_a_real_record_survives_the_refusal(self):
        """The whole point. An exception that still wiped the table first
        would pass the test above and fail the only one that matters."""
        with self.assertRaises(CommandError):
            call_command("seed_demo_data")

        self.assertEqual(Employee.objects.count(), 1)
        self.assertEqual(Company.objects.count(), 1)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.first_name, "Genuine")

    def test_the_refusal_names_the_database_it_would_have_wiped(self):
        """Somebody reads this message in the wrong terminal tab at 11pm.
        It has to say which instance they are actually pointed at."""
        with self.assertRaises(CommandError) as caught:
            call_command("seed_demo_data")
        message = str(caught.exception)
        self.assertIn("Database it would have wiped", message)
        self.assertIn(".env", message)

    def test_the_refusal_does_not_suggest_flagging_the_live_site(self):
        """An error that says 'set DEMO_MODE to fix this' and stops there
        invites exactly the change that would arm the wipe against
        production. It has to say the opposite out loud."""
        with self.assertRaises(CommandError) as caught:
            call_command("seed_demo_data")
        self.assertIn("Do not add DEMO_MODE to the live site", str(caught.exception))

    @override_settings(DEMO_MODE=True)
    def test_the_flag_alone_is_not_enough_if_the_database_is_not_a_demo(self):
        """The realistic accident is a .env copied from the live site: the
        flag gets added, DB_NAME never gets changed. The database name is
        the independent second check, and the test database here is named
        for the project, not for the demo."""
        with self.assertRaises(CommandError) as caught:
            call_command("seed_demo_data")
        message = str(caught.exception)
        self.assertIn("does not look like a demo database", message)
        self.assertEqual(Employee.objects.count(), 1)

    @override_settings(DEMO_MODE=True)
    def test_the_database_check_can_be_overridden_but_the_flag_cannot(self):
        """--i-know-what-i-am-doing is for a legitimately oddly-named demo
        database. It must not become a way past the flag itself."""
        call_command("seed_demo_data", "--i-know-what-i-am-doing",
                     "--anchor", "2026-06-01", verbosity=0)
        # It ran, so the real record is gone -- which is why the override is
        # spelled the way it is.
        self.assertFalse(Employee.objects.filter(employee_code="REAL001").exists())

        with self.assertRaises(CommandError):
            with self.settings(DEMO_MODE=False):
                call_command("seed_demo_data", "--i-know-what-i-am-doing")


class BannerTest(TestCase):
    """The banner is a label on the demo and an alarm anywhere else."""

    def setUp(self):
        self.company = Company.objects.create(
            name="Banner Co", short_name="BNR", phone="1",
            email="b@example.com", address="Addr")
        PayrollSettings.objects.create(company=self.company)
        user = User.objects.create_user("banner_user", password="pass12345")
        make_employee(self.company, "BNR001", "Reader", user=user)
        user.groups.add(Group.objects.get(name="Employee"))
        self.user = user

    def sign_in(self):
        self.client.force_login(self.user,
                                backend="django.contrib.auth.backends.ModelBackend")

    def test_the_login_page_carries_it_in_demo_mode(self):
        with self.settings(DEMO_MODE=True):
            response = self.client.get(reverse("login"))
        self.assertContains(response, "DEMO SITE")

    def test_the_login_page_does_not_carry_it_otherwise(self):
        response = self.client.get(reverse("login"))
        self.assertNotContains(response, "DEMO SITE")

    def test_an_signed_in_page_carries_it_in_demo_mode(self):
        """base2.html is what 53 templates extend, so this one include
        covers the application rather than a page of it."""
        self.sign_in()
        with self.settings(DEMO_MODE=True):
            response = self.client.get(reverse("employee-dashboard"))
        self.assertContains(response, "DEMO SITE")

    def test_a_signed_in_page_does_not_carry_it_otherwise(self):
        self.sign_in()
        response = self.client.get(reverse("employee-dashboard"))
        self.assertNotContains(response, "DEMO SITE")

    def test_the_password_reset_page_carries_it_in_demo_mode(self):
        """The third base template. Someone who lands on Forgot Password
        from a search result should still be told where they are."""
        with self.settings(DEMO_MODE=True):
            response = self.client.get(reverse("password-reset"))
        self.assertContains(response, "DEMO SITE")

    def test_it_says_the_data_is_not_real(self):
        """A bare 'DEMO' tells a visitor nothing about whether the employee
        records they are reading belong to actual people."""
        with self.settings(DEMO_MODE=True):
            response = self.client.get(reverse("login"))
        self.assertContains(response, "sample data")
        self.assertContains(response, "no real employee")


class DemoLoginListingTest(TestCase):
    def test_the_logins_are_listed_on_the_demo_sign_in_page(self):
        with self.settings(DEMO_MODE=True):
            response = self.client.get(reverse("login"))
        for entry in DEMO_ROLE_LOGINS:
            self.assertContains(response, entry["username"])
            self.assertContains(response, entry["role"])

    def test_the_shared_password_is_printed(self):
        """Deliberate: a demo whose credentials have to be asked for is a
        demo nobody signs into."""
        with self.settings(DEMO_MODE=True, DEMO_PASSWORD="demo12345"):
            response = self.client.get(reverse("login"))
        self.assertContains(response, "demo12345")

    def test_nothing_is_listed_on_the_live_sign_in_page(self):
        response = self.client.get(reverse("login"))
        self.assertNotContains(response, "Demo logins")
        self.assertNotContains(response, "superadmin")

    def test_there_is_one_login_per_system_role(self):
        """If a role is added to permissions_registry and not here, the
        demo silently stops showing a whole class of user."""
        covered = {entry["role"] for entry in DEMO_ROLE_LOGINS}
        self.assertTrue(set(SYSTEM_ROLES).issubset(covered),
                        f"roles with no demo login: {set(SYSTEM_ROLES) - covered}")

    def test_the_director_role_is_covered_too(self):
        """Granted executive_dashboard in SEED_GRANTS but absent from
        SYSTEM_ROLES, so the check above would not catch it."""
        self.assertIn("Director", {e["role"] for e in DEMO_ROLE_LOGINS})

    def test_every_login_has_a_distinct_username_and_code(self):
        usernames = [e["username"] for e in DEMO_ROLE_LOGINS]
        self.assertEqual(len(usernames), len(set(usernames)))
        self.assertEqual(len(DEMO_LOGIN_CODES), len(set(DEMO_LOGIN_CODES)))


class CredentialGuardTest(TestCase):
    """The demo's logins are shared, so a password change locks people out.

    Not a security control -- a visitor signed in as Super Admin can still
    delete every employee, and that is fine, the data is generated and
    rebuilt. This is about the one action whose blast radius outlives the
    data: everyone else's ability to sign in at all.
    """

    def setUp(self):
        self.company = Company.objects.create(
            name="Guard Co", short_name="GRD", phone="1",
            email="g@example.com", address="Addr")
        PayrollSettings.objects.create(company=self.company)
        self.user = User.objects.create_user("guard_user", password="OldPass!2345")
        make_employee(self.company, "GRD001", "Visitor", user=self.user)
        self.user.groups.add(Group.objects.get(name="Employee"))
        self.client.force_login(self.user,
                                backend="django.contrib.auth.backends.ModelBackend")

    def change(self):
        return self.client.post(reverse("change-password"), {
            "old_password": "OldPass!2345",
            "new_password1": "BrandNew!2345",
            "new_password2": "BrandNew!2345",
        })

    def test_the_password_does_not_change_in_demo_mode(self):
        with self.settings(DEMO_MODE=True):
            self.change()
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("OldPass!2345"),
                        "the demo accepted a password change")

    def test_it_says_why_rather_than_failing_silently(self):
        with self.settings(DEMO_MODE=True):
            response = self.change()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "switched off on the demo")

    def test_the_page_still_renders_so_the_feature_is_visible(self):
        """Hiding Change Password would demonstrate an app that does not
        have the feature. Showing it and declining the write demonstrates
        one that does."""
        with self.settings(DEMO_MODE=True):
            response = self.client.get(reverse("change-password"))
        self.assertEqual(response.status_code, 200)

    def test_an_ajax_caller_gets_json_not_a_redirect(self):
        """A redirect handed to fetch() arrives as unparseable HTML and is
        reported as a server error, hiding the real reason -- the same trap
        ForcePasswordChangeMiddleware documents."""
        with self.settings(DEMO_MODE=True):
            response = self.client.post(
                reverse("change-password"),
                {"old_password": "OldPass!2345", "new_password1": "BrandNew!2345",
                 "new_password2": "BrandNew!2345"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])
        self.assertTrue(response.json()["demo_mode"])

    def test_the_password_changes_normally_when_not_a_demo(self):
        """The guard must be inert on the live site -- this is the test
        that would fail if DEMO_MODE were ever read the wrong way round."""
        self.change()
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("BrandNew!2345"))
