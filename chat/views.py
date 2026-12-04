# chat/views.py - COMPLETE FIXED VERSION

from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from django.db.models import Q
from django.utils import timezone
from datetime import timedelta
from .models import ChatRoom, ChatRoomUserState, Message, UserStatus
from .serializers import ChatRoomSerializer, MessageSerializer, UserStatusSerializer, ChatRoomCreateSerializer
from accounts.models import User, StudentProfile, TeacherProfile
from accounts.serializers import UserSerializer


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


class ChatRoomDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = ChatRoomSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        return ChatRoom.objects.filter(participants=self.request.user)
    
    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context
    
    def delete(self, request, *args, **kwargs):
        room = self.get_object()
        ChatRoomUserState.objects.update_or_create(
            room=room,
            user=request.user,
            defaults={'cleared_at': timezone.now(), 'is_hidden': True},
        )
        return Response({'message': 'Chat removed from your conversation list'})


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

    def create(self, request, *args, **kwargs):
        room_id = self.kwargs.get('room_id')
        try:
            room = ChatRoom.objects.get(id=room_id, is_active=True)
        except ChatRoom.DoesNotExist:
            return Response({'error': 'Chat room not found'}, status=status.HTTP_404_NOT_FOUND)

        if not room.participants.filter(id=request.user.id).exists():
            return Response({'error': 'Not a participant'}, status=status.HTTP_403_FORBIDDEN)

        content = request.data.get('content', '').strip()
        if not content:
            return Response({'error': 'Message content required'}, status=status.HTTP_400_BAD_REQUEST)

        message = Message.objects.create(
            room=room,
            sender=request.user,
            content=content,
            message_type=request.data.get('message_type', 'TEXT')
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
        return Message.objects.filter(is_deleted=False)

    def delete(self, request, *args, **kwargs):
        message = self.get_object()

        # ✅ Only sender can delete
        if message.sender != request.user:
            return Response(
                {'error': 'You can only delete your own messages'},
                status=status.HTTP_403_FORBIDDEN
            )

        # ✅ Only participants can act on this room
        if not message.room.participants.filter(id=request.user.id).exists():
            return Response({'error': 'Not a participant'}, status=status.HTTP_403_FORBIDDEN)

        message.soft_delete(request.user)

        return Response({'message': 'Message deleted', 'id': message.id})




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
