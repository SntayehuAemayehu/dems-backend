import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer


class ChatCallConsumer(AsyncJsonWebsocketConsumer):
    allowed_actions = {
        'call_start',
        'call_join',
        'call_decline',
        'call_leave',
        'call_end',
        'offer',
        'answer',
        'ice_candidate',
    }

    async def connect(self):
        self.user = self.scope['user']
        if not self.user.is_authenticated:
            await self.close(code=4403)
            return

        self.group_name = f'chat_call_user_{self.user.id}'
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if hasattr(self, 'group_name'):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict) or len(json.dumps(content)) > 65536:
            await self.close(code=4400)
            return

        action = content.get('action')
        if action not in self.allowed_actions:
            await self.send_json({'error': 'Unsupported call signal'})
            return
        try:
            room_id = int(content.get('room_id'))
        except (TypeError, ValueError):
            await self.send_json({'error': 'Invalid chat room'})
            return
        participant_ids = await self.get_room_participant_ids(room_id)
        if self.user.id not in participant_ids:
            await self.send_json({'error': 'You are not a participant in this group'})
            return

        event = {
            'type': 'relay_signal',
            'action': action,
            'room_id': room_id,
            'user_id': self.user.id,
            'user_name': self.user.full_name,
        }
        if action == 'call_start':
            call_type = content.get('call_type')
            if call_type not in ('audio', 'video'):
                await self.send_json({'error': 'Choose an audio or video call'})
                return
            event['call_type'] = call_type
        elif action in ('offer', 'answer'):
            description = content.get('description')
            if not isinstance(description, dict) or description.get('type') not in ('offer', 'answer'):
                await self.send_json({'error': 'Invalid call description'})
                return
            event['description'] = description
            event['target_user_id'] = content.get('target_user_id')
        elif action == 'ice_candidate':
            candidate = content.get('candidate')
            if not isinstance(candidate, dict) or not candidate.get('candidate'):
                return
            event['candidate'] = candidate
            event['target_user_id'] = content.get('target_user_id')

        for participant_id in participant_ids:
            await self.channel_layer.group_send(
                f'chat_call_user_{participant_id}',
                event,
            )

    async def relay_signal(self, event):
        if event['user_id'] == self.user.id:
            return
        await self.send_json({
            key: value
            for key, value in event.items()
            if key != 'type'
        })

    @database_sync_to_async
    def get_room_participant_ids(self, room_id):
        from .models import ChatRoom
        room = ChatRoom.objects.filter(
            id=room_id,
            is_active=True,
            room_type='GROUP',
        ).first()
        if not room:
            return []
        return list(room.participants.values_list('id', flat=True))
