"""Downloading the Field Duty Log: who may, and what lands in the file.

The download is the page's own query written to a CSV, which is what makes
it worth testing separately. Two things can go wrong, and only one of them
is visible:

* **The file is wrong.** A blank out-time on a duty still running, hours
  that do not match the two punches, a branch column that is empty because
  the join was never made. Annoying, and obvious the moment somebody looks.

* **The file holds rows the page would not show.** This is the one that
  matters. An export that rebuilds its own filters eventually forgets the
  scope check, and then a team leader downloads a branch that is none of
  their business -- with names, timestamps and coordinates in it. Several
  tests here exist only to pin that: the same reader, the same query
  string, the same rows as the page.

Run with: python manage.py test website.tests.test_field_duty_export
"""
import csv
import io
from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from website.models import Branch, Employee, FieldDuty
from website.tests.test_field_duty import FieldDutyTestBase, LAT, LON, selfie


def read_csv(response):
    """The file as (headers, rows of dicts), BOM stripped."""
    text = response.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    return rows[0], [dict(zip(rows[0], row)) for row in rows[1:]]


class ExportTestBase(FieldDutyTestBase):
    def setUp(self):
        super().setUp()
        self.pune = Branch.objects.create(branch_name="Pune")
        self.mumbai = Branch.objects.create(branch_name="Mumbai")

    def duty_for(self, employee, purpose="Client site", hours_ago=4, length=2,
                 activity=FieldDuty.Activity.SITE_VISIT, close=True, day=None):
        """A duty that started `hours_ago` ago and ran `length` hours.

        Saved through the model so `duty_date` and `status` are set the way
        the real punch sets them, rather than asserted into a shape the
        application never produces.
        """
        started = timezone.now() - timedelta(hours=hours_ago)
        duty = FieldDuty(
            employee=employee, activity=activity, purpose=purpose,
            started_at=started, start_selfie=selfie(),
            start_latitude=LAT, start_longitude=LON, start_accuracy_m=10,
        )
        if close:
            duty.ended_at = started + timedelta(hours=length)
            duty.end_selfie = selfie()
            duty.end_latitude = LAT
            duty.end_longitude = LON
        duty.save()
        if day is not None:
            FieldDuty.objects.filter(pk=duty.pk).update(duty_date=day)
            duty.refresh_from_db()
        return duty

    def sign_in_as_hr(self, username="fdy_export_hr"):
        hr = User.objects.create_user(username=username, password="pass12345")
        hr.groups.add(Group.objects.get(name="HR"))
        self.client.force_login(hr, backend="django.contrib.auth.backends.ModelBackend")
        return hr

    def put_in_branch(self, employee, branch):
        employee.branch = branch
        employee.save(update_fields=["branch"])
        return employee

    def download(self, **params):
        return self.client.get(reverse("field-duty-export"), params)


class WhoMayDownloadTest(ExportTestBase):
    """The same three answers as the log page, and no fourth one."""

    def setUp(self):
        super().setUp()
        self.leader = self.make_employee("FDXTL1", first_name="Priya")
        self.reportee = self.make_employee("FDXTL2", first_name="Rohan")
        self.reportee.reporting_person = self.leader
        self.reportee.save(update_fields=["reporting_person"])
        self.outsider = self.make_employee("FDXOUT", first_name="Kabir")

        self.duty_for(self.reportee, "Reportee visit")
        self.duty_for(self.outsider, "Outsider visit")

    def test_hr_can_download(self):
        self.sign_in_as_hr()
        response = self.download()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")

    def test_an_admin_can_download(self):
        admin = User.objects.create_user(username="fdx_admin", password="pass12345")
        admin.groups.add(Group.objects.get(name="Admin"))
        self.client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.download().status_code, 200)

    def test_a_team_leader_can_download(self):
        self.sign_in(self.leader)
        self.assertEqual(self.download().status_code, 200)

    def test_an_employee_with_no_reportees_cannot_download(self):
        self.sign_in(self.outsider)
        self.assertEqual(self.download().status_code, 403)

    def test_anonymous_is_sent_to_the_login_page(self):
        self.client.logout()
        response = self.download()
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.url)

    def test_a_team_leader_downloads_only_their_own_team(self):
        self.sign_in(self.leader)
        _, rows = read_csv(self.download())
        purposes = {row["Client / Site / Destination"] for row in rows}
        self.assertIn("Reportee visit", purposes)
        self.assertNotIn("Outsider visit", purposes)

    def test_a_team_leader_cannot_name_an_outsider_in_the_query_string(self):
        """The filter narrows the scope; it never widens it.

        `?employee=` is the obvious way to try to reach past your own team,
        because it is the one filter that names a person directly.
        """
        self.sign_in(self.leader)
        _, rows = read_csv(self.download(employee=self.outsider.pk))
        self.assertEqual(rows, [])

    def test_a_team_leader_cannot_reach_another_branch_through_the_branch_filter(self):
        self.put_in_branch(self.outsider, self.mumbai)
        self.sign_in(self.leader)
        _, rows = read_csv(self.download(branch=self.mumbai.pk))
        self.assertEqual(rows, [])

    def test_hr_downloads_every_team(self):
        self.sign_in_as_hr()
        _, rows = read_csv(self.download())
        purposes = {row["Client / Site / Destination"] for row in rows}
        self.assertIn("Reportee visit", purposes)
        self.assertIn("Outsider visit", purposes)


class InAndOutTimeTest(ExportTestBase):
    """The two punches, and the hours between them."""

    def setUp(self):
        super().setUp()
        self.sign_in_as_hr()

    def test_the_file_carries_the_in_and_out_time(self):
        duty = self.duty_for(self.employee, hours_ago=5, length=3)
        _, rows = read_csv(self.download())
        row = rows[0]
        self.assertEqual(row["In time"], timezone.localtime(duty.started_at).strftime("%H:%M"))
        self.assertEqual(row["Out time"], timezone.localtime(duty.ended_at).strftime("%H:%M"))

    def test_hours_are_a_number_that_can_be_summed(self):
        self.duty_for(self.employee, hours_ago=5, length=3)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Hours"], "3.00")
        self.assertEqual(float(rows[0]["Hours"]), 3.0)

    def test_a_part_hour_is_not_rounded_away(self):
        started = timezone.now() - timedelta(hours=4)
        duty = self.duty_for(self.employee, hours_ago=4, length=2)
        FieldDuty.objects.filter(pk=duty.pk).update(ended_at=duty.started_at + timedelta(minutes=45))
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Hours"], "0.75")

    def test_a_duty_still_running_has_a_blank_out_time_and_no_hours(self):
        """Not a zero: nobody worked zero hours, they have not come back."""
        self.duty_for(self.employee, close=False)
        _, rows = read_csv(self.download())
        self.assertNotEqual(rows[0]["In time"], "")
        self.assertEqual(rows[0]["Out time"], "")
        self.assertEqual(rows[0]["Hours"], "")
        self.assertEqual(rows[0]["Status"], "In Progress")

    def test_the_date_and_weekday_are_both_given(self):
        duty = self.duty_for(self.employee)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Date"], duty.duty_date.strftime("%d-%m-%Y"))
        self.assertEqual(rows[0]["Day"], duty.duty_date.strftime("%A"))

    def test_the_locations_are_one_cell_each(self):
        self.duty_for(self.employee)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["In location"], f"{LAT}, {LON}")
        self.assertEqual(rows[0]["Out location"], f"{LAT}, {LON}")

    def test_an_open_duty_has_no_out_location(self):
        self.duty_for(self.employee, close=False)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Out location"], "")

    def test_a_meeting_with_no_minutes_is_marked_required_not_missing(self):
        self.duty_for(self.employee, activity=FieldDuty.Activity.MEETING)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Report"], "Required")
        self.assertEqual(rows[0]["Status"], "Pending Report")

    def test_a_site_visit_needs_no_report_so_the_column_is_blank(self):
        self.duty_for(self.employee, activity=FieldDuty.Activity.SITE_VISIT)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Report"], "")
        self.assertEqual(rows[0]["Status"], "Completed")

    def test_whether_the_duty_filled_the_days_attendance_is_recorded(self):
        """A duty next to an office punch is evidence of a trip, not of the
        hours paid -- the file has to say which this one was."""
        duty = self.duty_for(self.employee)
        FieldDuty.objects.filter(pk=duty.pk).update(
            filled_attendance_in=True, filled_attendance_out=True)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Filled attendance"], "in and out")

    def test_a_duty_that_filled_nothing_says_so_with_a_blank(self):
        self.duty_for(self.employee)
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Filled attendance"], "")


class BranchTest(ExportTestBase):
    """Branch-wise: the filter, the column and the order."""

    def setUp(self):
        super().setUp()
        self.pune_person = self.put_in_branch(
            self.make_employee("FDXPUN", first_name="Asha"), self.pune)
        self.mumbai_person = self.put_in_branch(
            self.make_employee("FDXMUM", first_name="Bilal"), self.mumbai)
        self.unposted = self.make_employee("FDXNOB", first_name="Chetan")

        self.duty_for(self.pune_person, "Pune client")
        self.duty_for(self.mumbai_person, "Mumbai client")
        self.duty_for(self.unposted, "Nowhere client")
        self.sign_in_as_hr()

    def test_the_branch_column_is_filled_in(self):
        _, rows = read_csv(self.download())
        by_purpose = {row["Client / Site / Destination"]: row for row in rows}
        self.assertEqual(by_purpose["Pune client"]["Branch"], "Pune")
        self.assertEqual(by_purpose["Mumbai client"]["Branch"], "Mumbai")

    def test_an_employee_with_no_branch_gets_a_blank_not_a_crash(self):
        _, rows = read_csv(self.download())
        by_purpose = {row["Client / Site / Destination"]: row for row in rows}
        self.assertEqual(by_purpose["Nowhere client"]["Branch"], "")

    def test_filtering_by_branch_narrows_the_file(self):
        _, rows = read_csv(self.download(branch=self.pune.pk))
        self.assertEqual([row["Client / Site / Destination"] for row in rows], ["Pune client"])

    def test_rows_are_grouped_by_branch(self):
        """Branch, then person, then day -- the order it is read in."""
        _, rows = read_csv(self.download())
        branches = [row["Branch"] for row in rows]
        self.assertEqual(branches, sorted(branches, key=lambda name: (name == "", name)))

    def test_an_unposted_employee_sorts_last_rather_than_first(self):
        """A blank branch at the top would read as the first group's heading."""
        _, rows = read_csv(self.download())
        self.assertEqual(rows[-1]["Branch"], "")

    def test_a_branch_nobody_is_posted_to_gives_an_empty_file_not_everyone(self):
        empty = Branch.objects.create(branch_name="Nagpur")
        _, rows = read_csv(self.download(branch=empty.pk))
        self.assertEqual(rows, [])

    def test_a_junk_branch_id_falls_back_to_all_branches(self):
        """A filter, not a form submission -- it should not 500."""
        response = self.download(branch="banana")
        self.assertEqual(response.status_code, 200)
        _, rows = read_csv(response)
        self.assertEqual(len(rows), 3)

    def test_the_filename_names_the_month_and_the_branch(self):
        response = self.download(branch=self.pune.pk)
        self.assertIn("field-duty-", response["Content-Disposition"])
        self.assertIn("pune.csv", response["Content-Disposition"])


class SameRowsAsThePageTest(ExportTestBase):
    """Every filter the page offers has to reach the download too."""

    def setUp(self):
        super().setUp()
        self.colleague = self.make_employee("FDXCOL", first_name="Deepa")
        self.visit = self.duty_for(self.employee, "Site inspection",
                                   activity=FieldDuty.Activity.SITE_VISIT)
        self.meeting = self.duty_for(self.colleague, "Quarterly review",
                                     activity=FieldDuty.Activity.MEETING)
        self.sign_in_as_hr()

    def purposes(self, **params):
        _, rows = read_csv(self.download(**params))
        return {row["Client / Site / Destination"] for row in rows}

    def test_the_employee_filter_applies(self):
        self.assertEqual(self.purposes(employee=self.colleague.pk), {"Quarterly review"})

    def test_the_activity_filter_applies(self):
        self.assertEqual(self.purposes(activity=FieldDuty.Activity.MEETING), {"Quarterly review"})

    def test_the_status_filter_applies(self):
        self.assertEqual(
            self.purposes(status=FieldDuty.Status.COMPLETED), {"Site inspection"})

    def test_the_search_box_applies(self):
        self.assertEqual(self.purposes(q="Quarterly"), {"Quarterly review"})

    def test_a_duty_from_another_month_is_not_in_this_months_file(self):
        old = self.duty_for(self.employee, "Last year's visit",
                            day=date(2020, 5, 14))
        self.assertNotIn("Last year's visit", self.purposes())

    def test_asking_for_that_month_brings_it_back(self):
        self.duty_for(self.employee, "Last year's visit", day=date(2020, 5, 14))
        self.assertIn("Last year's visit", self.purposes(month="2020-05"))

    def test_the_page_and_the_file_agree_on_the_count(self):
        """The page prints a row count next to the download button; if the
        two queries ever drift, this is where it shows."""
        page = self.client.get(reverse("field-duty-log"))
        _, rows = read_csv(self.download())
        self.assertEqual(len(rows), page.context["counts"]["total"])

    def test_the_file_is_not_capped_at_one_page_of_fifty(self):
        for index in range(55):
            self.duty_for(self.employee, f"Visit {index}")
        page = self.client.get(reverse("field-duty-log"))
        _, rows = read_csv(self.download())
        self.assertEqual(len(page.context["duties"]), 50)
        self.assertEqual(len(rows), 57)


class FileShapeTest(ExportTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in_as_hr()

    def test_every_row_has_a_cell_for_every_heading(self):
        self.put_in_branch(self.employee, self.pune)
        self.duty_for(self.employee)
        headers, rows = read_csv(self.download())
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(headers), len(rows[0]))

    def test_the_headings_say_in_time_and_out_time(self):
        headers, _ = read_csv(self.download())
        self.assertIn("In time", headers)
        self.assertIn("Out time", headers)
        self.assertIn("Branch", headers)
        self.assertIn("Employee", headers)

    def test_the_file_starts_with_a_bom_so_excel_reads_utf8(self):
        """Without it Excel mangles any non-ASCII name in the Employee
        column, which is most of them."""
        self.assertTrue(self.download().content.startswith(b"\xef\xbb\xbf"))

    def test_it_downloads_rather_than_opening_in_the_browser(self):
        self.assertIn("attachment;", self.download()["Content-Disposition"])

    def test_an_empty_result_still_returns_a_file_with_its_headings(self):
        headers, rows = read_csv(self.download(employee=999999))
        self.assertEqual(rows, [])
        self.assertIn("In time", headers)

    def test_a_purpose_that_looks_like_a_formula_cannot_run_in_excel(self):
        """`purpose` is typed by the employee. A client named '=...' would
        otherwise execute the moment somebody in HR opens the file."""
        self.duty_for(self.employee, "=cmd|' /c calc'!A1")
        _, rows = read_csv(self.download())
        self.assertEqual(rows[0]["Client / Site / Destination"], "'=cmd|' /c calc'!A1")


class LogPageTest(ExportTestBase):
    def setUp(self):
        super().setUp()
        self.duty_for(self.employee, "Client site")
        self.sign_in_as_hr()

    def test_the_download_button_is_on_the_page(self):
        response = self.client.get(reverse("field-duty-log"))
        self.assertContains(response, reverse("field-duty-export"))

    def test_the_branch_dropdown_is_on_the_page(self):
        response = self.client.get(reverse("field-duty-log"))
        self.assertContains(response, 'name="branch"')
        self.assertContains(response, "Pune")

    def test_the_download_link_keeps_the_filters_but_drops_the_page_number(self):
        """Otherwise a reader on page 2 downloads page 2's URL and wonders
        why nothing changed -- or worse, trusts that it did."""
        response = self.client.get(reverse("field-duty-log"),
                                   {"branch": self.pune.pk, "q": "Client", "page": "2"})
        query = response.context["export_query"]
        self.assertIn(f"branch={self.pune.pk}", query)
        self.assertIn("q=Client", query)
        self.assertNotIn("page=", query)

    def test_the_branch_shows_next_to_the_employee_code(self):
        self.put_in_branch(self.employee, self.mumbai)
        response = self.client.get(reverse("field-duty-log"))
        self.assertContains(response, "Mumbai")

    def test_an_employee_with_no_reportees_still_cannot_open_the_page(self):
        self.sign_in(self.make_employee("FDXNON", first_name="Esha"))
        self.assertEqual(self.client.get(reverse("field-duty-log")).status_code, 403)
