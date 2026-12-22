"""Searching the request history by employee.

The box narrows a list somebody already has the right to read. That is the
whole design, and it is also the thing that can go wrong: a search
implemented as its own query, rather than as one more filter on the scoped
queryset, becomes a way to read past your scope -- type a name, get a
stranger's correction request with their in and out times on it.

So most of what is pinned here is not "the search finds Rohan" but "the
search cannot reach anyone the page would not already show": a direct
report's manager searching outside their team, a plain employee searching
for a colleague, and the CSV export, which runs the same filters and must
not be the back door.

Correction requests are the kind this was asked for, so they are what the
scope tests use; the page is shared, so the box works on all four tabs and
a few tests check that it does.

Run with: python manage.py test website.tests.test_request_history_search
"""
import csv
import io
from datetime import date

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from website.models import (Attendance, AttendanceCorrectionRequest, Company,
                            Employee, LeaveApplication)
from .test_reporting_line import make_employee


def rows_of(response):
    """The export as a list of dicts."""
    text = response.content.decode("utf-8-sig")
    table = list(csv.reader(io.StringIO(text)))
    return [dict(zip(table[0], row)) for row in table[1:]]


class CorrectionSearchTest(TestCase):
    """One HR reader, four employees, one correction request each."""

    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Search Co")
        cls.rohan = make_employee(cls.company, "SRCH001", "Rohan", middle_name="Kumar",
                                  user=User.objects.create_user("srch_rohan"))
        cls.rohini = make_employee(cls.company, "SRCH002", "Rohini",
                                   user=User.objects.create_user("srch_rohini"))
        cls.sneha = make_employee(cls.company, "SRCH003", "Sneha",
                                  user=User.objects.create_user("srch_sneha"))
        cls.kabir = make_employee(cls.company, "ZZZ999", "Kabir",
                                  user=User.objects.create_user("srch_kabir"))
        for person in (cls.rohan, cls.rohini, cls.sneha, cls.kabir):
            person.user.groups.add(Group.objects.get(name="Employee"))
            cls.correction_for(person)

        cls.hr = User.objects.create_user("srch_hr", password="pass12345")
        cls.hr.groups.add(Group.objects.get(name="HR"))

    @classmethod
    def correction_for(cls, person, day=date(2026, 6, 10), reason=None):
        attendance = Attendance.objects.create(employee=person, date=day, status="Absent")
        return AttendanceCorrectionRequest.objects.create(
            attendance=attendance, new_in_time="09:30", new_out_time="18:30",
            reason=reason or f"Biometric missed for {person.first_name}",
        )

    def login(self, user):
        self.client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")

    def search(self, term, **extra):
        params = {"scope": "all", "status": "", "q": term}
        params.update(extra)
        return self.client.get(reverse("employee-request-history", args=["correction"]), params)

    def names_found(self, response):
        return {record.attendance.employee.first_name for record in response.context["page"]}

    # -- Finding the right person --------------------------------------

    def test_searching_a_first_name_finds_that_employee(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Sneha")), {"Sneha"})

    def test_the_search_is_case_insensitive(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("sneha")), {"Sneha"})

    def test_a_partial_name_matches(self):
        """'Rohan' and 'Rohini' both start with 'Roh' -- a prefix is how
        somebody actually types into a search box."""
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Roh")), {"Rohan", "Rohini"})

    def test_searching_an_employee_code_finds_that_employee(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("SRCH003")), {"Sneha"})

    def test_a_partial_employee_code_matches(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("ZZZ")), {"Kabir"})

    def test_a_middle_name_matches(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Kumar")), {"Rohan"})

    def test_a_surname_matches(self):
        """make_employee gives everyone the surname 'Test'."""
        self.login(self.hr)
        self.assertEqual(len(self.search("Test").context["page"].object_list), 4)

    def test_two_words_must_both_match_the_same_person(self):
        """'Rohan Test' means that one employee, not everybody called
        either -- an OR across words would return all four here."""
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Rohan Test")), {"Rohan"})

    def test_two_words_matching_nobody_in_common_find_nothing(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Rohan Sneha")), set())

    def test_a_name_nobody_has_finds_nothing_rather_than_everybody(self):
        """The failure that matters: a filter that silently drops itself
        returns the whole list and looks like it worked."""
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Nobody")), set())

    def test_an_empty_box_shows_everyone(self):
        self.login(self.hr)
        self.assertEqual(len(self.search("").context["page"].object_list), 4)

    def test_surrounding_spaces_are_ignored(self):
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("  Sneha  ")), {"Sneha"})

    def test_the_reason_text_is_not_searched(self):
        """Deliberate: the question is 'what has Rohan sent me'. Matching
        the reason too would return rows whose employee does not match what
        was typed, which reads as a bug."""
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Biometric")), set())

    # -- It narrows, never widens --------------------------------------

    def test_a_plain_employee_cannot_search_up_a_colleague(self):
        self.login(self.sneha.user)
        response = self.client.get(
            reverse("employee-request-history", args=["correction"]),
            {"status": "", "q": "Rohan"})
        self.assertEqual(self.names_found(response), set())

    def test_a_plain_employee_searching_their_own_name_still_sees_their_own(self):
        self.login(self.sneha.user)
        response = self.client.get(
            reverse("employee-request-history", args=["correction"]),
            {"status": "", "q": "Sneha"})
        self.assertEqual(self.names_found(response), {"Sneha"})

    def test_a_plain_employee_cannot_reach_all_scope_by_adding_a_search(self):
        self.login(self.sneha.user)
        response = self.client.get(
            reverse("employee-request-history", args=["correction"]),
            {"scope": "all", "q": "Rohan"})
        self.assertEqual(response.status_code, 403)

    def test_a_team_leader_searching_outside_their_team_finds_nothing(self):
        leader = make_employee(self.company, "SRCHTL", "Priya",
                               user=User.objects.create_user("srch_lead"))
        leader.user.groups.add(Group.objects.get(name="Employee"))
        self.rohan.reporting_person = leader
        self.rohan.save(update_fields=["reporting_person"])

        self.login(leader.user)
        url = reverse("employee-request-history", args=["correction"])
        self.assertEqual(
            self.names_found(self.client.get(url, {"scope": "team", "status": "", "q": "Rohan"})),
            {"Rohan"})
        self.assertEqual(
            self.names_found(self.client.get(url, {"scope": "team", "status": "", "q": "Sneha"})),
            set())

    # -- Alongside the other filters -----------------------------------

    def test_the_search_and_the_status_filter_both_apply(self):
        AttendanceCorrectionRequest.objects.filter(
            attendance__employee=self.rohan).update(status="Approved")
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Roh", status="approved")), {"Rohan"})
        self.assertEqual(self.names_found(self.search("Roh", status="pending")), {"Rohini"})

    def test_the_search_and_the_month_filter_both_apply(self):
        self.correction_for(self.sneha, day=date(2026, 7, 4))
        self.login(self.hr)
        self.assertEqual(self.names_found(self.search("Sneha", month="2026-07")), {"Sneha"})
        self.assertEqual(self.names_found(self.search("Rohan", month="2026-07")), set())

    def test_the_search_survives_paging(self):
        """`{% querystring %}` carries it, so page 2 of a search is still
        the search -- the alternative is page 2 quietly showing everybody."""
        for index in range(25):
            self.correction_for(self.rohan, day=date(2026, 8, index + 1))
        self.login(self.hr)
        response = self.search("Rohan", page="2")
        self.assertEqual(self.names_found(response), {"Rohan"})
        self.assertTrue(response.context["page"].has_previous())

    # -- The export runs the same filters ------------------------------

    def test_the_filtered_export_honours_the_search(self):
        self.login(self.hr)
        rows = rows_of(self.search("Sneha", export="filtered"))
        self.assertEqual({row["Employee"] for row in rows}, {"Sneha Test"})

    def test_the_export_of_all_statuses_honours_the_search(self):
        """This one is the back door worth closing: 'all requests /
        statuses' drops the status filter, so if it dropped the search too
        it would hand over every employee."""
        self.login(self.hr)
        rows = rows_of(self.search("Sneha", export="all"))
        self.assertEqual({row["Employee"] for row in rows}, {"Sneha Test"})

    def test_a_plain_employee_cannot_export_a_colleague_by_searching(self):
        self.login(self.sneha.user)
        response = self.client.get(
            reverse("employee-request-history", args=["correction"]),
            {"status": "", "q": "Rohan", "export": "filtered"})
        self.assertEqual(rows_of(response), [])

    # -- The box itself ------------------------------------------------

    def test_the_search_box_is_on_the_correction_page(self):
        self.login(self.hr)
        response = self.search("")
        self.assertContains(response, 'name="q"')
        self.assertContains(response, "Name or employee code")

    def test_the_box_keeps_what_was_typed(self):
        self.login(self.hr)
        self.assertContains(self.search("Sneha"), 'value="Sneha"')

    def test_an_employee_with_nobody_under_them_is_not_shown_an_empty_box(self):
        """With one person on the page there is nothing to search for, and
        a box that never does anything reads as broken."""
        self.login(self.sneha.user)
        response = self.client.get(reverse("employee-request-history", args=["correction"]))
        self.assertNotContains(response, 'name="q"')

    def test_clear_filters_clears_the_search_too(self):
        self.login(self.hr)
        self.assertContains(self.search("Sneha"), "q=")

    def test_a_search_with_no_matches_says_so_rather_than_looking_empty(self):
        self.login(self.hr)
        self.assertContains(self.search("Nobody"), "Nobody")


class OtherTabsTest(TestCase):
    """The page is shared, so the box works on the other three kinds too."""

    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Tabs Co")
        cls.asha = make_employee(cls.company, "TAB001", "Asha",
                                 user=User.objects.create_user("tab_asha"))
        cls.bilal = make_employee(cls.company, "TAB002", "Bilal",
                                  user=User.objects.create_user("tab_bilal"))
        for person in (cls.asha, cls.bilal):
            person.user.groups.add(Group.objects.get(name="Employee"))
            LeaveApplication.objects.create(
                employee=person, leave_type="CL", start_date=date(2026, 6, 8),
                end_date=date(2026, 6, 8), reason="Personal")
        cls.admin = User.objects.create_superuser("tab_admin", "tab@example.com", "pass")

    def test_the_search_works_on_the_leave_tab(self):
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        response = self.client.get(reverse("employee-request-history", args=["leave"]),
                                   {"scope": "all", "status": "", "q": "Asha"})
        self.assertEqual({record.employee.first_name for record in response.context["page"]},
                         {"Asha"})

    def test_the_search_carries_across_a_tab_change(self):
        """The tab links keep the query string, so switching from Leave to
        Attendance correction keeps whoever you were looking at."""
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        response = self.client.get(reverse("employee-request-history", args=["leave"]),
                                   {"scope": "all", "status": "", "q": "Asha"})
        self.assertContains(response, "q=Asha")

    def test_the_search_works_in_the_approvals_inbox(self):
        self.client.force_login(self.admin, backend="django.contrib.auth.backends.ModelBackend")
        response = self.client.get(reverse("my-approvals-kind", args=["leave"]),
                                   {"scope": "all", "status": "", "q": "Bilal"})
        self.assertEqual({record.employee.first_name for record in response.context["page"]},
                         {"Bilal"})
