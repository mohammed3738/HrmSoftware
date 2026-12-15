"""
Tests for the Super Admin password reset (website/views_admin_password.py):
setting any login's password from inside the app, for when the emailed
Forgot Password link never arrives.

This is the one screen in the application that hands out a working
credential, so most of what is pinned here is what it must *refuse* to do.

Run with: python manage.py test website.tests.test_admin_password_reset
"""
from datetime import date

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase
from django.urls import reverse

from website.models import AuditLog, Company, Employee
from website.views_admin_password import generate_password


def make_employee(company, code, first_name="Reset", **kwargs):
    """An employee with an auto-provisioned login (password Temp@123, via the
    sync_user signal), which is the state this page exists to rescue.

    That same signal sets force_password_change back to True after creation,
    whatever is passed here, so a test that needs it off has to clear it
    afterwards.
    """
    return Employee.objects.create(
        company=company, salutation="Mr", first_name=first_name, last_name="Target",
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


class AdminPasswordResetTest(TestCase):
    URL = None  # set in setUp, once reverse() is safe to call

    def setUp(self):
        self.URL = reverse("admin-password-reset")
        self.company = Company.objects.create(short_name="APR", name="Password Reset Co")

        self.super_admin = User.objects.create_user(username="apr_super", password="pass12345")
        self.super_admin.groups.add(Group.objects.get(name="Super Admin"))

        self.target = make_employee(self.company, "APR001")
        self.target_user = self.target.user

        self.client = Client()
        self.client.force_login(self.super_admin, backend="django.contrib.auth.backends.ModelBackend")

    def reset(self, **extra):
        """POST a reset for self.target_user, with sensible defaults."""
        data = {"account": self.target_user.pk, "mode": "manual",
                "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99"}
        data.update(extra)
        return self.client.post(self.URL, data, follow=True)

    # ── the thing actually working ───────────────────────────────────────

    def test_the_new_password_works_and_the_old_one_stops(self):
        self.reset()
        self.target_user.refresh_from_db()
        self.assertTrue(self.target_user.check_password("Str0ng!Phrase99"))
        self.assertFalse(self.target_user.check_password("Temp@123"))

    def test_the_password_is_shown_once_and_only_once(self):
        # The administrator has to be able to read it out; a refresh must not
        # leave it on screen, which is why the view pops it from the session.
        first = self.reset()
        self.assertContains(first, "Str0ng!Phrase99")
        again = self.client.get(self.URL)
        self.assertNotContains(again, "Str0ng!Phrase99")

    def test_a_generated_password_is_shown_and_works(self):
        response = self.client.post(
            self.URL, {"account": self.target_user.pk, "mode": "generate"}, follow=True,
        )
        shown = response.context["result"]["password"]
        self.target_user.refresh_from_db()
        self.assertTrue(self.target_user.check_password(shown))

    def test_generated_passwords_satisfy_the_configured_validators(self):
        from django.contrib.auth.password_validation import validate_password
        # Built one character per class then shuffled, so it cannot come out
        # all-digits; this pins that rather than trusting the odds.
        for _ in range(50):
            validate_password(generate_password())

    def test_the_employee_must_replace_the_password_at_next_sign_in(self):
        self.reset()
        self.target.refresh_from_db()
        self.assertTrue(self.target.force_password_change)

    def test_the_forced_change_can_be_turned_off(self):
        # Unticking the box sends only the hidden "off" partner field.
        self.reset(require_change="off")
        self.target.refresh_from_db()
        self.assertFalse(self.target.force_password_change)

    def test_a_login_with_no_employee_record_can_be_reset(self):
        # The setup account and service logins have no Employee row, and are
        # the ones with no HR record to mail a reset link to.
        orphan = User.objects.create_user(username="apr_orphan", password="pass12345")
        self.client.post(self.URL, {
            "account": orphan.pk, "mode": "manual",
            "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99",
        })
        orphan.refresh_from_db()
        self.assertTrue(orphan.check_password("Str0ng!Phrase99"))

    # ── what it must refuse ──────────────────────────────────────────────

    def test_only_super_admin_reaches_the_page(self):
        # Setting a password is taking over the account, so this is a plain
        # group check and not a permission the matrix can grant -- Admin and
        # HR are deliberately refused even though they manage logins.
        for role in ("Admin", "HR", "Payroll Officer", "HOD", "Employee"):
            with self.subTest(role=role):
                user = User.objects.create_user(username=f"apr_{role}", password="pass12345")
                user.groups.add(Group.objects.get(name=role))
                client = Client()
                client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
                self.assertEqual(client.get(self.URL).status_code, 403)

    def test_a_role_that_cannot_see_the_page_cannot_post_to_it_either(self):
        hr = User.objects.create_user(username="apr_hr_post", password="pass12345")
        hr.groups.add(Group.objects.get(name="HR"))
        client = Client()
        client.force_login(hr, backend="django.contrib.auth.backends.ModelBackend")
        response = client.post(self.URL, {
            "account": self.target_user.pk, "mode": "manual",
            "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99",
        })
        self.assertEqual(response.status_code, 403)
        self.target_user.refresh_from_db()
        self.assertTrue(self.target_user.check_password("Temp@123"))

    def test_a_signed_out_visitor_is_sent_to_the_login_page(self):
        response = Client().get(self.URL)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_a_weak_password_is_refused_and_changes_nothing(self):
        response = self.reset(new_password1="12345678", new_password2="12345678")
        self.target_user.refresh_from_db()
        self.assertTrue(self.target_user.check_password("Temp@123"))
        self.assertContains(response, "entirely numeric")

    def test_a_mistyped_confirmation_is_refused_and_changes_nothing(self):
        response = self.reset(new_password2="Str0ng!Phrase98")
        self.target_user.refresh_from_db()
        self.assertTrue(self.target_user.check_password("Temp@123"))
        self.assertContains(response, "do not match")

    def test_a_super_admin_cannot_reset_a_django_superuser(self):
        # Those accounts bypass every group check in the app and reach
        # /admin/, so the Super Admin group must not be a route into one.
        root = User.objects.create_superuser(username="apr_root", password="pass12345", email="")
        response = self.client.post(self.URL, {
            "account": root.pk, "mode": "manual",
            "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99",
        }, follow=True)
        root.refresh_from_db()
        self.assertTrue(root.check_password("pass12345"))
        self.assertContains(response, "Only another superuser can reset it")

    def test_a_real_superuser_may_reset_another_superuser(self):
        root = User.objects.create_superuser(username="apr_root2", password="pass12345", email="")
        other = User.objects.create_superuser(username="apr_root3", password="pass12345", email="")
        client = Client()
        client.force_login(root, backend="django.contrib.auth.backends.ModelBackend")
        client.post(self.URL, {
            "account": other.pk, "mode": "manual",
            "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99",
        })
        other.refresh_from_db()
        self.assertTrue(other.check_password("Str0ng!Phrase99"))

    def test_a_mistyped_account_id_is_a_404_not_a_server_error(self):
        self.assertEqual(self.client.get(self.URL + "?account=abc").status_code, 200)
        self.assertEqual(self.client.post(self.URL, {"account": "abc", "mode": "generate"}).status_code, 404)

    # ── sessions ─────────────────────────────────────────────────────────

    def test_the_reset_signs_the_account_out_everywhere_else(self):
        # If the reason for the reset is that somebody else has been using the
        # account, the reset has to end that. Django rotates the session auth
        # hash on a password change, which does it -- pinned so a later change
        # to how the password is saved cannot quietly stop it.
        theirs = Client()
        theirs.force_login(self.target_user, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(theirs.get(reverse("change-password")).status_code, 200)
        self.reset()
        self.assertEqual(theirs.get(reverse("change-password")).status_code, 302)

    def test_resetting_your_own_password_does_not_sign_you_out(self):
        response = self.client.post(self.URL, {
            "account": self.super_admin.pk, "mode": "manual",
            "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        # Still authenticated on the page that was just rendered.
        self.assertTrue(response.context["user"].is_authenticated)
        self.assertEqual(self.client.get(self.URL).status_code, 200)

    # ── audit trail ──────────────────────────────────────────────────────

    def test_the_reset_is_audited_without_recording_the_password(self):
        # Audit rows are readable by Admin and HR, so the row says a reset
        # happened and by whom -- never what the password was.
        self.reset()
        row = AuditLog.objects.get(action=AuditLog.Action.USER_PASSWORD_RESET)
        self.assertEqual(row.actor, self.super_admin)
        self.assertEqual(row.employee, self.target)
        self.assertIn(self.target_user.username, row.summary)
        self.assertNotIn("Str0ng!Phrase99", row.summary)
        self.assertNotIn("Str0ng!Phrase99", str(row.changes))

    def test_a_refused_reset_is_not_audited(self):
        self.reset(new_password1="12345678", new_password2="12345678")
        self.assertFalse(AuditLog.objects.filter(action=AuditLog.Action.USER_PASSWORD_RESET).exists())

    # ── finding the account ──────────────────────────────────────────────

    def test_accounts_can_be_found_by_code_name_or_username(self):
        make_employee(self.company, "APR002", first_name="Unrelated")
        for term in ("APR001", "Reset", "apr001"):
            with self.subTest(term=term):
                listed = self.client.get(self.URL, {"q": term}).context["accounts"]
                self.assertIn(self.target_user, listed)
                self.assertEqual(len(listed), 1)

    def test_choosing_an_account_shows_whose_password_is_being_replaced(self):
        response = self.client.get(self.URL, {"account": self.target_user.pk})
        self.assertEqual(response.context["selected"], self.target_user)
        self.assertContains(response, self.target.employee_code)

    def test_the_page_is_linked_in_the_navigation_for_super_admin_only(self):
        # A reset tool nobody can find is a reset tool nobody uses, and this
        # is the only entry point -- there is no link from the employee's own
        # record. Checked against navigation() directly rather than by
        # scraping the rendered header, so the assertion names the route.
        from django.test import RequestFactory

        from website.navigation import navigation

        def routes_for(user):
            request = RequestFactory().get("/")
            request.user = user
            sections = navigation(request)["sections"]
            return {entry["route"] for group in sections for entry in group["pages"]}

        self.assertIn("admin-password-reset", routes_for(self.super_admin))

        admin = User.objects.create_user(username="apr_nav_admin", password="pass12345")
        admin.groups.add(Group.objects.get(name="Admin"))
        self.assertNotIn("admin-password-reset", routes_for(admin))

    def test_a_ticked_checkbox_arrives_as_both_values_and_still_means_on(self):
        # What a browser actually posts: the hidden "off" partner field AND
        # the ticked box's "on". QueryDict.get() takes the last, so the order
        # in the template matters -- pinned here because the tests above post
        # one value at a time and would not catch it being reversed.
        self.client.post(self.URL, {
            "account": self.target_user.pk, "mode": "manual",
            "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99",
            "require_change": ["off", "on"],
        })
        self.target.refresh_from_db()
        self.assertTrue(self.target.force_password_change)

    def test_resetting_your_own_password_does_not_then_demand_another_one(self):
        # force_password_change exists so an administrator stops knowing a
        # working password. Resetting your own, you are the one who chose it,
        # so being bounced to Change Password on the next request would just
        # ask you to pick a second password for no reason.
        # force_password_change is set back to True by the sync_user signal on
        # creation, so it has to be cleared explicitly -- left on, the account
        # cannot reach this page at all (see the test below).
        mine = make_employee(self.company, "APR009", first_name="Selfie")
        mine.user = self.super_admin
        mine.force_password_change = False
        mine.save(update_fields=["user", "force_password_change"])

        response = self.client.post(self.URL, {
            "account": self.super_admin.pk, "mode": "manual",
            "new_password1": "Str0ng!Phrase99", "new_password2": "Str0ng!Phrase99",
            "require_change": ["off", "on"],
        }, follow=True)

        mine.refresh_from_db()
        self.assertFalse(mine.force_password_change)
        self.assertTrue(response.context["result"]["is_self"])
        # And they can still reach an ordinary page rather than being redirected.
        self.assertEqual(self.client.get(self.URL).status_code, 200)

    def test_a_super_admin_on_a_temporary_password_cannot_use_this_page(self):
        # ForcePasswordChangeMiddleware redirects every request from an account
        # that still holds the shared temporary password, this page included,
        # so Change Password stays the only way off it. Pinned because the
        # self-reset branch would otherwise look like a way around that.
        mine = make_employee(self.company, "APR010", first_name="Temp")
        mine.user = self.super_admin
        mine.force_password_change = True
        mine.save(update_fields=["user", "force_password_change"])
        response = self.client.get(self.URL)
        self.assertRedirects(response, reverse("change-password"))
