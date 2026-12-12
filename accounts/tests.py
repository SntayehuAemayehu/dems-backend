from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from unittest.mock import patch

from accounts.models import (
    Department,
    PendingStudentRegistration,
    StudentProfile,
    User,
)
from accounts.serializers import RegisterSerializer
from analytics.models import IDSequence, SystemConfig
from payments.models import PaymentProof, PaymentRollback, PaymentTransaction


class RegistrarStudentListTests(TestCase):
    def test_lists_students_with_real_profile_and_payment_states(self):
        registrar = User.objects.create_user(
            email='registrar@example.com',
            password='test-password',
            full_name='Test Registrar',
            role='REGISTRAR',
        )
        pending_user = User.objects.create_user(
            email='pending@example.com',
            password='test-password',
            full_name='Pending Student',
            role='STUDENT',
        )
        verified_user = User.objects.create_user(
            email='verified@example.com',
            password='test-password',
            full_name='Verified Student',
            role='STUDENT',
        )
        pending_student = StudentProfile.objects.create(
            user=pending_user,
            student_id='STU-PENDING',
            department='Computer Science',
            payment_status='PENDING',
        )
        StudentProfile.objects.create(
            user=verified_user,
            student_id='STU-VERIFIED',
            department='Software Engineering',
            payment_status='VERIFIED',
        )
        new_pending_user = User.objects.create_user(
            email='new-pending@example.com',
            password='test-password',
            full_name='New Pending Student',
            role='STUDENT',
        )
        new_pending = PendingStudentRegistration.objects.create(
            user=new_pending_user,
            department='Computer Science',
        )
        client = APIClient()
        client.force_authenticate(registrar)

        response = client.get('/api/auth/registrar/students/')

        self.assertEqual(response.status_code, 200)
        students_by_id = {student['id']: student for student in response.data['results']}
        pending_data = students_by_id[pending_student.id]
        self.assertEqual(pending_data['payment_status'], 'PENDING')
        self.assertEqual(pending_data['student_id'], 'STU-PENDING')
        self.assertEqual(pending_data['department'], 'Computer Science')
        self.assertEqual(pending_data['user']['full_name'], 'Pending Student')
        new_pending_data = students_by_id[-new_pending.id]
        self.assertTrue(new_pending_data['is_pending_registration'])
        self.assertEqual(new_pending_data['user']['full_name'], 'New Pending Student')
        self.assertFalse(StudentProfile.objects.filter(user=new_pending_user).exists())


class StudentRegistrationTests(TestCase):
    def test_senior_registration_does_not_mark_documents_as_submitted(self):
        department = Department.objects.create(
            name='Software Engineering',
            code='SE',
        )
        serializer = RegisterSerializer(data={
            'email': 'new-senior@example.com',
            'full_name': 'New Senior Student',
            'phone': '1234567890',
            'password': 'Zebra!Pass1234',
            'confirm_password': 'Zebra!Pass1234',
            'department': department.name,
            'registration_type': 'SENIOR',
            'year': 3,
            'semester': 1,
        })

        self.assertTrue(serializer.is_valid(), serializer.errors)
        user = serializer.save()
        student = user.pending_student_registration

        self.assertEqual(student.year, 3)
        self.assertFalse(student.documents_submitted)
        self.assertEqual(student.documents_status, 'NOT_SUBMITTED')
        self.assertFalse(StudentProfile.objects.filter(user=user).exists())
        registration = PendingStudentRegistration.objects.get(user=user)
        self.assertGreater(
            registration.expires_at,
            timezone.now() + timedelta(days=2, hours=23),
        )


class PendingStudentRegistrationExpiryTests(TestCase):
    def test_unexpired_pending_student_can_log_in_without_a_student_profile(self):
        user = User.objects.create_user(
            email='pending-login@example.com',
            password='test-password',
            full_name='Pending Login',
        )
        PendingStudentRegistration.objects.create(user=user)

        response = APIClient().post(
            '/api/auth/login/',
            {'email': user.email, 'password': 'test-password'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.data['user']['student_profile'])
        self.assertFalse(StudentProfile.objects.filter(user=user).exists())

    def test_expired_pending_user_is_deleted_when_attempting_to_log_in(self):
        user = User.objects.create_user(
            email='expired-login@example.com',
            password='test-password',
            full_name='Expired Login',
        )
        registration = PendingStudentRegistration.objects.create(
            user=user,
            expires_at=timezone.now() - timedelta(seconds=1),
        )

        response = APIClient().post(
            '/api/auth/login/',
            {'email': user.email, 'password': 'test-password'},
            format='json',
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.assertFalse(
            PendingStudentRegistration.objects.filter(user_id=user.pk).exists()
        )

    def test_expired_pending_user_cannot_upload_documents_with_existing_token(self):
        user = User.objects.create_user(
            email='expired-upload@example.com',
            password='test-password',
            full_name='Expired Upload',
        )
        PendingStudentRegistration.objects.create(
            user=user,
            payment_status='VERIFIED',
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        client = APIClient()
        client.force_authenticate(user)

        response = client.post(
            '/api/auth/documents/upload/',
            {'transcript': SimpleUploadedFile('transcript.pdf', b'doc', content_type='application/pdf')},
            format='multipart',
        )

        self.assertEqual(response.status_code, 403)

    def test_cleanup_deletes_expired_unactivated_accounts_only(self):
        expired_user = User.objects.create_user(
            email='expired@example.com',
            password='test-password',
            full_name='Expired Student',
        )
        PendingStudentRegistration.objects.create(
            user=expired_user,
            expires_at=timezone.now() - timedelta(seconds=1),
        )

        future_user = User.objects.create_user(
            email='future@example.com',
            password='test-password',
            full_name='Future Student',
        )
        future_registration = PendingStudentRegistration.objects.create(
            user=future_user,
            expires_at=timezone.now() + timedelta(days=1),
        )

        from django.core.management import call_command
        call_command('cleanup_expired_registrations', verbosity=0)

        self.assertFalse(User.objects.filter(pk=expired_user.pk).exists())
        self.assertTrue(User.objects.filter(pk=future_user.pk).exists())
        self.assertTrue(
            PendingStudentRegistration.objects.filter(pk=future_registration.pk).exists()
        )


class RegistrarStudentActivationTests(TestCase):
    def setUp(self):
        self.registrar = User.objects.create_user(
            email='registrar-activation@example.com',
            password='test-password',
            full_name='Test Registrar',
            role='REGISTRAR',
        )
        self.student_user = User.objects.create_user(
            email='new-student@example.com',
            password='test-password',
            full_name='New Student',
        )
        self.student = PendingStudentRegistration.objects.create(
            user=self.student_user,
            payment_status='VERIFIED',
            documents_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.registrar)

    @patch('accounts.views.send_notification')
    def test_activation_requires_student_id_then_promotes_pending_student(self, _notify):
        endpoint = f'/api/auth/registrar/students/{-self.student.id}/activate/'

        response = self.client.post(endpoint)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(
            PendingStudentRegistration.objects.filter(
                pk=self.student.pk,
            ).exists()
        )

        payment = PaymentProof.objects.create(
            pending_registration=self.student,
            transaction_id='pending-student-promotion',
            transaction_date='2026-01-01',
            amount=100,
            status='VERIFIED',
        )
        payment_transaction = PaymentTransaction.objects.create(
            pending_registration=self.student,
            tx_ref='pending-student-transaction',
            amount=100,
            payment_method='bank_transfer',
            status='PAID',
        )
        rollback = PaymentRollback.objects.create(
            payment=payment,
            pending_registration=self.student,
            rolled_by=self.registrar,
            reason='Test rollback record',
            amount=100,
            original_status='VERIFIED',
        )

        self.student.student_id = 'STU-NEW'
        self.student.save(update_fields=['student_id'])
        response = self.client.post(endpoint)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['is_enrolled'])
        promoted_student = StudentProfile.objects.get(user=self.student_user)
        self.assertEqual(promoted_student.student_id, 'STU-NEW')
        self.assertTrue(promoted_student.is_enrolled)
        self.assertFalse(
            PendingStudentRegistration.objects.filter(
                pk=self.student.pk,
            ).exists()
        )
        payment.refresh_from_db()
        payment_transaction.refresh_from_db()
        rollback.refresh_from_db()
        self.assertEqual(payment.student_id, promoted_student.pk)
        self.assertIsNone(payment.pending_registration_id)
        self.assertEqual(payment_transaction.student_id, promoted_student.pk)
        self.assertIsNone(payment_transaction.pending_registration_id)
        self.assertEqual(rollback.student_id, promoted_student.pk)
        self.assertIsNone(rollback.pending_registration_id)


class StudentDocumentReviewTests(TestCase):
    def setUp(self):
        self.student_user = User.objects.create_user(
            email='student@example.com',
            password='test-password',
            full_name='Test Student',
        )
        self.student = PendingStudentRegistration.objects.create(
            user=self.student_user,
            payment_status='VERIFIED',
        )
        self.registrar = User.objects.create_user(
            email='registrar@example.com',
            password='test-password',
            full_name='Test Registrar',
            role='REGISTRAR',
        )
        self.client = APIClient()

    def submit_freshman_documents(self):
        self.student.grade_8_certificate = SimpleUploadedFile(
            'grade-8.pdf',
            b'grade-8',
            content_type='application/pdf',
        )
        self.student.grade_12_certificate = SimpleUploadedFile(
            'grade-12.pdf',
            b'grade-12',
            content_type='application/pdf',
        )
        self.student.transcript = SimpleUploadedFile(
            'transcript.pdf',
            b'transcript',
            content_type='application/pdf',
        )
        self.student.documents_submitted = True
        self.student.documents_status = 'PENDING'
        self.student.save()

    @patch('accounts.views.send_notification')
    def test_senior_upload_saves_id_cgpa_and_supporting_pdf(self, _notify):
        self.student.registration_type = 'SENIOR'
        self.student.year = 2
        self.student.save(update_fields=['registration_type', 'year'])
        self.client.force_authenticate(self.student_user)

        response = self.client.post(
            '/api/auth/documents/upload/',
            {
                'cgpa': '3.45',
                'registration_document': SimpleUploadedFile(
                    'supporting-documents.pdf',
                    b'pdf-content',
                    content_type='application/pdf',
                ),
            },
            format='multipart',
        )

        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertFalse(self.student.national_id_number)
        self.assertEqual(str(self.student.cgpa), '3.45')
        self.assertTrue(self.student.registration_document.name)
        self.assertEqual(self.student.documents_status, 'PENDING')

        self.client.force_authenticate(self.registrar)
        review_response = self.client.get(
            f'/api/auth/registrar/students/{-self.student.id}/documents/'
        )
        self.assertEqual(review_response.status_code, 200)
        self.assertEqual(review_response.data['national_id_number'], '')
        self.assertEqual(review_response.data['cgpa'], '3.45')

    def test_senior_upload_requires_id_cgpa_and_pdf(self):
        self.student.registration_type = 'SENIOR'
        self.student.save(update_fields=['registration_type'])
        self.client.force_authenticate(self.student_user)

        response = self.client.post(
            '/api/auth/documents/upload/',
            {
                'registration_document': SimpleUploadedFile(
                    'supporting-documents.pdf',
                    b'pdf-content',
                    content_type='application/pdf',
                ),
            },
            format='multipart',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('CGPA', response.data['error'])
        self.student.refresh_from_db()
        self.assertFalse(self.student.documents_submitted)

    @patch('accounts.views.send_notification')
    def test_senior_registration_pending_without_a_file_can_submit_documents(self, _notify):
        self.student.registration_type = 'SENIOR'
        self.student.year = 3
        self.student.documents_submitted = True
        self.student.documents_status = 'PENDING'
        self.student.save(update_fields=[
            'registration_type',
            'year',
            'documents_submitted',
            'documents_status',
        ])
        self.client.force_authenticate(self.student_user)
        upload_url = '/api/auth/documents/upload/'

        response = self.client.post(
            upload_url,
            {'cgpa': '3.45'},
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.student.refresh_from_db()
        self.assertFalse(self.student.documents_submitted)
        self.assertEqual(self.student.documents_status, 'NOT_SUBMITTED')

        response = self.client.post(
            upload_url,
            {
                'cgpa': '3.45',
                'registration_document': SimpleUploadedFile(
                    'supporting-documents.pdf',
                    b'pdf-content',
                    content_type='application/pdf',
                ),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertTrue(self.student.registration_document.name)
        self.assertEqual(self.student.documents_status, 'PENDING')

    def test_registrar_cannot_review_documents_that_were_never_uploaded(self):
        self.client.force_authenticate(self.registrar)
        endpoint = f'/api/auth/registrar/students/{-self.student.id}/verify/'

        reject_response = self.client.post(
            endpoint,
            {'action': 'reject', 'reason': 'Please upload the documents'},
            format='json',
        )
        verify_response = self.client.post(
            endpoint,
            {'action': 'verify'},
            format='json',
        )

        self.assertEqual(reject_response.status_code, 400)
        self.assertEqual(verify_response.status_code, 400)
        self.student.refresh_from_db()
        self.assertFalse(self.student.documents_submitted)
        self.assertEqual(self.student.documents_status, 'NOT_SUBMITTED')

    @patch('accounts.views.send_notification')
    def test_rejection_notifies_student_and_resubmission_reopens_review(self, notify):
        self.submit_freshman_documents()
        self.client.force_authenticate(self.registrar)
        endpoint = f'/api/auth/registrar/students/{-self.student.id}/verify/'

        response = self.client.post(endpoint, {'action': 'reject'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.student.documents_status, 'PENDING')

        response = self.client.post(
            endpoint,
            {'action': 'reject', 'reason': 'Transcript is missing'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.documents_status, 'REJECTED')
        self.assertEqual(self.student.documents_rejection_reason, 'Transcript is missing')
        registrar_documents = self.client.get(
            f'/api/auth/registrar/students/{-self.student.id}/documents/'
        )
        self.assertEqual(registrar_documents.status_code, 200)
        self.assertEqual(
            registrar_documents.data['documents_rejection_reason'],
            'Transcript is missing',
        )
        notify.assert_called_once_with(
            recipient_user=self.student_user,
            title='❌ Documents Rejected',
            message='Your documents have been rejected. Reason: Transcript is missing. Please check and resubmit.',
            notification_type='SYSTEM_ALERT',
            link='/upload-documents',
        )

        self.client.force_authenticate(self.student_user)
        student_profile = self.client.get('/api/auth/profile/student/')
        self.assertEqual(student_profile.status_code, 200)
        self.assertEqual(
            student_profile.data['documents_rejection_reason'],
            'Transcript is missing',
        )
        upload_url = '/api/auth/documents/upload/'
        response = self.client.post(
            upload_url,
            {'transcript': SimpleUploadedFile('transcript.pdf', b'pdf-content', content_type='application/pdf')},
            format='multipart',
        )
        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.documents_status, 'PENDING')
        self.assertEqual(self.student.documents_rejection_reason, '')

        response = self.client.post(
            upload_url,
            {'transcript': SimpleUploadedFile('replacement.pdf', b'pdf-content', content_type='application/pdf')},
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)

    @patch('accounts.views.send_notification')
    def test_approved_documents_cannot_be_uploaded_again(self, _notify):
        self.submit_freshman_documents()
        self.client.force_authenticate(self.registrar)
        response = self.client.post(
            f'/api/auth/registrar/students/{-self.student.id}/verify/',
            {'action': 'verify'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_enrolled)
        self.assertIsNone(self.student.activated_at)
        self.assertTrue(
            PendingStudentRegistration.objects.filter(pk=self.student.pk).exists()
        )

        self.client.force_authenticate(self.student_user)
        response = self.client.post(
            '/api/auth/documents/upload/',
            {'transcript': SimpleUploadedFile('transcript.pdf', b'pdf-content', content_type='application/pdf')},
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)

    @patch('accounts.views.send_notification', side_effect=RuntimeError('notification unavailable'))
    def test_generate_student_id_handles_existing_id_collision(self, notify):
        year = timezone.now().year
        prefix = 'STU'
        format_string = '{prefix}{year}{seq_padded}'
        SystemConfig.objects.update_or_create(
            key='student_id_prefix',
            defaults={'value': prefix},
        )
        SystemConfig.objects.update_or_create(
            key='student_id_format',
            defaults={'value': format_string},
        )
        IDSequence.objects.create(prefix=prefix, year=year, last_number=2)

        existing_user = User.objects.create_user(
            email='existing@example.com',
            password='test-password',
            full_name='Existing Student',
        )
        StudentProfile.objects.create(
            user=existing_user,
            student_id=f'{prefix}{year}000003',
        )

        self.student.documents_verified = True
        self.student.save(update_fields=['documents_verified'])
        self.client.force_authenticate(self.registrar)

        response = self.client.post(
            f'/api/auth/registrar/students/{-self.student.id}/generate-id/',
            format='json',
        )

        expected_id = f'{prefix}{year}000003-{self.student.id}'
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['student_id'], expected_id)
        self.student.refresh_from_db()
        self.assertEqual(self.student.student_id, expected_id)

        retry_response = self.client.post(
            f'/api/auth/registrar/students/{-self.student.id}/generate-id/',
            format='json',
        )
        self.assertEqual(retry_response.status_code, 200)
        self.assertEqual(retry_response.data['student_id'], expected_id)
        notify.assert_called_once()
