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

    def test_user_can_delete_only_their_own_notification(self):
        own_notification = Notification.objects.create(
            recipient=self.user,
            title='My notification',
            message='This belongs to me.',
        )
        other_user = User.objects.create_user(
            email='other-notification-user@example.com',
            password='test-password',
            full_name='Other Notification User',
        )
        notification = Notification.objects.create(
            recipient=other_user,
            title='Private notification',
            message='This belongs to another user.',
        )

        own_response = self.client.delete(f'/api/notifications/{own_notification.id}/')
        response = self.client.delete(f'/api/notifications/{notification.id}/')

        self.assertEqual(own_response.status_code, 200)
        self.assertFalse(Notification.objects.filter(id=own_notification.id).exists())
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Notification.objects.filter(id=notification.id).exists())

    def test_mark_all_read_only_updates_requesting_users_visible_notifications(self):
        own_notification = Notification.objects.create(
            recipient=self.user,
            title='My notification',
            message='This should be read.',
        )
        chat_notification = Notification.objects.create(
            recipient=self.user,
            title='Chat message',
            message='This stays managed in chat.',
            notification_type='CHAT_MESSAGE',
        )
        other_user = User.objects.create_user(
            email='other-notification-user@example.com',
            password='test-password',
            full_name='Other Notification User',
        )
        other_notification = Notification.objects.create(
            recipient=other_user,
            title='Other notification',
            message='This belongs to another user.',
        )

        response = self.client.post('/api/notifications/mark-all-read/')

        self.assertEqual(response.status_code, 200)
        own_notification.refresh_from_db()
        chat_notification.refresh_from_db()
        other_notification.refresh_from_db()
        self.assertTrue(own_notification.is_read)
        self.assertIsNotNone(own_notification.read_at)
        self.assertFalse(chat_notification.is_read)
        self.assertFalse(other_notification.is_read)

    def test_clear_all_deletes_visible_notifications_only_for_requesting_user(self):
        own_notification = Notification.objects.create(
            recipient=self.user,
            title='My notification',
            message='This can be cleared.',
        )
        own_chat_notification = Notification.objects.create(
            recipient=self.user,
            title='Chat message',
            message='Chat messages remain managed in chat.',
            notification_type='CHAT_MESSAGE',
        )
        other_user = User.objects.create_user(
            email='other-notification-user@example.com',
            password='test-password',
            full_name='Other Notification User',
        )
        other_notification = Notification.objects.create(
            recipient=other_user,
            title='Other notification',
            message='This belongs to another user.',
        )

        response = self.client.delete('/api/notifications/clear-all/')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Notification.objects.filter(id=own_notification.id).exists())
        self.assertTrue(Notification.objects.filter(id=own_chat_notification.id).exists())
        self.assertTrue(Notification.objects.filter(id=other_notification.id).exists())
