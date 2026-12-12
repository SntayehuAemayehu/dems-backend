# dems-backend/certificates/models.py
from django.db import models


class Certificate(models.Model):
    """A generated course-completion certificate for a student."""

    student = models.ForeignKey(
        'accounts.StudentProfile',
        on_delete=models.CASCADE,
        related_name='certificates',
    )
    enrollment = models.ForeignKey(
        'courses.Enrollment',
        on_delete=models.CASCADE,
        related_name='certificates',
    )
    course = models.ForeignKey(
        'courses.Course',
        on_delete=models.CASCADE,
        related_name='certificates',
    )
    certification_id = models.CharField(max_length=64, unique=True, db_index=True)
    pdf_file = models.FileField(upload_to='certificates/')
    is_published = models.BooleanField(default=False)
    academic_year_snapshot = models.CharField(max_length=10, blank=True)
    year_snapshot = models.PositiveSmallIntegerField(null=True, blank=True)
    semester_snapshot = models.CharField(max_length=10, blank=True)
    semester_gpa_snapshot = models.DecimalField(max_digits=3, decimal_places=2, null=True, blank=True)
    cgpa_snapshot = models.DecimalField(max_digits=3, decimal_places=2, null=True, blank=True)
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-issued_at']
        unique_together = ('student', 'course')

    def __str__(self):
        return f"{self.certification_id} - {self.student} - {self.course.course_code}"


class AcademicTranscript(models.Model):
    student = models.OneToOneField(
        'accounts.StudentProfile',
        on_delete=models.CASCADE,
        related_name='academic_transcript',
    )
    transcript_id = models.CharField(max_length=64, unique=True, db_index=True)
    pdf_file = models.FileField(upload_to='transcripts/')
    issued_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_transcripts',
    )
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-issued_at']

    def __str__(self):
        return f"{self.transcript_id} - {self.student}"