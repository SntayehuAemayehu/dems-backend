from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import Department, User


class DepartmentProgramConfigurationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email='department-admin@example.com',
            password='test-password',
            full_name='Department Admin',
            role='ADMIN',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_admin_can_create_and_edit_program_years_and_semesters(self):
        created = self.client.post(
            '/api/analytics/admin/departments/create/',
            {
                'name': 'Software Engineering',
                'code': 'SE',
                'duration_years': 5,
                'semesters_per_year': 2,
            },
            format='json',
        )

        self.assertEqual(created.status_code, 201)
        department_id = created.data['department']['id']
        self.assertEqual(created.data['department']['duration_years'], 5)
        self.assertEqual(created.data['department']['semesters_per_year'], 2)
        department = Department.objects.get(pk=department_id)
        self.assertIsNone(department.head)

        department_head = User.objects.create_user(
            email='later-head@example.com',
            password='test-password',
            full_name='Later Head',
            role='DEPT_HEAD',
        )
        updated = self.client.put(
            f'/api/analytics/admin/departments/{department_id}/',
            {
                'duration_years': 4,
                'semesters_per_year': 3,
                'head': department_head.id,
            },
            format='json',
        )
        self.assertEqual(updated.status_code, 200)
        department.refresh_from_db()
        self.assertEqual(department.head_id, department_head.id)

        listed = self.client.get('/api/analytics/admin/departments/')
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.data[0]['duration_years'], 4)
        self.assertEqual(listed.data[0]['semesters_per_year'], 3)

    def test_admin_cannot_configure_invalid_program_duration(self):
        response = self.client.post(
            '/api/analytics/admin/departments/create/',
            {
                'name': 'Invalid Program',
                'code': 'IP',
                'duration_years': 6,
                'semesters_per_year': 2,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('between 1 and 5 years', response.data['error'])
