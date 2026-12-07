from datetime import timedelta

from django.test import TestCase, override_settings
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import StudentProfile, User
from chat.models import ChatRoom, ChatRoomUserState, Message, UserStatus
from chat.views import (
    AllUsersStatusView,
    BulkDeleteChatRoomsView,
    CallIceConfigView,
    ChatRoomDetailView,
    ChatRoomListView,
    ClearChatHistoryView,
    GroupChatCreateView,
    GroupParticipantsView,
    GetOrCreatePrivateRoomView,
    LeaveGroupView,
    MessageListView,
    PinMessageView,
    UserStatusView,
)
from notifications.models import Notification
from courses.models import Assignment, Course, Enrollment
from channels.testing import WebsocketCommunicator
from rest_framework_simplejwt.tokens import AccessToken
from dems_backend.asgi import application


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

    def test_clearing_history_for_everyone_deletes_private_chat_messages_for_both_users(self):
        room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        message = Message.objects.create(room=room, sender=self.sender, content='Shared history')
        request = self.factory.post(
            f'/chat/rooms/{room.id}/clear/',
            {'for_everyone': True},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = ClearChatHistoryView.as_view()(request, room_id=room.id)

        self.assertEqual(response.status_code, 200)
        message.refresh_from_db()
        self.assertTrue(message.is_deleted)
        for participant in (self.sender, self.recipient):
            messages_request = self.factory.get(
                f'/chat/rooms/{room.id}/messages/?known_message_ids={message.id}'
            )
            force_authenticate(messages_request, user=participant)
            messages_response = MessageListView.as_view()(messages_request, room_id=room.id)
            messages = messages_response.data.get('results', messages_response.data)
            self.assertEqual(len(messages), 0)
            self.assertEqual(messages_response.data['deleted_message_ids'], [message.id])
        self.assertTrue(room.is_active)

    def test_clearing_group_history_for_everyone_is_rejected(self):
        room = ChatRoom.objects.create(room_type='GROUP', name='Study group', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        Message.objects.create(room=room, sender=self.sender, content='Group history')
        request = self.factory.post(
            f'/chat/rooms/{room.id}/clear/',
            {'for_everyone': True},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = ClearChatHistoryView.as_view()(request, room_id=room.id)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Message.objects.get(room=room).is_deleted)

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

    def test_deleting_private_chat_for_everyone_deactivates_room_and_removes_messages(self):
        room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        message = Message.objects.create(room=room, sender=self.sender, content='Private history')
        request = self.factory.delete(
            f'/chat/rooms/{room.id}/',
            {'for_everyone': True},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = ChatRoomDetailView.as_view()(request, pk=room.id)

        self.assertEqual(response.status_code, 200)
        room.refresh_from_db()
        message.refresh_from_db()
        self.assertFalse(room.is_active)
        self.assertTrue(message.is_deleted)
        self.assertFalse(ChatRoom.objects.filter(
            id=room.id,
            participants=self.sender,
            is_active=True,
        ).exists())
        self.assertFalse(ChatRoom.objects.filter(
            id=room.id,
            participants=self.recipient,
            is_active=True,
        ).exists())
        messages_request = self.factory.get(
            f'/chat/rooms/{room.id}/messages/?known_message_ids={message.id}'
        )
        force_authenticate(messages_request, user=self.recipient)
        messages_response = MessageListView.as_view()(messages_request, room_id=room.id)
        self.assertTrue(messages_response.data['room_deleted'])
        self.assertEqual(messages_response.data['deleted_message_ids'], [message.id])

    def test_deleting_group_chat_for_everyone_is_rejected(self):
        room = ChatRoom.objects.create(room_type='GROUP', name='Study group', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        request = self.factory.delete(
            f'/chat/rooms/{room.id}/',
            {'for_everyone': True},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = ChatRoomDetailView.as_view()(request, pk=room.id)

        self.assertEqual(response.status_code, 400)
        room.refresh_from_db()
        self.assertTrue(room.is_active)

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

        self.assertEqual(response.status_code, 201, response.data)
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

    def test_student_can_create_assignment_group_with_course_teacher_included(self):
        teacher = User.objects.create_user(
            email='teacher@example.com',
            password='test-password',
            full_name='Course Teacher',
            role='TEACHER',
        )
        course = Course.objects.create(course_code='BIO101', title='Biology', instructor=teacher)
        sender_profile = StudentProfile.objects.create(user=self.sender)
        recipient_profile = StudentProfile.objects.create(user=self.recipient)
        Enrollment.objects.create(student=sender_profile, course=course, status='ACTIVE')
        Enrollment.objects.create(student=recipient_profile, course=course, status='ACTIVE')
        assignment = Assignment.objects.create(
            course=course,
            title='Group report',
            due_date=timezone.now() + timedelta(days=7),
            created_by=teacher,
        )
        request = self.factory.post(
            '/chat/groups/',
            {
                'name': 'Biology team',
                'participant_ids': [self.recipient.id],
                'assignment_id': assignment.id,
            },
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = GroupChatCreateView.as_view()(request)

        self.assertEqual(response.status_code, 201, response.data)
        room = ChatRoom.objects.get(id=response.data['id'])
        self.assertEqual(room.assignment, assignment)
        self.assertSetEqual(
            set(room.participants.values_list('id', flat=True)),
            {self.sender.id, self.recipient.id, teacher.id},
        )

    def test_assignment_group_rejects_student_outside_course(self):
        teacher = User.objects.create_user(
            email='teacher@example.com',
            password='test-password',
            full_name='Course Teacher',
            role='TEACHER',
        )
        course = Course.objects.create(course_code='BIO101', title='Biology', instructor=teacher)
        sender_profile = StudentProfile.objects.create(user=self.sender)
        Enrollment.objects.create(student=sender_profile, course=course, status='ACTIVE')
        assignment = Assignment.objects.create(
            course=course,
            title='Group report',
            due_date=timezone.now() + timedelta(days=7),
            created_by=teacher,
        )
        request = self.factory.post(
            '/chat/groups/',
            {
                'name': 'Invalid team',
                'participant_ids': [self.recipient.id],
                'assignment_id': assignment.id,
            },
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = GroupChatCreateView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ChatRoom.objects.exists())

    def test_group_members_can_pin_and_unpin_messages(self):
        room = ChatRoom.objects.create(room_type='GROUP', name='Study group', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        message = Message.objects.create(room=room, sender=self.recipient, content='Important detail')
        request = self.factory.post(f'/chat/messages/{message.id}/pin/')
        force_authenticate(request, user=self.sender)

        response = PinMessageView.as_view()(request, pk=message.id)

        self.assertEqual(response.status_code, 200)
        message.refresh_from_db()
        self.assertTrue(message.is_pinned)

        unpin_request = self.factory.delete(f'/chat/messages/{message.id}/pin/')
        force_authenticate(unpin_request, user=self.sender)
        unpin_response = PinMessageView.as_view()(unpin_request, pk=message.id)
        self.assertEqual(unpin_response.status_code, 200)
        message.refresh_from_db()
        self.assertFalse(message.is_pinned)

    def test_group_creator_can_manage_members_and_non_creator_cannot(self):
        room = ChatRoom.objects.create(room_type='GROUP', name='Study group', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        new_member = User.objects.create_user(
            email='new-member@example.com',
            password='test-password',
            full_name='New Member',
        )
        add_request = self.factory.post(
            f'/chat/rooms/{room.id}/participants/',
            {'user_id': new_member.id},
            format='json',
        )
        force_authenticate(add_request, user=self.sender)

        add_response = GroupParticipantsView.as_view()(add_request, room_id=room.id)

        self.assertEqual(add_response.status_code, 200)
        self.assertTrue(room.participants.filter(id=new_member.id).exists())

        unauthorized_request = self.factory.post(
            f'/chat/rooms/{room.id}/participants/',
            {'user_id': new_member.id},
            format='json',
        )
        force_authenticate(unauthorized_request, user=self.recipient)
        unauthorized_response = GroupParticipantsView.as_view()(unauthorized_request, room_id=room.id)
        self.assertEqual(unauthorized_response.status_code, 403)

    def test_group_creator_leaving_transfers_ownership_to_another_member(self):
        room = ChatRoom.objects.create(room_type='GROUP', name='Study group', created_by=self.sender)
        room.participants.add(self.sender, self.recipient)
        request = self.factory.post(f'/chat/rooms/{room.id}/leave/')
        force_authenticate(request, user=self.sender)

        response = LeaveGroupView.as_view()(request, room_id=room.id)

        self.assertEqual(response.status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.created_by, self.recipient)
        self.assertFalse(room.participants.filter(id=self.sender.id).exists())

    def test_generic_room_endpoint_cannot_create_unvalidated_groups(self):
        request = self.factory.post(
            '/chat/rooms/',
            {'name': 'Unvalidated group', 'room_type': 'GROUP', 'participants': [self.recipient.id]},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = ChatRoomListView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ChatRoom.objects.exists())

    def test_bulk_delete_hides_selected_rooms_only_for_the_requesting_user(self):
        first_room = ChatRoom.objects.create(room_type='PRIVATE', created_by=self.sender)
        first_room.participants.add(self.sender, self.recipient)
        second_room = ChatRoom.objects.create(room_type='GROUP', created_by=self.sender)
        second_room.participants.add(self.sender, self.recipient)

        request = self.factory.post(
            '/chat/rooms/bulk-delete/',
            {'room_ids': [first_room.id, second_room.id]},
            format='json',
        )
        force_authenticate(request, user=self.sender)

        response = BulkDeleteChatRoomsView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['deleted_count'], 2)
        self.assertEqual(
            ChatRoomUserState.objects.filter(
                user=self.sender,
                room__in=[first_room, second_room],
                is_hidden=True,
            ).count(),
            2,
        )
        self.assertFalse(
            ChatRoomUserState.objects.filter(
                user=self.recipient,
                room__in=[first_room, second_room],
                is_hidden=True,
            ).exists()
        )

    @override_settings(
        TURN_SERVER_URL='turns:turn.example.test:5349',
        TURN_SHARED_SECRET='test-shared-secret',
        TURN_CREDENTIAL_TTL=3600,
    )
    def test_call_config_returns_short_lived_turn_credentials(self):
        request = self.factory.get('/chat/call-config/')
        force_authenticate(request, user=self.sender)

        response = CallIceConfigView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['turn_configured'])
        turn_server = response.data['ice_servers'][1]
        self.assertEqual(turn_server['urls'], ['turns:turn.example.test:5349'])
        self.assertIn(f':{self.sender.id}', turn_server['username'])
        self.assertTrue(turn_server['credential'])


class ChatCallConsumerTests(TransactionTestCase):
    def setUp(self):
        self.sender = User.objects.create_user(
            email='call-sender@example.com',
            password='test-password',
            full_name='Call Sender',
        )
        self.recipient = User.objects.create_user(
            email='call-recipient@example.com',
            password='test-password',
            full_name='Call Recipient',
        )
        self.outsider = User.objects.create_user(
            email='call-outsider@example.com',
            password='test-password',
            full_name='Call Outsider',
        )
        self.room = ChatRoom.objects.create(
            room_type='GROUP',
            name='Call test group',
            created_by=self.sender,
        )
        self.room.participants.add(self.sender, self.recipient)
        self.private_room = ChatRoom.objects.create(
            room_type='PRIVATE',
            name='Call test private chat',
            created_by=self.sender,
        )
        self.private_room.participants.add(self.sender, self.recipient)

    async def test_only_group_members_receive_or_send_call_signals(self):
        communicators = []
        try:
            for user in (self.sender, self.recipient, self.outsider):
                token = AccessToken.for_user(user)
                communicator = WebsocketCommunicator(
                    application,
                    f'/ws/chat/calls/?token={token}',
                )
                connected, _ = await communicator.connect()
                self.assertTrue(connected)
                communicators.append(communicator)

            await communicators[0].send_json_to({
                'action': 'call_start',
                'room_id': self.room.id,
                'call_type': 'audio',
            })
            received = await communicators[1].receive_json_from()
            self.assertEqual(received['action'], 'call_start')
            self.assertEqual(received['room_id'], self.room.id)

            await communicators[2].send_json_to({
                'action': 'call_start',
                'room_id': self.room.id,
                'call_type': 'audio',
            })
            denied = await communicators[2].receive_json_from()
            self.assertIn('error', denied)
        finally:
            for communicator in communicators:
                await communicator.disconnect()

    async def test_private_chat_members_can_send_call_signals(self):
        communicators = []
        try:
            for user in (self.sender, self.recipient):
                token = AccessToken.for_user(user)
                communicator = WebsocketCommunicator(
                    application,
                    f'/ws/chat/calls/?token={token}',
                )
                connected, _ = await communicator.connect()
                self.assertTrue(connected)
                communicators.append(communicator)

            await communicators[0].send_json_to({
                'action': 'call_start',
                'room_id': self.private_room.id,
                'call_type': 'video',
            })
            received = await communicators[1].receive_json_from()

            self.assertEqual(received['action'], 'call_start')
            self.assertEqual(received['room_id'], self.private_room.id)
            self.assertEqual(received['call_type'], 'video')
        finally:
            for communicator in communicators:
                await communicator.disconnect()
