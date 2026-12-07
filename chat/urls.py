# chat/urls.py - COMPLETE FIXED

from django.urls import path
from . import views

urlpatterns = [
    # Chat Rooms
    path('rooms/bulk-delete/', views.BulkDeleteChatRoomsView.as_view(), name='chat-rooms-bulk-delete'),
    path('rooms/', views.ChatRoomListView.as_view(), name='chat-rooms'),
    path('rooms/<int:pk>/', views.ChatRoomDetailView.as_view(), name='chat-room-detail'),
    path('groups/', views.GroupChatCreateView.as_view(), name='chat-groups'),
    path('groups/assignment-options/', views.AssignmentGroupOptionsView.as_view(), name='chat-group-assignment-options'),
    path('call-config/', views.CallIceConfigView.as_view(), name='chat-call-config'),
    path('rooms/<int:room_id>/participants/', views.GroupParticipantsView.as_view(), name='chat-group-participants'),
    path('rooms/<int:room_id>/leave/', views.LeaveGroupView.as_view(), name='chat-group-leave'),
    
    # Messages
    path('rooms/<int:room_id>/messages/', views.MessageListView.as_view(), name='chat-messages'),
    path('messages/<int:pk>/', views.MessageDetailView.as_view(), name='message-detail'),
    path('messages/<int:pk>/pin/', views.PinMessageView.as_view(), name='message-pin'),
    
    # Mark messages as read
    path('rooms/<int:room_id>/read/', views.MarkMessagesReadView.as_view(), name='mark-read'),
    path('rooms/<int:room_id>/clear/', views.ClearChatHistoryView.as_view(), name='clear-chat-history'),
    
    # User Status
    path('status/', views.UserStatusView.as_view(), name='user-status'),
    path('status/all/', views.AllUsersStatusView.as_view(), name='all-user-status'),  # ✅ Fixed: AllUsersStatusView
    
    # Typing Indicator
    path('rooms/<int:room_id>/typing/', views.TypingIndicatorView.as_view(), name='typing-indicator'),
    
    # Get or create private room
    path('private-room/', views.GetOrCreatePrivateRoomView.as_view(), name='private-room'),
]