# chat/views.py - COMPLETE FIXED VERSION

from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from django.db.models import Q
from django.utils import timezone
from django.shortcuts import get_object_or_404
from django.db import transaction
from django.conf import settings
from datetime import timedelta
import base64
import hashlib
import hmac
import time
from .models import ChatRoom, ChatRoomUserState, Message, UserStatus
from .serializers import ChatRoomSerializer, MessageSerializer, UserStatusSerializer, ChatRoomCreateSerializer
from accounts.models import User, StudentProfile, TeacherProfile
from accounts.serializers import UserSerializer
from courses.models import Assignment


class ChatRoomListView(generics.ListCreateAPIView):
    serializer_class = ChatRoomSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        return ChatRoom.objects.filter(
            participants=self.request.user,
            is_active=True
        ).exclude(
            user_states__user=self.request.user,
            user_states__is_hidden=True,
        ).order_by('-updated_at')
    
    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context
    
    def create(self, request, *args, **kwargs):
        serializer = ChatRoomCreateSerializer(data=request.data, context={'request': request})
        if serializer.is_valid():
            room = serializer.save()
            return Response(ChatRoomSerializer(room, context={'request': request}).data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class BulkDeleteChatRoomsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        room_ids = request.data.get('room_ids')
        if (
            not isinstance(room_ids, list)
            or not room_ids
            or any(isinstance(room_id, bool) or not str(room_id).isdigit() for room_id in room_ids)
        ):
            return Response(
                {'error': 'room_ids must be a non-empty list of room IDs'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        room_ids = {int(room_id) for room_id in room_ids}
        accessible_ids = list(
            ChatRoom.objects.filter(
                id__in=room_ids,
                participants=request.user,
                is_active=True,
            ).values_list('id', flat=True)
        )
        if not accessible_ids:
            return Response(
                {'error': 'No selected conversations are available'},
                status=status.HTTP_404_NOT_FOUND,
            )

        now = timezone.now()
        with transaction.atomic():
            states = ChatRoomUserState.objects.filter(
                user=request.user,
                room_id__in=accessible_ids,
            )
            existing_room_ids = set(states.values_list('room_id', flat=True))
            states.update(cleared_at=now, is_hidden=True)
            ChatRoomUserState.objects.bulk_create([
                ChatRoomUserState(
                    user=request.user,
                    room_id=room_id,
                    cleared_at=now,
                    is_hidden=True,
                )
                for room_id in accessible_ids
                if room_id not in existing_room_ids
            ])

        return Response({
            'message': 'Selected conversations removed from your list',
            'deleted_count': len(accessible_ids),
        })


class ChatRoomDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = ChatRoomSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        return ChatRoom.objects.filter(participants=self.request.user, is_active=True)
    
    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context

    def update(self, request, *args, **kwargs):
        room = self.get_object()
        if room.room_type != 'GROUP' or not (
            room.created_by_id == request.user.id
            or (
                room.assignment_id
                and room.assignment.course.instructor_id == request.user.id
            )
        ):
            return Response(
                {'error': 'Only the group creator or assignment teacher can edit this group'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().update(request, *args, **kwargs)
    
    def delete(self, request, *args, **kwargs):
        room = self.get_object()
        delete_for_everyone = request.data.get('for_everyone', False)
        if not isinstance(delete_for_everyone, bool):
            return Response(
                {'error': 'for_everyone must be a boolean'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if delete_for_everyone:
            if room.room_type != 'PRIVATE':
                return Response(
                    {'error': 'Chats can only be deleted for everyone in private conversations'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            with transaction.atomic():
                Message.objects.filter(room=room, is_deleted=False).update(
                    is_deleted=True,
                    deleted_by=request.user,
                )
                room.is_active = False
                room.save(update_fields=['is_active'])
            return Response({'message': 'Chat deleted for everyone'})

        ChatRoomUserState.objects.update_or_create(
            room=room,
            user=request.user,
            defaults={'cleared_at': timezone.now(), 'is_hidden': True},
        )
        return Response({'message': 'Chat removed from your conversation list'})


class AssignmentGroupOptionsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        assignments = Assignment.objects.filter(
            course__is_active=True,
        ).select_related('course', 'course__instructor')
        if request.user.role == 'STUDENT':
            assignments = assignments.filter(
                course__enrollments__student__user=request.user,
                course__enrollments__status='ACTIVE',
            )
        elif request.user.role == 'TEACHER':
            assignments = assignments.filter(course__instructor=request.user)
        else:
            assignments = assignments.none()

        results = []
        for assignment in assignments.distinct().order_by('-created_at'):
            students = User.objects.filter(
                student_profile__enrollments__course=assignment.course,
                student_profile__enrollments__status='ACTIVE',
                role='STUDENT',
            ).order_by('full_name').distinct()
            results.append({
                'id': assignment.id,
                'title': assignment.title,
                'course_id': assignment.course_id,
                'course_title': assignment.course.title,
                'teacher_id': assignment.course.instructor_id,
                'due_date': assignment.due_date,
                'participants': [
                    {'id': student.id, 'full_name': student.full_name}
                    for student in students
                ],
            })
        return Response(results)


class CallIceConfigView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        ice_servers = [{'urls': 'stun:stun.l.google.com:19302'}]
        turn_url = settings.TURN_SERVER_URL
        shared_secret = settings.TURN_SHARED_SECRET
        if bool(turn_url) != bool(shared_secret):
            return Response(
                {'error': 'Configure both TURN_SERVER_URL and TURN_SHARED_SECRET to enable TURN.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if turn_url and shared_secret:
            turn_urls = [url.strip() for url in turn_url.split(',') if url.strip()]
            if settings.TURN_CREDENTIAL_TTL <= 0 or any(
                not url.startswith(('turn:', 'turns:')) for url in turn_urls
            ) or not turn_urls:
                return Response(
                    {'error': 'TURN_SERVER_URL must contain valid turn: or turns: URLs and a positive credential TTL.'},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            username = f'{int(time.time()) + settings.TURN_CREDENTIAL_TTL}:{request.user.id}'
            credential = base64.b64encode(
                hmac.new(
                    shared_secret.encode(),
                    username.encode(),
                    hashlib.sha1,
                ).digest()
            ).decode()
            ice_servers.append({
                'urls': turn_urls,
                'username': username,
                'credential': credential,
            })
        return Response({'ice_servers': ice_servers, 'turn_configured': bool(turn_url)})


class GroupChatCreateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        raw_name = request.data.get('name', '')
        if not isinstance(raw_name, str):
            return Response({'error': 'A group name is required'}, status=status.HTTP_400_BAD_REQUEST)
        name = raw_name.strip()
        participant_ids = request.data.get('participant_ids', [])
        assignment_id = request.data.get('assignment_id')

        if not name:
            return Response({'error': 'A group name is required'}, status=status.HTTP_400_BAD_REQUEST)
        if len(name) > 100:
            return Response({'error': 'Group names must be 100 characters or fewer'}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(participant_ids, list) or len(participant_ids) > 20:
            return Response({'error': 'Choose up to 20 group members'}, status=status.HTTP_400_BAD_REQUEST)

        selected_ids = {request.user.id}
        try:
            selected_ids.update(int(user_id) for user_id in participant_ids)
        except (TypeError, ValueError):
            return Response({'error': 'Invalid participant id'}, status=status.HTTP_400_BAD_REQUEST)
        if len(selected_ids) < 2:
            return Response({'error': 'Add at least two people to create a group'}, status=status.HTTP_400_BAD_REQUEST)

        assignment = None
        if assignment_id:
            try:
                assignment_id = int(assignment_id)
            except (TypeError, ValueError):
                return Response({'error': 'Invalid assignment id'}, status=status.HTTP_400_BAD_REQUEST)
            assignment = get_object_or_404(
                Assignment.objects.select_related('course', 'course__instructor'),
                id=assignment_id,
                course__is_active=True,
            )
            is_course_teacher = assignment.course.instructor_id == request.user.id
            is_enrolled_student = request.user.role == 'STUDENT' and assignment.course.enrollments.filter(
                student__user=request.user,
                status='ACTIVE',
            ).exists()
            if not (is_course_teacher or is_enrolled_student):
                return Response({'error': 'You are not enrolled in this assignment course'}, status=status.HTTP_403_FORBIDDEN)

            enrolled_ids = set(User.objects.filter(
                id__in=selected_ids,
                role='STUDENT',
                student_profile__enrollments__course=assignment.course,
                student_profile__enrollments__status='ACTIVE',
            ).values_list('id', flat=True))
            selected_student_ids = selected_ids - {assignment.course.instructor_id}
            if not selected_student_ids.issubset(enrolled_ids):
                return Response(
                    {'error': 'Every selected student must be actively enrolled in this assignment course'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if assignment.course.instructor_id:
                selected_ids.add(assignment.course.instructor_id)
        else:
            student_ids = set(User.objects.filter(
                id__in=selected_ids - {request.user.id},
                role='STUDENT',
            ).values_list('id', flat=True))
            if student_ids != selected_ids - {request.user.id}:
                return Response({'error': 'Groups can include students only'}, status=status.HTTP_400_BAD_REQUEST)
        if len(selected_ids) > 20:
            return Response({'error': 'Groups can have up to 20 members'}, status=status.HTTP_400_BAD_REQUEST)

        users = list(User.objects.filter(id__in=selected_ids))
        if len(users) != len(selected_ids):
            return Response({'error': 'One or more selected users could not be found'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            room = ChatRoom.objects.create(
                name=name,
                room_type='GROUP',
                created_by=request.user,
                assignment=assignment,
                course_id=assignment.course_id if assignment else None,
            )
            room.participants.set(users)

        return Response(
            ChatRoomSerializer(room, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class GroupParticipantsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, room_id):
        room = get_object_or_404(
            ChatRoom.objects.filter(room_type='GROUP', is_active=True),
            id=room_id,
            participants=request.user,
        )
        if not self._can_manage(room, request.user):
            return Response({'error': 'Only the group creator or assignment teacher can manage members'}, status=status.HTTP_403_FORBIDDEN)

        user_id = request.data.get('user_id')
        member = get_object_or_404(User, id=user_id)
        if room.assignment_id:
            if member.id != room.assignment.course.instructor_id and (
                member.role != 'STUDENT' or not room.assignment.course.enrollments.filter(
                    student__user=member,
                    status='ACTIVE',
                ).exists()
            ):
                return Response({'error': 'This member is not enrolled in the assignment course'}, status=status.HTTP_400_BAD_REQUEST)
        elif member.role != 'STUDENT':
            return Response({'error': 'Groups can include students only'}, status=status.HTTP_400_BAD_REQUEST)
        if room.participants.count() >= 20 and not room.participants.filter(id=member.id).exists():
            return Response({'error': 'This group has reached its 20-member limit'}, status=status.HTTP_400_BAD_REQUEST)
        room.participants.add(member)
        ChatRoomUserState.objects.filter(room=room, user=member).update(is_hidden=False)
        return Response(ChatRoomSerializer(room, context={'request': request}).data)

    def delete(self, request, room_id):
        room = get_object_or_404(
            ChatRoom.objects.filter(room_type='GROUP', is_active=True),
            id=room_id,
            participants=request.user,
        )
        if not self._can_manage(room, request.user):
            return Response({'error': 'Only the group creator or assignment teacher can manage members'}, status=status.HTTP_403_FORBIDDEN)
        user_id = request.data.get('user_id')
        if room.assignment_id and str(user_id) == str(room.assignment.course.instructor_id):
            return Response({'error': 'The assignment teacher cannot be removed from this group'}, status=status.HTTP_400_BAD_REQUEST)
        if str(user_id) == str(room.created_by_id):
            return Response({'error': 'The group creator cannot be removed'}, status=status.HTTP_400_BAD_REQUEST)
        member = get_object_or_404(room.participants, id=user_id)
        room.participants.remove(member)
        return Response({'message': 'Member removed'})

    @staticmethod
    def _can_manage(room, user):
        return room.created_by_id == user.id or bool(
            room.assignment_id and room.assignment.course.instructor_id == user.id
        )


class LeaveGroupView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, room_id):
        room = get_object_or_404(
            ChatRoom.objects.filter(room_type='GROUP', is_active=True),
            id=room_id,
            participants=request.user,
        )
        if room.created_by_id == request.user.id:
            successor = room.participants.exclude(id=request.user.id).order_by('id').first()
            if successor:
                room.created_by = successor
                room.save(update_fields=['created_by'])
            else:
                room.is_active = False
                room.save(update_fields=['is_active'])
        room.participants.remove(request.user)
        return Response({'message': 'You left the group'})


class ClearChatHistoryView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, room_id):
        try:
            room = ChatRoom.objects.get(
                id=room_id,
                participants=request.user,
                is_active=True,
            )
        except ChatRoom.DoesNotExist:
            return Response({'error': 'Chat room not found'}, status=status.HTTP_404_NOT_FOUND)

        delete_for_everyone = request.data.get('for_everyone', False)
        if not isinstance(delete_for_everyone, bool):
            return Response(
                {'error': 'for_everyone must be a boolean'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if delete_for_everyone:
            if room.room_type != 'PRIVATE':
                return Response(
                    {'error': 'History can only be cleared for everyone in private conversations'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            Message.objects.filter(room=room, is_deleted=False).update(
                is_deleted=True,
                deleted_by=request.user,
            )
            room.save()
            return Response({'message': 'Chat history cleared for everyone'})

        ChatRoomUserState.objects.update_or_create(
            room=room,
            user=request.user,
            defaults={'cleared_at': timezone.now(), 'is_hidden': False},
        )
        return Response({'message': 'Chat history cleared for you'})

# chat/views.py - REPLACE MessageListView

class MessageListView(generics.ListCreateAPIView):
    serializer_class = MessageSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        room_id = self.kwargs.get('room_id')
        # ✅ Only return messages if user is a participant
        if not ChatRoom.objects.filter(
            id=room_id, participants=self.request.user, is_active=True
        ).exists():
            return Message.objects.none()
        queryset = Message.objects.filter(
            room_id=room_id, is_deleted=False
        ).select_related('sender').order_by('-created_at')
        room_state = ChatRoomUserState.objects.filter(
            room_id=room_id,
            user=self.request.user,
        ).first()
        if room_state and room_state.is_hidden:
            return Message.objects.none()
        if room_state and room_state.cleared_at:
            queryset = queryset.filter(created_at__gt=room_state.cleared_at)
        return queryset

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        raw_known_ids = request.query_params.get('known_message_ids', '')
        known_ids = []
        for value in raw_known_ids.split(',')[:500]:
            try:
                known_ids.append(int(value))
            except (TypeError, ValueError):
                continue

        room = ChatRoom.objects.filter(
            id=self.kwargs.get('room_id'),
            participants=request.user,
        ).first()
        deleted_ids = []
        if room and known_ids:
            if room.is_active:
                deleted_ids = list(
                    Message.objects.filter(
                        room=room,
                        id__in=known_ids,
                        is_deleted=True,
                    ).values_list('id', flat=True)
                )
            else:
                deleted_ids = known_ids

        if isinstance(response.data, dict):
            response.data['deleted_message_ids'] = deleted_ids
            response.data['room_deleted'] = bool(room and not room.is_active)
        else:
            response.data = {
                'results': response.data,
                'deleted_message_ids': deleted_ids,
                'room_deleted': bool(room and not room.is_active),
            }
        return response

    def create(self, request, *args, **kwargs):
        room_id = self.kwargs.get('room_id')
        try:
            room = ChatRoom.objects.get(id=room_id, is_active=True)
        except ChatRoom.DoesNotExist:
            return Response({'error': 'Chat room not found'}, status=status.HTTP_404_NOT_FOUND)

        if not room.participants.filter(id=request.user.id).exists():
            return Response({'error': 'Not a participant'}, status=status.HTTP_403_FORBIDDEN)

        uploaded_file = request.data.get('file')
        raw_content = request.data.get('content', uploaded_file.name if uploaded_file else '')
        if not isinstance(raw_content, str):
            return Response({'error': 'Message content must be text'}, status=status.HTTP_400_BAD_REQUEST)
        content = raw_content.strip()
        if not content:
            return Response({'error': 'Message content or an attachment is required'}, status=status.HTTP_400_BAD_REQUEST)

        if uploaded_file and uploaded_file.size > 20 * 1024 * 1024:
            return Response({'error': 'Attachments must be 20 MB or smaller'}, status=status.HTTP_400_BAD_REQUEST)
        message_type = request.data.get('message_type', 'TEXT')
        if uploaded_file:
            content_type = getattr(uploaded_file, 'content_type', '') or ''
            message_type = 'IMAGE' if content_type.startswith('image/') else 'FILE'
        if not isinstance(message_type, str) or message_type not in dict(Message.MESSAGE_TYPES):
            return Response({'error': 'Invalid message type'}, status=status.HTTP_400_BAD_REQUEST)

        message = Message.objects.create(
            room=room,
            sender=request.user,
            content=content,
            message_type=message_type,
            file=uploaded_file,
        )
        ChatRoomUserState.objects.filter(
            room=room,
            user__in=room.participants.exclude(id=request.user.id),
            is_hidden=True,
        ).update(is_hidden=False)
        room.save()  # bumps updated_at

        return Response(self.get_serializer(message).data, status=status.HTTP_201_CREATED)

# chat/views.py - REPLACE MessageDetailView

class MessageDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = MessageSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Message.objects.filter(
            is_deleted=False,
            sender=self.request.user,
            room__participants=self.request.user,
        )

    def delete(self, request, *args, **kwargs):
        message = self.get_object()
        message.soft_delete(request.user)
        return Response({'message': 'Message deleted', 'id': message.id})


class PinMessageView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        return self._set_pinned(request, pk, True)

    def delete(self, request, pk):
        return self._set_pinned(request, pk, False)

    def _set_pinned(self, request, pk, is_pinned):
        message = get_object_or_404(
            Message.objects.select_related('room'),
            id=pk,
            is_deleted=False,
            room__room_type='GROUP',
            room__participants=request.user,
            room__is_active=True,
        )
        message.is_pinned = is_pinned
        message.save(update_fields=['is_pinned'])
        return Response(MessageSerializer(message).data)


class MarkMessagesReadView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def post(self, request, room_id):
        try:
            room = ChatRoom.objects.get(id=room_id, is_active=True)
        except ChatRoom.DoesNotExist:
            return Response({'error': 'Chat room not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if request.user not in room.participants.all():
            return Response({'error': 'You are not a participant in this chat'}, status=status.HTTP_403_FORBIDDEN)
        
        messages = Message.objects.filter(room=room, is_read=False).exclude(sender=request.user)
        for message in messages:
            message.mark_as_read()
        
        return Response({'message': f'Marked {messages.count()} messages as read'})


class UserStatusView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        status, _ = UserStatus.objects.get_or_create(user=request.user)
        return Response(UserStatusSerializer(status).data)
    
    def post(self, request):
        next_status = request.data.get('status', 'ONLINE')
        if next_status not in dict(UserStatus.STATUS_CHOICES):
            return Response({'error': 'Invalid chat status'}, status=status.HTTP_400_BAD_REQUEST)

        user_status, _ = UserStatus.objects.get_or_create(user=request.user)
        user_status.status = next_status
        if next_status != 'OFFLINE':
            user_status.last_seen = timezone.now()
        elif user_status.last_seen is not None:
            user_status.last_seen = timezone.now()
        user_status.save(update_fields=['status', 'last_seen'])
        return Response(UserStatusSerializer(user_status).data)


class AllUsersStatusView(APIView):
    """
    Get ALL users with their status for chat
    """
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        user = request.user
        
        all_users = list(User.objects.exclude(id=user.id).order_by('full_name'))
        statuses_by_user = UserStatus.objects.filter(
            user__in=all_users,
        ).in_bulk(field_name='user_id')
        
        result = []
        now = timezone.now()
        presence_cutoff = now - timedelta(seconds=60)
        for u in all_users:
            status_obj = statuses_by_user.get(u.id)
            last_seen = status_obj.last_seen if status_obj else None
            is_recently_active = bool(last_seen and last_seen >= presence_cutoff)
            status = (
                status_obj.status
                if status_obj and status_obj.status != 'OFFLINE' and is_recently_active
                else 'OFFLINE'
            )
            
            result.append({
                'id': u.id,
                'user': u.id,
                'full_name': u.full_name,
                'email': u.email,
                'role': u.role,
                'profile_picture': u.profile_picture.url if u.profile_picture else None,
                'status': status,
                'last_seen': last_seen,
                'is_typing': bool(status_obj and status_obj.is_typing and is_recently_active),
                'typing_room': status_obj.typing_room_id if status_obj and is_recently_active else None,
            })
        
        return Response(result)


class TypingIndicatorView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def post(self, request, room_id):
        try:
            room = ChatRoom.objects.get(id=room_id, is_active=True)
        except ChatRoom.DoesNotExist:
            return Response({'error': 'Chat room not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if request.user not in room.participants.all():
            return Response({'error': 'You are not a participant in this chat'}, status=status.HTTP_403_FORBIDDEN)
        
        status, _ = UserStatus.objects.get_or_create(user=request.user)
        status.is_typing = request.data.get('is_typing', False)
        status.typing_room = room if status.is_typing else None
        status.save()
        
        return Response({'is_typing': status.is_typing})

# chat/views.py - REPLACE GetOrCreatePrivateRoomView

class GetOrCreatePrivateRoomView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        other_user_id = request.data.get('user_id')
        if not other_user_id:
            return Response({'error': 'user_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            other_user = User.objects.get(id=other_user_id)
        except User.DoesNotExist:
            return Response({'error': 'User not found'}, status=status.HTTP_404_NOT_FOUND)

        if other_user == request.user:
            return Response({'error': 'Cannot create chat with yourself'}, status=status.HTTP_400_BAD_REQUEST)

        # ✅ Find EXISTING private room with EXACTLY these 2 participants
        from django.db.models import Count
        rooms = ChatRoom.objects.filter(
            room_type='PRIVATE',
            is_active=True,
            participants=request.user,
        ).filter(participants=other_user).annotate(
            num_participants=Count('participants')
        ).filter(num_participants=2)

        if rooms.exists():
            room = rooms.first()
            # Ensure both participants still in room
            room.participants.add(request.user, other_user)
        else:
            # Create new room
            room = ChatRoom.objects.create(
                room_type='PRIVATE',
                created_by=request.user,
            )
            room.participants.add(request.user, other_user)

        ChatRoomUserState.objects.filter(room=room, user=request.user).update(is_hidden=False)
        return Response(
            ChatRoomSerializer(room, context={'request': request}).data,
            status=status.HTTP_200_OK
        )
