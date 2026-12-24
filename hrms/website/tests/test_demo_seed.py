"""The demo seeder: that it runs, that it repeats, that you can sign in.

Runs the real builder, with its volume turned down. HEADCOUNT and
ATTENDANCE_MONTHS are patched to a fraction of their production values so
the suite finishes in seconds instead of minutes -- but every build_*
method still executes against a real database, which is the point: the
failures this catches are schema ones (a unique constraint, a field that
does not exist), and those do not care how many rows there are.

Two of them were caught exactly this way while it was being written: one
active Holiday per date, and at most one open FieldDuty per employee.

Run with: python manage.py test website.tests.test_demo_seed
"""
from datetime import date

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse

from website.demo import DEMO_ROLE_LOGINS
from website.models import (Announcement, Attendance, Company, Employee, FieldDuty,
                            Holiday, LeaveApplication, PayrollRecord, PayrollRun,
                            SalaryMaster)
from website.services.demo_data import DemoBuilder

ANCHOR = date(2026, 6, 15)


def seed(seed_value=20260101, anchor=ANCHOR):
    """A small but complete build."""
    builder = DemoBuilder(seed=seed_value, anchor=anchor, write=lambda *a, **k: None)
    builder.HEADCOUNT = 14
    builder.ATTENDANCE_MONTHS = 2
    return builder.rebuild()


@override_settings(DEMO_MODE=True, DEMO_PASSWORD="demo12345")
class SeederRunsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.counts = seed()

    def test_it_produces_an_organisation(self):
        self.assertEqual(Company.objects.count(), 3)
        self.assertEqual(Employee.objects.count(), 14)
        self.assertTrue(Holiday.objects.exists())

    def test_every_employee_has_a_salary_structure(self):
        """A payroll demo where half the people have no salary is not a
        payroll demo."""
        self.assertEqual(SalaryMaster.objects.filter(is_active=True).count(),
                         Employee.objects.count())

    def test_there_is_attendance_across_more_than_one_month(self):
        """Spread across time, so the month and payroll-period filters have
        something on both sides."""
        months = {d.strftime("%Y-%m") for d in
                  Attendance.objects.values_list("date", flat=True)}
        self.assertGreaterEqual(len(months), 2)

    def test_attendance_covers_every_status_a_report_groups_by(self):
        statuses = set(Attendance.objects.values_list("status", flat=True))
        for expected in ("Present", "Late Present", "Absent", "Weekend"):
            self.assertIn(expected, statuses)

    def test_requests_exist_in_each_decision_state(self):
        """An approvals queue with nothing pending demonstrates nothing."""
        statuses = set(LeaveApplication.objects.values_list("status", flat=True))
        self.assertIn("Pending", statuses)
        self.assertIn("Approved", statuses)

    def test_payroll_has_a_draft_and_a_finalized_run(self):
        """So the finalize action is visible, not only its aftermath."""
        statuses = set(PayrollRun.objects.values_list("status", flat=True))
        self.assertEqual(statuses, {"draft", "finalized"})
        self.assertTrue(PayrollRecord.objects.exists())

    def test_field_duty_respects_one_open_duty_per_employee(self):
        """The constraint that caught this out while it was written."""
        open_duties = FieldDuty.objects.filter(ended_at__isnull=True)
        owners = list(open_duties.values_list("employee_id", flat=True))
        self.assertEqual(len(owners), len(set(owners)))

    def test_field_duty_selfies_are_real_files(self):
        """start_selfie is a required ImageField; a duty without bytes
        behind it shows a broken image on the log."""
        duty = FieldDuty.objects.first()
        self.assertTrue(duty.start_selfie.name)
        self.assertTrue(duty.start_selfie.read(8).startswith(b"\x89PNG"))

    def test_announcements_are_live(self):
        self.assertTrue(Announcement.objects.filter(is_active=True).exists())

    def test_no_superuser_is_created(self):
        """Explicitly asked for. 'Super Admin' in this app is a Group, not
        a Django superuser, and the two must not be conflated."""
        self.assertFalse(User.objects.filter(is_superuser=True).exists())
        self.assertFalse(User.objects.filter(is_staff=True).exists())


@override_settings(DEMO_MODE=True, DEMO_PASSWORD="demo12345")
class DemoLoginsWorkTest(TestCase):
    """Every advertised login must actually sign in.

    Not a formality: EmployeeStatusBackend refuses any user whose Employee
    is not Active, and ForcePasswordChangeMiddleware redirects anyone whose
    employee still carries the temporary-password flag -- which the
    auto-provisioning signal sets by default. A login listed on the front
    page that lands on a password form is worse than no login at all.
    """

    @classmethod
    def setUpTestData(cls):
        seed()

    def test_each_advertised_login_exists_with_its_role(self):
        for entry in DEMO_ROLE_LOGINS:
            with self.subTest(role=entry["role"]):
                user = User.objects.get(username=entry["username"])
                self.assertIn(entry["role"],
                              list(user.groups.values_list("name", flat=True)))

    def test_each_login_can_authenticate_with_the_published_password(self):
        for entry in DEMO_ROLE_LOGINS:
            with self.subTest(role=entry["role"]):
                self.assertTrue(
                    self.client.login(username=entry["username"], password="demo12345"),
                    f"{entry['username']} could not sign in")
                self.client.logout()

    def test_no_login_is_forced_to_change_its_password(self):
        """The sync_user signal sets force_password_change on every
        auto-provisioned account. If the seeder let that stand, every demo
        visitor would land on the change-password page -- which the demo
        also refuses to process, so they would be stuck."""
        for entry in DEMO_ROLE_LOGINS:
            with self.subTest(role=entry["role"]):
                employee = Employee.objects.get(employee_code=entry["code"])
                self.assertFalse(employee.force_password_change)
                self.assertEqual(employee.status, "Active")

    def test_each_login_reaches_a_dashboard_rather_than_an_error(self):
        for entry in DEMO_ROLE_LOGINS:
            with self.subTest(role=entry["role"]):
                self.client.login(username=entry["username"], password="demo12345")
                response = self.client.get("/", follow=True)
                self.assertEqual(response.status_code, 200)
                self.client.logout()

    def test_the_hod_login_has_a_team_behind_it(self):
        """A HOD demo with no reportees shows every team screen empty,
        which is the opposite of what that login is for."""
        hod = Employee.objects.get(employee_code="DMO006")
        reportees = Employee.objects.filter(department="Engineering").exclude(pk=hod.pk)
        self.assertTrue(reportees.exists())


@override_settings(DEMO_MODE=True, DEMO_PASSWORD="demo12345")
class DeterminismTest(TestCase):
    """A reset must not change the site out from under tomorrow's visitor."""

    def test_the_same_seed_gives_the_same_people(self):
        seed()
        first = list(Employee.objects.order_by("employee_code")
                     .values_list("employee_code", "first_name", "last_name",
                                  "designation", "department"))
        seed()
        second = list(Employee.objects.order_by("employee_code")
                      .values_list("employee_code", "first_name", "last_name",
                                   "designation", "department"))
        self.assertEqual(first, second)

    def test_the_same_seed_gives_the_same_row_counts(self):
        first = seed()
        second = seed()
        self.assertEqual(first, second)

    def test_a_different_seed_gives_a_different_organisation(self):
        """Otherwise --seed is decoration and the determinism above proves
        nothing more than that the generator is ignored."""
        seed()
        first = list(Employee.objects.order_by("employee_code")
                     .values_list("first_name", "last_name"))
        seed(seed_value=99999)
        second = list(Employee.objects.order_by("employee_code")
                      .values_list("first_name", "last_name"))
        self.assertNotEqual(first, second)

    def test_a_reseed_leaves_no_duplicates_behind(self):
        """The wipe has to actually wipe. Row counts matching after two
        runs would also be satisfied by nothing being deleted and nothing
        being added."""
        seed()
        seed()
        self.assertEqual(Employee.objects.count(), 14)
        self.assertEqual(Company.objects.count(), 3)
        self.assertEqual(User.objects.filter(username="hr").count(), 1)


@override_settings(DEMO_MODE=True)
class WipeCoverageTest(TestCase):
    """The wipe lists its tables by hand, so it can fall behind the schema."""

    def test_the_wipe_order_names_every_model_it_should(self):
        """A model added to website/models.py and not to WIPE_ORDER would
        accumulate stale rows through every nightly reseed. The builder
        raises in that case; this test says so before a deploy does."""
        from django.apps import apps

        known = set(DemoBuilder.WIPE_ORDER) | DemoBuilder.WIPE_KEEP
        actual = {m.__name__ for m in apps.get_app_config("website").get_models()}
        missing = actual - known
        self.assertEqual(
            missing, set(),
            f"These models are neither wiped nor explicitly kept: {sorted(missing)}. "
            f"Add them to DemoBuilder.WIPE_ORDER (children before parents) "
            f"or to WIPE_KEEP.")

    def test_the_wipe_order_names_no_model_that_does_not_exist(self):
        from django.apps import apps

        actual = {m.__name__ for m in apps.get_app_config("website").get_models()}
        stale = set(DemoBuilder.WIPE_ORDER) - actual
        self.assertEqual(stale, set(), f"WIPE_ORDER names missing models: {sorted(stale)}")


@override_settings(DEMO_MODE=True, DEMO_PASSWORD="demo12345")
class NoAccidentalLoginsTest(TestCase):
    """Only the published logins exist.

    Creating an Employee fires sync_user, which provisions an account with
    the password "Temp@123" -- a literal in this repository. The first
    version of the seeder left 113 of those behind on a 120-person demo:
    accounts anyone could read the password for, each of which landed on
    the change-password page that the demo declines to process. Harmless
    for the data, which is fake, and still the wrong thing to publish.
    """

    @classmethod
    def setUpTestData(cls):
        seed()

    def test_only_the_published_logins_and_the_system_account_exist(self):
        expected = {e["username"] for e in DEMO_ROLE_LOGINS} | {"demo-system"}
        self.assertEqual(set(User.objects.values_list("username", flat=True)), expected)

    def test_no_account_answers_to_the_signals_default_password(self):
        """The specific thing that was wrong, asserted directly."""
        for user in User.objects.all():
            with self.subTest(user=user.username):
                self.assertFalse(user.check_password("Temp@123"),
                                 f"{user.username} accepts the signal's default password")

    def test_ordinary_employees_have_no_login(self):
        from website.demo import DEMO_LOGIN_CODES

        others = Employee.objects.exclude(employee_code__in=DEMO_LOGIN_CODES)
        self.assertTrue(others.exists())
        self.assertEqual(others.exclude(user=None).count(), 0)

    def test_nobody_is_left_pending_a_password_change(self):
        """What the onboarding screens count. 113 people 'pending' is a
        misleading figure to show a visitor."""
        self.assertEqual(Employee.objects.filter(force_password_change=True).count(), 0)

    def test_the_employees_themselves_survived(self):
        """Employee.user is SET_NULL, so removing the accounts must not
        have taken the people with them."""
        self.assertEqual(Employee.objects.count(), 14)
        self.assertTrue(Attendance.objects.exists())

    def test_the_system_account_cannot_be_signed_into(self):
        """It exists only to own Holiday rows, whose created_by is
        PROTECT. It is not a way in."""
        system = User.objects.get(username="demo-system")
        self.assertFalse(system.is_active)
        self.assertFalse(system.has_usable_password())
        self.assertFalse(self.client.login(username="demo-system", password="Temp@123"))
