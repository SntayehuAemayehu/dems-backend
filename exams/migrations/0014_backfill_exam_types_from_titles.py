from django.db import migrations


def backfill_exam_types_from_titles(apps, schema_editor):
    Exam = apps.get_model('exams', 'Exam')
    Exam.objects.filter(title__iexact='Quiz', exam_type='MID').update(exam_type='QUIZ')
    Exam.objects.filter(title__iexact='Final', exam_type='MID').update(exam_type='FINAL')


class Migration(migrations.Migration):

    dependencies = [
        ('exams', '0013_alter_exam_seb_config_file'),
    ]

    operations = [
        migrations.RunPython(
            backfill_exam_types_from_titles,
            migrations.RunPython.noop,
        ),
    ]
