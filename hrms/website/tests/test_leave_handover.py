"""
Tests for the work handover on a leave application
(website/services/handover.py).

The handover used to appear on the colleague's dashboard only once the leave
had already been approved, so the approver decided without knowing whether
cover was in place and the colleague learned they were covering after the
fact. It is now asked for as soon as the leave is applied for, and the
colleague can decline as well as accept.

A decline records the answer and nothing more: it does not reject the leave
and does not block approval. That is deliberate and pinned below -- otherwise
every colleague would hold a veto over everyone else's leave, and a handover
person who is slow or away would stall a genuine request.

Run with: python manage.py test website.tests.test_leave_handover
"""
from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from website.models import Company, Employee, LeaveApplication
from website.services.handover import HandoverError, pending_for, respond, visible_for


def make_employee(company, code, first_name="Hand", user=None, **kwargs):
    return Employee.objects.create(
        company=company, user=user, salutation="Mr", first_name=first_name, last_name="Over",
        father_name="Father", gender="Male", blood_group="O+", date_of_birth=date(1990, 1, 1),
        place_of_birth="City", personal_email=f"{code}@test.com", present_address="Addr",
        permanent_address="Addr", personal_mobile="1234567890", employee_code=code,
        designation="Dev", department="IT", date_of_joining=date(2020, 1, 1), location="City",
        pan_no="ABCDE1234F", aadhar_no="123456789012", name_as_per_bank=first_name,
        salary_account_number="1234567890", ifsc_code="TEST0001234",
        emergency_contact_name1="Jane", emergency_contact_relation1="Spouse",
        emergency_contact_mobile1="0987654321", status="Active", force_password_change=False,
        **kwargs
    )


class LeaveHandoverTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(short_name="HND", name="Handover Co")
        self.today = timezone.localdate()

        self.cover_user = User.objects.create_user(username="hnd_cover", password="pass12345")
        self.cover_user.groups.add(Group.objects.get(name="Employee"))
        self.cover = make_employee(self.company, "HND001", first_name="Ansh", user=self.cover_user)
        self.applicant = make_employee(self.company, "HND002", first_name="Applicant")

        self.client = Client()
        self.client.force_login(self.cover_user, backend="django.contrib.auth.backends.ModelBackend")

    def leave(self, status="Pending", start=None, end=None, handover=True):
        start = start or self.today + timedelta(days=7)
        return LeaveApplication.objects.create(
            employee=self.applicant, start_date=start, end_date=end or start,
            status=status, reason="Away",
            work_handover_to=self.cover if handover else None,
        )

    # ── when the handover becomes visible ────────────────────────────────

    def test_a_pending_leave_asks_for_cover_straight_away(self):
        # The whole point of the change: the approver needs to know whether
        # cover is in place *before* deciding.
        leave = self.leave(status="Pending")
        self.assertIn(leave, visible_for(self.cover, self.today))
        self.assertIn(leave, pending_for(self.cover))

    def test_an_approved_leave_still_shows(self):
        leave = self.leave(status="Approved")
        self.assertIn(leave, visible_for(self.cover, self.today))

    def test_a_rejected_leave_drops_off(self):
        # Nothing left to cover, so it should not sit there asking.
        leave = self.leave(status="Rejected")
        self.assertNotIn(leave, visible_for(self.cover, self.today))
        self.assertNotIn(leave, pending_for(self.cover))

    def test_an_unanswered_handover_stays_visible_after_the_leave_has_ended(self):
        # It is still an unanswered question; dropping it would leave the row
        # permanently "awaiting their answer" with nowhere to answer it.
        leave = self.leave(status="Approved", start=self.today - timedelta(days=30))
        self.assertIn(leave, visible_for(self.cover, self.today))

    def test_an_answered_handover_disappears_once_the_leave_is_over(self):
        leave = self.leave(status="Approved", start=self.today - timedelta(days=30))
        respond(leave, "accept", self.cover_user)
        self.assertNotIn(leave, visible_for(self.cover, self.today))

    def test_an_answered_handover_stays_while_the_leave_is_running(self):
        leave = self.leave(status="Approved",
                           start=self.today - timedelta(days=1), end=self.today + timedelta(days=1))
        respond(leave, "accept", self.cover_user)
        self.assertIn(leave, visible_for(self.cover, self.today))

    def test_somebody_else_s_handover_is_not_yours(self):
        other = make_employee(self.company, "HND003", first_name="Other")
        LeaveApplication.objects.create(
            employee=self.applicant, start_date=self.today, end_date=self.today,
            status="Pending", reason="Away", work_handover_to=other,
        )
        self.assertEqual(list(visible_for(self.cover, self.today)), [])

    # ── answering ────────────────────────────────────────────────────────

    def test_accepting_records_who_answered_and_when(self):
        leave = self.leave()
        response = self.client.post(reverse("accept-leave-handover", args=[leave.pk]))
        self.assertEqual(response.status_code, 302)
        leave.refresh_from_db()
        self.assertEqual(leave.handover_status, "accepted")
        self.assertEqual(leave.handover_accepted_by, self.cover_user)
        self.assertIsNotNone(leave.handover_accepted_at)

    def test_declining_records_the_answer_too(self):
        leave = self.leave()
        self.client.post(reverse("decline-leave-handover", args=[leave.pk]))
        leave.refresh_from_db()
        self.assertEqual(leave.handover_status, "declined")
        self.assertEqual(leave.handover_accepted_by, self.cover_user)
        self.assertIsNotNone(leave.handover_accepted_at)

    def test_a_pending_leave_can_be_answered(self):
        # Before this change the lookup required status="Approved", so posting
        # an answer to a pending leave 404'd.
        leave = self.leave(status="Pending")
        self.client.post(reverse("accept-leave-handover", args=[leave.pk]))
        leave.refresh_from_db()
        self.assertEqual(leave.handover_status, "accepted")

    def test_an_answer_cannot_be_changed(self):
        leave = self.leave()
        respond(leave, "accept", self.cover_user)
        with self.assertRaises(HandoverError):
            respond(leave, "decline", self.cover_user)
        leave.refresh_from_db()
        self.assertEqual(leave.handover_status, "accepted")

    def test_a_rejected_leave_cannot_be_answered(self):
        leave = self.leave(status="Rejected")
        with self.assertRaises(HandoverError):
            respond(leave, "accept", self.cover_user)

    def test_a_nonsense_decision_is_refused(self):
        leave = self.leave()
        with self.assertRaises(HandoverError):
            respond(leave, "maybe", self.cover_user)
        leave.refresh_from_db()
        self.assertEqual(leave.handover_status, "pending")

    def test_only_the_named_person_may_answer(self):
        other_user = User.objects.create_user(username="hnd_other", password="pass12345")
        other_user.groups.add(Group.objects.get(name="Employee"))
        make_employee(self.company, "HND004", first_name="Impostor", user=other_user)
        leave = self.leave()
        client = Client()
        client.force_login(other_user, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(
            client.post(reverse("accept-leave-handover", args=[leave.pk])).status_code, 404)
        leave.refresh_from_db()
        self.assertEqual(leave.handover_status, "pending")

    def test_answering_needs_a_post(self):
        leave = self.leave()
        self.assertEqual(
            self.client.get(reverse("accept-leave-handover", args=[leave.pk])).status_code, 405)
        self.assertEqual(
            self.client.get(reverse("decline-leave-handover", args=[leave.pk])).status_code, 405)

    # ── a decline decides nothing ────────────────────────────────────────

    def test_a_decline_does_not_reject_the_leave(self):
        leave = self.leave(status="Pending")
        respond(leave, "decline", self.cover_user)
        leave.refresh_from_db()
        self.assertEqual(leave.status, "Pending")

    def test_a_declined_handover_does_not_block_approval(self):
        # A colleague declining extra work must not veto someone's leave, and
        # a slow or absent handover person must not stall it either.
        from website.views import _approve_leave_item

        approver = User.objects.create_user(username="hnd_boss", password="pass12345")
        approver.groups.add(Group.objects.get(name="Admin"))
        leave = self.leave(status="Pending")
        respond(leave, "decline", self.cover_user)
        self.assertIsNone(_approve_leave_item(leave, actor=approver))
        leave.refresh_from_db()
        self.assertEqual(leave.status, "Approved")
        self.assertEqual(leave.handover_status, "declined")

    def test_an_unanswered_handover_does_not_block_approval(self):
        from website.views import _approve_leave_item

        approver = User.objects.create_user(username="hnd_boss2", password="pass12345")
        approver.groups.add(Group.objects.get(name="Admin"))
        leave = self.leave(status="Pending")
        self.assertIsNone(_approve_leave_item(leave, actor=approver))
        leave.refresh_from_db()
        self.assertEqual(leave.status, "Approved")

    # ── the dashboard ────────────────────────────────────────────────────

    def test_the_dashboard_offers_both_answers_on_a_pending_leave(self):
        leave = self.leave(status="Pending")
        response = self.client.get(reverse("employee-dashboard"))
        self.assertContains(response, reverse("accept-leave-handover", args=[leave.pk]))
        self.assertContains(response, reverse("decline-leave-handover", args=[leave.pk]))
        # And says the leave itself is not decided yet, so "answer this for a
        # pending leave" makes sense to the reader.
        self.assertContains(response, "awaiting approval")

    def test_the_dashboard_shows_the_answer_once_given(self):
        leave = self.leave(status="Approved")
        respond(leave, "decline", self.cover_user)
        response = self.client.get(reverse("employee-dashboard"))
        self.assertContains(response, "Declined")
        self.assertNotContains(response, reverse("accept-leave-handover", args=[leave.pk]))
