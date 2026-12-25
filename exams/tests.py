import gzip
import json
import plistlib
import re
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from accounts.models import Department, StudentProfile, TeacherProfile, User
from courses.models import Course, Enrollment
from exams.models import Exam, ExamAttempt, ExaminerAssignment, Question, SEBSession
from exams.serializers import ExamSerializer
from exams.seb_service import build_seb_config, generate_seb_file
from exams.views import SEBDownloadView
from exams.consumers import ExamProctorConsumer
from proctoring.models import ProctorImage


class StartExamViewTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            email='student@example.com',
            password='test-password',
            full_name='Test Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.user,
            department='Computer Science',
            is_enrolled=True,
        )
        self.department = Department.objects.create(
            name='Computer Science',
            code='CS',
        )
        self.course = Course.objects.create(
            course_code='CS101',
            title='Introduction to Computer Science',
            department=self.department,
        )
        self.exam = Exam.objects.create(
            course=self.course,
            title='Test Exam',
            start_time=timezone.now() - timezone.timedelta(minutes=1),
            end_time=timezone.now() + timezone.timedelta(hours=1),
            is_published=True,
        )
        self.enrollment = Enrollment.objects.create(
            student=self.student,
            course=self.course,
            status='ACTIVE',
            percentage_score=0,
        )
        self.question = Question.objects.create(
            exam=self.exam,
            text='Test question',
            correct_answer='Correct',
            marks=1,
        )
        self.client.force_authenticate(user=self.user)

    def test_start_exam_allows_enrolled_course_without_department(self):
        self.course.department = None
        self.course.save(update_fields=['department'])

        response = self.client.post(f'/api/exams/{self.exam.id}/start/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('attempt_id', response.data)

    def test_start_exam_creates_attempt_for_valid_course(self):
        response = self.client.post(f'/api/exams/{self.exam.id}/start/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('attempt_id', response.data)
        self.assertEqual(response.data['questions'][0]['text'], 'Test question')

    def test_start_exam_allows_enrolled_student_without_a_recorded_grade(self):
        self.enrollment.percentage_score = None
        self.enrollment.save(update_fields=['percentage_score'])

        response = self.client.post(f'/api/exams/{self.exam.id}/start/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('attempt_id', response.data)

    def test_zero_course_grade_is_eligible_for_exam_access(self):
        self.enrollment.percentage_score = 0
        self.enrollment.save(update_fields=['percentage_score'])

        response = self.client.post(f'/api/exams/{self.exam.id}/start/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('attempt_id', response.data)

    def test_student_exam_list_includes_published_enrolled_course_exam(self):
        response = self.client.get('/api/exams/')

        self.assertEqual(response.status_code, 200)
        exams = response.data.get('results', response.data)
        self.assertIn(self.exam.id, [exam['id'] for exam in exams])

    def test_student_without_course_enrollment_cannot_see_or_open_exam(self):
        self.enrollment.status = 'DROPPED'
        self.enrollment.save(update_fields=['status'])

        list_response = self.client.get('/api/exams/')
        self.assertEqual(list_response.status_code, 200)
        exams = list_response.data.get('results', list_response.data)
        self.assertNotIn(self.exam.id, [exam['id'] for exam in exams])

        detail_response = self.client.get(f'/api/exams/{self.exam.id}/')
        self.assertEqual(detail_response.status_code, 404)

        question_response = self.client.get(f'/api/exams/{self.exam.id}/questions/')
        self.assertEqual(question_response.status_code, 200)
        questions = question_response.data.get('results', question_response.data)
        self.assertEqual(questions, [])

        start_response = self.client.post(f'/api/exams/{self.exam.id}/start/')
        self.assertEqual(start_response.status_code, 400)
        self.assertIn('not enrolled', start_response.data['error'])

    def test_student_exam_list_allows_enrolled_student_without_a_grade(self):
        self.enrollment.percentage_score = None
        self.enrollment.save(update_fields=['percentage_score'])

        response = self.client.get('/api/exams/')

        self.assertEqual(response.status_code, 200)
        exams = response.data.get('results', response.data)
        exam = next(row for row in exams if row['id'] == self.exam.id)
        self.assertTrue(exam['can_take_exam'])
        self.assertEqual(exam['exam_access_reason'], '')

    @patch('exams.views.send_notification')
    def test_submitted_exam_score_is_saved_and_returned_in_student_results(self, _send_notification):
        self.exam.exam_type = 'QUIZ'
        self.exam.save(update_fields=['exam_type'])

        start_response = self.client.post(f'/api/exams/{self.exam.id}/start/')
        self.assertEqual(start_response.status_code, 200)

        submit_response = self.client.post(
            f"/api/exams/attempt/{start_response.data['attempt_id']}/submit/",
            {'answers': {str(self.question.id): self.question.correct_answer}},
            format='json',
        )
        self.assertEqual(submit_response.status_code, 200)
        self.assertEqual(float(submit_response.data['score']), 1)
        attempt = ExamAttempt.objects.get(id=start_response.data['attempt_id'])
        self.assertEqual(attempt.status, 'GRADED')
        self.assertEqual(
            self.client.post(f'/api/exams/{self.exam.id}/start/').status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                f'/api/exams/attempt/{attempt.id}/submit/',
                {'answers': {str(self.question.id): self.question.correct_answer}},
                format='json',
            ).status_code,
            400,
        )

        results_response = self.client.get('/api/exams/results/')
        self.assertEqual(results_response.status_code, 200)
        self.assertEqual(len(results_response.data), 1)
        self.assertEqual(float(results_response.data[0]['score']), 1)

        self.enrollment.refresh_from_db()
        self.assertEqual(float(self.enrollment.total_marks_obtained), 1)
        self.assertEqual(float(self.enrollment.total_marks_possible), 1)

        course_results_response = self.client.get('/api/courses/my-grades/')
        self.assertEqual(course_results_response.status_code, 200)
        self.assertEqual(
            course_results_response.data['courses'][0]['assessment_grades']['quiz'],
            {'obtained': 1.0, 'possible': 1.0},
        )

    @patch('exams.views.send_notification')
    def test_mcq_letter_answer_is_graded_against_option_letter_and_text(self, _send_notification):
        self.question.type = 'MCQ'
        self.question.options = ['Alpha', 'Beta', 'Gamma', 'Delta']
        self.question.correct_answer = 'B'
        self.question.save(update_fields=['type', 'options', 'correct_answer'])

        start_response = self.client.post(f'/api/exams/{self.exam.id}/start/')
        self.assertEqual(start_response.status_code, 200)

        submit_response = self.client.post(
            f"/api/exams/attempt/{start_response.data['attempt_id']}/submit/",
            {'answers': {str(self.question.id): 'B'}},
            format='json',
        )

        self.assertEqual(submit_response.status_code, 200)
        self.assertEqual(float(submit_response.data['score']), 1)
        answer = self.question.answer_set.get()
        self.assertTrue(answer.is_correct)
        self.assertEqual(float(answer.marks_obtained), 1)

    def test_student_exam_list_uses_enrollment_not_department_label(self):
        self.student.department = 'Different Department Label'
        self.student.save(update_fields=['department'])

        response = self.client.get('/api/exams/')

        self.assertEqual(response.status_code, 200)
        exams = response.data.get('results', response.data)
        self.assertIn(self.exam.id, [exam['id'] for exam in exams])

    def test_student_exam_list_includes_completed_course_enrollment(self):
        enrollment = Enrollment.objects.get(student=self.student, course=self.course)
        enrollment.status = 'COMPLETED'
        enrollment.save(update_fields=['status'])

        response = self.client.get('/api/exams/')

        self.assertEqual(response.status_code, 200)
        exams = response.data.get('results', response.data)
        self.assertIn(self.exam.id, [exam['id'] for exam in exams])

    def test_exam_results_include_exam_type_and_course_identity(self):
        self.exam.exam_type = 'QUIZ'
        self.exam.save(update_fields=['exam_type'])
        attempt = ExamAttempt.objects.create(
            student=self.student,
            exam=self.exam,
            status='GRADED',
            score=8,
            total_marks=10,
        )

        response = self.client.get('/api/exams/results/')

        self.assertEqual(response.status_code, 200)
        result = next(row for row in response.data if row['id'] == attempt.id)
        self.assertEqual(result['exam_type'], 'QUIZ')
        self.assertEqual(result['course_id'], self.course.id)
        self.assertEqual(result['course_code'], self.course.course_code)

    def test_completed_flagged_attempt_still_appears_in_student_results(self):
        attempt = ExamAttempt.objects.create(
            student=self.student,
            exam=self.exam,
            status='FLAGGED',
            score=8,
            total_marks=10,
        )
        ExamAttempt.objects.create(
            student=self.student,
            exam=self.exam,
            status='FLAGGED',
        )

        response = self.client.get('/api/exams/results/')

        self.assertEqual(response.status_code, 200)
        self.assertIn(attempt.id, [row['id'] for row in response.data])
        self.assertEqual(len(response.data), 1)

    def test_seb_launch_status_reports_submitted_attempt_for_its_student(self):
        session = SEBSession.objects.create(
            student=self.student,
            exam=self.exam,
            expires_at=timezone.now() + timezone.timedelta(minutes=5),
        )
        attempt = ExamAttempt.objects.create(
            student=self.student,
            exam=self.exam,
            status='SUBMITTED',
            score=8,
            total_marks=10,
        )
        session.attempt = attempt
        session.used = True
        session.save(update_fields=['attempt', 'used'])

        response = self.client.get(f'/api/exams/seb-launch/{session.id}/status/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'SUBMITTED')
        self.assertTrue(response.data['completed'])
        self.assertFalse(response.data['expired'])

    @override_settings(SEB_ENABLED=True)
    def test_normal_browser_config_request_does_not_download_seb_file(self):
        response = self.client.get(
            f'/api/exams/{self.exam.id}/seb-config.seb',
            secure=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/html; charset=utf-8')
        self.assertNotIn('attachment', response.get('Content-Disposition', ''))
        content = response.content.decode()
        self.assertIn('window.location.replace("sebs://', content)
        self.assertNotIn('Open this exam in Safe Exam Browser', content)
        self.assertNotIn('Open Safe Exam Browser', content)

    def test_student_with_completed_enrollment_can_start_exam(self):
        enrollment = Enrollment.objects.get(student=self.student, course=self.course)
        enrollment.status = 'COMPLETED'
        enrollment.save(update_fields=['status'])

        response = self.client.post(f'/api/exams/{self.exam.id}/start/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('attempt_id', response.data)

    def test_seb_exam_requires_a_session_bound_to_the_student(self):
        self.exam.seb_enabled = True
        self.exam.save(update_fields=['seb_enabled'])

        response = self.client.post(f'/api/exams/{self.exam.id}/start/')
        self.assertEqual(response.status_code, 403)

        session = SEBSession.objects.create(
            student=self.student,
            exam=self.exam,
            expires_at=timezone.now() + timezone.timedelta(minutes=5),
        )
        self.client.cookies['seb_session_id'] = str(session.id)
        response = self.client.post(f'/api/exams/{self.exam.id}/start/')

        self.assertEqual(response.status_code, 200)
        session.refresh_from_db()
        self.assertTrue(session.used)
        self.assertIsNotNone(session.attempt_id)

    @override_settings(SEB_ENABLED=True, FRONTEND_URL='https://dems-frontend.onrender.com')
    def test_seb_launch_signs_student_in_without_password_once(self):
        launch_response = self.client.post(f'/api/exams/{self.exam.id}/seb-launch/')
        self.assertEqual(launch_response.status_code, 201)
        self.assertIn('launch_id', launch_response.data)
        self.assertIn(
            f'/api/exams/{self.exam.id}/seb-config.seb?launch_id=',
            launch_response.data['seb_file_url'],
        )
        launch_id = launch_response.data['seb_file_url'].split('launch_id=')[1]

        unauthenticated_client = APIClient()
        config_response = unauthenticated_client.get(
            f'/api/exams/{self.exam.id}/seb-config.seb?launch_id={launch_id}',
            HTTP_USER_AGENT='SEB/3.5.0 (Windows)',
        )
        self.assertEqual(config_response.status_code, 200)
        self.assertEqual(config_response['Content-Type'], 'application/seb')
        self.assertIn('.seb"', config_response['Content-Disposition'])

        entry_response = unauthenticated_client.get(
            f'/api/exams/{self.exam.id}/seb-entry/?launch_id={launch_id}'
        )
        self.assertEqual(entry_response.status_code, 302)
        self.assertEqual(
            entry_response['Location'],
            f'https://dems-frontend.onrender.com/login?seb_return=/exams/{self.exam.id}/start&seb_session={launch_id}',
        )

        login_response = unauthenticated_client.post(
            f'/api/exams/{self.exam.id}/seb-login/',
            {'launch_id': launch_id},
            format='json',
        )
        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(login_response.data['user']['id'], self.user.id)
        self.assertTrue(login_response.data['access'])
        self.assertTrue(login_response.data['refresh'])

        session = SEBSession.objects.get(id=launch_id)
        self.assertTrue(session.login_used)
        reused_login_response = unauthenticated_client.post(
            f'/api/exams/{self.exam.id}/seb-login/',
            {'launch_id': launch_id},
            format='json',
        )
        self.assertEqual(reused_login_response.status_code, 403)

        response = self.client.post(
            f'/api/exams/{self.exam.id}/start/',
            {'seb_session_id': launch_id},
            format='json',
        )
        self.assertEqual(response.status_code, 200)

    def test_live_monitoring_returns_user_id_for_matching_web_rtc_stream(self):
        ExamAttempt.objects.create(
            student=self.student,
            exam=self.exam,
            status='IN_PROGRESS',
        )
        teacher = User.objects.create_user(
            email='teacher@example.com',
            password='test-password',
            full_name='Test Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        self.client.force_authenticate(user=teacher)

        response = self.client.get(f'/api/exams/{self.exam.id}/live-monitoring/')

        self.assertEqual(response.status_code, 200)
        student = response.data['students'][0]
        self.assertEqual(student['user_id'], self.user.id)

    def test_course_instructor_can_update_exam_and_question_during_live_exam(self):
        teacher = User.objects.create_user(
            email='teacher@example.com',
            password='test-password',
            full_name='Test Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        self.exam.created_by = teacher
        self.exam.save(update_fields=['created_by'])
        question = self.exam.questions.first()
        self.client.force_authenticate(user=teacher)

        exam_response = self.client.patch(
            f'/api/exams/{self.exam.id}/',
            {'title': 'Updated live exam'},
            format='json',
        )
        question_response = self.client.patch(
            f'/api/exams/questions/{question.id}/',
            {'text': 'Updated live question', 'type': 'SHORT'},
            format='json',
        )

        self.assertEqual(exam_response.status_code, 200)
        self.assertEqual(question_response.status_code, 200)
        self.exam.refresh_from_db()
        question.refresh_from_db()
        self.assertEqual(self.exam.title, 'Updated live exam')
        self.assertEqual(question.text, 'Updated live question')

    def test_teacher_can_filter_proctor_images_by_exam_type(self):
        quiz = Exam.objects.create(
            course=self.course,
            title='Quiz',
            exam_type='QUIZ',
            start_time=timezone.now() - timezone.timedelta(hours=2),
            end_time=timezone.now() - timezone.timedelta(hours=1),
        )
        final = Exam.objects.create(
            course=self.course,
            title='Final',
            exam_type='FINAL',
            start_time=timezone.now() - timezone.timedelta(hours=2),
            end_time=timezone.now() - timezone.timedelta(hours=1),
        )
        quiz_attempt = ExamAttempt.objects.create(
            student=self.student,
            exam=quiz,
            status='SUBMITTED',
        )
        final_attempt = ExamAttempt.objects.create(
            student=self.student,
            exam=final,
            status='SUBMITTED',
        )
        ProctorImage.objects.create(attempt=quiz_attempt, image='proctor_images/quiz.jpg')
        ProctorImage.objects.create(attempt=final_attempt, image='proctor_images/final.jpg')
        teacher = User.objects.create_user(
            email='teacher@example.com',
            password='test-password',
            full_name='Test Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        self.client.force_authenticate(user=teacher)

        quiz_response = self.client.get(
            f'/api/exams/course/{self.course.id}/proctoring-images/?exam_type=QUIZ&student_id={self.student.id}'
        )
        final_response = self.client.get(
            f'/api/exams/course/{self.course.id}/proctoring-images/?exam_type=FINAL&student_id={self.student.id}'
        )

        self.assertEqual(quiz_response.status_code, 200)
        self.assertEqual(quiz_response.data['total_images'], 1)
        self.assertEqual(quiz_response.data['exam_type'], 'QUIZ')
        self.assertEqual(quiz_response.data['images'][0]['exam_title'], 'Quiz')
        self.assertEqual(final_response.data['exam_type'], 'FINAL')
        self.assertEqual(final_response.status_code, 200)
        self.assertEqual(final_response.data['total_images'], 1)
        self.assertEqual(final_response.data['images'][0]['exam_title'], 'Final')


class ExaminerAssignmentViewTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department = Department.objects.create(name='Mathematics', code='MATH')
        self.instructor = User.objects.create_user(
            email='instructor@example.com',
            password='test-password',
            full_name='Course Instructor',
            role='TEACHER',
        )
        self.examiner = User.objects.create_user(
            email='examiner@example.com',
            password='test-password',
            full_name='Department Examiner',
            role='TEACHER',
        )
        TeacherProfile.objects.create(user=self.examiner, department=self.department.name)
        self.other_examiner = User.objects.create_user(
            email='other@example.com',
            password='test-password',
            full_name='Other Department Teacher',
            role='TEACHER',
        )
        TeacherProfile.objects.create(user=self.other_examiner, department='Physics')
        self.course = Course.objects.create(
            course_code='MATH101',
            title='Mathematics',
            department=self.department,
            instructor=self.instructor,
        )
        self.exam = Exam.objects.create(
            course=self.course,
            title='Midterm',
            created_by=self.instructor,
            start_time=timezone.now() - timezone.timedelta(minutes=1),
            end_time=timezone.now() + timezone.timedelta(hours=1),
        )
        self.students = []
        self.attempts = []
        for index in range(2):
            user = User.objects.create_user(
                email=f'student{index}@example.com',
                password='test-password',
                full_name=f'Student {index}',
                role='STUDENT',
            )
            profile = StudentProfile.objects.create(user=user, department=self.department.name)
            self.students.append(user)
            self.attempts.append(ExamAttempt.objects.create(
                student=profile,
                exam=self.exam,
                status='IN_PROGRESS',
            ))

    def test_instructor_assigns_only_selected_active_students_to_department_teacher(self):
        self.client.force_authenticate(user=self.instructor)
        response = self.client.post(
            f'/api/exams/{self.exam.id}/examiner-assignments/',
            {'examiner_id': str(self.examiner.id), 'attempt_ids': [self.attempts[0].id]},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['assigned_count'], 1)
        self.assertTrue(ExaminerAssignment.objects.filter(
            exam=self.exam,
            attempt=self.attempts[0],
            examiner=self.examiner,
        ).exists())
        self.assertFalse(ExaminerAssignment.objects.filter(attempt=self.attempts[1]).exists())

        self.client.force_authenticate(user=self.examiner)
        monitoring = self.client.get(f'/api/exams/{self.exam.id}/live-monitoring/')
        self.assertEqual(monitoring.status_code, 200)
        self.assertEqual([row['attempt_id'] for row in monitoring.data['students']], [self.attempts[0].id])
        self.assertEqual(
            monitoring.data['students'][0]['assigned_examiner_name'],
            self.examiner.full_name,
        )
        exam_list = self.client.get('/api/exams/')
        exam_ids = [row['id'] for row in exam_list.data.get('results', exam_list.data)]
        self.assertIn(self.exam.id, exam_ids)

        question = Question.objects.create(exam=self.exam, text='Original question')
        exam_update = self.client.patch(
            f'/api/exams/{self.exam.id}/',
            {'title': 'Changed title'},
            format='json',
        )
        question_update = self.client.patch(
            f'/api/exams/questions/{question.id}/',
            {'text': 'Changed question'},
            format='json',
        )
        self.assertEqual(exam_update.status_code, 403)
        self.assertEqual(question_update.status_code, 403)

    def test_instructor_cannot_assign_teacher_from_another_department(self):
        self.client.force_authenticate(user=self.instructor)
        response = self.client.post(
            f'/api/exams/{self.exam.id}/examiner-assignments/',
            {'examiner_id': self.other_examiner.id, 'attempt_ids': [self.attempts[0].id]},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ExaminerAssignment.objects.exists())

    def test_unassigned_teacher_cannot_monitor_exam(self):
        self.client.force_authenticate(user=self.other_examiner)

        response = self.client.get(f'/api/exams/{self.exam.id}/live-monitoring/')

        self.assertEqual(response.status_code, 403)


class ExamProctorConsumerJoinTests(IsolatedAsyncioTestCase):
    async def test_authorized_teacher_join_is_forwarded_to_active_student(self):
        consumer = ExamProctorConsumer()
        consumer.user = SimpleNamespace(id=12, role='STUDENT')
        consumer.send = AsyncMock()
        consumer.can_signal_to_staff = AsyncMock(return_value=True)

        await consumer.user_join({
            'user': 'Exam teacher',
            'role': 'TEACHER',
            'user_id': 34,
        })

        consumer.can_signal_to_staff.assert_awaited_once_with(34)
        payload = json.loads(consumer.send.await_args.kwargs['text_data'])
        self.assertEqual(payload['type'], 'user_join')
        self.assertEqual(payload['role'], 'TEACHER')
        self.assertEqual(payload['user_id'], 34)

    async def test_unassigned_teacher_join_is_not_forwarded_to_student(self):
        consumer = ExamProctorConsumer()
        consumer.user = SimpleNamespace(id=12, role='STUDENT')
        consumer.send = AsyncMock()
        consumer.can_signal_to_staff = AsyncMock(return_value=False)

        await consumer.user_join({
            'user': 'Other teacher',
            'role': 'TEACHER',
            'user_id': 34,
        })

        consumer.send.assert_not_awaited()

    async def test_authorized_teacher_can_request_student_stream_refresh(self):
        consumer = ExamProctorConsumer()
        consumer.user = SimpleNamespace(id=12, role='STUDENT')
        consumer.send = AsyncMock()
        consumer.has_active_attempt = AsyncMock(return_value=True)
        consumer.can_signal_to_staff = AsyncMock(return_value=True)

        await consumer.request_student_streams({'requester_id': 34})

        consumer.can_signal_to_staff.assert_awaited_once_with(34)
        payload = json.loads(consumer.send.await_args.kwargs['text_data'])
        self.assertEqual(payload, {'type': 'stream_request', 'sender_id': 34})

    async def test_stream_refresh_is_not_sent_without_active_attempt(self):
        consumer = ExamProctorConsumer()
        consumer.user = SimpleNamespace(id=12, role='STUDENT')
        consumer.send = AsyncMock()
        consumer.has_active_attempt = AsyncMock(return_value=False)
        consumer.can_signal_to_staff = AsyncMock(return_value=True)

        await consumer.request_student_streams({'requester_id': 34})

        consumer.send.assert_not_awaited()

    async def test_hand_raise_is_forwarded_to_authorized_teacher(self):
        consumer = ExamProctorConsumer()
        consumer.user = SimpleNamespace(id=34, role='TEACHER')
        consumer.send = AsyncMock()
        consumer.can_view_student = AsyncMock(return_value=True)

        await consumer.student_hand_state({'user_id': 12, 'raised': True})

        consumer.can_view_student.assert_awaited_once_with(12)
        payload = json.loads(consumer.send.await_args.kwargs['text_data'])
        self.assertEqual(payload, {'type': 'hand_state', 'user_id': 12, 'raised': True})

    async def test_proctor_alert_is_not_sent_to_unauthorized_teacher(self):
        consumer = ExamProctorConsumer()
        consumer.user = SimpleNamespace(id=34, role='TEACHER')
        consumer.send = AsyncMock()
        consumer.can_view_student = AsyncMock(return_value=False)

        await consumer.proctor_alert({
            'student_id': 12,
            'student_name': 'Student',
            'event_type': 'PHONE_DETECTED',
            'message': 'Mobile phone detected',
        })

        consumer.send.assert_not_awaited()


class StartExamProctorImageTests(TestCase):
    def setUp(self):
        StartExamViewTests.setUp(self)

    def test_teacher_can_list_students_and_filter_images_by_student(self):
        quiz = Exam.objects.create(
            course=self.course,
            title='Quiz',
            exam_type='QUIZ',
            start_time=timezone.now() - timezone.timedelta(hours=2),
            end_time=timezone.now() - timezone.timedelta(hours=1),
        )
        first_attempt = ExamAttempt.objects.create(
            student=self.student,
            exam=quiz,
            status='SUBMITTED',
        )
        second_user = User.objects.create_user(
            email='second-student@example.com',
            password='test-password',
            full_name='Second Student',
            role='STUDENT',
        )
        second_student = StudentProfile.objects.create(
            user=second_user,
            department='Computer Science',
            is_enrolled=True,
        )
        second_attempt = ExamAttempt.objects.create(
            student=second_student,
            exam=quiz,
            status='SUBMITTED',
        )
        ProctorImage.objects.create(attempt=first_attempt, image='proctor_images/first.jpg')
        ProctorImage.objects.create(attempt=second_attempt, image='proctor_images/second.jpg')
        teacher = User.objects.create_user(
            email='teacher@example.com',
            password='test-password',
            full_name='Test Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        self.client.force_authenticate(user=teacher)

        students_response = self.client.get(
            f'/api/exams/course/{self.course.id}/proctoring-images/?exam_type=QUIZ'
        )
        selected_student_response = self.client.get(
            f'/api/exams/course/{self.course.id}/proctoring-images/?exam_type=QUIZ&student_id={second_student.id}'
        )

        self.assertEqual(students_response.status_code, 200)
        self.assertEqual(
            {student['name'] for student in students_response.data['students']},
            {'Test Student', 'Second Student'},
        )
        self.assertEqual(students_response.data['total_images'], 2)
        self.assertEqual(selected_student_response.status_code, 200)
        self.assertEqual(selected_student_response.data['total_images'], 1)
        self.assertEqual(
            selected_student_response.data['images'][0]['student_name'],
            'Second Student',
        )

    def test_student_cannot_view_teacher_proctoring_image_collection(self):
        response = self.client.get(
            f'/api/exams/course/{self.course.id}/proctoring-images/?exam_type=QUIZ'
        )

        self.assertEqual(response.status_code, 403)

    def test_student_can_start_enrolled_exam_when_department_label_differs(self):
        self.student.department = 'Different Department Label'
        self.student.save(update_fields=['department'])

        response = self.client.post(f'/api/exams/{self.exam.id}/start/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('attempt_id', response.data)

    def test_student_with_active_enrollment_can_load_and_start_exam(self):
        self.student.is_enrolled = False
        self.student.save(update_fields=['is_enrolled'])

        list_response = self.client.get('/api/exams/')
        self.assertEqual(list_response.status_code, 200)
        exams = list_response.data.get('results', list_response.data)
        self.assertIn(self.exam.id, [exam['id'] for exam in exams])

        start_response = self.client.post(f'/api/exams/{self.exam.id}/start/')
        self.assertEqual(start_response.status_code, 200)


class SEBConfigTests(SimpleTestCase):
    @override_settings(
        SEB_BASE_URL='https://dems-backend-0dxk.onrender.com',
        FRONTEND_URL='https://dems-frontend.onrender.com',
    )
    def test_url_filter_rules_are_valid_and_allow_application_hosts(self):
        config = build_seb_config(SimpleNamespace(id=42))
        rules = config['URLFilterRules']

        for rule in rules:
            re.compile(rule['expression'])

        self.assertEqual(len(rules), 4)
        self.assertTrue(all(rule['action'] == 1 for rule in rules))
        self.assertRegex(
            'https://dems-backend-0dxk.onrender.com/api/exams/42/seb-entry/',
            rules[0]['expression'],
        )
        self.assertRegex(
            'https://dems-frontend.onrender.com/exams/42/start',
            rules[1]['expression'],
        )
        self.assertRegex(
            'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.35/wasm/vision_wasm_internal.js',
            rules[2]['expression'],
        )
        self.assertRegex(
            'https://storage.googleapis.com/tfjs-models/savedmodel/ssdlite/model.json',
            rules[3]['expression'],
        )

    @override_settings(
        SEB_BASE_URL='',
        BACKEND_URL='https://dems-backend-0dxk.onrender.com',
        FRONTEND_URL='https://dems-frontend.onrender.com',
    )
    def test_config_uses_backend_url_when_seb_base_url_is_not_set(self):
        config = build_seb_config(SimpleNamespace(id=42))

        self.assertEqual(
            config['startURL'],
            'https://dems-backend-0dxk.onrender.com/api/exams/42/seb-entry/',
        )

    @override_settings(
        SEB_BASE_URL='https://dems-backend-0dxk.onrender.com',
        FRONTEND_URL='https://dems-frontend.onrender.com',
    )
    def test_config_uses_launch_ticket_for_seamless_student_sign_in(self):
        config = build_seb_config(SimpleNamespace(id=42), launch_id='launch-token')

        self.assertEqual(
            config['startURL'],
            'https://dems-backend-0dxk.onrender.com/api/exams/42/seb-entry/?launch_id=launch-token',
        )

    @override_settings(
        SEB_BASE_URL='https://dems-backend-0dxk.onrender.com',
        FRONTEND_URL='https://dems-frontend.onrender.com',
    )
    def test_generated_seb_file_uses_unencrypted_config_link_format(self):
        _, file_bytes = generate_seb_file(SimpleNamespace(id=42))

        plain_data = gzip.decompress(file_bytes)
        self.assertTrue(plain_data.startswith(b'plnd'))
        config = plistlib.loads(gzip.decompress(plain_data[4:]))
        self.assertEqual(
            config['startURL'],
            'https://dems-backend-0dxk.onrender.com/api/exams/42/seb-entry/',
        )
        self.assertEqual(config['quitURL'], 'seb://quit')
        self.assertFalse(config['quitURLConfirm'])


    def test_existing_exam_launch_url_uses_config_endpoint(self):
        request = APIRequestFactory().get('/api/exams/42/')
        exam = SimpleNamespace(
            id=42,
            is_published=True,
        )

        with override_settings(SEB_ENABLED=True):
            serializer = ExamSerializer(context={'request': request})
            url = serializer.get_seb_file_url(exam)

        self.assertEqual(url, 'http://testserver/api/exams/42/seb-config.seb')

    @override_settings(SEB_ENABLED=True)
    def test_seb_download_generates_current_config_and_enables_legacy_exam(self):
        exam = SimpleNamespace(
            id=42,
            seb_config_file=SimpleNamespace(name='old-config.seb'),
            end_time=timezone.now() + timezone.timedelta(minutes=1),
            seb_config_key='old-key',
            seb_generated_at=None,
            seb_enabled=False,
            save=Mock(),
        )
        request = APIRequestFactory().get(
            '/api/exams/42/seb-config/',
            HTTP_USER_AGENT='SEB/3.5.0 (Windows)',
        )

        with (
            patch('exams.views.Exam.objects.get', return_value=exam),
            patch('exams.views.generate_seb_file', return_value=('new-key', b'fresh-config')),
        ):
            response = SEBDownloadView.as_view()(request, exam_id=42)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'fresh-config')
        self.assertEqual(exam.seb_config_key, 'new-key')
        self.assertTrue(exam.seb_enabled)
        exam.save.assert_called_once_with(
            update_fields=['seb_config_key', 'seb_generated_at', 'seb_enabled']
        )
