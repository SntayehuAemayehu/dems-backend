from unittest.mock import patch

from datetime import timedelta

from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import (
    Department,
    PendingStudentRegistration,
    StudentProfile,
    User,
)
from analytics.models import GamificationEvent, SystemLog
from courses.models import Assignment, AssignmentSubmission, Course, Enrollment
from exams.models import Exam, ExamAttempt
from analytics.views import (
    AdminLogsView,
    AdminUserDetailView,
    AdminUsersView,
    ClearSystemLogsView,
    CheckStudentAccessView,
    RealtimeDashboardView,
)
from middleware.activity_log import ActivityLogMiddleware
from services.ai_learning_assistant import AILearningAssistant
from services.gamification import GamificationEngine


class PendingRegistrationDashboardAccessTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='new-student@example.test',
            password='test-password',
            full_name='New Student',
            role='STUDENT',
        )
        self.factory = APIRequestFactory()

    def test_pending_student_can_open_dashboard_while_payment_is_pending(self):
        PendingStudentRegistration.objects.create(user=self.user)
        request = self.factory.get('/api/analytics/check-access/')
        force_authenticate(request, user=self.user)

        response = CheckStudentAccessView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['has_access'])
        self.assertEqual(response.data['status'], 'REGISTRATION_FLOW')
        self.assertFalse(response.data['payment_verified'])

    def test_expired_pending_registration_does_not_get_dashboard_access(self):
        PendingStudentRegistration.objects.create(
            user=self.user,
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        request = self.factory.get('/api/analytics/check-access/')
        force_authenticate(request, user=self.user)

        response = CheckStudentAccessView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['has_access'])
        self.assertEqual(response.data['status'], 'REGISTRATION_EXPIRED')


class StudentFeatureServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='learner@example.test',
            password='test-password',
            full_name='Learner One',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.user,
            student_id='ST-1001',
            department='Computer Science',
            current_semester=1,
            is_enrolled=True,
        )
        self.department = Department.objects.create(
            name='Computer Science',
            code='CS',
        )
        self.factory = APIRequestFactory()
        self.course = Course.objects.create(
            course_code='CS101',
            title='Foundations',
            department=self.department,
            semester='1',
            is_active=True,
            is_approved=True,
        )

    def test_activity_rewards_are_idempotent_and_include_assignment_points(self):
        active_course = Course.objects.create(
            course_code='CS102',
            title='Programming',
            department=self.department,
        )
        Enrollment.objects.create(student=self.student, course=self.course, status='COMPLETED')
        Enrollment.objects.create(student=self.student, course=active_course, status='ACTIVE')

        exam = Exam.objects.create(
            course=self.course,
            title='Midterm',
            start_time=timezone.now() - timedelta(days=1),
            end_time=timezone.now(),
        )
        ExamAttempt.objects.create(
            student=self.student,
            exam=exam,
            status='GRADED',
            passed=True,
            percentage=100,
        )
        assignment = Assignment.objects.create(
            course=self.course,
            title='Project',
            due_date=timezone.now() + timedelta(days=1),
            total_marks=100,
        )
        AssignmentSubmission.objects.create(
            assignment=assignment,
            student=self.student,
            marks_obtained=90,
        )

        engine = GamificationEngine()
        self.assertEqual(engine._calculate_total_points(self.student), 1160)
        self.assertEqual(engine._calculate_total_points(self.student), 1160)
        self.assertEqual(GamificationEvent.objects.filter(student=self.student).count(), 8)

    def test_daily_login_rewards_are_unique_and_streak_uses_login_history(self):
        engine = GamificationEngine()
        yesterday = timezone.localdate() - timedelta(days=1)
        GamificationEvent.objects.create(
            student=self.student,
            event_type='DAILY_LOGIN',
            points=20,
            source_key=f'daily-login:{self.student.id}:{yesterday.isoformat()}',
            created_at=timezone.now() - timedelta(days=1),
        )

        self.assertTrue(engine.record_daily_login(self.student))
        self.assertFalse(engine.record_daily_login(self.student))
        self.assertEqual(engine._get_login_streak(self.student)['current_streak'], 2)

    def test_leaderboard_respects_visibility_filters_and_masks_student_number(self):
        visible_user = User.objects.create_user(
            email='visible@example.test',
            password='test-password',
            full_name='Visible Learner',
            role='STUDENT',
        )
        visible_student = StudentProfile.objects.create(
            user=visible_user,
            student_id='ST-234567',
            department='Computer Science',
            current_semester=2,
            is_enrolled=True,
        )
        hidden_user = User.objects.create_user(
            email='hidden@example.test',
            password='test-password',
            full_name='Hidden Learner',
            role='STUDENT',
        )
        StudentProfile.objects.create(
            user=hidden_user,
            student_id='ST-765432',
            department='Computer Science',
            current_semester=2,
            is_enrolled=True,
            leaderboard_visible=False,
        )
        Enrollment.objects.create(
            student=visible_student,
            course=self.course,
            status='ACTIVE',
        )

        leaderboard = GamificationEngine().get_leaderboard(
            department='Computer Science',
            semester='2',
            search='ST-234567',
        )

        self.assertEqual(len(leaderboard), 1)
        self.assertEqual(leaderboard[0]['name'], 'Visible Learner')
        self.assertEqual(leaderboard[0]['student_number'], '••••4567')
        self.assertNotIn('Hidden Learner', [entry['name'] for entry in leaderboard])

    def test_exam_performance_trend_requires_enough_data_and_uses_recent_scores(self):
        exam = Exam.objects.create(
            course=self.course,
            title='Final',
            start_time=timezone.now() - timedelta(days=1),
            end_time=timezone.now(),
        )
        for days_ago, score in enumerate([50, 55, 60, 65, 75][::-1]):
            ExamAttempt.objects.create(
                student=self.student,
                exam=exam,
                status='GRADED',
                percentage=score,
                start_time=timezone.now() - timedelta(days=days_ago),
            )

        summary = AILearningAssistant()._get_performance_summary(self.student)

        self.assertEqual(summary['exam_count'], 5)
        self.assertEqual(summary['trend'], 'improving')
        self.assertGreater(summary['change_points'], 5)

    def test_student_can_opt_out_of_leaderboard(self):
        from accounts.views import StudentProfileView

        request = self.factory.patch(
            '/auth/profile/student/',
            {'leaderboard_visible': False},
            format='json',
        )
        force_authenticate(request, user=self.user)

        response = StudentProfileView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertFalse(self.student.leaderboard_visible)

    def test_successful_student_login_records_daily_gamification_event(self):
        from accounts.views import LoginView

        request = self.factory.post(
            '/auth/login/',
            {'email': self.user.email, 'password': 'test-password'},
            format='json',
        )

        response = LoginView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            GamificationEvent.objects.filter(
                student=self.student,
                event_type='DAILY_LOGIN',
            ).count(),
            1,
        )


class AdminUserManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email='admin@example.test',
            password='test-password',
            full_name='Admin User',
            role='ADMIN',
        )
        self.factory = APIRequestFactory()

    def test_students_by_department_groups_profile_department_text(self):
        from analytics.realtime_analytics import RealtimeAnalyticsEngine

        for suffix, department in [('one', 'Computer Science'), ('two', 'Computer Science'), ('three', 'Mathematics')]:
            student_user = User.objects.create_user(
                email=f'student-{suffix}@example.test',
                password='test-password',
                full_name=f'Student {suffix}',
                role='STUDENT',
            )
            StudentProfile.objects.create(user=student_user, department=department)

        analytics = RealtimeAnalyticsEngine()._get_user_analytics()

        self.assertEqual(
            analytics['students_by_department'],
            [
                {'department': 'Computer Science', 'count': 2},
                {'department': 'Mathematics', 'count': 1},
            ],
        )

    @patch('analytics.realtime_analytics.analytics_engine.get_dashboard_data')
    def test_realtime_dashboard_returns_data_for_admin(self, get_dashboard_data):
        dashboard_data = {'user_analytics': {'students_by_year': {'Year 1': 3}}}
        get_dashboard_data.return_value = dashboard_data
        request = self.factory.get('/api/analytics/realtime/dashboard/')
        force_authenticate(request, user=self.admin)

        response = RealtimeDashboardView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, dashboard_data)
        get_dashboard_data.assert_called_once_with()

    @patch('analytics.views.send_notification')
    def test_create_student_saves_academic_details_and_audit_log(self, _send_notification):
        request = self.factory.post('/analytics/admin/users/', {
            'email': 'student@example.test',
            'full_name': 'New Student',
            'password': 'test-password',
            'role': 'STUDENT',
            'department': 'Computer Science',
            'year': 3,
            'semester': 2,
        }, format='json')
        force_authenticate(request, user=self.admin)

        response = AdminUsersView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        student = User.objects.get(email='student@example.test')
        profile = StudentProfile.objects.get(user=student)
        self.assertEqual((profile.year, profile.current_semester), (3, 2))
        log = SystemLog.objects.get(action='USER_CREATED')
        self.assertEqual(log.user, self.admin)
        self.assertEqual(log.details['target_role'], 'STUDENT')

    def test_create_teacher_saves_department(self):
        request = self.factory.post('/analytics/admin/users/', {
            'email': 'teacher@example.test',
            'full_name': 'New Teacher',
            'password': 'test-password',
            'role': 'TEACHER',
            'department': 'Mathematics',
        }, format='json')
        force_authenticate(request, user=self.admin)

        response = AdminUsersView.as_view()(request)

        self.assertEqual(response.status_code, 201)
        teacher = User.objects.get(email='teacher@example.test')
        self.assertEqual(teacher.teacher_profile.department, 'Mathematics')

    def test_update_and_delete_users_are_logged(self):
        target = User.objects.create_user(
            email='target@example.test',
            password='test-password',
            full_name='Before Update',
            role='TEACHER',
        )

        request = self.factory.put(
            f'/analytics/admin/users/{target.id}/',
            {'full_name': 'After Update', 'role': 'TEACHER'},
            format='json',
        )
        force_authenticate(request, user=self.admin)
        response = AdminUserDetailView.as_view()(request, user_id=target.id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(SystemLog.objects.filter(action='USER_UPDATED', user=self.admin).exists())

        request = self.factory.delete(f'/analytics/admin/users/{target.id}/')
        force_authenticate(request, user=self.admin)
        response = AdminUserDetailView.as_view()(request, user_id=target.id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(SystemLog.objects.filter(action='USER_DELETED', user=self.admin).exists())

    def test_logs_can_be_filtered_by_actor_role(self):
        teacher = User.objects.create_user(
            email='teacher@example.test',
            password='test-password',
            full_name='Teacher User',
            role='TEACHER',
        )
        SystemLog.objects.create(user=self.admin, action='ADMIN_ACTION')
        SystemLog.objects.create(user=teacher, action='TEACHER_ACTION')
        SystemLog.objects.create(action='SYSTEM_ACTION')

        request = self.factory.get('/analytics/admin/logs/', {'limit': 50, 'role': 'TEACHER'})
        force_authenticate(request, user=self.admin)
        response = AdminLogsView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual([log['action'] for log in response.data], ['TEACHER_ACTION'])

    def test_clearing_logs_records_the_admin_action(self):
        SystemLog.objects.create(user=self.admin, action='OLD_EVENT')
        request = self.factory.post('/analytics/admin/logs/clear/')
        force_authenticate(request, user=self.admin)

        response = ClearSystemLogsView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(SystemLog.objects.filter(action='OLD_EVENT').exists())
        audit_log = SystemLog.objects.get(action='SYSTEM_LOGS_CLEARED')
        self.assertEqual(audit_log.user, self.admin)
        self.assertEqual(audit_log.details['deleted_count'], 1)


class ActivityLogMiddlewareTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='finance@example.test',
            password='test-password',
            full_name='Finance User',
            role='FINANCE',
        )
        self.factory = RequestFactory()

    def test_authenticated_api_changes_are_logged_with_the_actor_role(self):
        request = self.factory.patch('/api/payments/42/', {'status': 'VERIFIED'})
        request.user = self.user
        middleware = ActivityLogMiddleware(lambda _request: HttpResponse(status=200))

        response = middleware(request)

        self.assertEqual(response.status_code, 200)
        log = SystemLog.objects.get(action='API_PATCH', user=self.user)
        self.assertEqual(log.details['path'], '/api/payments/42/')
        self.assertEqual(log.details['role'], 'FINANCE')
        self.assertEqual(log.details['status_code'], 200)

    def test_authenticated_api_reads_are_logged(self):
        request = self.factory.get('/api/courses/')
        request.user = self.user
        middleware = ActivityLogMiddleware(lambda _request: HttpResponse(status=200))

        response = middleware(request)

        self.assertEqual(response.status_code, 200)
        log = SystemLog.objects.get(action='API_GET', user=self.user)
        self.assertEqual(log.details['path'], '/api/courses/')
