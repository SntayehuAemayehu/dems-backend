import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('chat', '0002_alter_userstatus_last_seen_chatroomuserstate'),
        ('courses', '0008_coursematerial_is_visible_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='chatroom',
            name='assignment',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='chat_groups',
                to='courses.assignment',
            ),
        ),
        migrations.AddField(
            model_name='message',
            name='is_pinned',
            field=models.BooleanField(default=False),
        ),
    ]
