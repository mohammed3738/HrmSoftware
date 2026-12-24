"""Two endpoints that answered with a 500.

Both were found by walking every route as each role while building the
demo, and both had been broken since they were written -- which is the
telling part: a page nobody had a test for, and a method nobody tried.

  * /download-leave/ read `emp.shift`, which is not a field on Employee
    (the columns are shift_start_time / shift_end_time / is_night_shift).
    Every click on that download raised AttributeError. There was no test
    for the view at all, so nothing noticed.

  * /submit-correction-request/ did all its work inside
    `if request.method == "POST"` and had nothing after it, so a GET fell
    off the end returning None and Django turned that into a 500.

Neither is exotic. A link in the UI and a URL typed into a browser.

Run with: python manage.py test website.tests.test_wrong_method_and_shift_column
"""
from datetime import date, time

import openpyxl
import io

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from website.models import (Attendance, Company, Employee, LeaveBalance,
                            PayrollSettings)
from .test_reporting_line import make_employee


class LeaveDownloadTest(TestCase):
    """The download works at all, and its Shift column says something."""

    def setUp(self):
        self.company = Company.objects.create(
            name="Shift Co", short_name="SHFT", phone="1",
            email="s@example.com", address="Addr")
        PayrollSettings.objects.create(company=self.company)

        self.day_worker = make_employee(
            self.company, "SHF001", "Daytime",
            shift_start_time=time(9, 30), shift_end_time=time(18, 30))
        self.night_worker = make_employee(
            self.company, "SHF002", "Nightly",
            shift_start_time=time(22, 0), shift_end_time=time(6, 30),
            is_night_shift=True)
        self.unset = make_employee(self.company, "SHF003", "Unassigned")

        for employee in (self.day_worker, self.night_worker, self.unset):
            LeaveBalance.objects.create(
                employee=employee,
                period_from_date=date(2026, 6, 1), period_to_date=date(2026, 6, 30))

        admin = User.objects.create_superuser("shift_admin", "s@example.com", "pass")
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")

    def sheet(self):
        response = self.client.get(reverse("download_leave"))
        self.assertEqual(response.status_code, 200,
                         "the leave download 500'd")
        book = openpyxl.load_workbook(io.BytesIO(response.content))
        return book["Active Leave Balance"]

    def column(self, sheet, header):
        headers = [cell.value for cell in sheet[1]]
        index = headers.index(header) + 1
        return {sheet.cell(row, 1).value: sheet.cell(row, index).value
                for row in range(2, sheet.max_row + 1)}

    def test_the_download_succeeds(self):
        """The regression itself. Before the fix this raised
        AttributeError: 'Employee' object has no attribute 'shift'."""
        self.assertEqual(self.client.get(reverse("download_leave")).status_code, 200)

    def test_the_shift_column_shows_the_hours(self):
        shifts = self.column(self.sheet(), "Shift")
        self.assertEqual(shifts["SHF001"], "09:30 - 18:30")

    def test_a_night_shift_says_so(self):
        """Otherwise 22:00 - 06:30 reads as a 16-hour day."""
        shifts = self.column(self.sheet(), "Shift")
        self.assertEqual(shifts["SHF002"], "22:00 - 06:30 (night)")

    def test_an_unset_shift_is_blank_not_none(self):
        """"None - None" in a spreadsheet cell is worse than an empty one."""
        shifts = self.column(self.sheet(), "Shift")
        self.assertIn(shifts["SHF003"], ("", None))

    def test_a_half_set_shift_prints_the_end_it_knows(self):
        """Both times are optional independently, so one of them being
        there should not mean the other prints as None."""
        from website.views import _shift_label

        self.unset.shift_end_time = time(17, 0)
        self.assertEqual(_shift_label(self.unset), "? - 17:00")

    def test_the_leave_figures_are_still_there(self):
        """The fix touched one column; this is the rest of the file."""
        sheet = self.sheet()
        headers = [cell.value for cell in sheet[1]]
        for expected in ("Employee Code", "Opening Balance", "Leave Taken",
                        "Closing Balance", "Leave Balance"):
            self.assertIn(expected, headers)


class CorrectionWrongMethodTest(TestCase):
    """A GET to the correction endpoint is a 405, not a 500."""

    def setUp(self):
        self.company = Company.objects.create(
            name="Method Co", short_name="MTHD", phone="1",
            email="m@example.com", address="Addr")
        PayrollSettings.objects.create(company=self.company)
        self.user = User.objects.create_user("method_user", password="pass12345")
        self.employee = make_employee(self.company, "MTH001", "Caller", user=self.user)
        self.user.groups.add(Group.objects.get(name="Employee"))
        self.client.force_login(self.user,
                                backend="django.contrib.auth.backends.ModelBackend")

    def test_a_get_does_not_raise(self):
        """Before the fix this was a 500: the view returned None."""
        response = self.client.get(reverse("submit_correction_request"))
        self.assertEqual(response.status_code, 405)

    def test_it_says_what_was_wrong(self):
        response = self.client.get(reverse("submit_correction_request"))
        self.assertIn("POST", response.json()["error"])

    def test_the_answer_is_json_because_every_caller_is_fetch(self):
        """An HTML error page handed to fetch() is reported as a parse
        failure, which tells the user nothing about the method."""
        response = self.client.get(reverse("submit_correction_request"))
        self.assertEqual(response["Content-Type"], "application/json")

    def test_a_post_still_works(self):
        """The guard must not have swallowed the real path."""
        attendance = Attendance.objects.create(
            employee=self.employee, date=date.today(), status="Absent")
        response = self.client.post(reverse("submit_correction_request"), {
            "attendance_id": attendance.pk, "new_in_time": "09:30",
            "new_out_time": "18:30", "reason": "Biometric missed",
        })
        self.assertEqual(response.status_code, 200)
