"""
Tests for the per-employee leave history page (website/views_leave_history.py
and website/services/leave_history.py): when someone took leave and how much,
this financial year and before.

The request pages only ever showed the open queue, so there was no way to
answer "how much leave has this person taken this year" without reading the
database by hand.

Run with: python manage.py test website.tests.test_leave_history
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase
from django.urls import reverse

from website.models import (
    Company, Employee, LeaveApplication, PayrollSettings,
)
from website.services import leave_history


def make_employee(company, code, first_name="Leave", **kwargs):
    return Employee.objects.create(
        company=company, salutation="Mr", first_name=first_name, last_name="Taker",
        father_name="Father", gender="Male", blood_group="O+", date_of_birth=date(1990, 1, 1),
        place_of_birth="City", personal_email=f"{code}@test.com", present_address="Addr",
        permanent_address="Addr", personal_mobile="1234567890", employee_code=code,
        designation="Dev", department="IT", date_of_joining=date(2018, 1, 1), location="City",
        pan_no="ABCDE1234F", aadhar_no="123456789012", name_as_per_bank=first_name,
        salary_account_number="1234567890", ifsc_code="TEST0001234",
        emergency_contact_name1="Jane", emergency_contact_relation1="Spouse",
        emergency_contact_mobile1="0987654321", status="Active", force_password_change=False,
        **kwargs
    )


def apply_leave(employee, start, end, status="Approved", **kwargs):
    return LeaveApplication.objects.create(
        employee=employee, start_date=start, end_date=end, status=status,
        reason=kwargs.pop("reason", "Away"), **kwargs
    )


class FinancialYearMathTest(TestCase):
    """The year boundary, independent of the page."""

    def test_an_april_year_runs_to_the_following_march(self):
        self.assertEqual(leave_history.bounds(2026, 4), (date(2026, 4, 1), date(2027, 3, 31)))
        self.assertEqual(leave_history.label(2026, 4), "2026-27")

    def test_a_january_year_is_just_the_calendar_year(self):
        # A company configured to start in January gets the calendar year, and
        # is labelled "2026" -- not "2026-27", which would be a lie.
        self.assertEqual(leave_history.bounds(2026, 1), (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(leave_history.label(2026, 1), "2026")

    def test_march_belongs_to_the_year_that_opened_last_april(self):
        self.assertEqual(leave_history.year_of(date(2027, 3, 31), 4), 2026)
        self.assertEqual(leave_history.year_of(date(2027, 4, 1), 4), 2027)

    def test_a_company_with_no_payroll_settings_falls_back_to_april(self):
        company = Company.objects.create(short_name="NOFY", name="No Settings Co")
        self.assertEqual(leave_history.start_month_for(company), 4)
        self.assertEqual(leave_history.start_month_for(None), 4)


class LeaveHistoryPageTest(TestCase):
    def setUp(self):
        self.URL = reverse("leave-history")
        self.company = Company.objects.create(short_name="LVH", name="Leave History Co")
        PayrollSettings.objects.create(company=self.company, financial_year_start_month=4)

        self.hr = User.objects.create_user(username="lvh_hr", password="pass12345")
        self.hr.groups.add(Group.objects.get(name="HR"))

        self.employee = make_employee(self.company, "LVH001")
        self.client = Client()
        self.client.force_login(self.hr, backend="django.contrib.auth.backends.ModelBackend")

    def rows_by_year(self, response):
        return {row["year"]: row for row in response.context["years"]}

    # ── the totals ───────────────────────────────────────────────────────

    def test_approved_days_are_totalled_for_the_financial_year(self):
        # Mon 8 - Wed 10 June 2027 is three working days; a separate single day.
        apply_leave(self.employee, date(2027, 6, 8), date(2027, 6, 10))
        apply_leave(self.employee, date(2027, 7, 1), date(2027, 7, 1))
        response = self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.rows_by_year(response)[2027]["approved"], Decimal("4"))

    def test_a_weekend_inside_a_leave_is_not_counted(self):
        # Fri 11 to Mon 14 June 2027 spans Sat and Sun: two working days, the
        # same as the leave balance counts, not four.
        apply_leave(self.employee, date(2027, 6, 11), date(2027, 6, 14))
        response = self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027})
        self.assertEqual(self.rows_by_year(response)[2027]["approved"], Decimal("2"))

    def test_a_half_day_counts_as_half(self):
        apply_leave(self.employee, date(2027, 6, 8), date(2027, 6, 8),
                    is_half_day=True, half_day_period="first")
        response = self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027})
        self.assertEqual(self.rows_by_year(response)[2027]["approved"], Decimal("0.50"))

    def test_pending_and_rejected_are_kept_apart_from_days_taken(self):
        apply_leave(self.employee, date(2027, 6, 8), date(2027, 6, 8))
        apply_leave(self.employee, date(2027, 6, 15), date(2027, 6, 15), status="Pending")
        apply_leave(self.employee, date(2027, 6, 22), date(2027, 6, 22), status="Rejected")
        row = self.rows_by_year(
            self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027}))[2027]
        self.assertEqual(row["approved"], Decimal("1"))
        self.assertEqual(row["pending"], Decimal("1"))
        self.assertEqual(row["rejected"], 1)
        self.assertEqual(row["applications"], 3)

    def test_leave_without_pay_is_shown_separately_but_still_counted(self):
        apply_leave(self.employee, date(2027, 6, 8), date(2027, 6, 9), leave_type="LWP")
        row = self.rows_by_year(
            self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027}))[2027]
        self.assertEqual(row["approved"], Decimal("2"))
        self.assertEqual(row["lwp"], Decimal("2"))

    def test_a_leave_crossing_the_year_end_splits_its_days_between_both_years(self):
        # Mon 29 Mar 2027 to Fri 2 Apr 2027: two days in 2026-27 (29, 30, 31
        # minus nothing = 3) and the rest in 2027-28. Attributing the whole
        # leave to the year it started in would make both years wrong.
        apply_leave(self.employee, date(2027, 3, 29), date(2027, 4, 2))
        rows = self.rows_by_year(
            self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027}))
        self.assertEqual(rows[2026]["approved"], Decimal("3"))   # 29, 30, 31 Mar
        self.assertEqual(rows[2027]["approved"], Decimal("2"))   # 1, 2 Apr
        self.assertEqual(rows[2026]["approved"] + rows[2027]["approved"], Decimal("5"))

    def test_previous_years_are_listed_even_when_no_leave_was_taken(self):
        # A year with nothing in it has to stay selectable: "did they take any
        # leave in 2025-26" is answered by an empty list, not by the year
        # vanishing from the dropdown.
        apply_leave(self.employee, date(2025, 6, 9), date(2025, 6, 9))
        response = self.client.get(self.URL, {"employee": self.employee.pk})
        years = [row["year"] for row in response.context["years"]]
        self.assertIn(2025, years)
        self.assertIn(2026, years)
        self.assertEqual(years, sorted(years, reverse=True))

    # ── the detail list ──────────────────────────────────────────────────

    def test_the_list_shows_only_the_selected_year(self):
        apply_leave(self.employee, date(2027, 6, 8), date(2027, 6, 8))
        apply_leave(self.employee, date(2025, 6, 9), date(2025, 6, 9))
        shown = self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027}).context["page"]
        self.assertEqual([leave.start_date for leave in shown], [date(2027, 6, 8)])

    def test_all_years_shows_everything(self):
        apply_leave(self.employee, date(2027, 6, 8), date(2027, 6, 8))
        apply_leave(self.employee, date(2025, 6, 9), date(2025, 6, 9))
        shown = self.client.get(self.URL, {"employee": self.employee.pk, "year": "all"}).context["page"]
        self.assertEqual(len(shown), 2)

    def test_a_leave_crossing_the_year_end_appears_under_both_years(self):
        apply_leave(self.employee, date(2027, 3, 29), date(2027, 4, 2))
        for year in (2026, 2027):
            with self.subTest(year=year):
                shown = self.client.get(
                    self.URL, {"employee": self.employee.pk, "year": year}).context["page"]
                self.assertEqual(len(shown), 1)

    def test_a_junk_year_falls_back_to_the_current_one_rather_than_erroring(self):
        response = self.client.get(self.URL, {"employee": self.employee.pk, "year": "banana"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_year"], response.context["current_year"])

    # ── who may read whose ───────────────────────────────────────────────

    def test_hr_may_read_anyone(self):
        other = make_employee(self.company, "LVH002", first_name="Other")
        response = self.client.get(self.URL, {"employee": other.pk})
        self.assertEqual(response.context["employee"], other)

    def test_an_employee_may_read_their_own_record(self):
        user = User.objects.create_user(username="lvh_self", password="pass12345")
        user.groups.add(Group.objects.get(name="Employee"))
        me = make_employee(self.company, "LVH003", first_name="Selfy", user=user)
        apply_leave(me, date(2027, 6, 8), date(2027, 6, 8))
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        response = client.get(self.URL, {"employee": me.pk})
        self.assertEqual(response.context["employee"], me)
        self.assertEqual({row["year"]: row for row in response.context["years"]}[2027]["approved"],
                         Decimal("1"))

    def test_an_employee_may_not_read_a_colleague(self):
        user = User.objects.create_user(username="lvh_nosy", password="pass12345")
        user.groups.add(Group.objects.get(name="Employee"))
        make_employee(self.company, "LVH004", first_name="Nosy", user=user)
        colleague = make_employee(self.company, "LVH005", first_name="Private")
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        # A 404, not a 403: a guessed id should not confirm that the record
        # exists, let alone whose it is.
        self.assertEqual(client.get(self.URL, {"employee": colleague.pk}).status_code, 404)

    def test_a_hod_reads_their_own_team_and_not_the_rest_of_the_company(self):
        user = User.objects.create_user(username="lvh_hod", password="pass12345")
        user.groups.add(Group.objects.get(name="HOD"))
        boss = make_employee(self.company, "LVH006", first_name="Boss", user=user)
        reportee = make_employee(self.company, "LVH007", first_name="Mine", reporting_person=boss)
        indirect = make_employee(self.company, "LVH008", first_name="Deeper", manager=reportee)
        stranger = make_employee(self.company, "LVH009", first_name="Stranger")
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")

        for person in (boss, reportee, indirect):
            with self.subTest(person=person.first_name):
                self.assertEqual(
                    client.get(self.URL, {"employee": person.pk}).context["employee"], person)
        self.assertEqual(client.get(self.URL, {"employee": stranger.pk}).status_code, 404)

    def test_the_picker_offers_exactly_what_the_page_will_open(self):
        # One definition for both, so the dropdown can never list somebody the
        # page then refuses.
        user = User.objects.create_user(username="lvh_hod2", password="pass12345")
        user.groups.add(Group.objects.get(name="HOD"))
        boss = make_employee(self.company, "LVH010", first_name="Boss2", user=user)
        reportee = make_employee(self.company, "LVH011", first_name="Mine2", reporting_person=boss)
        make_employee(self.company, "LVH012", first_name="Stranger2")
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        offered = set(client.get(self.URL).context["people"].values_list("pk", flat=True))
        self.assertEqual(offered, {boss.pk, reportee.pk})

    def test_a_login_with_no_employee_record_is_offered_nobody(self):
        user = User.objects.create_user(username="lvh_ghost", password="pass12345")
        user.groups.add(Group.objects.get(name="Employee"))
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        response = client.get(self.URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["people"]), [])
        self.assertIsNone(response.context["employee"])

    def test_the_page_opens_on_your_own_record_by_default(self):
        user = User.objects.create_user(username="lvh_default", password="pass12345")
        user.groups.add(Group.objects.get(name="Employee"))
        me = make_employee(self.company, "LVH013", first_name="Default", user=user)
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(client.get(self.URL).context["employee"], me)

    def test_a_signed_out_visitor_is_sent_to_the_login_page(self):
        response = Client().get(self.URL)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_the_page_renders_the_totals_and_the_dates(self):
        # The numbers above are read off the context; this checks they reach
        # the page, and that the template itself does not error.
        apply_leave(self.employee, date(2027, 6, 8), date(2027, 6, 10))
        response = self.client.get(self.URL, {"employee": self.employee.pk, "year": 2027})
        self.assertContains(response, "2027-28")
        self.assertContains(response, "8 Jun 2027")
        self.assertContains(response, self.employee.employee_code)

    def test_leave_booked_for_a_future_year_is_not_dropped(self):
        # Leave is applied for before it is taken, so a pending leave can sit
        # in a financial year that has not started. Listing only years up to
        # the current one hid exactly the requests most likely to be pending.
        today = date.today()
        # Nudged onto a Wednesday: a Saturday would correctly count zero
        # working days and prove nothing about the year being listed.
        far = date(today.year + 2, 6, 10)
        far += timedelta(days=(2 - far.weekday()) % 7)
        apply_leave(self.employee, far, far, status="Pending")
        response = self.client.get(self.URL, {"employee": self.employee.pk})
        far_year = leave_history.year_of(far, 4)
        rows = {row["year"]: row for row in response.context["years"]}
        self.assertIn(far_year, rows)
        self.assertEqual(rows[far_year]["pending"], Decimal("1"))
        shown = self.client.get(
            self.URL, {"employee": self.employee.pk, "year": far_year}).context["page"]
        self.assertEqual([leave.start_date for leave in shown], [far])
