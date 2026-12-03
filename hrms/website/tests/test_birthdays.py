"""
Birthday announcements on the dashboards.

Run with: python manage.py test website.tests.test_birthdays
"""
from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from website.models import Company, Employee
from website.views import _upcoming_birthdays


def born_on(day, years_ago=30):
    try:
        return day.replace(year=day.year - years_ago)
    except ValueError:
        return date(day.year - years_ago, 2, 28)


class UpcomingBirthdaysTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Cake Co", short_name="CKC")
        self.other_company = Company.objects.create(name="Other Co", short_name="OTC")

    def _emp(self, code, dob, company=None, status="Active", user=None):
        return Employee.objects.create(
            company=company or self.company, user=user, first_name=code, last_name="X", employee_code=code,
            date_of_birth=dob, status=status, date_of_joining=date(2020, 1, 1), force_password_change=False,
        )

    def test_window_order_and_exclusions(self):
        today = date(2026, 10, 6)
        self._emp("TODAY", date(1990, 10, 6))
        self._emp("TMRW", date(1985, 10, 7))
        self._emp("WEEK", date(1999, 10, 13))
        self._emp("LATER", date(1999, 10, 14))      # 8 days away -> out
        self._emp("PAST", date(1999, 10, 5))        # yesterday -> next year, out
        self._emp("NODOB", None)
        found = _upcoming_birthdays(Employee.objects.all(), today)
        self.assertEqual([b["employee"].employee_code for b in found], ["TODAY", "TMRW", "WEEK"])
        self.assertTrue(found[0]["is_today"])
        self.assertEqual(found[2]["days_away"], 7)

    def test_year_end_wraps(self):
        self._emp("NEWYEAR", date(1990, 1, 2))
        found = _upcoming_birthdays(Employee.objects.all(), date(2026, 12, 30))
        self.assertEqual(found[0]["date"], date(2027, 1, 2))

    def test_leap_day_birthday_on_28_feb(self):
        self._emp("LEAP", date(1996, 2, 29))
        found = _upcoming_birthdays(Employee.objects.all(), date(2027, 2, 28))
        self.assertTrue(found and found[0]["is_today"])

    def test_employee_dashboard_greets_and_lists_every_company(self):
        today = date.today()
        user = User.objects.create_user("bd_emp", password="pass12345")
        user.groups.add(Group.objects.get(name="Employee"))
        me = self._emp("ME", born_on(today), user=user)
        self._emp("MATE", born_on(today + timedelta(days=2)))
        self._emp("STRANGER", born_on(today), company=self.other_company)
        self._emp("GONE", born_on(today), status="Left")

        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        resp = client.get(reverse("employee-dashboard"))
        self.assertContains(resp, f"Happy Birthday, {me.first_name}!")
        codes = [b["employee"].employee_code for b in resp.context["birthdays"]]
        # Everyone's birthday, across every company -- but never someone who has left.
        self.assertEqual(sorted(codes), ["MATE", "ME", "STRANGER"])
        self.assertNotContains(resp, str(me.date_of_birth.year))  # never reveal birth year / age

    def test_wishes_are_delivered_once_for_each_visible_occasion(self):
        today = timezone.localdate()
        sender = self._emp("SENDER", None, user=User.objects.create_user("sender"))
        recipient = self._emp("MATE", born_on(today), user=User.objects.create_user("recipient"))
        recipient.date_of_joining = born_on(today, 5)
        recipient.save(update_fields=["date_of_joining"])
        self.client.force_login(sender.user, backend="django.contrib.auth.backends.ModelBackend")
        payload = {"event_date": today.isoformat()}
        for occasion in ("birthday", "anniversary"):
            url = reverse("send-celebration-wish", args=[recipient.pk, occasion])
            for _ in range(2):
                self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(recipient.wishes_received.count(), 2)
        self.assertContains(self.client.get(reverse("employee-dashboard")), "Wish sent", count=2)
        self.client.force_login(recipient.user, backend="django.contrib.auth.backends.ModelBackend")
        self.assertContains(self.client.get(reverse("employee-dashboard")), "SENDER X wished you a happy birthday")
        self.assertEqual(self.client.post(url, payload).status_code, 404)

    def test_an_anniversary_in_another_company_can_be_wished(self):
        """Both occasions reach across companies. The group is one workplace
        for this purpose, and an anniversary HR is shown is one HR can wish."""
        today = timezone.localdate()
        sender = self._emp("SENDER", None, user=User.objects.create_user("x_sender"))
        other = self._emp("OTHER", None, company=self.other_company)
        Employee.objects.filter(pk=other.pk).update(date_of_joining=born_on(today, 5))
        self.client.force_login(sender.user, backend="django.contrib.auth.backends.ModelBackend")
        url = reverse("send-celebration-wish", args=[other.pk, "anniversary"])
        self.assertEqual(self.client.post(url, {"event_date": today.isoformat()}).status_code, 302)
        self.assertEqual(other.wishes_received.count(), 1)

    def test_a_wish_still_needs_a_real_occasion_on_the_posted_date(self):
        """Dropping the company rule must not drop the occasion check: the
        date posted has to be one the recipient actually has."""
        today = timezone.localdate()
        sender = self._emp("SENDER", None, user=User.objects.create_user("x_fake"))
        nobody = self._emp("NOBODY", None)              # no birthday, joined this year
        nobody.date_of_joining = today
        nobody.save(update_fields=["date_of_joining"])
        self.client.force_login(sender.user, backend="django.contrib.auth.backends.ModelBackend")
        for occasion in ("birthday", "anniversary"):
            resp = self.client.post(reverse("send-celebration-wish", args=[nobody.pk, occasion]),
                                    {"event_date": today.isoformat()})
            self.assertEqual(resp.status_code, 404, occasion)
        self.assertEqual(nobody.wishes_received.count(), 0)

    def test_hr_can_wish_every_company_from_the_admin_dashboard(self):
        """HR lands on the admin dashboard, not the self-service one, and its
        Birthdays card used to carry no Wish button at all -- so the one role
        whose job this is was the only role that could not wish anybody."""
        today = timezone.localdate()
        hr_user = User.objects.create_user("bd_hr", password="pass12345")
        hr_user.groups.add(Group.objects.get(name="HR"))
        hr = self._emp("HRWISH", None, user=hr_user)
        mate = self._emp("MATE", born_on(today))
        mate.date_of_joining = born_on(today, 5)
        mate.save(update_fields=["date_of_joining"])
        # The admin dashboard lists every company, so HR has to be able to
        # wish every company -- this row is the one the old rule refused.
        far = self._emp("FAR", born_on(today), company=self.other_company)
        far.date_of_joining = born_on(today, 3)
        far.save(update_fields=["date_of_joining"])

        client = Client()
        client.force_login(hr_user, backend="django.contrib.auth.backends.ModelBackend")
        dashboard = client.get(reverse("admin-dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(
            sorted(row["person"].employee_code for row in dashboard.context["birthday_celebrations"]),
            ["FAR", "MATE"])
        for card in ("birthday_celebrations", "anniversary_celebrations"):
            self.assertTrue(dashboard.context[card], card)
            self.assertTrue(all(row["can_wish"] for row in dashboard.context[card]), card)
        self.assertContains(dashboard, "Send birthday wish to")
        self.assertContains(dashboard, "Send anniversary wish to")

        for occasion in ("birthday", "anniversary"):
            self.assertEqual(client.post(reverse("send-celebration-wish", args=[far.pk, occasion]),
                                         {"event_date": today.isoformat(),
                                          "next": "admin-dashboard"}).status_code, 302)
        self.assertEqual(far.wishes_received.count(), 2)

        payload = {"event_date": today.isoformat(), "next": "admin-dashboard"}
        for occasion in ("birthday", "anniversary"):
            resp = client.post(reverse("send-celebration-wish", args=[mate.pk, occasion]), payload)
            # Back to the dashboard they clicked from, not the employee one.
            self.assertEqual(resp["Location"], reverse("admin-dashboard") + "#celebrations")
        self.assertEqual(
            sorted(mate.wishes_received.values_list("occasion", flat=True)), ["anniversary", "birthday"])
        self.assertEqual(mate.wishes_received.first().sender_id, hr.pk)
        # Two occasions each, for the colleague and for the other company's.
        self.assertContains(client.get(reverse("admin-dashboard")), "Wish sent", count=4)

    def test_a_login_with_no_employee_record_is_told_why_it_cannot_wish(self):
        today = timezone.localdate()
        mate = self._emp("MATE", born_on(today))
        admin = User.objects.create_superuser("bd_bare", "bare@test.com", "pass12345")
        client = Client()
        client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        # No Employee row behind the login, so no sender and no button either.
        dashboard = client.get(reverse("admin-dashboard"))
        self.assertFalse(any(row["can_wish"] for row in dashboard.context["birthday_celebrations"]))
        self.assertNotContains(dashboard, "Send birthday wish to")
        resp = client.post(reverse("send-celebration-wish", args=[mate.pk, "birthday"]),
                           {"event_date": today.isoformat(), "next": "admin-dashboard"})
        self.assertEqual(resp["Location"], reverse("admin-dashboard"))
        self.assertEqual(mate.wishes_received.count(), 0)

    def test_a_wish_cannot_be_turned_into_a_redirect_off_the_dashboards(self):
        today = timezone.localdate()
        sender = self._emp("SENDER", None, user=User.objects.create_user("bd_redir"))
        mate = self._emp("MATE", born_on(today))
        self.client.force_login(sender.user, backend="django.contrib.auth.backends.ModelBackend")
        resp = self.client.post(
            reverse("send-celebration-wish", args=[mate.pk, "birthday"]),
            {"event_date": today.isoformat(), "next": "https://example.com/"},
        )
        self.assertEqual(resp["Location"], reverse("employee-dashboard") + "#celebrations")

    def test_admin_dashboard_shows_birthdays(self):
        today = date.today()
        self._emp("ADMINSEE", born_on(today))
        admin = User.objects.create_superuser("bd_admin", "bd@test.com", "pass12345")
        client = Client()
        client.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
        resp = client.get(reverse("admin-dashboard"))
        self.assertContains(resp, "Birthdays")
        self.assertIn("ADMINSEE", [b["employee"].employee_code for b in resp.context["birthdays"]])
