from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from notifications.models import Notification


class ChatNotificationVisibilityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='notification-user@example.com',
            password='test-password',
            full_name='Notification User',
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_chat_notifications_are_excluded_from_bell_and_unread_count(self):
        chat_notification = Notification.objects.create(
            recipient=self.user,
            title='New chat message',
            message='Open chat to read it.',
            notification_type='CHAT_MESSAGE',
        )
        visible_notification = Notification.objects.create(
            recipient=self.user,
            title='Course update',
            message='A course was updated.',
            notification_type='SYSTEM_ALERT',
        )

        response = self.client.get('/api/notifications/')
        unread_count = self.client.get('/api/notifications/unread-count/')

        self.assertEqual(response.status_code, 200)
        notifications = (
            response.data['results']
            if isinstance(response.data, dict)
            else response.data
        )
        self.assertEqual([item['id'] for item in notifications], [visible_notification.id])
        self.assertEqual(unread_count.data['unread_count'], 1)
        chat_notification.refresh_from_db()
        self.assertFalse(chat_notification.is_read)
