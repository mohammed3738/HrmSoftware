"""The all-employees attendance download honours Branch and Department.

The bug these pin down: the download dialog has its own Branch and
Department selects and sends both to the export, but the export built its
visible sheet from an employee queryset that only ever had the *company*
filter applied. A branch-wise download therefore returned the whole
company, silently -- the file arrived, it looked right, and it was wrong.

Silently is the problem. A download that errors gets reported; one that
quietly includes 400 extra people gets used, and someone reconciles a
branch's muster against a company's figures. So the assertions here are on
who is *absent* from the file as much as who is present.

The file also used to disagree with itself: the hidden Detailed and Summary
sheets went through scope['apply'] and did narrow correctly, while the
visible sheet did not. Both are now checked against each other, because two
code paths producing one spreadsheet is exactly where this kind of drift
comes back.

Run with: python manage.py test website.tests.test_attendance_export_filters
"""
import io
from datetime import date, time

import openpyxl
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from website.models import Attendance, Branch, Company, Employee, PayrollSettings
from .test_reporting_line import make_employee

DAY = date(2026, 6, 1)  # a Monday


class ExportFilterTestBase(TestCase):
    """Two branches crossed with two departments, so every filter has
    something it must exclude as well as something it must keep.

    One employee sits in each cell of the grid. That is the smallest
    fixture in which "branch only", "department only" and "both" give three
    different answers -- with a single branch or a single department, a
    broken filter and a working one look identical.
    """

    def setUp(self):
        self.company = Company.objects.create(name="Export Co", short_name="EXPC")
        PayrollSettings.objects.create(company=self.company)
        self.pune = Branch.objects.create(branch_name="Pune")
        self.mumbai = Branch.objects.create(branch_name="Mumbai")

        self.pune_sales = self._person("EXP001", "Rohan", self.pune, "Sales")
        self.pune_ops = self._person("EXP002", "Sneha", self.pune, "Operations")
        self.mumbai_sales = self._person("EXP003", "Kabir", self.mumbai, "Sales")
        self.mumbai_ops = self._person("EXP004", "Priya", self.mumbai, "Operations")

        admin = User.objects.create_superuser("exp_admin", "exp@example.com", "pass")
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")

    def _person(self, code, name, branch, department):
        employee = make_employee(self.company, code, name,
                                 branch=branch, department=department)
        # Every employee gets a row, so a missing name in the file is
        # always the filter's doing and never an absent attendance record.
        Attendance.objects.create(employee=employee, date=DAY, status="Present",
                                  in_time=time(9, 30), out_time=time(18, 30))
        return employee

    def download(self, **params):
        query = {"from_date": DAY.isoformat(), "to_date": DAY.isoformat()}
        query.update(params)
        return self.client.get(reverse("attendance_export"), query)

    def workbook(self, **params):
        response = self.download(**params)
        self.assertEqual(response.status_code, 200, response.content[:200])
        return openpyxl.load_workbook(io.BytesIO(response.content))

    def names_in(self, **params):
        """First names on the visible sheet, which is the one people read."""
        sheet = self.workbook(**params)["Attendance"]
        return {sheet.cell(row, 1).value.split()[0]
                for row in range(2, sheet.max_row + 1)}

    def names_in_detailed(self, **params):
        """And on the hidden sheet, which took the other code path."""
        sheet = self.workbook(**params)["Detailed"]
        return {sheet.cell(row, 2).value.split()[0]
                for row in range(4, sheet.max_row + 1)
                if sheet.cell(row, 2).value}


class BranchFilterTest(ExportFilterTestBase):
    def test_without_a_filter_everyone_is_there(self):
        """The baseline. Without it, a filter test passing could just mean
        the export is empty."""
        self.assertEqual(self.names_in(),
                         {"Rohan", "Sneha", "Kabir", "Priya"})

    def test_one_branch_gives_only_that_branch(self):
        self.assertEqual(self.names_in(branch_id=str(self.pune.pk)),
                         {"Rohan", "Sneha"})

    def test_the_other_branch_is_absent_not_merely_outnumbered(self):
        """The old behaviour returned everyone, so the branch's own people
        were present and correct -- it was the strangers that made it
        wrong. This asserts on their absence directly."""
        names = self.names_in(branch_id=str(self.mumbai.pk))
        self.assertNotIn("Rohan", names)
        self.assertNotIn("Sneha", names)

    def test_the_branch_column_holds_one_value(self):
        sheet = self.workbook(branch_id=str(self.pune.pk))["Attendance"]
        branches = {sheet.cell(row, 2).value for row in range(2, sheet.max_row + 1)}
        self.assertEqual(branches, {"Pune"})


class DepartmentFilterTest(ExportFilterTestBase):
    def test_one_department_gives_only_that_department(self):
        self.assertEqual(self.names_in(department="Sales"),
                         {"Rohan", "Kabir"})

    def test_a_department_spans_branches(self):
        """Sales is in both branches, so this also checks the department
        filter isn't accidentally doing a branch's work."""
        sheet = self.workbook(department="Sales")["Attendance"]
        self.assertEqual({sheet.cell(row, 2).value for row in range(2, sheet.max_row + 1)},
                         {"Pune", "Mumbai"})

    def test_the_department_column_holds_one_value(self):
        sheet = self.workbook(department="Operations")["Attendance"]
        self.assertEqual({sheet.cell(row, 3).value for row in range(2, sheet.max_row + 1)},
                         {"Operations"})


class BothFiltersTest(ExportFilterTestBase):
    def test_branch_and_department_narrow_together(self):
        """One person sits in both, and the filters have to intersect
        rather than one of them winning."""
        self.assertEqual(
            self.names_in(branch_id=str(self.pune.pk), department="Sales"),
            {"Rohan"},
        )

    def test_a_combination_nobody_matches_is_empty_not_everybody(self):
        """The failure mode of an ignored filter is the whole company. An
        empty file is the correct answer here and the loudest signal that
        both filters ran."""
        branch = Branch.objects.create(branch_name="Nagpur")
        self.assertEqual(self.names_in(branch_id=str(branch.pk), department="Sales"),
                         set())


class SheetsAgreeTest(ExportFilterTestBase):
    """The visible sheet and the hidden Detailed sheet are built by
    different code. One spreadsheet should not contradict itself."""

    def test_the_hidden_detailed_sheet_matches_the_visible_one(self):
        for params in ({}, {"branch_id": "PUNE"}, {"department": "Sales"}):
            params = {k: (str(self.pune.pk) if v == "PUNE" else v)
                      for k, v in params.items()}
            with self.subTest(params=params):
                self.assertEqual(self.names_in(**params),
                                 self.names_in_detailed(**params))

    def test_the_summary_sheet_is_narrowed_too(self):
        sheet = self.workbook(branch_id=str(self.mumbai.pk))["Summary"]
        names = {sheet.cell(row, 2).value.split()[0]
                 for row in range(4, sheet.max_row + 1) if sheet.cell(row, 2).value}
        self.assertEqual(names, {"Kabir", "Priya"})


class FilenameTest(ExportFilterTestBase):
    """Four downloads of the same month used to arrive with one name. Once
    they are in a downloads folder there is nothing left to tell them
    apart, which makes mixing them up a matter of time."""

    def filename(self, **params):
        return self.download(**params)["Content-Disposition"]

    def test_the_branch_is_named(self):
        self.assertIn("pune", self.filename(branch_id=str(self.pune.pk)).lower())

    def test_the_department_is_named(self):
        self.assertIn("sales", self.filename(department="Sales").lower())

    def test_both_are_named(self):
        name = self.filename(branch_id=str(self.pune.pk), department="Sales").lower()
        self.assertIn("pune", name)
        self.assertIn("sales", name)

    def test_an_unfiltered_download_names_neither(self):
        name = self.filename().lower()
        self.assertNotIn("pune", name)
        self.assertNotIn("sales", name)

    def test_a_department_with_spaces_stays_a_usable_filename(self):
        self.pune_sales.department = "Human Resources"
        self.pune_sales.save(update_fields=["department"])
        name = self.filename(department="Human Resources")
        self.assertIn("human_resources", name.lower())
        self.assertNotIn(" human", name.lower())


class DropdownTest(ExportFilterTestBase):
    """Narrowing the export must not narrow the thing you narrow it with.

    The department list is built from the same employee queryset the filter
    now applies to, so the obvious implementation leaves a chosen
    department as the only one on offer -- and no way back to the others
    short of editing the URL.
    """

    def page(self, **params):
        return self.client.get(reverse("attendance"), params)

    def test_every_department_is_still_offered_when_one_is_chosen(self):
        response = self.page(department="Sales")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(response.context["departments"]),
                         ["Operations", "Sales"])

    def test_every_department_is_still_offered_when_a_branch_is_chosen(self):
        response = self.page(branch_id=str(self.pune.pk))
        self.assertEqual(sorted(response.context["departments"]),
                         ["Operations", "Sales"])

    def test_the_chosen_filters_come_back_to_the_page(self):
        """So the dialog opens on what the page is already filtered to."""
        response = self.page(branch_id=str(self.pune.pk), department="Sales")
        self.assertEqual(response.context["selected_branch_id"], str(self.pune.pk))
        self.assertEqual(response.context["selected_department"], "Sales")


class StillScopedTest(ExportFilterTestBase):
    """A filter narrows; it must never widen. Branch and Department are
    read straight from the URL, so the company gate has to survive them."""

    def test_another_companys_branch_yields_nothing_of_theirs(self):
        other = Company.objects.create(name="Other Co", short_name="OTHC")
        PayrollSettings.objects.create(company=other)
        outsider = make_employee(other, "OTH001", "Meera",
                                 branch=self.pune, department="Sales")
        Attendance.objects.create(employee=outsider, date=DAY, status="Present",
                                  in_time=time(9, 30), out_time=time(18, 30))

        # A superuser sees every company, so the check that matters is the
        # one below: a company-scoped user asking for the same branch.
        self.assertIn("Meera", self.names_in(branch_id=str(self.pune.pk)))

        hr_user = User.objects.create_user("exp_hr", password="pass12345")
        make_employee(self.company, "EXP009", "Asha", user=hr_user,
                      branch=self.pune, department="Sales")
        from django.contrib.auth.models import Group
        hr_user.groups.add(Group.objects.get(name="HR"))
        self.client.force_login(hr_user, backend="django.contrib.auth.backends.ModelBackend")

        response = self.download(branch_id=str(self.pune.pk))
        if response.status_code == 200:
            sheet = openpyxl.load_workbook(io.BytesIO(response.content))["Attendance"]
            names = {sheet.cell(row, 1).value.split()[0]
                     for row in range(2, sheet.max_row + 1)}
            self.assertNotIn("Meera", names,
                             "the branch filter widened past the viewer's company")
        else:
            # HR not holding attendance_register:download is also a correct
            # outcome -- the point is that it is never "Meera's row".
            self.assertIn(response.status_code, (302, 403))
