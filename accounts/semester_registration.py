from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from payments.models import PaymentProof

from .models import RegistrationConfig, StudentProfile, StudentSemesterRegistration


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

        if proof:
            payment_status = 'VERIFIED'
        elif PaymentProof.objects.filter(
            student=student,
            payment_type='SEMESTER',
            academic_year=config.academic_year,
            semester=config.semester,
            status='PENDING',
        ).exists():
            payment_status = 'PENDING'
        else:
            payment_status = 'NOT_PAID'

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

        return {
            'available': True,
            'academic_year': config.academic_year,
            'semester': config.semester,
            'registration_start_date': config.registration_start_date,
            'registration_end_date': config.registration_end_date,
            'registration_open': period_open,
            'registration_type': student.registration_type,
            'payment_status': payment_status,
            'payment_proof_id': proof.id if proof else None,
            'first_time_documents_required': documents_required,
            'documents_status': student.documents_status,
            'registered': registration is not None,
            'registration_id': registration.id if registration else None,
            'registration_year': registration.year_of_study if registration else None,
            'registration_semester': registration.current_semester if registration else None,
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
        if getattr(request.user, 'role', None) != 'STUDENT':
            return Response(
                {'error': 'Only students can register for a semester.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            with transaction.atomic():
                student = StudentProfile.objects.select_for_update().get(user=request.user)
                details, config, proof = self._get_status(student)
                if config is None:
                    return Response(details, status=status.HTTP_400_BAD_REQUEST)
                if details['registered']:
                    return Response(details, status=status.HTTP_409_CONFLICT)
                if not details['can_register']:
                    return Response(
                        {'error': details['reason'], **details},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                proof = PaymentProof.objects.select_for_update().get(pk=proof.pk)
                latest_registration = StudentSemesterRegistration.objects.filter(
                    student=student,
                ).first()
                if latest_registration:
                    target_semester = latest_registration.current_semester + 1
                    target_year = (target_semester + 1) // 2
                    is_retake = (
                        target_year > latest_registration.year_of_study
                        and Decimal(str(student.cgpa)) < Decimal('1.75')
                    )
                    if is_retake:
                        target_semester = latest_registration.current_semester
                        target_year = latest_registration.year_of_study
                else:
                    target_semester = max(student.current_semester, 1)
                    target_year = max(student.get_current_year(), 1)
                    is_retake = False

                registration = StudentSemesterRegistration.objects.create(
                    student=student,
                    payment_proof=proof,
                    academic_year=config.academic_year,
                    semester=config.semester,
                    year_of_study=target_year,
                    current_semester=target_semester,
                    cgpa_at_registration=student.cgpa,
                    is_retake=is_retake,
                )
                student.current_semester = target_semester
                student.year = target_year
                student.save(update_fields=['current_semester', 'year'])
        except StudentProfile.DoesNotExist:
            return Response(
                {'error': 'Student profile not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        except IntegrityError:
            return Response(
                {'error': 'You are already registered for this semester.'},
                status=status.HTTP_409_CONFLICT,
            )

        return Response({
            'registered': True,
            'registration_id': registration.id,
            'academic_year': registration.academic_year,
            'semester': registration.semester,
            'year_of_study': registration.year_of_study,
            'current_semester': registration.current_semester,
            'cgpa': float(registration.cgpa_at_registration),
            'is_retake': registration.is_retake,
        }, status=status.HTTP_201_CREATED)
