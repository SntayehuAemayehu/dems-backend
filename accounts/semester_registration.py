from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from notifications.utils import send_notification
from payments.models import PaymentProof

from .models import Department, RegistrationConfig, StudentProfile, StudentSemesterRegistration


def _registration_target(student, latest_registration, config=None):
    department = Department.objects.filter(name=student.department).first()
    semesters_per_year = department.semesters_per_year if department and department.semesters_per_year else 2
    if latest_registration:
        target_ordinal = latest_registration.current_semester + 1
    else:
        try:
            configured_semester = int(config.semester) if config else 0
        except (TypeError, ValueError):
            configured_semester = 0
        target_year = max(student.year, 1)
        if 1 <= configured_semester <= semesters_per_year:
            target_ordinal = (target_year - 1) * semesters_per_year + configured_semester
        else:
            target_ordinal = max(student.current_semester, 1)
    target_year = (target_ordinal - 1) // semesters_per_year + 1
    is_retake = False

    if latest_registration and target_year > latest_registration.year_of_study:
        is_retake = Decimal(str(student.cgpa)) < Decimal('1.75')
        if is_retake:
            target_ordinal = latest_registration.current_semester
            target_year = latest_registration.year_of_study

    if department and department.duration_years:
        maximum_semester = department.duration_years * semesters_per_year
        if target_ordinal > maximum_semester:
            return None

    return {
        'year': target_year,
        'semester': (target_ordinal - 1) % semesters_per_year + 1,
        'ordinal': target_ordinal,
        'is_retake': is_retake,
    }


def _semester_payment_status(student, config):
    proofs = PaymentProof.objects.filter(
        student=student,
        payment_type='SEMESTER',
        academic_year=config.academic_year,
        semester=config.semester,
        is_rolled_back=False,
    )
    if proofs.filter(status='VERIFIED').exists():
        return 'VERIFIED'
    if proofs.filter(status='PENDING').exists():
        return 'PENDING'
    return 'NOT_PAID'


class StudentSemesterRegistrationView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def _get_student(self, request):
        if getattr(request.user, 'role', None) != 'STUDENT':
            return None
        try:
            return StudentProfile.objects.get(user=request.user)
        except StudentProfile.DoesNotExist:
            return None

    def _get_status(self, student):
        config = RegistrationConfig.objects.filter(is_active=True).order_by('-created_at').first()
        if config is None:
            return {
                'available': False,
                'can_register': False,
                'reason': 'Semester registration is not configured.',
                'registered': False,
            }, None, None

        today = timezone.localdate()
        period_open = config.registration_start_date <= today <= config.registration_end_date
        registration = StudentSemesterRegistration.objects.filter(
            student=student,
            academic_year=config.academic_year,
            semester=config.semester,
        ).first()
        proof = PaymentProof.objects.filter(
            student=student,
            payment_type='SEMESTER',
            academic_year=config.academic_year,
            semester=config.semester,
            status='VERIFIED',
            is_rolled_back=False,
        ).order_by('-verified_at', '-uploaded_at').first()
        payment_status = _semester_payment_status(student, config)

        is_fresh = student.registration_type == 'FRESH'
        documents_required = is_fresh and not (
            student.documents_verified and student.is_enrolled
        )
        registration_type_allowed = (
            config.allow_fresh_registration if is_fresh
            else config.allow_senior_registration
        )

        reason = ''
        if not period_open:
            reason = 'Semester registration is outside the configured registration dates.'
        elif not registration_type_allowed:
            reason = 'Registration is not open for your student category.'
        elif not student.is_enrolled:
            reason = 'Your account must be activated before semester registration.'
        elif documents_required:
            reason = 'Submit and receive approval for your first-time student documents before registering.'
        elif payment_status != 'VERIFIED':
            reason = 'Pay the semester fee and wait for Finance to verify it.'
        elif registration:
            reason = 'You are already registered for this semester.'

        latest_registration = StudentSemesterRegistration.objects.filter(
            student=student,
        ).first()
        target = _registration_target(student, latest_registration, config)
        if target is None and not reason:
            reason = 'You have completed the configured duration of your program.'
        department = Department.objects.filter(name=student.department).first()
        semesters_per_year = department.semesters_per_year if department and department.semesters_per_year else 2
        registered_semester = (
            (registration.current_semester - 1) % semesters_per_year + 1
            if registration else None
        )

        return {
            'available': True,
            'academic_year': config.academic_year,
            'semester': config.semester,
            'registration_start_date': config.registration_start_date,
            'registration_end_date': config.registration_end_date,
            'registration_open': period_open,
            'registration_type': student.registration_type,
            'payment_status': payment_status,
            'registration_status': (
                'REGISTERED' if registration else
                'AWAITING_REGISTRAR' if payment_status == 'VERIFIED' and not reason else
                payment_status
            ),
            'payment_proof_id': proof.id if proof else None,
            'first_time_documents_required': documents_required,
            'documents_status': student.documents_status,
            'registered': registration is not None,
            'registration_id': registration.id if registration else None,
            'registration_year': registration.year_of_study if registration else None,
            'registration_semester': registered_semester,
            'registration_ordinal': registration.current_semester if registration else None,
            'target_year': target['year'] if target else None,
            'target_semester': target['semester'] if target else None,
            'cgpa': float(student.cgpa),
            'can_register': not reason,
            'reason': reason,
        }, config, proof

    def get(self, request):
        student = self._get_student(request)
        if student is None:
            return Response(
                {'error': 'Only students with a student profile can register.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        details, _, _ = self._get_status(student)
        return Response(details)

    def post(self, request):
        return Response(
            {'error': 'The Registrar completes semester registration after Finance verifies payment.'},
            status=status.HTTP_403_FORBIDDEN,
        )


class RegistrarSemesterRegistrationListView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if request.user.role not in ('REGISTRAR', 'ADMIN'):
            return Response({'error': 'Only the Registrar can view this queue.'}, status=403)

        config = RegistrationConfig.objects.filter(is_active=True).order_by('-created_at').first()
        if config is None:
            return Response({'academic_year': None, 'semester': None, 'results': []})
        if not (
            config.registration_start_date
            <= timezone.localdate()
            <= config.registration_end_date
        ):
            return Response({
                'academic_year': config.academic_year,
                'semester': config.semester,
                'results': [],
            })

        proofs = PaymentProof.objects.filter(
            payment_type='SEMESTER',
            academic_year=config.academic_year,
            semester=config.semester,
            status='VERIFIED',
            is_rolled_back=False,
        ).select_related('student__user').order_by('-verified_at', '-uploaded_at')
        results = []
        seen_student_ids = set()
        for proof in proofs:
            student = proof.student
            if student.id in seen_student_ids:
                continue
            seen_student_ids.add(student.id)
            if not student.is_enrolled:
                continue
            if (
                student.registration_type == 'FRESH' and not (
                    config.allow_fresh_registration
                    and student.documents_verified
                )
            ) or (
                student.registration_type != 'FRESH'
                and not config.allow_senior_registration
            ):
                continue
            if StudentSemesterRegistration.objects.filter(
                student=student,
                academic_year=config.academic_year,
                semester=config.semester,
            ).exists():
                continue

            target = _registration_target(
                student,
                StudentSemesterRegistration.objects.filter(student=student).first(),
                config,
            )
            if target is None:
                continue
            results.append({
                'student_id': student.id,
                'student_number': student.student_id,
                'student_name': student.user.full_name,
                'email': student.user.email,
                'department': student.department,
                'payment_id': proof.id,
                'transaction_id': proof.transaction_id,
                'amount': str(proof.amount),
                'verified_at': proof.verified_at,
                'academic_year': config.academic_year,
                'academic_semester': config.semester,
                'target_year': target['year'],
                'target_semester': target['semester'],
                'is_retake': target['is_retake'],
            })
        return Response({
            'academic_year': config.academic_year,
            'semester': config.semester,
            'results': results,
        })


class RegistrarSemesterRegistrationView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, student_id):
        if request.user.role not in ('REGISTRAR', 'ADMIN'):
            return Response({'error': 'Only the Registrar can register students.'}, status=403)

        try:
            with transaction.atomic():
                student = StudentProfile.objects.select_for_update().select_related('user').get(pk=student_id)
                config = RegistrationConfig.objects.select_for_update().filter(
                    is_active=True,
                ).order_by('-created_at').first()
                if config is None:
                    return Response({'error': 'Semester registration is not configured.'}, status=400)
                if not (
                    config.registration_start_date
                    <= timezone.localdate()
                    <= config.registration_end_date
                ):
                    return Response({'error': 'Semester registration is outside the configured dates.'}, status=400)
                if not student.is_enrolled:
                    return Response({'error': 'The student account must be activated first.'}, status=400)
                registration_type_allowed = (
                    config.allow_fresh_registration
                    if student.registration_type == 'FRESH'
                    else config.allow_senior_registration
                )
                if not registration_type_allowed:
                    return Response({'error': 'Registration is not open for this student category.'}, status=400)
                if student.registration_type == 'FRESH' and not student.documents_verified:
                    return Response({'error': 'The student documents must be verified before registration.'}, status=400)

                existing = StudentSemesterRegistration.objects.filter(
                    student=student,
                    academic_year=config.academic_year,
                    semester=config.semester,
                ).first()
                if existing:
                    return Response({'error': 'The student is already registered for this semester.'}, status=409)

                proof = PaymentProof.objects.select_for_update().filter(
                    pk=request.data.get('payment_id'),
                    student=student,
                    payment_type='SEMESTER',
                    academic_year=config.academic_year,
                    semester=config.semester,
                    status='VERIFIED',
                    is_rolled_back=False,
                ).first()
                if proof is None:
                    return Response({'error': 'A verified payment for this semester is required.'}, status=400)

                latest_registration = StudentSemesterRegistration.objects.filter(student=student).first()
                target = _registration_target(student, latest_registration, config)
                if target is None:
                    return Response({'error': 'The student has completed the configured duration of this program.'}, status=400)

                registration = StudentSemesterRegistration.objects.create(
                    student=student,
                    payment_proof=proof,
                    academic_year=config.academic_year,
                    semester=config.semester,
                    year_of_study=target['year'],
                    current_semester=target['ordinal'],
                    cgpa_at_registration=student.cgpa,
                    is_retake=target['is_retake'],
                )
                student.current_semester = target['ordinal']
                student.year = target['year']
                student.save(update_fields=['current_semester', 'year'])
        except StudentProfile.DoesNotExist:
            return Response({'error': 'Student not found.'}, status=404)
        except IntegrityError:
            return Response({'error': 'The student is already registered for this semester.'}, status=409)

        send_notification(
            recipient_user=student.user,
            title='Semester Registration Complete',
            message=(
                f'You are registered for Year {target["year"]}, '
                f'Semester {target["semester"]}.'
            ),
            notification_type='SYSTEM_ALERT',
            link='/dashboard',
        )
        return Response({
            'registered': True,
            'registration_id': registration.id,
            'student_id': student.id,
            'year_of_study': target['year'],
            'semester_of_year': target['semester'],
            'current_semester': target['ordinal'],
            'is_retake': target['is_retake'],
        }, status=status.HTTP_201_CREATED)
