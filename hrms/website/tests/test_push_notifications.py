from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from website.models import PushNotificationPreference, PushSubscription


class BrowserPushTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("push-user", password="pass-12345")
        self.client.login(username="push-user", password="pass-12345")

    def test_service_worker_is_root_scoped_and_public(self):
        response = self.client.get(reverse("service-worker"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/javascript", response["Content-Type"])
        self.assertIn("notificationclick", response.content.decode())

    def test_notification_settings_page_is_available_to_employee(self):
        response = self.client.get(reverse("notification-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Allow HRMS browser notifications")

    def test_preferences_and_subscription_are_owned_by_logged_in_user(self):
        response = self.client.post(
            reverse("save-notification-preferences"),
            data='{"enabled": true, "categories": {"leave": false}}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        preference = PushNotificationPreference.objects.get(user=self.user)
        self.assertTrue(preference.enabled)
        self.assertFalse(preference.categories["leave"])

        response = self.client.post(
            reverse("push-subscription"),
            data='{"endpoint":"https://push.example/subscription/1",'
                 '"keys":{"p256dh":"public-key","auth":"auth-key"}}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        subscription = PushSubscription.objects.get()
        self.assertEqual(subscription.user, self.user)
        self.assertTrue(subscription.is_active)

        response = self.client.delete(
            reverse("push-subscription"),
            data='{"endpoint":"https://push.example/subscription/1"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        subscription.refresh_from_db()
        self.assertFalse(subscription.is_active)
