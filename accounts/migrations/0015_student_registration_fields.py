from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0014_department_program_duration'),
    ]

    operations = [
        migrations.AddField(
            model_name='studentprofile',
            name='national_id_number',
            field=models.CharField(blank=True, max_length=100, null=True),
        ),
        migrations.AddField(
            model_name='studentprofile',
            name='registration_document',
            field=models.FileField(blank=True, null=True, upload_to='student_documents/registration/'),
        ),
    ]
