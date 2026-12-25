from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    Department,
    DepartmentPlacement,
    DepartmentPlacementChoice,
    StudentProfile,
)


def _is_registrar(user):
    return getattr(user, 'role', None) in ('REGISTRAR', 'ADMIN')


def _student_department_placement(user):
    if getattr(user, 'role', None) != 'STUDENT':
        return None
    try:
        return StudentProfile.objects.get(user=user)
    except StudentProfile.DoesNotExist:
        return None


def _placement_department_data(department, occupied=None):
    if occupied is None:
        occupied = DepartmentPlacement.objects.filter(
            assigned_department=department,
            status='APPROVED',
        ).count()
    return {
        'id': department.id,
        'name': department.name,
        'code': department.code,
        'minimum_cgpa': str(department.placement_min_cgpa),
        'capacity': department.placement_capacity,
        'occupied': occupied,
        'available_seats': max(department.placement_capacity - occupied, 0),
    }


def _application_data(placement, occupancy):
    student = placement.student
    choices = []
    for choice in placement.choices.all():
        department = choice.department
        occupied = occupancy.get(department.id, 0)
        choices.append({
            **_placement_department_data(department, occupied),
            'rank': choice.rank,
            'eligible_by_cgpa': student.cgpa >= department.placement_min_cgpa,
        })
    return {
        'id': placement.id,
        'status': placement.status,
        'student_id': student.id,
        'student_number': student.student_id,
        'student_name': student.user.full_name,
        'student_email': student.user.email,
        'year': student.year,
        'cgpa': str(student.cgpa),
        'current_department': student.department,
        'assigned_department': (
            placement.assigned_department.name if placement.assigned_department else None
        ),
        'reviewed_by': placement.reviewed_by.full_name if placement.reviewed_by else None,
        'reviewed_at': placement.reviewed_at,
        'rejection_reason': placement.rejection_reason,
        'choices': choices,
        'submitted_at': placement.created_at,
    }


class StudentDepartmentPlacementView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        student = _student_department_placement(request.user)
        if student is None:
            return Response(
                {'error': 'Only students with a student profile can use department selection.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        application = DepartmentPlacement.objects.filter(student=student).first()
        eligible = student.is_enrolled and student.year == 2 and not (
            application and application.status == 'APPROVED'
        )
        if not student.is_enrolled:
            reason = 'Your student account must be activated first.'
        elif student.year != 2:
            reason = 'Department selection is available after you advance to Year 2.'
        elif application and application.status == 'APPROVED':
            reason = 'Your department placement has been approved.'
        else:
            reason = ''

        departments = list(Department.objects.all().order_by('name'))
        occupancy = dict(
            DepartmentPlacement.objects.filter(status='APPROVED')
            .values('assigned_department_id')
            .annotate(total=Count('id'))
            .values_list('assigned_department_id', 'total')
        )
        response_data = {
            'eligible': eligible,
            'reason': reason,
            'student_year': student.year,
            'cgpa': str(student.cgpa),
            'departments': [
                _placement_department_data(department, occupancy.get(department.id, 0))
                for department in departments
            ],
            'application': (
                _application_data(application, occupancy) if application else None
            ),
        }
        return Response(response_data)

    def post(self, request):
        student = _student_department_placement(request.user)
        if student is None:
            return Response(
                {'error': 'Only students with a student profile can submit department choices.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not student.is_enrolled or student.year != 2:
            return Response(
                {'error': 'Department choices are available only to enrolled Year 2 students.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        submitted_ids = request.data.get('department_ids')
        if not isinstance(submitted_ids, list) or not submitted_ids:
            return Response(
                {'error': 'Rank every department before submitting your choices.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            department_ids = [int(department_id) for department_id in submitted_ids]
        except (TypeError, ValueError):
            return Response(
                {'error': 'Department choices must contain valid department IDs.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(set(department_ids)) != len(department_ids):
            return Response(
                {'error': 'Each department can appear only once in your ranking.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        departments = list(Department.objects.filter(id__in=department_ids))
        if len(departments) != len(department_ids) or set(department_ids) != set(
            Department.objects.values_list('id', flat=True)
        ):
            return Response(
                {'error': 'Rank every department currently in the database.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        by_id = {department.id: department for department in departments}
        try:
            with transaction.atomic():
                student = StudentProfile.objects.select_for_update().get(pk=student.pk)
                if not student.is_enrolled or student.year != 2:
                    return Response(
                        {'error': 'Department choices are available only to enrolled Year 2 students.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                placement, _ = DepartmentPlacement.objects.select_for_update().get_or_create(
                    student=student,
                )
                if placement.status == 'APPROVED':
                    return Response(
                        {'error': 'Your department placement has already been approved.'},
                        status=status.HTTP_409_CONFLICT,
                    )
                placement.status = 'PENDING'
                placement.assigned_department = None
                placement.reviewed_by = None
                placement.reviewed_at = None
                placement.rejection_reason = ''
                placement.save()
                placement.choices.all().delete()
                DepartmentPlacementChoice.objects.bulk_create([
                    DepartmentPlacementChoice(
                        placement=placement,
                        department=by_id[department_id],
                        rank=rank,
                    )
                    for rank, department_id in enumerate(department_ids, start=1)
                ])
        except IntegrityError:
            return Response(
                {'error': 'Your department choices could not be saved. Please try again.'},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {'message': 'Your ranked department choices were submitted.', 'status': 'PENDING'},
            status=status.HTTP_201_CREATED,
        )


class RegistrarDepartmentPlacementListView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not _is_registrar(request.user):
            return Response({'error': 'Only the Registrar can review department placements.'}, status=403)

        departments = list(Department.objects.all().order_by('name'))
        occupancy = dict(
            DepartmentPlacement.objects.filter(status='APPROVED')
            .values('assigned_department_id')
            .annotate(total=Count('id'))
            .values_list('assigned_department_id', 'total')
        )
        placements = DepartmentPlacement.objects.select_related(
            'student__user', 'assigned_department', 'reviewed_by'
        ).prefetch_related('choices__department')
        return Response({
            'departments': [
                _placement_department_data(department, occupancy.get(department.id, 0))
                for department in departments
            ],
            'applications': [
                _application_data(placement, occupancy)
                for placement in placements
            ],
        })


class RegistrarDepartmentPlacementSettingsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, department_id):
        if not _is_registrar(request.user):
            return Response({'error': 'Only the Registrar can manage placement settings.'}, status=403)
        try:
            department = Department.objects.get(pk=department_id)
        except Department.DoesNotExist:
            return Response({'error': 'Department not found.'}, status=404)

        if 'minimum_cgpa' in request.data:
            try:
                minimum_cgpa = Decimal(str(request.data['minimum_cgpa']))
            except (InvalidOperation, TypeError, ValueError):
                return Response({'error': 'Minimum CGPA must be a number.'}, status=400)
            if not minimum_cgpa.is_finite() or not Decimal('0') <= minimum_cgpa <= Decimal('4'):
                return Response({'error': 'Minimum CGPA must be between 0.00 and 4.00.'}, status=400)
            department.placement_min_cgpa = minimum_cgpa

        if 'capacity' in request.data:
            try:
                capacity = int(request.data['capacity'])
            except (TypeError, ValueError):
                return Response({'error': 'Capacity must be a whole number.'}, status=400)
            if capacity < 0:
                return Response({'error': 'Capacity cannot be negative.'}, status=400)
            department.placement_capacity = capacity

        department.save(update_fields=['placement_min_cgpa', 'placement_capacity'])
        occupied = DepartmentPlacement.objects.filter(
            assigned_department=department,
            status='APPROVED',
        ).count()
        return Response(_placement_department_data(department, occupied))


class RegistrarDepartmentPlacementDecisionView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, placement_id):
        if not _is_registrar(request.user):
            return Response({'error': 'Only the Registrar can decide department placements.'}, status=403)

        action = request.data.get('action', 'assign')
        try:
            with transaction.atomic():
                try:
                    placement = DepartmentPlacement.objects.select_for_update().select_related(
                        'student__user'
                    ).get(pk=placement_id)
                except DepartmentPlacement.DoesNotExist:
                    return Response({'error': 'Department placement not found.'}, status=404)

                if placement.status != 'PENDING':
                    return Response(
                        {'error': 'This department placement has already been reviewed.'},
                        status=status.HTTP_409_CONFLICT,
                    )

                if action == 'reject':
                    placement.status = 'REJECTED'
                    placement.rejection_reason = str(request.data.get('reason', '')).strip()
                    placement.reviewed_by = request.user
                    placement.reviewed_at = timezone.now()
                    placement.save(update_fields=[
                        'status', 'rejection_reason', 'reviewed_by', 'reviewed_at', 'updated_at',
                    ])
                elif action == 'assign':
                    try:
                        department_id = int(request.data.get('department_id'))
                    except (TypeError, ValueError):
                        return Response({'error': 'Choose one of the student’s ranked departments.'}, status=400)
                    choice = placement.choices.filter(department_id=department_id).select_related(
                        'department'
                    ).first()
                    if choice is None:
                        return Response(
                            {'error': 'The selected department is not in this student’s ranking.'},
                            status=400,
                        )

                    department = Department.objects.select_for_update().get(pk=department_id)
                    student = StudentProfile.objects.select_for_update().get(pk=placement.student_id)
                    if student.cgpa < department.placement_min_cgpa:
                        return Response(
                            {'error': f'The student does not meet {department.name}’s minimum CGPA.'},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    occupied = DepartmentPlacement.objects.filter(
                        assigned_department=department,
                        status='APPROVED',
                    ).count()
                    if occupied >= department.placement_capacity:
                        return Response(
                            {'error': f'{department.name} is full. Review the student’s next choice.'},
                            status=status.HTTP_409_CONFLICT,
                        )

                    placement.status = 'APPROVED'
                    placement.assigned_department = department
                    placement.reviewed_by = request.user
                    placement.reviewed_at = timezone.now()
                    placement.rejection_reason = ''
                    placement.save(update_fields=[
                        'status', 'assigned_department', 'reviewed_by', 'reviewed_at',
                        'rejection_reason', 'updated_at',
                    ])
                    student.department = department.name
                    student.save(update_fields=['department'])
                else:
                    return Response(
                        {'error': 'Action must be either assign or reject.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
        except IntegrityError:
            return Response(
                {'error': 'The placement decision could not be saved. Please try again.'},
                status=status.HTTP_409_CONFLICT,
            )

        return Response({'message': 'Department placement decision saved.', 'status': placement.status})
