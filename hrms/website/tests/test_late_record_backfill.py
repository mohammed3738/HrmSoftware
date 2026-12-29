"""
An employee's date_of_joining can predate the day HR actually creates their
record (e.g. joined 5 Apr, record entered 7 Apr). date_of_joining already
gates every other day-of-joining check -- the biometric sync, the leave
balance, payroll -- but nothing ever ran for the gap between it and record
creation, because every one of those jobs only acts on employees that
already exist. The gap days got no Attendance row at all: not Present, not
Absent, just missing from the register as if the employee started on the
day the record was created.

create_or_edit_employee() now closes that gap itself, right after saving a
new employee, by backfilling Absent (or Weekend/Holiday) rows for every day
from date_of_joining up to yesterday.

Run with: python manage.py test website.tests.test_late_record_backfill
"""
from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from website.models import Attendance, Branch, Company, Department, Employee, PayrollSettings


def _gap_start(days_back=3):
    """date_of_joining days_back days before today, nudged so neither it
    nor the following day is a Sunday -- the suite's weekend setting --
    so the gap is unambiguously made of working days."""
    day = date.today() - timedelta(days=days_back)
    while day.weekday() == 6 or (day + timedelta(days=1)).weekday() == 6:
        day -= timedelta(days=1)
    return day


@override_settings(MEDIA_ROOT="/tmp/hrms_test_media_late_record")
class LateRecordBackfillTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Late Co", short_name="LATE")
        self.branch = Branch.objects.create(branch_name="Late HQ")
        Department.objects.create(name="IT", is_active=True)
        PayrollSettings.objects.create(company=self.company, weekend_days="sun")
        self.admin = User.objects.create_superuser("late_admin", "late@test.com", "pass12345")
        self.client = Client()
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")

    def _create(self, date_of_joining):
        data = dict(
            company=self.company.id, branch=self.branch.id,
            salutation="Mr.", first_name="Late", last_name="Joiner", father_name="F",
            gender="Male", blood_group="O+", date_of_birth=date(1990, 1, 1),
            place_of_birth="City", personal_email="late@test.com", present_address="A",
            permanent_address="A", personal_mobile="1234567890", employee_code="LATE001",
            designation="Dev", department="IT", date_of_joining=date_of_joining,
            location="City", pan_no="ABCDE1234F", aadhar_no="123456789012",
            name_as_per_bank="Late Joiner", salary_account_number="1", ifsc_code="TEST0001234",
            emergency_contact_name1="J", emergency_contact_relation1="Spouse",
            emergency_contact_mobile1="0987654321", status="Active",
        )
        for formset_prefix in ("previous_employments", "attachments"):
            data[f"{formset_prefix}-TOTAL_FORMS"] = "0"
            data[f"{formset_prefix}-INITIAL_FORMS"] = "0"
            data[f"{formset_prefix}-MIN_NUM_FORMS"] = "0"
            data[f"{formset_prefix}-MAX_NUM_FORMS"] = "1000"
        resp = self.client.post(reverse("employee_create"), data=data)
        if resp.status_code == 200 and resp.context:
            self.fail(f"Form invalid: {resp.context['form'].errors}, "
                      f"{resp.context.get('formset').errors if resp.context.get('formset') else ''}")
        return resp

    def test_the_days_between_joining_and_record_creation_are_backfilled(self):
        joined = _gap_start(days_back=3)
        self._create(joined)
        employee = Employee.objects.get(employee_code="LATE001")
        yesterday = date.today() - timedelta(days=1)

        day = joined
        while day <= yesterday:
            if day.weekday() != 6:
                row = Attendance.objects.filter(employee=employee, date=day).first()
                self.assertIsNotNone(row, f"{day} has no row at all")
                self.assertEqual(row.status, "Absent")
                self.assertEqual(row.count, 0)
            day += timedelta(days=1)

    def test_a_day_before_joining_gets_no_row(self):
        joined = _gap_start(days_back=3)
        self._create(joined)
        employee = Employee.objects.get(employee_code="LATE001")
        self.assertIsNone(
            Attendance.objects.filter(employee=employee, date=joined - timedelta(days=1)).first()
        )

    def test_editing_an_existing_employee_does_not_backfill(self):
        """The gap only exists at the moment of creation; touching an
        employee's record later must not retroactively invent absences."""
        joined = _gap_start(days_back=10)
        self._create(joined)
        employee = Employee.objects.get(employee_code="LATE001")
        Attendance.objects.filter(employee=employee).delete()

        resp = self.client.post(
            reverse("employee_edit", args=[employee.pk]),
            data=self._edit_data(employee),
        )
        self.assertNotEqual(resp.status_code, 500)
        self.assertEqual(Attendance.objects.filter(employee=employee).count(), 0)

    def _edit_data(self, employee):
        from django.forms.models import model_to_dict
        data = {k: v for k, v in model_to_dict(employee).items() if v is not None and k != "photo"}
        for formset_prefix in ("previous_employments", "attachments"):
            data[f"{formset_prefix}-TOTAL_FORMS"] = "0"
            data[f"{formset_prefix}-INITIAL_FORMS"] = "0"
            data[f"{formset_prefix}-MIN_NUM_FORMS"] = "0"
            data[f"{formset_prefix}-MAX_NUM_FORMS"] = "1000"
        return data
