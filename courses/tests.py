from unittest.mock import Mock, patch
from decimal import Decimal

import requests
from django.test import SimpleTestCase, TestCase
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Department, StudentProfile, User
from courses.models import (
    Assignment,
    AssignmentSubmission,
    Course,
    CourseAIConversation,
    CourseMaterial,
    Enrollment,
)
from exams.models import Exam, ExamAttempt
from dems_backend.storages import SmartCloudinaryStorage
from notifications.models import Notification


class SmartCloudinaryStorageTests(SimpleTestCase):
    @patch('dems_backend.storages.cloudinary.CloudinaryResource')
    def test_file_urls_use_the_stored_cloudinary_public_id_as_is(self, cloudinary_resource):
        cloudinary_resource.return_value.url = (
            'https://res.cloudinary.com/demo/raw/upload/v1/assignments/task.pdf'
        )
        storage = SmartCloudinaryStorage()

        url = storage.url('assignments/task.pdf')

        self.assertEqual(
            url,
            'https://res.cloudinary.com/demo/raw/upload/v1/assignments/task.pdf',
        )
        cloudinary_resource.assert_called_once_with(
            'assignments/task.pdf',
            default_resource_type='raw',
        )


class StudentCourseContentTests(TestCase):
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
            department='A department label that does not match',
            is_enrolled=False,
        )
        self.department = Department.objects.create(
            name='Computer Science',
            code='CS',
        )
        self.course = Course.objects.create(
            course_code='CS101',
            title='Introduction to Computer Science',
            department=self.department,
            is_approved=False,
        )
        Enrollment.objects.create(
            student=self.student,
            course=self.course,
            status='ACTIVE',
        )
        self.material = CourseMaterial.objects.create(
            course=self.course,
            title='Lecture file',
        )
        self.assignment = Assignment.objects.create(
            course=self.course,
            title='First assignment',
            due_date=timezone.now() + timezone.timedelta(days=1),
        )
        self.client.force_authenticate(user=self.user)

    def test_active_enrollment_makes_course_visible(self):
        response = self.client.get('/api/courses/')

        self.assertEqual(response.status_code, 200)
        courses = response.data.get('results', response.data)
        self.assertIn(self.course.id, [course['id'] for course in courses])

    def test_active_enrollment_allows_course_detail(self):
        response = self.client.get(f'/api/courses/{self.course.id}/')

        self.assertEqual(response.status_code, 200)

    def test_students_only_see_courses_for_their_current_year_and_semester(self):
        self.student.department = self.department.name
        self.student.year = 2
        self.student.current_semester = 4
        self.student.save(update_fields=['department', 'year', 'current_semester'])
        matching_course = Course.objects.create(
            course_code='CS202',
            title='Year 2 Semester 2',
            department=self.department,
            year=2,
            semester='2',
            is_approved=True,
        )
        other_semester = Course.objects.create(
            course_code='CS201',
            title='Year 2 Semester 1',
            department=self.department,
            year=2,
            semester='1',
            is_approved=True,
        )
        other_year = Course.objects.create(
            course_code='CS301',
            title='Year 3 Semester 2',
            department=self.department,
            year=3,
            semester='2',
            is_approved=True,
        )

        response = self.client.get('/api/courses/')
        course_ids = [
            course['id']
            for course in response.data.get('results', response.data)
        ]

        self.assertEqual(response.status_code, 200)
        self.assertIn(matching_course.id, course_ids)
        self.assertNotIn(other_semester.id, course_ids)
        self.assertNotIn(other_year.id, course_ids)
        self.assertNotIn(self.course.id, course_ids)

    def test_department_head_course_target_is_saved_and_visible_to_matching_student(self):
        department_head = User.objects.create_user(
            email='department-head@example.com',
            password='test-password',
            full_name='Department Head',
            role='DEPT_HEAD',
        )
        instructor = User.objects.create_user(
            email='course-instructor@example.com',
            password='test-password',
            full_name='Course Instructor',
            role='TEACHER',
        )
        self.department.head = department_head
        self.department.save(update_fields=['head'])
        department_head_client = APIClient()
        department_head_client.force_authenticate(user=department_head)

        response = department_head_client.post(
            '/api/courses/',
            {
                'course_code': 'CS202',
                'title': 'Year 2 Semester 2',
                'year': 2,
                'semester': '2',
                'instructor': instructor.id,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['year'], 2)
        self.assertEqual(response.data['semester'], '2')
        self.assertEqual(response.data['department'], self.department.id)
        self.assertTrue(response.data['is_approved'])

        self.student.department = self.department.name
        self.student.year = 2
        self.student.current_semester = 4
        self.student.save(update_fields=['department', 'year', 'current_semester'])
        student_courses = self.client.get('/api/courses/').data
        course_ids = [
            course['id']
            for course in student_courses.get('results', student_courses)
        ]
        self.assertIn(response.data['id'], course_ids)

    def test_mismatched_course_level_blocks_content_and_enrollment(self):
        future_course = Course.objects.create(
            course_code='CS202',
            title='Year 2 Semester 2',
            department=self.department,
            year=2,
            semester='2',
            is_approved=True,
        )
        Enrollment.objects.create(
            student=self.student,
            course=future_course,
            status='ACTIVE',
        )
        material = CourseMaterial.objects.create(
            course=future_course,
            title='Future course file',
        )
        assignment = Assignment.objects.create(
            course=future_course,
            title='Future course assignment',
            due_date=timezone.now() + timezone.timedelta(days=1),
        )

        course_response = self.client.get(f'/api/courses/{future_course.id}/')
        materials_response = self.client.get(
            f'/api/courses/student/{future_course.id}/materials/'
        )
        assignments_response = self.client.get(
            f'/api/courses/student/{future_course.id}/assignments/'
        )
        enrollment_response = self.client.post(
            '/api/courses/enrollments/',
            {'course': future_course.id},
            format='json',
        )
        submission_response = self.client.post(
            f'/api/courses/student/assignments/{assignment.id}/submit/',
            {'submission_text': 'Attempt to submit for a different year'},
            format='json',
        )

        self.assertEqual(course_response.status_code, 404)
        self.assertEqual(
            materials_response.data.get('results', materials_response.data),
            [],
        )
        self.assertEqual(assignments_response.data, [])
        self.assertEqual(enrollment_response.status_code, 400)
        self.assertEqual(submission_response.status_code, 403)
        self.assertEqual(
            self.client.get(f'/api/courses/materials/{material.id}/').status_code,
            404,
        )

    def test_active_enrollment_loads_course_materials_and_assignments(self):
        materials_response = self.client.get(
            f'/api/courses/student/{self.course.id}/materials/'
        )
        assignments_response = self.client.get(
            f'/api/courses/student/{self.course.id}/assignments/'
        )

        self.assertEqual(materials_response.status_code, 200)
        materials = materials_response.data.get('results', materials_response.data)
        self.assertIn(self.material.id, [material['id'] for material in materials])

        self.assertEqual(assignments_response.status_code, 200)
        self.assertIn(
            self.assignment.id,
            [assignment['id'] for assignment in assignments_response.data],
        )

    def test_completed_enrollment_keeps_course_content_available(self):
        enrollment = Enrollment.objects.get(student=self.student, course=self.course)
        enrollment.status = 'COMPLETED'
        enrollment.save(update_fields=['status'])

        courses_response = self.client.get('/api/courses/')
        course_data = courses_response.data.get('results', courses_response.data)
        self.assertIn(self.course.id, [course['id'] for course in course_data])
        self.assertTrue(
            next(course for course in course_data if course['id'] == self.course.id)['is_enrolled']
        )

        materials_response = self.client.get(
            f'/api/courses/student/{self.course.id}/materials/'
        )
        general_materials_response = self.client.get(
            f'/api/courses/{self.course.id}/materials/'
        )
        assignments_response = self.client.get(
            f'/api/courses/student/{self.course.id}/assignments/'
        )

        self.assertEqual(materials_response.status_code, 200)
        materials = materials_response.data.get('results', materials_response.data)
        self.assertIn(self.material.id, [material['id'] for material in materials])
        self.assertEqual(general_materials_response.status_code, 200)
        general_materials = general_materials_response.data.get(
            'results',
            general_materials_response.data,
        )
        self.assertIn(self.material.id, [material['id'] for material in general_materials])
        self.assertEqual(assignments_response.status_code, 200)
        self.assertIn(
            self.assignment.id,
            [assignment['id'] for assignment in assignments_response.data],
        )

    def test_hidden_course_material_is_not_returned_to_students(self):
        self.material.is_visible = False
        self.material.save(update_fields=['is_visible'])

        materials_response = self.client.get(
            f'/api/courses/student/{self.course.id}/materials/'
        )
        general_materials_response = self.client.get(
            f'/api/courses/{self.course.id}/materials/'
        )
        course_response = self.client.get(f'/api/courses/{self.course.id}/')
        direct_material_response = self.client.get(
            f'/api/courses/materials/{self.material.id}/'
        )

        self.assertEqual(materials_response.status_code, 200)
        self.assertEqual(
            materials_response.data.get('results', materials_response.data),
            [],
        )
        self.assertEqual(general_materials_response.status_code, 200)
        self.assertEqual(
            general_materials_response.data.get('results', general_materials_response.data),
            [],
        )
        self.assertNotIn(self.material.id, [
            item['id'] for item in course_response.data['materials']
        ])
        self.assertEqual(direct_material_response.status_code, 404)

    def test_course_teacher_can_hide_and_unhide_material(self):
        teacher = User.objects.create_user(
            email='material-teacher@example.com',
            password='test-password',
            full_name='Course Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        teacher_client = APIClient()
        teacher_client.force_authenticate(user=teacher)

        hidden = teacher_client.patch(
            f'/api/courses/materials/{self.material.id}/',
            {'is_visible': False},
            format='json',
        )
        self.assertEqual(hidden.status_code, 200)
        self.assertFalse(hidden.data['is_visible'])
        hidden_materials = self.client.get(
            f'/api/courses/student/{self.course.id}/materials/'
        ).data
        self.assertEqual(
            hidden_materials.get('results', hidden_materials),
            [],
        )

        visible = teacher_client.patch(
            f'/api/courses/materials/{self.material.id}/',
            {'is_visible': True},
            format='json',
        )
        self.assertEqual(visible.status_code, 200)
        self.assertTrue(visible.data['is_visible'])

    def test_hidden_assignments_are_not_exposed_or_submittable_by_students(self):
        self.assignment.is_visible = False
        self.assignment.save(update_fields=['is_visible'])

        course_assignments = self.client.get(
            f'/api/courses/student/{self.course.id}/assignments/'
        )
        general_assignments = self.client.get(
            f'/api/courses/{self.course.id}/assignments/'
        )
        course_detail = self.client.get(f'/api/courses/{self.course.id}/')
        assignment_detail = self.client.get(
            f'/api/courses/assignments/{self.assignment.id}/'
        )
        submission = self.client.post(
            f'/api/courses/student/assignments/{self.assignment.id}/submit/',
            {'submission_text': 'Attempt to submit a hidden assignment'},
            format='json',
        )

        self.assertEqual(course_assignments.status_code, 200)
        self.assertEqual(course_assignments.data, [])
        self.assertEqual(general_assignments.status_code, 200)
        self.assertEqual(general_assignments.data.get('results', general_assignments.data), [])
        self.assertEqual(course_detail.data['assignments'], [])
        self.assertEqual(assignment_detail.status_code, 404)
        self.assertEqual(submission.status_code, 404)

    @patch('courses.views.send_notification')
    def test_course_teacher_can_create_assignment(self, send_notification):
        teacher = User.objects.create_user(
            email='assignment-create-teacher@example.com',
            password='test-password',
            full_name='Assignment Creation Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        teacher_client = APIClient()
        teacher_client.force_authenticate(user=teacher)

        response = teacher_client.post(
            f'/api/courses/{self.course.id}/assignments/',
            {
                'title': 'New assignment',
                'description': 'Assignment creation regression test',
                'due_date': (timezone.now() + timezone.timedelta(days=1)).isoformat(),
                'total_marks': '100',
            },
            format='multipart',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['title'], 'New assignment')
        self.assertTrue(response.data['is_visible'], response.data)
        send_notification.assert_called_once()

    def test_course_teacher_can_hide_and_unhide_assignments(self):
        teacher = User.objects.create_user(
            email='assignment-visibility-teacher@example.com',
            password='test-password',
            full_name='Assignment Visibility Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        teacher_client = APIClient()
        teacher_client.force_authenticate(user=teacher)
        assignment_url = f'/api/courses/assignments/{self.assignment.id}/'

        hidden = teacher_client.patch(
            assignment_url,
            {'is_visible': False},
            format='json',
        )

        self.assertEqual(hidden.status_code, 200)
        self.assertFalse(hidden.data['is_visible'])
        self.assertEqual(
            self.client.get(f'/api/courses/student/{self.course.id}/assignments/').data,
            [],
        )

        visible = teacher_client.patch(
            assignment_url,
            {'is_visible': True},
            format='json',
        )

        self.assertEqual(visible.status_code, 200)
        self.assertTrue(visible.data['is_visible'])
        self.assertIn(
            self.assignment.id,
            [
                assignment['id']
                for assignment in self.client.get(
                    f'/api/courses/student/{self.course.id}/assignments/'
                ).data
            ],
        )

    def test_enrollment_request_activates_existing_pending_enrollment(self):
        self.student.department = self.department.name
        self.student.is_enrolled = True
        self.student.payment_status = 'VERIFIED'
        self.student.save(update_fields=['department', 'is_enrolled', 'payment_status'])
        self.course.is_approved = True
        self.course.save(update_fields=['is_approved'])
        enrollment = Enrollment.objects.get(student=self.student, course=self.course)
        enrollment.status = 'PENDING'
        enrollment.save(update_fields=['status'])

        response = self.client.post(
            '/api/courses/enrollments/',
            {'course': self.course.id},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'ACTIVE')
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, 'ACTIVE')

    def test_enrolling_again_in_completed_course_is_idempotent(self):
        enrollment = Enrollment.objects.get(student=self.student, course=self.course)
        enrollment.status = 'COMPLETED'
        enrollment.save(update_fields=['status'])

        response = self.client.post(
            '/api/courses/enrollments/',
            {'course': self.course.id},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'COMPLETED')
        self.assertEqual(
            Enrollment.objects.filter(student=self.student, course=self.course).count(),
            1,
        )

    def test_assignment_results_include_course_id_for_result_grouping(self):
        submission = AssignmentSubmission.objects.create(
            assignment=self.assignment,
            student=self.student,
            marks_obtained=8,
        )

        response = self.client.get('/api/courses/student/assignments/results/')

        self.assertEqual(response.status_code, 200)
        result = next(row for row in response.data if row['id'] == submission.id)
        self.assertEqual(result['course_id'], self.course.id)

    def test_my_grades_includes_student_year_and_semester(self):
        self.student.year = 3
        self.student.current_semester = 5
        self.student.save(update_fields=['year', 'current_semester'])

        response = self.client.get('/api/courses/my-grades/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['year'], 3)
        self.assertEqual(response.data['semester'], 5)

    def test_teacher_results_place_submitted_scores_in_their_assessment_categories(self):
        teacher = User.objects.create_user(
            email='category-teacher@example.com',
            password='test-password',
            full_name='Category Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])

        exam_results = (
            ('QUIZ', 'Quiz', 7, 10),
            ('MID', 'Mid', 8, 20),
            ('FINAL', 'Final', 9, 30),
        )
        for exam_type, title, score, maximum in exam_results:
            exam = Exam.objects.create(
                course=self.course,
                title=title,
                exam_type=exam_type,
                start_time=timezone.now(),
                end_time=timezone.now() + timezone.timedelta(hours=1),
            )
            ExamAttempt.objects.create(
                student=self.student,
                exam=exam,
                status='SUBMITTED',
                score=score,
                total_marks=maximum,
            )

        self.assignment.total_marks = 10
        self.assignment.save(update_fields=['total_marks'])
        AssignmentSubmission.objects.create(
            assignment=self.assignment,
            student=self.student,
            marks_obtained=5,
        )

        self.client.force_authenticate(user=teacher)
        response = self.client.get(f'/api/courses/teacher/course/{self.course.id}/grades/')

        self.assertEqual(response.status_code, 200)
        grades = response.data['students'][0]['assessment_grades']
        self.assertEqual(grades['quiz'], {'obtained': 7.0, 'possible': 10.0})
        self.assertEqual(grades['mid'], {'obtained': 8.0, 'possible': 20.0})
        self.assertEqual(grades['final'], {'obtained': 9.0, 'possible': 30.0})
        self.assertEqual(grades['assignment'], {'obtained': 5.0, 'possible': 10.0})

    def test_submitted_exam_and_teacher_edited_grade_appear_in_student_results(self):
        teacher = User.objects.create_user(
            email='results-teacher@example.com',
            password='test-password',
            full_name='Results Teacher',
            role='TEACHER',
        )
        self.course.instructor = teacher
        self.course.save(update_fields=['instructor'])
        enrollment = Enrollment.objects.get(student=self.student, course=self.course)
        exam = Exam.objects.create(
            course=self.course,
            title='Course Quiz',
            exam_type='QUIZ',
            start_time=timezone.now(),
            end_time=timezone.now() + timezone.timedelta(hours=1),
        )
        ExamAttempt.objects.create(
            student=self.student,
            exam=exam,
            status='SUBMITTED',
            score=6,
            total_marks=10,
        )

        self.client.force_authenticate(user=self.user)
        student_results = self.client.get('/api/courses/my-grades/')
        self.assertEqual(student_results.status_code, 200)
        self.assertEqual(
            student_results.data['courses'][0]['assessment_grades']['quiz'],
            {'obtained': 6.0, 'possible': 10.0},
        )

        forbidden_edit = self.client.patch(
            f'/api/courses/teacher/enrollments/{enrollment.id}/grades/',
            {'category': 'quiz', 'marks_obtained': 8},
            format='json',
        )
        self.assertEqual(forbidden_edit.status_code, 403)

        self.client.force_authenticate(user=teacher)
        teacher_edit = self.client.patch(
            f'/api/courses/teacher/enrollments/{enrollment.id}/grades/',
            {'category': 'quiz', 'marks_obtained': 8},
            format='json',
        )
        self.assertEqual(teacher_edit.status_code, 200)

        self.client.force_authenticate(user=self.user)
        updated_student_results = self.client.get('/api/courses/my-grades/')
        self.assertEqual(updated_student_results.status_code, 200)
        self.assertEqual(
            updated_student_results.data['courses'][0]['assessment_grades']['quiz'],
            {'obtained': 8.0, 'possible': 10.0},
        )


class DepartmentHeadCourseEditTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department_head = User.objects.create_user(
            email='course-edit-head@example.com',
            password='test-password',
            full_name='Course Editor',
            role='DEPT_HEAD',
        )
        self.department = Department.objects.create(
            name='Course Edit Department',
            code='CED',
            head=self.department_head,
        )
        self.other_department = Department.objects.create(
            name='Other Course Department',
            code='OCD',
        )
        self.course = Course.objects.create(
            course_code='EDIT101',
            title='Original course',
            department=self.department,
        )
        self.other_course = Course.objects.create(
            course_code='OTHER101',
            title='Other department course',
            department=self.other_department,
        )
        self.client.force_authenticate(user=self.department_head)

    def test_department_head_can_edit_course_fields(self):
        response = self.client.patch(
            f'/api/courses/{self.course.id}/',
            {'title': 'Updated course', 'year': 2, 'semester': '2'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.course.refresh_from_db()
        self.assertEqual(self.course.title, 'Updated course')
        self.assertEqual(self.course.year, 2)
        self.assertEqual(self.course.semester, '2')

    def test_department_head_course_list_includes_edit_form_fields(self):
        self.course.year = 2
        self.course.semester = '2'
        self.course.class_credit_hours = 3
        self.course.lab_credit_hours = 1
        self.course.save()

        response = self.client.get('/api/auth/dept-head/courses/')
        course_data = next(
            item for item in response.data['results']
            if item['id'] == self.course.id
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(course_data['year'], 2)
        self.assertEqual(course_data['semester'], '2')
        self.assertEqual(course_data['class_credit_hours'], 3)
        self.assertEqual(course_data['lab_credit_hours'], 1)

    def test_department_head_cannot_edit_or_move_another_department_course(self):
        other_course_response = self.client.patch(
            f'/api/courses/{self.other_course.id}/',
            {'title': 'Unauthorized change'},
            format='json',
        )
        move_course_response = self.client.patch(
            f'/api/courses/{self.course.id}/',
            {'department': self.other_department.id},
            format='json',
        )

        self.assertEqual(other_course_response.status_code, 404)
        self.assertEqual(move_course_response.status_code, 200)
        self.course.refresh_from_db()
        self.other_course.refresh_from_db()
        self.assertEqual(self.course.department_id, self.department.id)
        self.assertEqual(self.other_course.title, 'Other department course')


class TeacherCourseGradesTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department = Department.objects.create(name='Mathematics', code='MATH')
        self.teacher = User.objects.create_user(
            email='teacher-grades@example.com',
            password='test-password',
            full_name='Course Teacher',
            role='TEACHER',
        )
        self.student_user = User.objects.create_user(
            email='student-grades@example.com',
            password='test-password',
            full_name='Grade Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            department=self.department.name,
        )
        self.course = Course.objects.create(
            course_code='MATH101',
            title='Mathematics',
            department=self.department,
            instructor=self.teacher,
        )
        self.enrollment = Enrollment.objects.create(
            student=self.student,
            course=self.course,
            status='ACTIVE',
        )
        self.client.force_authenticate(user=self.teacher)

    def test_course_grades_include_marks_by_assessment_category(self):
        for exam_type, score in (('QUIZ', 8), ('MID', 70), ('FINAL', 85)):
            exam = Exam.objects.create(
                course=self.course,
                title=f'{exam_type} exam',
                exam_type=exam_type,
                created_by=self.teacher,
                start_time=timezone.now() - timezone.timedelta(hours=2),
                end_time=timezone.now() - timezone.timedelta(hours=1),
                total_marks=100,
            )
            ExamAttempt.objects.create(
                student=self.student,
                exam=exam,
                status='SUBMITTED' if exam_type == 'QUIZ' else 'GRADED',
                score=score,
                total_marks=100,
            )

        assignment = Assignment.objects.create(
            course=self.course,
            title='Assignment',
            due_date=timezone.now() - timezone.timedelta(days=1),
            total_marks=20,
        )
        AssignmentSubmission.objects.create(
            assignment=assignment,
            student=self.student,
            marks_obtained=18,
        )

        response = self.client.get(
            f'/api/courses/teacher/course/{self.course.id}/grades/'
        )

        self.assertEqual(response.status_code, 200)
        student_grade = response.data['students'][0]
        self.assertEqual(student_grade['assessment_grades'], {
            'quiz': {'obtained': 8.0, 'possible': 100.0},
            'mid': {'obtained': 70.0, 'possible': 100.0},
            'assignment': {'obtained': 18.0, 'possible': 20.0},
            'final': {'obtained': 85.0, 'possible': 100.0},
        })
        self.assertEqual(student_grade['total_marks_obtained'], 181.0)
        self.assertEqual(student_grade['total_marks_possible'], 320.0)
        self.assertEqual(student_grade['percentage'], 56.56)
        self.assertEqual(student_grade['grade_letter'], 'C')

    def test_assigned_teacher_can_edit_a_category_result(self):
        exam = Exam.objects.create(
            course=self.course,
            title='Mid exam',
            exam_type='MID',
            created_by=self.teacher,
            start_time=timezone.now() - timezone.timedelta(hours=2),
            end_time=timezone.now() - timezone.timedelta(hours=1),
            total_marks=100,
        )
        ExamAttempt.objects.create(
            student=self.student,
            exam=exam,
            status='GRADED',
            score=10,
            total_marks=100,
        )

        response = self.client.patch(
            f'/api/courses/teacher/enrollments/{self.enrollment.id}/grades/',
            {'category': 'mid', 'marks_obtained': 12},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        grades = self.client.get(
            f'/api/courses/teacher/course/{self.course.id}/grades/'
        )
        self.assertEqual(
            grades.data['students'][0]['assessment_grades']['mid'],
            {'obtained': 12.0, 'possible': 100.0},
        )
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.percentage_score, 12)
        self.assertEqual(self.enrollment.grade_letter, 'F')

    def test_assigned_teacher_can_fill_a_null_category_result(self):
        response = self.client.patch(
            f'/api/courses/teacher/enrollments/{self.enrollment.id}/grades/',
            {
                'category': 'quiz',
                'marks_obtained': 18,
                'possible_marks': 20,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        grades = self.client.get(
            f'/api/courses/teacher/course/{self.course.id}/grades/'
        )
        self.assertEqual(
            grades.data['students'][0]['assessment_grades']['quiz'],
            {'obtained': 18.0, 'possible': 20.0},
        )
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.total_marks_obtained, 18)
        self.assertEqual(self.enrollment.total_marks_possible, 20)
        self.assertEqual(self.enrollment.percentage_score, 90)
        self.assertEqual(self.enrollment.status, 'COMPLETED')

    def test_assigned_teacher_can_clear_numeric_result_to_null(self):
        exam = Exam.objects.create(
            course=self.course,
            title='Mid exam',
            exam_type='MID',
            created_by=self.teacher,
            start_time=timezone.now() - timezone.timedelta(hours=2),
            end_time=timezone.now() - timezone.timedelta(hours=1),
            total_marks=100,
        )
        ExamAttempt.objects.create(
            student=self.student,
            exam=exam,
            status='GRADED',
            score=10,
            total_marks=100,
        )
        self.enrollment.update_course_grade()
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'COMPLETED')

        response = self.client.patch(
            f'/api/courses/teacher/enrollments/{self.enrollment.id}/grades/',
            {'category': 'mid', 'marks_obtained': None},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        grades = self.client.get(
            f'/api/courses/teacher/course/{self.course.id}/grades/'
        )
        student_grade = grades.data['students'][0]
        self.assertEqual(
            student_grade['assessment_grades']['mid'],
            {'obtained': 0.0, 'possible': 0.0},
        )
        self.assertEqual(student_grade['grade_letter'], 'NON')
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'ACTIVE')
        self.assertIsNone(self.enrollment.percentage_score)
        self.assertIsNone(self.enrollment.total_marks_obtained)
        self.assertIsNone(self.enrollment.total_marks_possible)
        self.assertEqual(self.enrollment.grade_letter, 'NON')


class GradePointCalculationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='grade-student@example.com',
            password='test-password',
            full_name='Grade Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(user=self.user)
        self.department = Department.objects.create(name='Grade Department', code='GR')

    def test_semester_gpa_and_cgpa_use_credit_weighted_quality_points(self):
        for code, semester, credits, grade_points in (
            ('GR101', '1', 5, '4.00'),
            ('GR102', '1', 4, '3.50'),
            ('GR103', '1', 3, '3.00'),
            ('GR201', '2', 5, '4.00'),
            ('GR202', '2', 4, '3.50'),
            ('GR203', '2', 3, '3.00'),
            ('GR204', '2', 3, '3.00'),
        ):
            course = Course.objects.create(
                course_code=code,
                title=code,
                department=self.department,
                year=1,
                semester=semester,
                class_credit_hours=credits,
            )
            Enrollment.objects.create(
                student=self.student,
                course=course,
                status='COMPLETED',
                percentage_score=80,
                grade_points=grade_points,
            )

        self.student.current_semester = 1
        self.student.save(update_fields=['current_semester'])

        self.assertEqual(self.student.calculate_semester_gpa(), Decimal('3.58'))
        self.assertEqual(self.student.update_cgpa(), Decimal('3.52'))
        self.student.refresh_from_db()
        self.assertEqual(self.student.total_credits, 27)

    def test_zero_grade_point_course_is_included_in_cgpa(self):
        for code, credits, percentage, grade_points in (
            ('GR301', 5, 80, '3.75'),
            ('GR302', 3, 0, '0.00'),
        ):
            course = Course.objects.create(
                course_code=code,
                title=code,
                department=self.department,
                class_credit_hours=credits,
            )
            Enrollment.objects.create(
                student=self.student,
                course=course,
                status='COMPLETED',
                percentage_score=percentage,
                grade_points=grade_points,
            )

        self.assertEqual(self.student.update_cgpa(), Decimal('2.34'))
        self.assertEqual(self.student.total_credits, 8)


class CourseAIChatTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department = Department.objects.create(
            name='AI Chat Department',
            code='AIC',
        )
        self.teacher = User.objects.create_user(
            email='ai-chat-teacher@example.com',
            password='test-password',
            full_name='AI Chat Teacher',
            role='TEACHER',
        )
        self.student_user = User.objects.create_user(
            email='ai-chat-student@example.com',
            password='test-password',
            full_name='AI Chat Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            department=self.department.name,
        )
        self.course = Course.objects.create(
            course_code='AIC101',
            title='AI Chat Course',
            department=self.department,
            instructor=self.teacher,
        )
        self.client.force_authenticate(user=self.teacher)

    @override_settings(GEMINI_API_KEY='test-gemini-key')
    @patch('courses.views.requests.post')
    def test_course_ai_chat_returns_gemini_answer_for_course_instructor(self, post):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            'candidates': [{'content': {'parts': [{'text': 'A course answer'}]}}],
        }
        post.return_value = response

        result = self.client.post(
            f'/api/courses/{self.course.id}/ai-chat/',
            {'messages': [{'role': 'user', 'content': 'Explain this course'}]},
            format='json',
        )

        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['answer'], 'A course answer')
        self.assertIn('conversation', result.data)
        self.assertEqual(result.data['conversation']['title'], 'Explain this course')
        self.assertEqual(post.call_args.kwargs['headers']['x-goog-api-key'], 'test-gemini-key')

        conversations = self.client.get(f'/api/courses/{self.course.id}/ai-chat/')
        self.assertEqual(conversations.status_code, 200)
        self.assertEqual(len(conversations.data), 1)
        self.assertEqual(
            conversations.data[0]['id'],
            result.data['conversation']['id'],
        )

        conversation = self.client.get(
            f'/api/courses/{self.course.id}/ai-chat/',
            {'conversation_id': result.data['conversation']['id']},
        )
        self.assertEqual(conversation.status_code, 200)
        self.assertEqual(len(conversation.data['messages']), 2)


    @override_settings(GEMINI_API_KEY='test-gemini-key')
    @patch('courses.views.requests.post')
    def test_course_ai_chat_continues_saved_conversation(self, post):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            'candidates': [{'content': {'parts': [{'text': 'A course answer'}]}}],
        }
        post.return_value = response
        conversation = CourseAIConversation.objects.create(
            user=self.teacher,
            course=self.course,
            title='First question',
            messages=[
                {'role': 'user', 'content': 'First question'},
                {'role': 'assistant', 'content': 'First answer'},
            ],
        )

        result = self.client.post(
            f'/api/courses/{self.course.id}/ai-chat/',
            {
                'conversation_id': conversation.id,
                'message': 'My follow-up question',
            },
            format='json',
        )

        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['conversation']['id'], conversation.id)
        conversation.refresh_from_db()
        self.assertEqual(len(conversation.messages), 4)
        self.assertEqual(
            post.call_args.kwargs['json']['contents'][-1]['parts'][0]['text'],
            'My follow-up question',
        )

        other_user_conversation = CourseAIConversation.objects.create(
            user=self.student_user,
            course=self.course,
            title='Private conversation',
        )
        private_result = self.client.get(
            f'/api/courses/{self.course.id}/ai-chat/',
            {'conversation_id': other_user_conversation.id},
        )
        self.assertEqual(private_result.status_code, 404)

    @override_settings(GEMINI_API_KEY='test-gemini-key')
    @patch('courses.views.requests.post')
    def test_course_ai_chat_reports_gemini_access_error(self, post):
        response = Mock()
        response.raise_for_status.side_effect = requests.HTTPError(
            response=Mock(status_code=403),
        )
        post.return_value = response

        result = self.client.post(
            f'/api/courses/{self.course.id}/ai-chat/',
            {'messages': [{'role': 'user', 'content': 'Explain this course'}]},
            format='json',
        )

        self.assertEqual(result.status_code, 503)
        self.assertIn('GEMINI_API_KEY', result.data['error'])

    @override_settings(GEMINI_API_KEY='test-gemini-key')
    @patch('courses.views.requests.post')
    def test_course_ai_chat_reports_gemini_quota_error(self, post):
        response = Mock()
        response.raise_for_status.side_effect = requests.HTTPError(
            response=Mock(status_code=429),
        )
        post.return_value = response

        result = self.client.post(
            f'/api/courses/{self.course.id}/ai-chat/',
            {'messages': [{'role': 'user', 'content': 'Explain this course'}]},
            format='json',
        )

        self.assertEqual(result.status_code, 503)
        self.assertIn('usage limit', result.data['error'])

    @override_settings(GEMINI_API_KEY='test-gemini-key')
    @patch('courses.views.requests.post')
    def test_course_ai_chat_includes_gemini_bad_request_reason(self, post):
        response = Mock()
        response.raise_for_status.side_effect = requests.HTTPError(
            response=Mock(
                status_code=400,
                json=Mock(return_value={
                    'error': {'message': 'API key not valid. Please pass a valid API key.'},
                }),
            ),
        )
        post.return_value = response

        result = self.client.post(
            f'/api/courses/{self.course.id}/ai-chat/',
            {'messages': [{'role': 'user', 'content': 'Explain this course'}]},
            format='json',
        )

        self.assertEqual(result.status_code, 502)
        self.assertIn('API key not valid', result.data['error'])

    @override_settings(GEMINI_API_KEY='')
    def test_course_ai_chat_reports_missing_gemini_configuration(self):
        result = self.client.post(
            f'/api/courses/{self.course.id}/ai-chat/',
            {'messages': [{'role': 'user', 'content': 'Explain this course'}]},
            format='json',
        )

        self.assertEqual(result.status_code, 503)
        self.assertIn('GEMINI_API_KEY', result.data['error'])


class LiveClassNotificationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.teacher = User.objects.create_user(
            email='live-class-teacher@example.com',
            password='test-password',
            full_name='Live Class Teacher',
            role='TEACHER',
        )
        self.student_user = User.objects.create_user(
            email='live-class-student@example.com',
            password='test-password',
            full_name='Live Class Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            department='Computer Science',
        )
        self.course = Course.objects.create(
            course_code='LIVE101',
            title='Live Class Course',
            instructor=self.teacher,
        )
        Enrollment.objects.create(
            student=self.student,
            course=self.course,
            status='ACTIVE',
        )
        self.client.force_authenticate(user=self.teacher)

    def test_start_notification_is_sent_once_per_live_session(self):
        start_url = f'/api/courses/{self.course.id}/start-live/'

        first_response = self.client.post(start_url)
        repeated_response = self.client.post(start_url)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(repeated_response.status_code, 200)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.student_user,
                notification_type='LIVE_CLASS_STARTED',
            ).count(),
            1,
        )

        end_response = self.client.post(f'/api/courses/{self.course.id}/end-live/')
        restarted_response = self.client.post(start_url)

        self.assertEqual(end_response.status_code, 200)
        self.assertEqual(restarted_response.status_code, 200)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.student_user,
                notification_type='LIVE_CLASS_STARTED',
            ).count(),
            2,
        )
        self.course.refresh_from_db()
        self.assertTrue(self.course.is_live)
