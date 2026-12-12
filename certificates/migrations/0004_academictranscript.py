import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0014_department_program_duration'),
        ('certificates', '0003_certificate_academic_year_snapshot_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='AcademicTranscript',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('transcript_id', models.CharField(db_index=True, max_length=64, unique=True)),
                ('pdf_file', models.FileField(upload_to='transcripts/')),
                ('issued_at', models.DateTimeField(auto_now_add=True)),
                ('issued_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='issued_transcripts', to=settings.AUTH_USER_MODEL)),
                ('student', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='academic_transcript', to='accounts.studentprofile')),
            ],
            options={
                'ordering': ['-issued_at'],
            },
        ),
    ]
