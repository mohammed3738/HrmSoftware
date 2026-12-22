"""The window for raising an attendance correction or a comp-off.

The requirement in the user's own words: an attendance query for 4 April can
be raised "only till 14 april ... after 10 days he/she cannot raise
attendance for 4th april". So the boundary tests here are not decoration --
whether 14 April is in or out is the whole specification, and an off-by-one
either refuses a request the policy allows or allows one it refuses.

Four things are pinned:

* **The arithmetic.** 4 April + 10 days = 14 April, inclusive. 15 April is
  too late. Every other test depends on getting this right.
* **Who it binds.** Employees, not HR or Admin raising on somebody's
  behalf. A dispute that surfaces in June about April still needs a route
  in, and they are it.
* **That it is enforced where it counts.** The buttons disappearing is
  cosmetic; the POST handler refusing is the rule. Both are tested, and the
  POST tests do not go through the page at all.
* **That it is off when unset.** An empty setting means no deadline, so a
  company can turn it back off without a code change.

Run with: python manage.py test website.tests.test_request_window
"""
from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from website.models import (Attendance, AttendanceCorrectionRequest, CompOffRequest,
                            Company, PayrollSettings)
from website.services import request_window
from .test_reporting_line import make_employee

APRIL_4 = date(2026, 4, 4)


class WindowArithmeticTest(TestCase):
    """The spec is one sentence, so it gets exact tests."""

    def setUp(self):
        self.company = Company.objects.create(name="Window Math Co", short_name="WMC")
        self.settings = PayrollSettings.objects.create(company=self.company,
                                                       request_window_days=10)

    def test_a_4_april_query_closes_on_14_april(self):
        self.assertEqual(request_window.deadline_for(self.company, APRIL_4),
                         date(2026, 4, 14))

    def test_14_april_is_still_in_time(self):
        self.assertTrue(request_window.is_open(self.company, APRIL_4, today=date(2026, 4, 14)))

    def test_15_april_is_too_late(self):
        self.assertFalse(request_window.is_open(self.company, APRIL_4, today=date(2026, 4, 15)))

    def test_the_day_itself_is_in_time(self):
        self.assertTrue(request_window.is_open(self.company, APRIL_4, today=APRIL_4))

    def test_a_future_date_is_in_time(self):
        """Comp-off for work booked ahead, and attendance rows that exist
        before the day is over. Never the thing this rule is about."""
        self.assertTrue(request_window.is_open(self.company, date(2026, 5, 1), today=APRIL_4))

    def test_the_window_scales_with_the_setting(self):
        for days, deadline in ((1, date(2026, 4, 5)), (3, date(2026, 4, 7)),
                               (30, date(2026, 5, 4))):
            with self.subTest(days=days):
                self.settings.request_window_days = days
                self.settings.save(update_fields=["request_window_days"])
                self.assertEqual(request_window.deadline_for(self.company, APRIL_4), deadline)

    def test_the_earliest_open_date_mirrors_the_deadline(self):
        """A date is open exactly when it is on or after earliest_open_date;
        if the two disagree the date picker and the server disagree."""
        today = date(2026, 4, 20)
        earliest = request_window.earliest_open_date(self.company, today=today)
        self.assertTrue(request_window.is_open(self.company, earliest, today=today))
        self.assertFalse(request_window.is_open(
            self.company, earliest - timedelta(days=1), today=today))

    # -- Turning it off -------------------------------------------------

    def test_an_empty_setting_means_no_deadline(self):
        self.settings.request_window_days = None
        self.settings.save(update_fields=["request_window_days"])
        self.assertIsNone(request_window.deadline_for(self.company, APRIL_4))
        self.assertTrue(request_window.is_open(self.company, APRIL_4, today=date(2030, 1, 1)))

    def test_a_zero_is_treated_as_no_deadline_rather_than_locking_everything(self):
        """A zero is far more likely a mis-saved empty box than a policy of
        'raise it on the day or never'."""
        PayrollSettings.objects.filter(pk=self.settings.pk).update(request_window_days=0)
        self.assertTrue(request_window.is_open(self.company, APRIL_4, today=date(2030, 1, 1)))

    def test_a_company_with_no_settings_row_still_gets_the_default_window(self):
        """A window with a hole in it is not a window -- a half-configured
        company must not be the one place the deadline does not apply."""
        bare = Company.objects.create(name="No Settings Co", short_name="NSC")
        self.assertEqual(request_window.window_days(bare), 10)
        self.assertFalse(request_window.is_open(bare, APRIL_4, today=date(2026, 4, 15)))

    def test_one_company_tightening_does_not_tighten_another(self):
        other = Company.objects.create(name="Other Window Co", short_name="OWC")
        PayrollSettings.objects.create(company=other, request_window_days=None)
        self.settings.request_window_days = 3
        self.settings.save(update_fields=["request_window_days"])
        self.assertFalse(request_window.is_open(self.company, APRIL_4, today=date(2026, 4, 10)))
        self.assertTrue(request_window.is_open(other, APRIL_4, today=date(2026, 4, 10)))

    # -- The message ----------------------------------------------------

    def test_the_refusal_names_both_dates(self):
        message = request_window.window_error(self.company, APRIL_4, today=date(2026, 4, 20))
        self.assertIn("04 Apr 2026", message)
        self.assertIn("14 Apr 2026", message)
        self.assertIn("10 days", message)

    def test_there_is_no_message_when_the_date_is_open(self):
        self.assertIsNone(request_window.window_error(self.company, APRIL_4, today=APRIL_4))

    def test_a_one_day_window_is_not_described_as_1_days(self):
        self.settings.request_window_days = 1
        self.settings.save(update_fields=["request_window_days"])
        message = request_window.window_error(self.company, APRIL_4, today=date(2026, 5, 1))
        self.assertIn("within 1 day of", message)


class SubmitWindowTestBase(TestCase):
    """A company with a 10-day window and one employee inside it."""

    def setUp(self):
        self.company = Company.objects.create(name="Window Co", short_name="WC")
        PayrollSettings.objects.create(company=self.company, request_window_days=10)
        self.employee = make_employee(
            self.company, "WIN001", "Rohan",
            user=User.objects.create_user("win_rohan", password="pass12345"))
        self.employee.user.groups.add(Group.objects.get(name="Employee"))

    def login_employee(self):
        self.client.force_login(self.employee.user,
                                backend="django.contrib.auth.backends.ModelBackend")

    def login_admin(self):
        admin = User.objects.create_superuser("win_admin", "win@example.com", "pass")
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        return admin

    def attendance_on(self, day):
        return Attendance.objects.create(employee=self.employee, date=day, status="Absent")

    def raise_correction(self, attendance):
        return self.client.post(reverse("submit_correction_request"), {
            "attendance_id": attendance.pk, "new_in_time": "09:30",
            "new_out_time": "18:30", "reason": "Biometric missed",
        })

    def raise_compoff(self, from_day, to_day=None):
        return self.client.post(reverse("submit_comp_off_request"), {
            "employee_id": self.employee.pk,
            "from_date": from_day.isoformat(),
            "to_date": (to_day or from_day).isoformat(),
            "reason": "Weekend deployment",
        })


class CorrectionSubmitTest(SubmitWindowTestBase):
    """The POST handler is the rule. These never touch the page."""

    def test_a_recent_date_can_be_raised(self):
        attendance = self.attendance_on(date.today() - timedelta(days=2))
        self.login_employee()
        self.assertEqual(self.raise_correction(attendance).status_code, 200)
        self.assertEqual(AttendanceCorrectionRequest.objects.count(), 1)

    def test_today_can_be_raised(self):
        attendance = self.attendance_on(date.today())
        self.login_employee()
        self.assertEqual(self.raise_correction(attendance).status_code, 200)

    def test_the_last_day_of_the_window_can_still_be_raised(self):
        """Ten days back is in; this is the boundary the spec names."""
        attendance = self.attendance_on(date.today() - timedelta(days=10))
        self.login_employee()
        self.assertEqual(self.raise_correction(attendance).status_code, 200)
        self.assertEqual(AttendanceCorrectionRequest.objects.count(), 1)

    def test_one_day_past_the_window_is_refused(self):
        attendance = self.attendance_on(date.today() - timedelta(days=11))
        self.login_employee()
        response = self.raise_correction(attendance)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()["window_closed"])
        self.assertEqual(AttendanceCorrectionRequest.objects.count(), 0)

    def test_a_much_older_date_is_refused(self):
        attendance = self.attendance_on(date.today() - timedelta(days=200))
        self.login_employee()
        self.assertEqual(self.raise_correction(attendance).status_code, 400)
        self.assertEqual(AttendanceCorrectionRequest.objects.count(), 0)

    def test_the_refusal_explains_itself(self):
        attendance = self.attendance_on(date.today() - timedelta(days=30))
        self.login_employee()
        error = self.raise_correction(attendance).json()["error"]
        self.assertIn("within 10 days", error)
        self.assertIn("Contact HR", error)

    def test_an_admin_may_still_raise_an_old_one(self):
        """The exemption asked for: HR and Admin are the route in for a
        dispute that surfaces late."""
        attendance = self.attendance_on(date.today() - timedelta(days=200))
        self.login_admin()
        self.assertEqual(self.raise_correction(attendance).status_code, 200)
        self.assertEqual(AttendanceCorrectionRequest.objects.count(), 1)

    def test_with_no_deadline_set_an_old_date_is_accepted_again(self):
        PayrollSettings.objects.filter(company=self.company).update(request_window_days=None)
        attendance = self.attendance_on(date.today() - timedelta(days=200))
        self.login_employee()
        self.assertEqual(self.raise_correction(attendance).status_code, 200)

    def test_the_window_does_not_replace_the_ownership_check(self):
        """An out-of-window date must not become the reason a request is
        refused when the real reason is that it is somebody else's."""
        colleague = make_employee(self.company, "WIN002", "Sneha",
                                  user=User.objects.create_user("win_sneha"))
        attendance = Attendance.objects.create(employee=colleague, date=date.today(),
                                               status="Absent")
        self.login_employee()
        self.assertEqual(self.raise_correction(attendance).status_code, 403)


class CompOffSubmitTest(SubmitWindowTestBase):
    def test_a_recent_day_worked_can_be_claimed(self):
        self.login_employee()
        self.assertEqual(self.raise_compoff(date.today() - timedelta(days=3)).status_code, 200)
        self.assertEqual(CompOffRequest.objects.count(), 1)

    def test_the_last_day_of_the_window_can_still_be_claimed(self):
        self.login_employee()
        self.assertEqual(self.raise_compoff(date.today() - timedelta(days=10)).status_code, 200)
        self.assertEqual(CompOffRequest.objects.count(), 1)

    def test_one_day_past_the_window_is_refused(self):
        self.login_employee()
        response = self.raise_compoff(date.today() - timedelta(days=11))
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()["window_closed"])
        self.assertEqual(CompOffRequest.objects.count(), 0)

    def test_the_deadline_runs_from_the_last_day_worked(self):
        """A stretch of overtime that started 12 days ago and finished 8
        days ago is still claimable: the work finished inside the window, so
        it does not lose days to when it began."""
        self.login_employee()
        response = self.raise_compoff(date.today() - timedelta(days=12),
                                     date.today() - timedelta(days=8))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(CompOffRequest.objects.count(), 1)

    def test_a_range_that_finished_outside_the_window_is_refused(self):
        self.login_employee()
        response = self.raise_compoff(date.today() - timedelta(days=30),
                                      date.today() - timedelta(days=20))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CompOffRequest.objects.count(), 0)

    def test_an_admin_may_still_claim_an_old_one(self):
        self.login_admin()
        self.assertEqual(self.raise_compoff(date.today() - timedelta(days=200)).status_code, 200)
        self.assertEqual(CompOffRequest.objects.count(), 1)

    def test_with_no_deadline_set_an_old_day_is_accepted_again(self):
        PayrollSettings.objects.filter(company=self.company).update(request_window_days=None)
        self.login_employee()
        self.assertEqual(self.raise_compoff(date.today() - timedelta(days=200)).status_code, 200)

    def test_the_window_does_not_replace_the_ownership_check(self):
        colleague = make_employee(self.company, "WIN003", "Kabir",
                                  user=User.objects.create_user("win_kabir"))
        self.login_employee()
        response = self.client.post(reverse("submit_comp_off_request"), {
            "employee_id": colleague.pk,
            "from_date": date.today().isoformat(),
            "to_date": date.today().isoformat(),
            "reason": "Weekend work",
        })
        self.assertEqual(response.status_code, 403)


class AttendancePageTest(SubmitWindowTestBase):
    """The buttons. Cosmetic next to the POST check, but it is what stops
    somebody filling in a form that was always going to be refused."""

    def page(self):
        return self.client.get(reverse("employee_attendance_detail", args=[self.employee.pk]))

    def test_a_recent_row_still_offers_the_buttons(self):
        self.attendance_on(date.today() - timedelta(days=2))
        self.login_employee()
        response = self.page()
        self.assertContains(response, 'onclick="openCorrectionModal(')
        self.assertContains(response, 'onclick="openCompOffModal(')

    def test_an_old_row_says_the_window_closed_instead(self):
        self.attendance_on(date.today() - timedelta(days=40))
        self.login_employee()
        response = self.page()
        self.assertContains(response, "Window closed")
        self.assertNotContains(response, 'onclick="openCorrectionModal(')
        self.assertNotContains(response, 'onclick="openCompOffModal(')

    def test_an_admin_sees_the_buttons_on_an_old_row(self):
        self.attendance_on(date.today() - timedelta(days=40))
        self.login_admin()
        response = self.page()
        self.assertContains(response, 'onclick="openCorrectionModal(')
        self.assertNotContains(response, "Window closed")

    def test_with_no_deadline_set_old_rows_keep_their_buttons(self):
        PayrollSettings.objects.filter(company=self.company).update(request_window_days=None)
        self.attendance_on(date.today() - timedelta(days=400))
        self.login_employee()
        response = self.page()
        self.assertContains(response, 'onclick="openCorrectionModal(')
        self.assertNotContains(response, "Window closed")

    def test_the_comp_off_date_picker_refuses_old_dates(self):
        self.attendance_on(date.today())
        self.login_employee()
        earliest = (date.today() - timedelta(days=10)).isoformat()
        self.assertContains(self.page(), f'min="{earliest}"')

    def test_the_dialog_says_how_far_back_you_can_go(self):
        self.attendance_on(date.today())
        self.login_employee()
        self.assertContains(self.page(), "within 10 days of the day worked")

    def test_an_admin_gets_no_minimum_on_the_date_picker(self):
        self.attendance_on(date.today())
        self.login_admin()
        # Other inputs on this page carry a min of their own, so the check
        # is for this window's specific boundary date, not any min at all.
        earliest = (date.today() - timedelta(days=10)).isoformat()
        response = self.page()
        self.assertNotContains(response, f'min="{earliest}"')
        self.assertNotContains(response, "within 10 days of the day worked")


class SettingsTest(TestCase):
    """The number is editable without a deploy, which was the whole reason
    for making it a setting."""

    def setUp(self):
        self.company = Company.objects.create(name="Window Settings Co", short_name="WSC")
        PayrollSettings.objects.create(company=self.company, request_window_days=10)
        self.admin = User.objects.create_superuser("win_setadmin", "s@example.com", "pass")
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")

    def save(self, value):
        return self.client.post(reverse("save-payroll-settings"), {
            "company_id": self.company.pk, "request_window_days": value,
        })

    def current(self):
        return PayrollSettings.objects.get(company=self.company).request_window_days

    def test_the_window_can_be_changed(self):
        self.save("5")
        self.assertEqual(self.current(), 5)

    def test_the_window_can_be_cleared_to_mean_no_deadline(self):
        self.save("")
        self.assertIsNone(self.current())

    def test_a_non_number_is_refused_rather_than_silently_ignored(self):
        response = self.save("ten")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.current(), 10)

    def test_a_request_that_does_not_mention_the_field_leaves_it_alone(self):
        """This endpoint is posted by two different pages. One of them not
        sending the field must not clear what the other just set."""
        self.client.post(reverse("save-payroll-settings"), {"company_id": self.company.pk})
        self.assertEqual(self.current(), 10)

    def test_the_field_is_on_the_settings_page(self):
        response = self.client.get(reverse("company-settings-hub"),
                                   {"company_id": self.company.pk})
        self.assertContains(response, 'name="request_window_days"')
