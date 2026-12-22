import csv
import io
from datetime import date

from django.contrib.auth.models import User, Group
from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from website.models import Company, Department, CompOffRequest, LeaveApplication, PayrollSettings
from website.models import CompOffRequestAttachment
from .test_reporting_line import make_employee


class RequestWorkflowTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Workflow Co")
        # No raising deadline: the fixtures below use fixed June dates and
        # these tests are about the verify/approve/reject workflow, not
        # about how late a request was filed. See test_request_window.py.
        PayrollSettings.objects.create(company=cls.company, request_window_days=None)
        cls.admin = User.objects.create_superuser("workflow_admin", "admin@example.com", "pass")
        cls.people = []
        for code in ("lead", "verifier", "member", "outsider"):
            user = User.objects.create_user("workflow_" + code)
            user.groups.add(Group.objects.get(name="Employee"))
            cls.people.append(make_employee(cls.company, "WF" + code, code, user=user, department="Sales" if code == "member" else code))
        cls.lead, cls.verifier, cls.member, cls.outsider = cls.people
        cls.department = Department.objects.create(name="Sales", reporting_person=cls.lead, manager=cls.lead, compoff_verifier=cls.verifier)
        cls.compoff = CompOffRequest.objects.create(employee=cls.member, from_date=date(2026, 6, 1), to_date=date(2026, 6, 1), reason="Weekend work")

    def login(self, user):
        self.client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")

    def verify(self):
        self.login(self.verifier.user)
        return self.client.post(reverse("compoff-verify", args=[self.compoff.pk]), {"decision": "verify", "remark": "Checked work log"})

    def test_unverified_comp_off_blocks_single_and_bulk_and_rejection(self):
        self.login(self.admin)
        self.assertEqual(self.client.post(reverse("approve_compoff", args=[self.compoff.pk])).status_code, 400)
        self.assertEqual(self.client.post(reverse("reject_compoff", args=[self.compoff.pk]), {"remark": "No"}).status_code, 400)
        response = self.client.post(reverse("bulk_approve_compoff"), {"ids": [self.compoff.pk]})
        self.assertEqual(response.json()["approved"], [])
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.status, "Pending")

    def test_verification_then_half_day_approval_records_actors_and_notes(self):
        self.assertEqual(self.verify().status_code, 302)
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.status, "Pending")
        self.assertEqual(self.compoff.verified_by, self.verifier.user)
        self.login(self.lead.user)
        response = self.client.post(reverse("request-decide", args=["comp-off", self.compoff.pk]), {"decision": "approve", "half_day": "true", "remark": "Half day credited"})
        self.assertEqual(response.status_code, 302)
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.status, "Approved")
        self.assertEqual(str(self.compoff.count), "0.50")
        self.assertEqual(self.compoff.decided_by, self.lead.user)
        self.assertEqual(self.compoff.decision_note, "Half day credited")
        self.assertEqual(self.client.post(reverse("approve_compoff", args=[self.compoff.pk])).status_code, 400)

    def test_verified_request_can_be_rejected_with_remark(self):
        self.verify()
        self.login(self.lead.user)
        self.client.post(reverse("request-decide", args=["comp-off", self.compoff.pk]), {"decision": "reject", "remark": "Not eligible"})
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.status, "Rejected")
        self.assertEqual(self.compoff.rejection_reason, "Not eligible")

    def test_verifier_does_not_gain_final_approval_permission(self):
        self.verify()
        self.assertEqual(self.client.post(reverse("request-decide", args=["comp-off", self.compoff.pk]), {"decision": "approve"}).status_code, 403)

    def test_unauthorized_and_self_verification_denied(self):
        self.login(self.outsider.user)
        self.assertEqual(self.client.post(reverse("compoff-verify", args=[self.compoff.pk]), {"decision": "verify"}).status_code, 404)
        self.department.compoff_verifier = self.member
        self.department.save()
        self.login(self.member.user)
        self.assertEqual(self.client.post(reverse("compoff-verify", args=[self.compoff.pk]), {"decision": "verify"}).status_code, 404)

    def test_return_requires_note_and_does_not_unlock_approval(self):
        self.login(self.verifier.user)
        url = reverse("compoff-verify", args=[self.compoff.pk])
        self.client.post(url, {"decision": "return"})
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.verification_status, "pending")
        self.client.post(url, {"decision": "return", "remark": "Provide work log"})
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.verification_status, "returned")
        self.login(self.admin)
        self.assertEqual(self.client.post(reverse("approve_compoff", args=[self.compoff.pk])).status_code, 400)

    def test_reassigned_verifier_loses_access(self):
        self.department.compoff_verifier = self.outsider
        self.department.save()
        self.login(self.verifier.user)
        self.assertEqual(self.client.post(reverse("compoff-verify", args=[self.compoff.pk]), {"decision": "verify"}).status_code, 404)

    def test_verification_page_scoped_and_dashboard_card_shown(self):
        CompOffRequest.objects.create(employee=self.outsider, from_date=date(2026, 6, 1), to_date=date(2026, 6, 1), reason="Private outsider request")
        self.login(self.verifier.user)
        response = self.client.get(reverse("compoff-verification"))
        self.assertContains(response, "Verify work")
        self.assertNotContains(response, "Private outsider request")
        self.assertContains(self.client.get(reverse("employee-dashboard")), "View pending verification")

    def test_approval_page_uses_history_and_correct_actions(self):
        self.login(self.lead.user)
        response = self.client.get(reverse("my-approvals-kind", args=["comp-off"]))
        self.assertTemplateUsed(response, "employee/request_history.html")
        self.assertContains(response, "Awaiting department verification")
        self.assertNotContains(response, 'value="approve"')
        self.verify()
        self.login(self.lead.user)
        self.assertContains(self.client.get(reverse("my-approvals-kind", args=["comp-off"])), 'value="approve"')

    def test_hr_can_view_all_request_types_without_approval_authority(self):
        hr = User.objects.create_user("workflow_hr", password="pass")
        hr.groups.add(Group.objects.get(name="HR"))
        LeaveApplication.objects.create(
            employee=self.outsider,
            start_date=date(2026, 6, 2),
            end_date=date(2026, 6, 2),
            reason="Company-wide HR visibility",
        )
        self.login(hr)
        response = self.client.get(reverse("my-approvals-kind", args=["leave"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Company-wide HR visibility")
        self.assertTrue(response.context["can_view_all"])
        self.assertNotContains(response, 'value="approve"')

    def test_export_all_types_statuses_and_scope_with_safe_cells(self):
        for status in ("Pending", "Approved", "Rejected"):
            LeaveApplication.objects.create(employee=self.member, start_date=date(2026, 6, 1), end_date=date(2026, 6, 1), status=status, reason="=unsafe")
        LeaveApplication.objects.create(employee=self.outsider, start_date=date(2026, 6, 1), end_date=date(2026, 6, 1), reason="Not accessible")
        self.login(self.lead.user)
        response = self.client.get(reverse("my-approvals"), {"export": "all"})
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 5)
        self.assertEqual({row[12] for row in rows[1:]}, {"Pending", "Approved", "Rejected"})
        self.assertIn("'=unsafe", response.content.decode())
        self.assertNotIn("Not accessible", response.content.decode())

    def test_export_is_not_limited_to_page(self):
        for _ in range(22):
            LeaveApplication.objects.create(employee=self.member, start_date=date(2026, 6, 1), end_date=date(2026, 6, 1))
        self.login(self.lead.user)
        response = self.client.get(reverse("my-approvals"), {"export": "filtered", "month": "2026-06"})
        self.assertEqual(len(list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))), 23)

    def test_department_verifier_can_be_assigned(self):
        self.login(self.admin)
        self.client.post(reverse("department-edit", args=[self.department.pk]), {"name": "Sales", "reporting_person": self.lead.pk, "manager": self.lead.pk, "compoff_verifier": self.outsider.pk})
        self.department.refresh_from_db()
        self.assertEqual(self.department.compoff_verifier_id, self.outsider.pk)

    def test_get_cannot_approve_or_verify(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse("approve_compoff", args=[self.compoff.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse("compoff-verify", args=[self.compoff.pk])).status_code, 405)

    def test_changing_verified_work_requires_verification_again(self):
        self.verify()
        self.compoff.refresh_from_db()
        self.compoff.reason = "Changed work details"
        self.compoff.save(update_fields=["reason"])
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.verification_status, "pending")
        self.assertIsNone(self.compoff.verified_at)
        self.login(self.admin)
        self.assertEqual(self.client.post(reverse("approve_compoff", args=[self.compoff.pk])).status_code, 400)

    def test_employee_can_submit_clarification_with_multiple_files(self):
        self.login(self.verifier.user)
        self.client.post(reverse("compoff-verify", args=[self.compoff.pk]), {"decision": "return", "remark": "Attach the work log"})
        self.login(self.member.user)
        response = self.client.post(reverse("submit-compoff-clarification", args=[self.compoff.pk]), {
            "clarification_note": "The work was completed for the weekend release.",
            "attachments": [
                SimpleUploadedFile("work-log.pdf", b"pdf contents", content_type="application/pdf"),
                SimpleUploadedFile("manager-note.txt", b"approved", content_type="text/plain"),
            ],
        })
        self.assertEqual(response.status_code, 200)
        self.compoff.refresh_from_db()
        self.assertEqual(self.compoff.verification_status, "pending")
        self.assertEqual(self.compoff.clarification_note, "The work was completed for the weekend release.")
        self.assertEqual(self.compoff.attachments.filter(kind="clarification").count(), 2)

    def test_employee_can_raise_compoff_with_multiple_files(self):
        self.login(self.member.user)
        response = self.client.post(reverse("submit_comp_off_request"), {
            "employee_id": self.member.pk, "from_date": "2026-06-10", "to_date": "2026-06-10",
            "start_time": "09:00", "end_time": "18:00", "reason": "Release support",
            "attachments": [
                SimpleUploadedFile("roster.pdf", b"roster", content_type="application/pdf"),
                SimpleUploadedFile("approval.txt", b"approved", content_type="text/plain"),
            ],
        })
        self.assertEqual(response.status_code, 200)
        created = CompOffRequest.objects.filter(employee=self.member, reason="Release support").get()
        self.assertEqual(created.attachments.count(), 2)
