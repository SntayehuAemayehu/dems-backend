from unittest.mock import Mock, patch
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import PendingStudentRegistration, StudentProfile, User
from courses.models import Course, Enrollment
from notifications.models import Notification
from payments.models import PaymentProof, PaymentTransaction
from payments.views import payment_submission_block_reason
from payments.payment_methods.chapa import ChapaMethod


class PaymentReceiptAccessTests(TestCase):
    def setUp(self):
        self.student_user = User.objects.create_user(
            email='receipt-student@example.com',
            password='test-password',
            full_name='Receipt Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(user=self.student_user)
        self.finance_user = User.objects.create_user(
            email='receipt-finance@example.com',
            password='test-password',
            full_name='Receipt Finance',
            role='FINANCE',
        )
        self.payment = PaymentProof.objects.create(
            student=self.student,
            transaction_id='receipt-access-test',
            transaction_date='2026-01-01',
            receipt_image=SimpleUploadedFile(
                'receipt.png',
                b'receipt-content',
                content_type='image/png',
            ),
        )

    def tearDown(self):
        if self.payment.receipt_image:
            self.payment.receipt_image.delete(save=False)

    def test_student_and_finance_can_read_receipt_for_any_review_status(self):
        client = APIClient()
        client.force_authenticate(self.student_user)
        receipt_url = f'/api/payments/{self.payment.id}/receipt/'

        for payment_status in ['PENDING', 'VERIFIED', 'REJECTED']:
            self.payment.status = payment_status
            self.payment.save(update_fields=['status'])

            payment_list = client.get('/api/payments/proofs/')
            self.assertEqual(payment_list.status_code, 200)
            self.assertEqual(payment_list.data[0]['status'], payment_status)
            self.assertTrue(payment_list.data[0]['receipt_image'])

            response = client.get(receipt_url)

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Content-Type'], 'image/png')
            self.assertEqual(b''.join(response.streaming_content), b'receipt-content')

        client.force_authenticate(self.finance_user)
        payment_list = client.get('/api/payments/proofs/')
        self.assertEqual(payment_list.status_code, 200)
        self.assertEqual(payment_list.data[0]['status'], 'REJECTED')
        self.assertTrue(payment_list.data[0]['receipt_image'])
        response = client.get(receipt_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertEqual(b''.join(response.streaming_content), b'receipt-content')


class PaymentSubmissionEligibilityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='student@example.com',
            password='test-password',
            full_name='Test Student',
        )
        self.student = StudentProfile.objects.create(
            user=self.user,
            payment_status='VERIFIED',
        )
        self.payment = PaymentProof.objects.create(
            student=self.student,
            transaction_id='verified-payment',
            transaction_date='2026-01-01',
            status='VERIFIED',
        )
        self.course = Course.objects.create(
            course_code='TEST101',
            title='Test Course',
        )

    def test_verified_payment_blocks_submission_regardless_of_enrollment(self):
        self.assertIsNotNone(payment_submission_block_reason(self.student))

        Enrollment.objects.create(
            student=self.student,
            course=self.course,
            status='ACTIVE',
        )
        self.assertIsNotNone(payment_submission_block_reason(self.student))

        self.student.payment_status = 'PENDING'
        self.student.save(update_fields=['payment_status'])
        self.assertIsNotNone(payment_submission_block_reason(self.student))

    def test_pending_proof_blocks_submission_but_rejected_proof_does_not(self):
        self.student.payment_status = 'PENDING'
        self.student.save(update_fields=['payment_status'])
        self.payment.status = 'REJECTED'
        self.payment.save(update_fields=['status'])
        self.assertIsNone(payment_submission_block_reason(self.student))

        self.payment.status = 'PENDING'
        self.payment.save(update_fields=['status'])
        self.assertIsNotNone(payment_submission_block_reason(self.student))

    def test_payment_for_an_older_term_does_not_block_the_new_term(self):
        self.payment.payment_type = 'SEMESTER'
        self.payment.semester = '1'
        self.payment.academic_year = '2025/2026'
        self.payment.save(update_fields=['payment_type', 'semester', 'academic_year'])

        self.assertIsNotNone(
            payment_submission_block_reason(self.student, '1', '2025/2026')
        )
        self.assertIsNone(
            payment_submission_block_reason(self.student, '2', '2025/2026')
        )

    def test_pending_transaction_blocks_retry_but_failed_transaction_does_not(self):
        self.payment.status = 'REJECTED'
        self.payment.save(update_fields=['status'])
        self.student.payment_status = 'PENDING'
        self.student.save(update_fields=['payment_status'])
        transaction = PaymentTransaction.objects.create(
            student=self.student,
            tx_ref='retryable-payment',
            amount=100,
            payment_method='chapa',
            status='PENDING',
        )

        self.assertIsNotNone(payment_submission_block_reason(self.student))

        transaction.status = 'FAILED'
        transaction.save(update_fields=['status'])
        self.assertIsNone(payment_submission_block_reason(self.student))

    def test_initialize_rejects_pending_transaction_and_allows_failed_retry(self):
        self.payment.status = 'REJECTED'
        self.payment.save(update_fields=['status'])
        client = APIClient()
        client.force_authenticate(self.user)
        transaction = PaymentTransaction.objects.create(
            student=self.student,
            tx_ref='retryable-payment',
            amount=100,
            payment_method='chapa',
            status='PENDING',
        )
        payment_method = Mock()
        payment_method.initialize_payment.return_value = {
            'success': True,
            'reference': 'new-payment',
        }

        with patch('payments.views.get_payment_method', return_value=payment_method):
            pending_response = client.post(
                '/api/payments/initialize/',
                {'method': 'chapa', 'amount': 100},
                format='json',
            )
            self.assertEqual(pending_response.status_code, 409)
            payment_method.initialize_payment.assert_not_called()

            transaction.status = 'FAILED'
            transaction.save(update_fields=['status'])
            retry_response = client.post(
                '/api/payments/initialize/',
                {'method': 'chapa', 'amount': 100},
                format='json',
            )

        self.assertEqual(retry_response.status_code, 200)
        payment_method.initialize_payment.assert_called_once()


class PendingStudentPaymentTests(TestCase):
    def test_expired_pending_student_cannot_submit_payment(self):
        student_user = User.objects.create_user(
            email='expired-payment@example.com',
            password='test-password',
            full_name='Expired Payment Student',
            role='STUDENT',
        )
        pending_student = PendingStudentRegistration.objects.create(
            user=student_user,
            expires_at=timezone.now() - timedelta(seconds=1),
        )

        self.assertIn(
            'expired',
            payment_submission_block_reason(pending_student).lower(),
        )

    def test_finance_can_verify_pending_students_payment_without_creating_profile(self):
        student_user = User.objects.create_user(
            email='pending-payment@example.com',
            password='test-password',
            full_name='Pending Payment Student',
            role='STUDENT',
        )
        pending_student = PendingStudentRegistration.objects.create(user=student_user)
        payment = PaymentProof.objects.create(
            pending_registration=pending_student,
            transaction_id='pending-payment-verification',
            transaction_date='2026-01-01',
            amount=100,
        )
        finance_user = User.objects.create_user(
            email='pending-payment-finance@example.com',
            password='test-password',
            full_name='Finance User',
            role='FINANCE',
        )
        client = APIClient()
        client.force_authenticate(finance_user)

        with patch('payments.views.send_notification'):
            response = client.post(
                f'/api/payments/proofs/{payment.pk}/verify/',
                {'action': 'approve'},
                format='json',
            )

        self.assertEqual(response.status_code, 200)
        pending_student.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(pending_student.payment_status, 'VERIFIED')
        self.assertEqual(payment.pending_registration_id, pending_student.pk)
        self.assertIsNone(payment.student_id)
        self.assertFalse(StudentProfile.objects.filter(user=student_user).exists())


class FinanceSemesterPaymentVerificationTests(TestCase):
    def test_verified_returning_student_payment_notifies_student_and_registrar(self):
        student_user = User.objects.create_user(
            email='returning-student@example.com',
            password='test-password',
            full_name='Returning Student',
            role='STUDENT',
        )
        student = StudentProfile.objects.create(user=student_user, is_enrolled=True)
        finance_user = User.objects.create_user(
            email='semester-finance@example.com',
            password='test-password',
            full_name='Finance Officer',
            role='FINANCE',
        )
        User.objects.create_user(
            email='semester-registrar@example.com',
            password='test-password',
            full_name='Semester Registrar',
            role='REGISTRAR',
        )
        payment = PaymentProof.objects.create(
            student=student,
            transaction_id='returning-semester-payment',
            transaction_date='2026-01-01',
            payment_type='SEMESTER',
            semester='2',
            academic_year='2026/2027',
            status='PENDING',
        )
        client = APIClient()
        client.force_authenticate(finance_user)

        response = client.post(
            f'/api/payments/proofs/{payment.id}/verify/',
            {'action': 'approve'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'VERIFIED')
        self.assertTrue(Notification.objects.filter(
            recipient=student_user,
            title='Payment Verified - Awaiting Registration',
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient__role='REGISTRAR',
            title='Student Payment Verified - Registration Required',
        ).exists())


class ChapaPaymentRetryTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(
            email='chapa-retry@example.com',
            password='test-password',
            full_name='Chapa Retry Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(user=user)
        self.transaction = PaymentTransaction.objects.create(
            student=self.student,
            tx_ref='chapa-failed-payment',
            amount=100,
            payment_method='chapa',
            status='PENDING',
            response_data={'checkout_url': 'https://example.test/checkout'},
        )

    @patch('payments.payment_methods.chapa.requests.get')
    def test_terminal_chapa_failure_releases_transaction_for_retry(self, get):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            'status': 'success',
            'data': {'status': 'failed'},
        }
        get.return_value = response

        result = ChapaMethod().verify_payment(self.transaction.tx_ref)

        self.assertFalse(result['success'])
        self.transaction.refresh_from_db()
        self.assertEqual(self.transaction.status, 'FAILED')
        self.assertEqual(
            self.transaction.response_data['checkout_url'],
            'https://example.test/checkout',
        )

    @patch('payments.payment_methods.chapa.requests.get')
    def test_chapa_confirmation_creates_pending_proof_for_finance_review(self, get):
        self.transaction.response_data.update({
            'payment_type': 'SEMESTER',
            'semester': '2',
            'academic_year': '2026/2027',
        })
        self.transaction.save(update_fields=['response_data'])
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            'status': 'success',
            'data': {'status': 'success'},
        }
        get.return_value = response

        result = ChapaMethod().verify_payment(self.transaction.tx_ref)

        self.assertTrue(result['success'])
        proof = PaymentProof.objects.get(transaction_id=self.transaction.tx_ref)
        self.assertEqual(proof.status, 'PENDING')
        self.assertEqual(proof.payment_type, 'SEMESTER')
        self.assertEqual(proof.semester, '2')
        self.assertEqual(proof.academic_year, '2026/2027')
        self.assertNotEqual(self.student.payment_status, 'VERIFIED')
