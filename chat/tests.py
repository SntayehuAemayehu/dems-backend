from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import User
from chat.models import ChatRoom, ChatRoomUserState, Message, UserStatus
from chat.views import (
    AllUsersStatusView,
    ChatRoomDetailView,
    ChatRoomListView,
    ClearChatHistoryView,
    GetOrCreatePrivateRoomView,
    MessageListView,
    UserStatusView,
)
from notifications.models import Notification


class ChatExperienceTests(TestCase):
    def setUp(self):
        self.sender = User.objects.create_user(
            email='sender@example.com',
            password='test-password',
            full_name='Temesgen Minwyelet',
        )
        self.recipient = User.objects.create_user(
            email='recipient@example.com',
            password='test-password',
            full_name='Desti',
        )
        self.factory = APIRequestFactory()

    def test_private_room_does_not_store_a_combined_participant_title(self):
        request = self.factory.post(
            '/chat/private-room/',
            {'user_id': self.recipient.id},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = GetOrCreatePrivateRoomView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['name'])
        self.assertEqual(
            [participant['full_name'] for participant in response.data['participants_info']],
            ['Temesgen Minwyelet', 'Desti'],
        )

    def test_all_user_status_includes_typing_room(self):
        room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        UserStatus.objects.create(
            user=self.recipient,
            status='ONLINE',
            is_typing=True,
            typing_room=room,
            last_seen=timezone.now(),
        )
        request = self.factory.get('/chat/status/all/')
        force_authenticate(request, user=self.sender)

        response = AllUsersStatusView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        recipient_status = next(item for item in response.data if item['id'] == self.recipient.id)
        self.assertTrue(recipient_status['is_typing'])
        self.assertEqual(recipient_status['status'], 'ONLINE')
        self.assertEqual(recipient_status['typing_room'], room.id)

    def test_stale_online_status_is_reported_as_offline_with_recent_last_seen(self):
        UserStatus.objects.create(
            user=self.recipient,
            status='ONLINE',
            last_seen=timezone.now() - timedelta(minutes=2),
        )
        request = self.factory.get('/chat/status/all/')
        force_authenticate(request, user=self.sender)

        response = AllUsersStatusView.as_view()(request)

        recipient_status = next(item for item in response.data if item['id'] == self.recipient.id)
        self.assertEqual(recipient_status['status'], 'OFFLINE')
        self.assertIsNotNone(recipient_status['last_seen'])

    def test_presence_toggle_updates_online_and_offline_state(self):
        online_request = self.factory.post('/chat/status/', {'status': 'ONLINE'}, format='json')
        force_authenticate(online_request, user=self.sender)

        online_response = UserStatusView.as_view()(online_request)

        self.assertEqual(online_response.status_code, 200)
        self.assertEqual(online_response.data['status'], 'ONLINE')
        self.assertIsNotNone(online_response.data['last_seen'])

        offline_request = self.factory.post('/chat/status/', {'status': 'OFFLINE'}, format='json')
        force_authenticate(offline_request, user=self.sender)

        offline_response = UserStatusView.as_view()(offline_request)

        self.assertEqual(offline_response.status_code, 200)
        self.assertEqual(offline_response.data['status'], 'OFFLINE')

    def test_clearing_history_only_hides_messages_for_requesting_user(self):
        room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        Message.objects.create(room=room, sender=self.sender, content='Old history')
        request = self.factory.post(f'/chat/rooms/{room.id}/clear/')
        force_authenticate(request, user=self.sender)

        response = ClearChatHistoryView.as_view()(request, room_id=room.id)

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(ChatRoomUserState.objects.get(room=room, user=self.sender).cleared_at)
        own_request = self.factory.get(f'/chat/rooms/{room.id}/messages/')
        force_authenticate(own_request, user=self.sender)
        own_response = MessageListView.as_view()(own_request, room_id=room.id)
        other_request = self.factory.get(f'/chat/rooms/{room.id}/messages/')
        force_authenticate(other_request, user=self.recipient)
        other_response = MessageListView.as_view()(other_request, room_id=room.id)

        own_messages = own_response.data.get('results', own_response.data)
        other_messages = other_response.data.get('results', other_response.data)
        self.assertEqual(len(own_messages), 0)
        self.assertEqual(len(other_messages), 1)

    def test_deleting_chat_hides_it_only_for_the_requesting_user(self):
        room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        request = self.factory.delete(f'/chat/rooms/{room.id}/')
        force_authenticate(request, user=self.sender)

        response = ChatRoomDetailView.as_view()(request, pk=room.id)

        self.assertEqual(response.status_code, 200)
        room.refresh_from_db()
        self.assertTrue(room.is_active)
        sender_state = ChatRoomUserState.objects.get(room=room, user=self.sender)
        self.assertTrue(sender_state.is_hidden)
        self.assertIsNotNone(sender_state.cleared_at)
        self.assertFalse(ChatRoomUserState.objects.filter(room=room, user=self.recipient).exists())
        sender_list_request = self.factory.get('/chat/rooms/')
        force_authenticate(sender_list_request, user=self.sender)
        sender_rooms = ChatRoomListView.as_view()(sender_list_request)
        recipient_list_request = self.factory.get('/chat/rooms/')
        force_authenticate(recipient_list_request, user=self.recipient)
        recipient_rooms = ChatRoomListView.as_view()(recipient_list_request)
        sender_results = sender_rooms.data.get('results', sender_rooms.data)
        recipient_results = recipient_rooms.data.get('results', recipient_rooms.data)
        self.assertEqual(len(sender_results), 0)
        self.assertEqual([item['id'] for item in recipient_results], [room.id])

    def test_incoming_message_restores_a_deleted_chat_for_the_recipient(self):
        room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        ChatRoomUserState.objects.create(room=room, user=self.recipient, is_hidden=True)
        request = self.factory.post(
            f'/chat/rooms/{room.id}/messages/',
            {'content': 'This starts the chat again.'},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = MessageListView.as_view()(request, room_id=room.id)

        self.assertEqual(response.status_code, 201)
        self.assertFalse(ChatRoomUserState.objects.get(room=room, user=self.recipient).is_hidden)

    def test_sending_a_chat_message_does_not_create_a_bell_notification(self):
        room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        request = self.factory.post(
            f'/chat/rooms/{room.id}/messages/',
            {'content': 'This stays in chat.'},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = MessageListView.as_view()(request, room_id=room.id)

        self.assertEqual(response.status_code, 201)
        self.assertFalse(Notification.objects.filter(recipient=self.recipient).exists())
