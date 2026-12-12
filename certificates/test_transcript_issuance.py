import tempfile

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Department, StudentProfile, StudentSemesterRegistration, User
from certificates.models import AcademicTranscript, Certificate
from courses.models import Course, Enrollment


class RegistrarTranscriptIssuanceTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        settings_override = override_settings(
            MEDIA_ROOT=self.media.name,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.addCleanup(self.media.cleanup)

        self.department = Department.objects.create(
            name='Software Engineering',
            code='SE',
            duration_years=1,
            semesters_per_year=2,
        )
        self.student_user = User.objects.create_user(
            email='transcript-student@example.com',
            password='test-password',
            full_name='Transcript Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            student_id='SE-1001',
            department=self.department.name,
            current_semester=2,
            year=1,
            is_enrolled=True,
        )
        registrar = User.objects.create_user(
            email='transcript-registrar@example.com',
            password='test-password',
            full_name='Transcript Registrar',
            role='REGISTRAR',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=registrar)

        for semester in ('1', '2'):
            course = Course.objects.create(
                course_code=f'SE10{semester}',
                title=f'Software Engineering Semester {semester}',
                department=self.department,
                year=1,
                semester=semester,
                credit_hours=3,
            )
            enrollment = Enrollment.objects.create(
                student=self.student,
                course=course,
                status='COMPLETED',
                percentage_score=85,
                result_sent_to_registrar=True,
            )
            Certificate.objects.create(
                student=self.student,
                enrollment=enrollment,
                course=course,
                certification_id=f'CERT-SE-{semester}',
                is_published=True,
            )
        StudentSemesterRegistration.objects.create(
            student=self.student,
            academic_year='2026/2027',
            semester='2',
            year_of_study=1,
            current_semester=2,
            cgpa_at_registration='3.00',
        )

    def test_registrar_can_issue_consolidated_transcript_after_final_term_certificates(self):
        eligible = self.client.get('/api/certificates/registrar/transcripts/eligible/')
        self.assertEqual(eligible.status_code, 200)
        self.assertEqual(len(eligible.data['results']), 1)

        response = self.client.post(
            f'/api/certificates/students/{self.student.id}/transcript/generate/',
        )
        self.assertEqual(response.status_code, 201)
        transcript = AcademicTranscript.objects.get(student=self.student)
        with transcript.pdf_file.open('rb') as pdf:
            self.assertTrue(pdf.read().startswith(b'%PDF'))

        self.client.force_authenticate(user=self.student_user)
        listed = self.client.get('/api/certificates/transcripts/')
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.data[0]['transcript_id'], transcript.transcript_id)

        downloaded = self.client.get(
            f'/api/certificates/transcripts/{transcript.id}/download/',
        )
        self.assertEqual(downloaded.status_code, 200)
        self.assertTrue(b''.join(downloaded.streaming_content).startswith(b'%PDF'))

    def test_transcript_requires_all_course_certificates_to_be_issued(self):
        final_course = Course.objects.get(course_code='SE102')
        final_certificate = Certificate.objects.get(course=final_course)
        final_certificate.is_published = False
        final_certificate.save(update_fields=['is_published'])

        response = self.client.post(
            f'/api/certificates/students/{self.student.id}/transcript/generate/',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('semester certificates must be issued', response.data['error'])
