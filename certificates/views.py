# dems-backend/certificates/views.py
from io import BytesIO
import logging
import uuid

from django.core.files.base import ContentFile
from django.http import FileResponse, Http404
from django.db import IntegrityError, transaction
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Department, StudentProfile
from courses.models import Enrollment
from notifications.utils import send_notification

from .models import AcademicTranscript, Certificate
from .serializers import CertificateSerializer
from services.certificate_service import certificate_service
from .transcript_service import generate_transcript_pdf
from django.utils import timezone
from decimal import Decimal

logger = logging.getLogger(__name__)


def _transcript_eligibility(student):
    department = Department.objects.filter(name=student.department).first()
    if not department or not department.duration_years:
        return None, 'Set the department program duration before issuing a transcript.'

    semesters_per_year = department.semesters_per_year or 2
    final_ordinal = department.duration_years * semesters_per_year
    if student.current_semester < final_ordinal:
        return None, 'The student has not reached the final semester of the program.'
    enrollments = list(
        Enrollment.objects.filter(
            student=student,
            course__department=department,
        ).exclude(status='DROPPED').select_related('course').order_by(
            'course__year',
            'course__semester',
            'course__academic_year',
            'course__course_code',
        )
    )
    final_enrollments = [
        enrollment for enrollment in enrollments
        if enrollment.course.year == department.duration_years
        and str(enrollment.course.semester) == str(semesters_per_year)
    ]
    if not final_enrollments:
        return None, 'No final-semester course results were found for this student.'

    published_ids = set(Certificate.objects.filter(
        student=student,
        is_published=True,
    ).values_list('enrollment_id', flat=True))
    incomplete = [
        enrollment for enrollment in enrollments
        if (
            enrollment.status != 'COMPLETED'
            or not enrollment.result_sent_to_registrar
            or enrollment.id not in published_ids
        )
    ]
    if incomplete:
        return None, 'All program course results and semester certificates must be issued first.'
    return enrollments, ''


class MyCertificatesView(APIView):
    """GET /api/certificates/ -> list the logged-in student's certificates."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if request.user.role != 'STUDENT':
            return Response({'error': 'Only students can view their certificates'}, status=403)
        certs = list(Certificate.objects.filter(
            student__user=request.user,
            is_published=True,
        ).select_related('student__user', 'course', 'enrollment'))
        if not certs:
            return Response([])

        student = certs[0].student
        enrollments = list(student.enrollments.select_related('course').order_by(
            'course__year',
            'course__semester',
            'course__course_code',
        ))
        published_enrollment_ids = {
            certificate.enrollment_id
            for certificate in certs
        }
        serializer = CertificateSerializer(
            certs,
            many=True,
            context={
                'request': request,
                'student_enrollments': enrollments,
                'published_enrollment_ids': published_enrollment_ids,
            },
        )
        return Response(serializer.data)


class RegistrarTranscriptEligibleView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if request.user.role not in ('REGISTRAR', 'ADMIN'):
            return Response({'error': 'Only the Registrar can view transcript eligibility.'}, status=403)

        eligible = []
        students = StudentProfile.objects.filter(is_enrolled=True).select_related('user')
        for student in students:
            if AcademicTranscript.objects.filter(student=student).exists():
                continue
            enrollments, _reason = _transcript_eligibility(student)
            if enrollments is None:
                continue
            eligible.append({
                'student_id': student.id,
                'student_number': student.student_id,
                'student_name': student.user.full_name,
                'email': student.user.email,
                'department': student.department,
                'completed_courses': len(enrollments),
            })
        return Response({'results': eligible})


class RegistrarGenerateTranscriptView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, student_id):
        if request.user.role not in ('REGISTRAR', 'ADMIN'):
            return Response({'error': 'Only the Registrar can issue transcripts.'}, status=403)
        try:
            student = StudentProfile.objects.select_related('user').get(pk=student_id)
        except StudentProfile.DoesNotExist:
            raise Http404('Student not found')

        enrollments, reason = _transcript_eligibility(student)
        if enrollments is None:
            return Response({'error': reason}, status=400)
        if AcademicTranscript.objects.filter(student=student).exists():
            return Response({'error': 'A consolidated transcript has already been issued.'}, status=409)

        transcript_id = f'TRN-{uuid.uuid4().hex[:12].upper()}'
        try:
            with transaction.atomic():
                transcript = AcademicTranscript.objects.create(
                    student=student,
                    transcript_id=transcript_id,
                    issued_by=request.user,
                )
                pdf = generate_transcript_pdf(student, enrollments, transcript_id)
                transcript.pdf_file.save(
                    f'transcript_{student.student_id or student.id}.pdf',
                    ContentFile(pdf),
                    save=True,
                )
        except IntegrityError:
            return Response({'error': 'A consolidated transcript has already been issued.'}, status=409)

        send_notification(
            recipient_user=student.user,
            title='Your Official Transcript Is Ready',
            message='The Registrar has issued your consolidated academic transcript. You can download it from Certificates.',
            notification_type='SYSTEM_ALERT',
            link='/certificates',
        )
        return Response({
            'id': transcript.id,
            'transcript_id': transcript.transcript_id,
            'issued_at': transcript.issued_at,
            'completed_courses': len(enrollments),
        }, status=201)


class MyTranscriptsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if request.user.role != 'STUDENT':
            return Response({'error': 'Only students can view their transcripts.'}, status=403)
        transcripts = AcademicTranscript.objects.filter(
            student__user=request.user,
        ).select_related('student')
        return Response([{
            'id': transcript.id,
            'transcript_id': transcript.transcript_id,
            'student_name': transcript.student.user.full_name,
            'student_id': transcript.student.student_id,
            'department': transcript.student.department,
            'issued_at': transcript.issued_at,
        } for transcript in transcripts])


class TranscriptDownloadView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, transcript_id):
        transcript_query = AcademicTranscript.objects.select_related('student__user')
        if request.user.role not in ('REGISTRAR', 'ADMIN'):
            transcript_query = transcript_query.filter(student__user=request.user)
        try:
            transcript = transcript_query.get(pk=transcript_id)
        except AcademicTranscript.DoesNotExist:
            raise Http404('Transcript not found')
        if not transcript.pdf_file or not transcript.pdf_file.name:
            raise Http404('Transcript PDF is not available')
        try:
            pdf_file = transcript.pdf_file.open('rb')
        except (FileNotFoundError, OSError, ValueError):
            logger.exception('Stored transcript PDF is unavailable: %s', transcript.transcript_id)
            raise Http404('Transcript PDF is not available')
        return FileResponse(
            pdf_file,
            as_attachment=True,
            filename=f'transcript_{transcript.student.student_id or transcript.student_id}.pdf',
            content_type='application/pdf',
        )


class RegistrarGenerateCertificateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, enrollment_id):
        if request.user.role not in ('REGISTRAR', 'ADMIN'):
            return Response({'error': 'Only the Registrar can issue certificates'}, status=403)

        try:
            enrollment = Enrollment.objects.select_related(
                'student__user', 'course'
            ).get(pk=enrollment_id)
        except Enrollment.DoesNotExist:
            raise Http404("Enrollment not found")

        if not enrollment.result_sent_to_registrar:
            return Response(
                {'error': 'The Department Head must send this result to the Registrar first'},
                status=400,
            )
        if enrollment.status != 'COMPLETED':
            return Response({'error': 'Only completed course results can be certified'}, status=400)

        certificate = Certificate.objects.filter(
            student=enrollment.student,
            course=enrollment.course,
        ).first()
        if certificate and certificate.is_published:
            serializer = CertificateSerializer(certificate, context={'request': request})
            return Response(serializer.data)

        result = certificate_service.generate_course_certificate(enrollment.student, enrollment)
        released_enrollments = list(
            enrollment.student.enrollments.filter(
                status='COMPLETED',
                result_sent_to_registrar=True,
                percentage_score__isnull=False,
            ).select_related('course')
        )
        term_enrollments = [
            item for item in released_enrollments
            if item.course.year == enrollment.course.year
            and str(item.course.semester) == str(enrollment.course.semester)
            and item.course.academic_year == enrollment.course.academic_year
        ]

        def weighted_gpa(enrollments):
            quality_points = Decimal('0.00')
            credits = 0
            for item in enrollments:
                credit_hours = item.course.credit_hours or 0
                if credit_hours <= 0:
                    continue
                grade_points = certificate_service._grade_calculation(item)['gpa']
                quality_points += Decimal(str(grade_points)) * credit_hours
                credits += credit_hours
            return (
                (quality_points / Decimal(credits)).quantize(Decimal('0.01'))
                if credits else None
            )

        if certificate is None:
            certificate = Certificate(
                student=enrollment.student,
                enrollment=enrollment,
                course=enrollment.course,
                certification_id=result['certification_id'],
            )
        else:
            certificate.certification_id = result['certification_id']
        certificate.issued_at = timezone.now()
        certificate.is_published = True
        certificate.academic_year_snapshot = enrollment.course.academic_year
        certificate.year_snapshot = enrollment.course.year
        certificate.semester_snapshot = str(enrollment.course.semester)
        certificate.semester_gpa_snapshot = weighted_gpa(term_enrollments)
        certificate.cgpa_snapshot = weighted_gpa(released_enrollments)
        certificate.pdf_file.save(result['filename'], ContentFile(result['pdf']), save=False)
        certificate.save()

        serializer = CertificateSerializer(certificate, context={'request': request})
        return Response(serializer.data, status=201)


class CertificateDownloadView(APIView):
    """GET /api/certificates/<certification_id>/download/ -> PDF."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, certification_id):
        try:
            cert = Certificate.objects.get(
                certification_id=certification_id,
                student__user=request.user,
                is_published=True,
            )
        except Certificate.DoesNotExist:
            raise Http404("Certificate not found")

        pdf_file = None
        if cert.pdf_file and cert.pdf_file.name:
            try:
                if cert.pdf_file.storage.exists(cert.pdf_file.name):
                    pdf_file = cert.pdf_file.open('rb')
            except (FileNotFoundError, OSError, ValueError):
                logger.warning(
                    "Stored PDF missing for certificate %s; regenerating it",
                    cert.certification_id,
                    exc_info=True,
                )

        if pdf_file is None:
            generated = certificate_service.generate_course_certificate(
                cert.student,
                cert.enrollment,
                certification_id=cert.certification_id,
            )
            pdf_file = BytesIO(generated['pdf'])

        return FileResponse(
            pdf_file,
            as_attachment=True,
            filename=f"certificate_{cert.course.course_code}.pdf",
            content_type='application/pdf',
        )


class CertificateVerifyView(APIView):
    """GET /api/certificates/verify/<certification_id>/ -> {valid: bool}"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, certification_id):
        certificate = Certificate.objects.filter(
            certification_id=certification_id,
            is_published=True,
        ).first()
        if certificate is None:
            return Response({'valid': False, 'message': 'Certificate not found'})
        result = certificate_service.verify_certificate(certification_id)
        return Response(result)