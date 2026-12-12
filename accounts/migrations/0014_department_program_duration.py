from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0013_studentprofile_leaderboard_visible'),
    ]

    operations = [
        migrations.AddField(
            model_name='department',
            name='duration_years',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='department',
            name='semesters_per_year',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
