from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('courses', '0008_coursematerial_is_visible_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='assignment',
            name='is_visible',
            field=models.BooleanField(default=True),
        ),
    ]
