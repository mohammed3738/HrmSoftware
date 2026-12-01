"""
Salary slip self-service list and the combined multi-month statement.

Run with: python manage.py test website.tests.test_salary_slips
"""
from datetime import date
from decimal import Decimal
from io import BytesIO

from pypdf import PdfReader

from django.contrib.auth.models import User, Group
from django.test import TestCase, Client
from django.urls import reverse

from website.models import Company, Employee, PayrollRun, PayrollRecord


class SalarySlipsTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            short_name="SS", name="Slip Co", phone="1", email="ss@test.com", address="Addr",
        )
        self.self_user = User.objects.create_user(username="ss_self", password="pass12345")
        self.self_user.groups.add(Group.objects.get(name="Employee"))
        self.me = self._employee("SS001", "Self", user=self.self_user)
        self.other = self._employee("SS002", "Other")

        self.officer = User.objects.create_user(username="ss_payroll", password="pass12345")
        self.officer.groups.add(Group.objects.get(name="Payroll Officer"))
        self.hr = User.objects.create_user(username="ss_hr", password="pass12345")
        self.hr.groups.add(Group.objects.get(name="HR"))

        self.jan = self._record(self.me, date(2026, 1, 1), net=20000)
        self.feb = self._record(self.me, date(2026, 2, 1), net=21000)
        self.mar = self._record(self.me, date(2026, 3, 1), net=22000)
        self.apr_draft = self._record(self.me, date(2026, 4, 1), net=23000, finalized=False)
        self.other_jan = self._record(self.other, date(2026, 1, 1), net=50000)

    def _employee(self, code, first_name, user=None):
        return Employee.objects.create(
            company=self.company, user=user, salutation="Mr", first_name=first_name, last_name="Doe",
            father_name="Father", gender="Male", blood_group="O+", date_of_birth=date(1990, 1, 1),
            place_of_birth="City", personal_email=f"{code}@test.com", present_address="Addr",
            permanent_address="Addr", personal_mobile="1234567890", employee_code=code,
            designation="Dev", department="IT", date_of_joining=date(2020, 1, 1), location="City",
            pan_no="ABCDE1234F", aadhar_no="123456789012", name_as_per_bank=first_name,
            salary_account_number="1234567890", ifsc_code="TEST0001234",
            emergency_contact_name1="Jane", emergency_contact_relation1="Spouse",
            emergency_contact_mobile1="0987654321", status="Active", force_password_change=False,
        )

    def _record(self, employee, month, net, finalized=True):
        run = PayrollRun.objects.create(
            company=self.company, month=month, start_date=month, end_date=month.replace(day=28),
            status=PayrollRun.STATUS_FINALIZED if finalized else PayrollRun.STATUS_DRAFT,
        )
        return PayrollRecord.objects.create(
            payroll=run, employee=employee, employee_code=employee.employee_code,
            employee_name=f"{employee.first_name} Doe", total_days=28, leave_without_pay=Decimal("1"),
            basic_processed=Decimal(net), gross_processed=Decimal(net + 200),
            professional_tax=Decimal(200), total_deductions=Decimal(200), net_salary=Decimal(net),
        )

    def _client(self, user):
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        return client

    # ── list ────────────────────────────────────────────────────────────
    def test_employee_list_shows_only_own_finalized_slips(self):
        resp = self._client(self.self_user).get(reverse("salary-slips"))
        self.assertEqual(resp.status_code, 200)
        ids = {r.id for r in resp.context["records"]}
        self.assertEqual(ids, {self.jan.id, self.feb.id, self.mar.id})

    def test_employee_cannot_list_someone_else_by_query_param(self):
        resp = self._client(self.self_user).get(reverse("salary-slips"), {"employee": self.other.id})
        self.assertEqual(resp.context["employee"], self.me)

    def test_month_detail_uses_only_visible_records(self):
        client = self._client(self.self_user)
        response = client.get(reverse("salary-slips"), {"slip": self.jan.pk})
        self.assertEqual(response.context["selected"], self.jan)
        self.assertEqual(response.context["overview"]["net"], "20,000")
        for excluded in (self.other_jan, self.apr_draft):
            response = client.get(reverse("salary-slips"), {"slip": excluded.pk})
            self.assertEqual(response.context["selected"], self.mar)

    def test_year_filter(self):
        resp = self._client(self.self_user).get(reverse("salary-slips"), {"year": "2025"})
        self.assertEqual(list(resp.context["records"]), [])
        self.assertEqual(resp.context["years"], [2026])

    def test_payroll_officer_can_list_any_employee_including_drafts(self):
        resp = self._client(self.officer).get(reverse("salary-slips"), {"employee": self.me.id})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(self.apr_draft.id, {r.id for r in resp.context["records"]})

    def test_hr_without_employee_profile_is_denied(self):
        resp = self._client(self.hr).get(reverse("salary-slips"))
        self.assertEqual(resp.status_code, 403)

    # ── combined statement ──────────────────────────────────────────────
    def _statement(self, user, records, **extra):
        return self._client(user).get(
            reverse("salary-slip-statement"), {"ids": [r.id for r in records], **extra},
        )

    def test_employee_combined_statement_lists_each_month_and_totals(self):
        resp = self._statement(self.self_user, [self.mar, self.jan, self.feb])
        self.assertEqual(resp.status_code, 200)
        months = [cells[0]["value"] for cells in resp.context["rows"]]
        self.assertEqual(months, ["Jan-26", "Feb-26", "Mar-26"])
        self.assertEqual(resp.context["net_total"], "63,000")
        self.assertEqual(resp.context["period_label"], "Jan-26 to Mar-26")

    def test_combined_statement_pdf(self):
        resp = self._statement(self.self_user, [self.jan, self.feb, self.mar], format="pdf")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF"))

    def test_printed_draft_slip_identifies_its_status(self):
        response = self._client(self.officer).get(
            reverse("salary-slip", args=[self.apr_draft.pk]), {"format": "pdf"},
        )
        pages = PdfReader(BytesIO(response.content)).pages
        self.assertEqual(len(pages), 1)
        self.assertIn("SALARY SLIP (Draft)", pages[0].extract_text())
        self.assertIn("23,000", pages[0].extract_text())

    def test_a_fully_populated_slip_still_prints_on_one_page(self):
        """The slip is padded to a fixed body height and ends with a
        signature note, so its total height is near A4's. A slip with every
        earning and deduction filled in (and the longest labels wrapping)
        used to push that note onto a second, otherwise blank page."""
        self.company.name = "Zaco Advanced Manufacturing And Engineering Industries Private Limited"
        self.company.address = ("Plot 42 & 43, Survey No. 118/2, Industrial Development Area, "
                                "Phase II, Jeedimetla, Hyderabad, Telangana 500055, India")
        self.company.save()
        record = self._record(self.me, date(2026, 5, 1), net=90000)
        for field in ("basic", "hra", "stat_bonus", "sp_allowance", "allowance1", "allowance2"):
            setattr(record, field + "_pm", Decimal("25000"))
            setattr(record, field + "_processed", Decimal("24000"))
        for field in ("pf_employee", "esic_employee", "professional_tax", "tds",
                      "advance", "other_deductions"):
            setattr(record, field, Decimal("1800"))
        record.save()

        response = self._client(self.officer).get(
            reverse("salary-slip", args=[record.pk]), {"format": "pdf"},
        )
        pages = PdfReader(BytesIO(response.content)).pages
        self.assertEqual(len(pages), 1)
        text = pages[0].extract_text()
        # "Employee Provident Fund" is the label that wraps to a second line
        # in its column, which is what made the slip overflow; the extracted
        # text carries that line break, so match the first line of it.
        self.assertIn("Employee Provident", text)
        self.assertIn("Other Deductions", text)
        self.assertIn("Allowance 2", text)
        self.assertIn("requires no signature", text)

    def test_long_statement_repeats_column_headings_on_continuation_pages(self):
        records = [
            self._record(self.me, date(2018 + i // 12, i % 12 + 1, 1), net=20000)
            for i in range(60)
        ]
        response = self._statement(self.self_user, records, format="pdf")
        pages = PdfReader(BytesIO(response.content)).pages
        self.assertGreater(len(pages), 1)
        text_pages = [page.extract_text() for page in pages]
        for text in text_pages:
            if "20,000" in text:
                self.assertIn("Net Pay", text)
                self.assertIn("Month", text)
        text = "".join(text_pages)
        for record in records:
            self.assertIn(record.payroll.month.strftime("%b-%y"), text)
        self.assertIn("1200000", text_pages[-1].replace(",", ""))

    def test_employee_cannot_include_draft_month(self):
        resp = self._statement(self.self_user, [self.jan, self.apr_draft])
        self.assertEqual(resp.status_code, 404)

    def test_employee_cannot_combine_someone_elses_slips(self):
        resp = self._statement(self.self_user, [self.other_jan])
        self.assertEqual(resp.status_code, 403)

    def test_cannot_mix_employees_in_one_statement(self):
        resp = self._statement(self.officer, [self.jan, self.other_jan])
        self.assertEqual(resp.status_code, 400)

    def test_requires_at_least_one_month(self):
        resp = self._client(self.self_user).get(reverse("salary-slip-statement"))
        self.assertEqual(resp.status_code, 400)

    # ── only components with a value ───────────────────────────────────
    def test_slip_shows_only_components_with_a_value(self):
        resp = self._client(self.self_user).get(reverse("salary-slip", args=[self.jan.id]))
        self.assertEqual(resp.status_code, 200)
        earnings = [r["earning"] for r in resp.context["rows"] if r["earning"]]
        deductions = [r["deduction"] for r in resp.context["rows"] if r["deduction"]]
        self.assertEqual(earnings, ["Basic Salary"])
        self.assertEqual(deductions, ["Professional Tax"])
        for absent in ("H.R.A", "Statutory Bonus", "Employee Provident Fund", "ESIC", "T D S", "Staff Advance"):
            self.assertNotContains(resp, absent)

    def test_statement_drops_columns_empty_in_every_month(self):
        resp = self._statement(self.self_user, [self.jan, self.feb])
        labels = [c["label"] for c in resp.context["columns"]]
        self.assertEqual(labels, ["Month", "Days Paid", "LWP", "Basic", "Gross Payable", "Prof. Tax",
                                  "Total Ded.", "Net Pay"])
        self.assertTrue(all(len(cells) == len(labels) for cells in resp.context["rows"]))
        self.assertEqual(len(resp.context["total_cells"]), len(labels))

    def test_statement_keeps_a_column_used_in_any_month(self):
        PayrollRecord.objects.filter(pk=self.feb.pk).update(hra_processed=Decimal(5000))
        PayrollRecord.objects.filter(pk__in=[self.jan.pk, self.feb.pk]).update(leave_without_pay=0)
        resp = self._statement(self.self_user, [self.jan, self.feb])
        labels = [c["label"] for c in resp.context["columns"]]
        self.assertIn("H.R.A", labels)
        self.assertNotIn("LWP", labels)
