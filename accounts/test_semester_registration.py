from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import (
    RegistrationConfig,
    StudentProfile,
    StudentSemesterRegistration,
    User,
)
from payments.models import PaymentProof


class StudentSemesterRegistrationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            email='semester-student@example.com',
            password='test-password',
            full_name='Semester Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.user,
            registration_type='SENIOR',
            is_enrolled=True,
            documents_verified=True,
            year=1,
            current_semester=1,
            cgpa=2.00,
        )
        today = timezone.localdate()
        self.config = RegistrationConfig.objects.create(
            registration_start_date=today - timedelta(days=1),
            registration_end_date=today + timedelta(days=3),
            semester='1',
            academic_year='2026/2027',
            is_active=True,
        )
        self.payment = self.create_payment(
            'current-term-payment',
            self.config.academic_year,
            self.config.semester,
        )
        self.client.force_authenticate(user=self.user)

    def create_payment(self, transaction_id, academic_year, semester, status='VERIFIED'):
        return PaymentProof.objects.create(
            student=self.student,
            transaction_id=transaction_id,
            transaction_date=timezone.localdate(),
            payment_type='SEMESTER',
            academic_year=academic_year,
            semester=semester,
            status=status,
        )

    def create_previous_registration(self):
        previous_payment = self.create_payment(
            'previous-term-payment',
            '2025/2026',
            '2',
        )
        return StudentSemesterRegistration.objects.create(
            student=self.student,
            payment_proof=previous_payment,
            academic_year='2025/2026',
            semester='2',
            year_of_study=1,
            current_semester=2,
            cgpa_at_registration=Decimal('2.00'),
        )

    def test_student_registers_only_after_current_semester_payment_is_verified(self):
        self.payment.status = 'PENDING'
        self.payment.save(update_fields=['status'])

        response = self.client.post('/api/auth/semester-registration/')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data['can_register'])
        self.assertFalse(
            StudentSemesterRegistration.objects.filter(student=self.student).exists()
        )

        self.payment.status = 'VERIFIED'
        self.payment.save(update_fields=['status'])
        response = self.client.post('/api/auth/semester-registration/')

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['registered'])
        self.assertTrue(
            StudentSemesterRegistration.objects.filter(
                student=self.student,
                academic_year=self.config.academic_year,
                semester=self.config.semester,
            ).exists()
        )

    def test_fresh_student_must_have_verified_documents_before_registration(self):
        self.student.registration_type = 'FRESH'
        self.student.documents_verified = False
        self.student.save(update_fields=['registration_type', 'documents_verified'])

        response = self.client.post('/api/auth/semester-registration/')

        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.data['first_time_documents_required'])

    def test_low_cgpa_repeats_current_year_instead_of_advancing(self):
        self.create_previous_registration()
        self.student.cgpa = Decimal('1.74')
        self.student.current_semester = 2
        self.student.year = 1
        self.student.save(update_fields=['cgpa', 'current_semester', 'year'])

        response = self.client.post('/api/auth/semester-registration/')

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['is_retake'])
        self.assertEqual(response.data['year_of_study'], 1)
        self.assertEqual(response.data['current_semester'], 2)

    def test_cgpa_at_threshold_allows_year_progression(self):
        self.create_previous_registration()
        self.student.cgpa = Decimal('1.75')
        self.student.current_semester = 2
        self.student.year = 1
        self.student.save(update_fields=['cgpa', 'current_semester', 'year'])

        response = self.client.post('/api/auth/semester-registration/')

        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.data['is_retake'])
        self.assertEqual(response.data['year_of_study'], 2)
        self.assertEqual(response.data['current_semester'], 3)
