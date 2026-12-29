"""
Branch-wise filtering of the request history / approvals pages, alongside
the existing employee-name search (see test_request_history_search.py).

The export runs the same filtered queryset the page shows, so filtering by
branch before exporting is how "download leave / comp-off / correction
requests for a branch" works -- there is no separate branch-export endpoint.

Run with: python manage.py test website.tests.test_request_history_branch_filter
"""
import csv
import io

from datetime import date

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from website.models import AttendanceCorrectionRequest, Attendance, Branch, Company, LeaveApplication
from .test_reporting_line import make_employee


def rows_of(response):
    text = response.content.decode("utf-8-sig")
    table = list(csv.reader(io.StringIO(text)))
    return [dict(zip(table[0], row)) for row in table[1:]]


class BranchFilterTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Branch Filter Co")
        cls.mumbai = Branch.objects.create(branch_name="Mumbai")
        cls.pune = Branch.objects.create(branch_name="Pune")
        cls.asha = make_employee(cls.company, "BR001", "Asha", branch=cls.mumbai,
                                  user=User.objects.create_user("br_asha"))
        cls.bilal = make_employee(cls.company, "BR002", "Bilal", branch=cls.pune,
                                   user=User.objects.create_user("br_bilal"))
        for person in (cls.asha, cls.bilal):
            person.user.groups.add(Group.objects.get(name="Employee"))
            LeaveApplication.objects.create(
                employee=person, leave_type="CL", start_date=date(2026, 6, 8),
                end_date=date(2026, 6, 8), reason="Personal")
        cls.hr = User.objects.create_user("br_hr", password="pass12345")
        cls.hr.groups.add(Group.objects.get(name="HR"))

    def login(self, user):
        self.client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")

    def get(self, **params):
        params.setdefault("scope", "all")
        params.setdefault("status", "")
        return self.client.get(reverse("employee-request-history", args=["leave"]), params)

    def names_found(self, response):
        return {record.employee.first_name for record in response.context["page"]}

    def test_filtering_by_branch_narrows_to_that_branchs_employees(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.get(branch=self.mumbai.pk)), {"Asha"})
        self.assertEqual(self.names_found(self.get(branch=self.pune.pk)), {"Bilal"})

    def test_no_branch_selected_shows_everyone(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.get()), {"Asha", "Bilal"})

    def test_branch_and_employee_search_both_apply(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.get(branch=self.pune.pk, q="Asha")), set())
        self.assertEqual(self.names_found(self.get(branch=self.pune.pk, q="Bilal")), {"Bilal"})

    def test_the_export_honours_the_branch_filter(self):
        self.login(self.hr)
        rows = rows_of(self.get(branch=self.mumbai.pk, export="filtered"))
        self.assertEqual({row["Employee"] for row in rows}, {"Asha Test"})

    def test_the_export_includes_a_branch_column(self):
        self.login(self.hr)
        rows = rows_of(self.get(export="all"))
        self.assertEqual({row["Branch"] for row in rows}, {"Mumbai", "Pune"})

    def test_a_plain_employee_cannot_widen_scope_with_a_branch_filter(self):
        self.login(self.asha.user)
        response = self.client.get(reverse("employee-request-history", args=["leave"]),
                                    {"status": "", "branch": self.pune.pk})
        self.assertEqual(self.names_found(response), set())

    def test_the_branch_dropdown_is_on_the_page_for_a_reader_with_scope(self):
        self.login(self.hr)
        response = self.get()
        self.assertContains(response, 'name="branch"')
        self.assertContains(response, "Mumbai")
        self.assertContains(response, "Pune")
