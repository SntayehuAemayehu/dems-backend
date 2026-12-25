from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import (
    Department,
    DepartmentPlacement,
    StudentProfile,
    User,
)


class DepartmentPlacementTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.student_user = User.objects.create_user(
            email='placement-student@example.com',
            password='test-password',
            full_name='Placement Student',
            role='STUDENT',
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user,
            student_id='STU-PLACEMENT',
            is_enrolled=True,
            year=2,
            current_semester=3,
            cgpa=Decimal('2.00'),
        )
        self.registrar = User.objects.create_user(
            email='placement-registrar@example.com',
            password='test-password',
            full_name='Placement Registrar',
            role='REGISTRAR',
        )
        self.first = Department.objects.create(name='Software Engineering', code='SE')
        self.second = Department.objects.create(name='Computer Science', code='CS')
        self.third = Department.objects.create(name='Information Technology', code='IT')

    def submit_choices(self, department_ids=None):
        self.client.force_authenticate(self.student_user)
        return self.client.post(
            '/api/auth/student/department-placement/',
            {'department_ids': department_ids or [self.first.id, self.second.id, self.third.id]},
            format='json',
        )

    def test_student_must_rank_every_department_and_order_is_preserved(self):
        incomplete = self.submit_choices([self.first.id, self.second.id])
        self.assertEqual(incomplete.status_code, 400)

        submitted = self.submit_choices()
        self.assertEqual(submitted.status_code, 201)
        response = self.client.get('/api/auth/student/department-placement/')
        self.assertEqual(
            [choice['id'] for choice in response.data['application']['choices']],
            [self.first.id, self.second.id, self.third.id],
        )

    def test_registrar_cannot_assign_full_or_ineligible_choice_and_can_assign_next(self):
        self.assertEqual(self.submit_choices().status_code, 201)
        placement = DepartmentPlacement.objects.get(student=self.student)

        occupied_user = User.objects.create_user(
            email='occupied-student@example.com',
            password='test-password',
            full_name='Occupied Student',
            role='STUDENT',
        )
        occupied_student = StudentProfile.objects.create(
            user=occupied_user,
            student_id='STU-OCCUPIED',
            is_enrolled=True,
            year=2,
        )
        self.first.placement_capacity = 1
        self.first.save(update_fields=['placement_capacity'])
        DepartmentPlacement.objects.create(
            student=occupied_student,
            assigned_department=self.first,
            status='APPROVED',
        )

        self.second.placement_min_cgpa = Decimal('2.50')
        self.second.save(update_fields=['placement_min_cgpa'])
        self.client.force_authenticate(self.registrar)
        full_response = self.client.post(
            f'/api/auth/registrar/department-placements/{placement.id}/decision/',
            {'action': 'assign', 'department_id': self.first.id},
            format='json',
        )
        self.assertEqual(full_response.status_code, 409)

        cutoff_response = self.client.post(
            f'/api/auth/registrar/department-placements/{placement.id}/decision/',
            {'action': 'assign', 'department_id': self.second.id},
            format='json',
        )
        self.assertEqual(cutoff_response.status_code, 400)

        self.second.placement_min_cgpa = Decimal('1.75')
        self.second.save(update_fields=['placement_min_cgpa'])
        assigned = self.client.post(
            f'/api/auth/registrar/department-placements/{placement.id}/decision/',
            {'action': 'assign', 'department_id': self.second.id},
            format='json',
        )
        self.assertEqual(assigned.status_code, 200)
        self.assertEqual(DepartmentPlacement.objects.get(pk=placement.id).status, 'APPROVED')
        self.student.refresh_from_db()
        self.assertEqual(self.student.department, self.second.name)

    def test_placement_is_hidden_until_student_advances_to_year_two(self):
        self.student.year = 1
        self.student.current_semester = 2
        self.student.save(update_fields=['year', 'current_semester'])
        self.client.force_authenticate(self.student_user)

        response = self.client.get('/api/auth/student/department-placement/')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['eligible'])
        self.assertIn('Year 2', response.data['reason'])

    def test_department_cutoff_defaults_to_175(self):
        self.assertEqual(self.first.placement_min_cgpa, Decimal('1.75'))

    def test_registrar_can_load_department_and_application_lists(self):
        self.client.force_authenticate(self.registrar)

        response = self.client.get('/api/auth/registrar/department-placements/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['departments']), 3)
        self.assertEqual(response.data['applications'], [])
