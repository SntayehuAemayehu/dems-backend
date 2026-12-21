# courses/views.py - COMPLETE FIXED VERSION
# With proper assignment viewing for students

from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.conf import settings
from decimal import Decimal, InvalidOperation
from .models import (
    COURSE_ACCESS_ENROLLMENT_STATUSES,
    Course,
    CourseAIConversation,
    CourseMaterial,
    Enrollment,
    Assignment,
    AssignmentSubmission,
)
from .assessment_grades import build_assessment_grade_breakdowns
from .serializers import (
    CourseSerializer, CourseMaterialSerializer, EnrollmentSerializer,
    AssignmentSerializer, AssignmentSubmissionSerializer
)
from accounts.models import StudentProfile, Department, RegistrationConfig
from accounts.models import StudentSemesterRegistration
from notifications.utils import send_notification
import os
from rest_framework.views import APIView
import magic
from django.core.files.storage import default_storage
import logging
import requests

logger = logging.getLogger(__name__)


def get_student_course_level(student):
    registration = student.semester_registrations.first()
    if registration:
        return registration.year_of_study, registration.semester

    department = Department.objects.filter(name__iexact=student.department).first()
    semesters_per_year = max(department.semesters_per_year if department and department.semesters_per_year else 2, 1)
    current_semester = max(student.current_semester or 1, 1)
    if current_semester > semesters_per_year:
        year = (current_semester - 1) // semesters_per_year + 1
        semester = (current_semester - 1) % semesters_per_year + 1
    else:
        year = student.year
        semester = current_semester
    return year, str(semester)


def course_matches_student_level(student, course):
    year, semester = get_student_course_level(student)
    return course.year == year and str(course.semester) == str(semester)


class CourseListView(generics.ListCreateAPIView):
    serializer_class = CourseSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Course.objects.filter(is_active=True)

        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
                active_enrollments = Enrollment.objects.filter(
                    student=student,
                    status__in=COURSE_ACCESS_ENROLLMENT_STATUSES
                ).values_list('course_id', flat=True)
                year, semester = get_student_course_level(student)
                queryset = queryset.filter(
                    year=year,
                    semester=semester,
                ).filter(
                    Q(pk__in=active_enrollments)
                    | Q(is_approved=True, department__name=student.department)
                )
            except StudentProfile.DoesNotExist:
                return Course.objects.none()

        elif user.role == 'TEACHER':
            # ✅ FIX: Teacher sees ALL courses where they are the assigned instructor
            queryset = queryset.filter(instructor=user)

        elif user.role == 'DEPT_HEAD':
            try:
                department = user.headed_department
                queryset = queryset.filter(department=department)
            except:
                pass

        return queryset.order_by('course_code')

    def create(self, request, *args, **kwargs):
        if request.user.role not in ['TEACHER', 'ADMIN', 'DEPT_HEAD']:
            return Response(
                {'error': 'Only teachers, admins, and department heads can create courses'},
                status=status.HTTP_403_FORBIDDEN
            )

        data = request.data.copy()

        if request.user.role == 'DEPT_HEAD':
            data['is_approved'] = True
            data['approved_by'] = request.user.id
            try:
                department = request.user.headed_department
                if department:
                    data['department'] = department.id
            except:
                pass

        if request.user.role == 'ADMIN':
            data['is_approved'] = True

        # ✅ FIX: Respect the instructor from the payload (set by Dept Head)
        instructor_id = data.get('instructor') or request.user.id

        serializer = self.get_serializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Save with the specific instructor ID selected by Dept Head.
        course = serializer.save(instructor_id=instructor_id)
        if request.user.role in ['DEPT_HEAD', 'ADMIN']:
            course.is_approved = True
            course.approved_by = request.user
            course.save(update_fields=['is_approved', 'approved_by'])
        return Response(serializer.data, status=status.HTTP_201_CREATED)

class CourseDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = Course.objects.all()
    serializer_class = CourseSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        user = self.request.user
        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
                active_enrollments = Enrollment.objects.filter(
                    student=student,
                    status__in=COURSE_ACCESS_ENROLLMENT_STATUSES
                ).values_list('course_id', flat=True)
                year, semester = get_student_course_level(student)
                return Course.objects.filter(
                    year=year,
                    semester=semester,
                ).filter(
                    Q(pk__in=active_enrollments)
                    | Q(is_approved=True, department__name=student.department)
                ).distinct()
            except StudentProfile.DoesNotExist:
                return Course.objects.none()
        if user.role == 'DEPT_HEAD':
            department = Department.objects.filter(head=user).first()
            return Course.objects.filter(department=department) if department else Course.objects.none()
        return Course.objects.all()

    def update(self, request, *args, **kwargs):
        course = self.get_object()
        if request.user.role == 'DEPT_HEAD':
            department_id = Department.objects.filter(head=request.user).values_list('id', flat=True).first()
            if course.department_id != department_id:
                return Response(
                    {'error': 'You can only edit courses in your department'},
                    status=status.HTTP_403_FORBIDDEN,
                )
        elif request.user.role == 'TEACHER':
            if course.instructor_id != request.user.id:
                return Response({'error': 'You can only edit your own courses'}, status=status.HTTP_403_FORBIDDEN)
        elif request.user.role != 'ADMIN':
            return Response({'error': 'You do not have permission to edit courses'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        if self.request.user.role == 'DEPT_HEAD':
            serializer.save(department=serializer.instance.department)
        else:
            serializer.save()
    
    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        data = serializer.data
        
        # ✅ Add assignments for this course
        assignments = Assignment.objects.filter(course=instance).order_by('due_date')
        if request.user.role == 'STUDENT':
            assignments = assignments.filter(is_visible=True)
        assignment_serializer = AssignmentSerializer(assignments, many=True)
        
        # ✅ If student, add submission status
        if request.user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=request.user)
                for assignment in assignment_serializer.data:
                    has_submitted = AssignmentSubmission.objects.filter(
                        assignment_id=assignment['id'],
                        student=student
                    ).exists()
                    assignment['has_submitted'] = has_submitted
                    if has_submitted:
                        submission = AssignmentSubmission.objects.get(
                            assignment_id=assignment['id'],
                            student=student
                        )
                        assignment['submission_id'] = submission.id
                        assignment['submitted_at'] = submission.submitted_at.isoformat() if submission.submitted_at else None
                        assignment['marks_obtained'] = float(submission.marks_obtained) if submission.marks_obtained is not None else None
                        assignment['feedback'] = submission.feedback or ''
                        assignment['submission_status'] = 'submitted'
                    else:
                        assignment['submission_status'] = 'pending'
            except StudentProfile.DoesNotExist:
                pass
        
        data['assignments'] = assignment_serializer.data
        data['assignments_count'] = len(assignment_serializer.data)
        
        return Response(data)
    
    def destroy(self, request, *args, **kwargs):
        course = self.get_object()
        if request.user.role != 'ADMIN' and course.instructor != request.user:
            return Response(
                {'error': 'You do not have permission to delete this course'},
                status=status.HTTP_403_FORBIDDEN
            )
        course.is_active = False
        course.save()
        return Response({'message': 'Course deleted successfully'}, status=status.HTTP_200_OK)


class TeacherSubmitCourseResultView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, course_id):
        user = request.user
        if user.role != 'TEACHER':
            return Response({'error': 'Only teachers can submit results'}, status=status.HTTP_403_FORBIDDEN)

        try:
            course = Course.objects.get(pk=course_id, instructor=user)
        except Course.DoesNotExist:
            return Response({'error': 'Course not found or not assigned to you'}, status=status.HTTP_404_NOT_FOUND)

        student_id = request.data.get('student_id')
        try:
            enrollment = Enrollment.objects.select_related('student', 'course').get(
                course=course,
                student_id=student_id,
            )
        except (Enrollment.DoesNotExist, TypeError, ValueError):
            return Response({'error': 'Student is not enrolled in this course'}, status=status.HTTP_404_NOT_FOUND)

        if enrollment.result_submitted_to_department:
            return Response({'message': 'Result has already been submitted to the Department Head'}, status=status.HTTP_200_OK)

        enrollment.update_course_grade()
        if enrollment.status != 'COMPLETED' or not enrollment.grade_letter or enrollment.grade_letter == 'NON':
            return Response(
                {'error': 'This result cannot be submitted until all course assessments are graded'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        enrollment.result_submitted_to_department = True
        enrollment.result_submitted_at = timezone.now()
        enrollment.result_submitted_by = user
        enrollment.save(update_fields=[
            'result_submitted_to_department',
            'result_submitted_at',
            'result_submitted_by',
        ])
        return Response({'message': 'Result submitted to the Department Head'})


class TeacherSubmitResultsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        user = request.user
        if user.role != 'TEACHER':
            return Response({'error': 'Only teachers can submit results'}, status=status.HTTP_403_FORBIDDEN)

        enrollment_ids = request.data.get('enrollment_ids')
        if not isinstance(enrollment_ids, list) or not enrollment_ids:
            return Response({'error': 'Select at least one student result'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            enrollment_ids = list(dict.fromkeys(int(enrollment_id) for enrollment_id in enrollment_ids))
        except (TypeError, ValueError):
            return Response({'error': 'Enrollment IDs must be integers'}, status=status.HTTP_400_BAD_REQUEST)

        enrollments = list(Enrollment.objects.filter(
            id__in=enrollment_ids,
            course__instructor=user,
        ).select_related('course', 'student'))
        if len(enrollments) != len(enrollment_ids):
            return Response(
                {'error': 'One or more selected results are not assigned to you'},
                status=status.HTTP_403_FORBIDDEN,
            )

        submitted_ids = []
        skipped_ids = []
        already_submitted_ids = []
        for enrollment in enrollments:
            if enrollment.result_submitted_to_department:
                already_submitted_ids.append(enrollment.id)
                continue
            enrollment.update_course_grade()
            if enrollment.status != 'COMPLETED' or not enrollment.grade_letter or enrollment.grade_letter == 'NON':
                skipped_ids.append(enrollment.id)
                continue
            enrollment.result_submitted_to_department = True
            enrollment.result_submitted_at = timezone.now()
            enrollment.result_submitted_by = user
            enrollment.save(update_fields=[
                'result_submitted_to_department',
                'result_submitted_at',
                'result_submitted_by',
            ])
            submitted_ids.append(enrollment.id)

        return Response({
            'message': f'{len(submitted_ids)} result(s) submitted to the Department Head.',
            'submitted_ids': submitted_ids,
            'skipped_ids': skipped_ids,
            'already_submitted_ids': already_submitted_ids,
        })


class CourseMaterialView(generics.ListCreateAPIView):
    serializer_class = CourseMaterialSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        course_id = self.kwargs.get('course_id')
        user = self.request.user
        
        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
                year, semester = get_student_course_level(student)
                if Enrollment.objects.filter(
                    student=student,
                    course_id=course_id,
                    course__year=year,
                    course__semester=semester,
                    status__in=COURSE_ACCESS_ENROLLMENT_STATUSES,
                ).exists():
                    return CourseMaterial.objects.filter(course_id=course_id, is_visible=True)
                return CourseMaterial.objects.none()
            except StudentProfile.DoesNotExist:
                return CourseMaterial.objects.none()
        
        if user.role == 'ADMIN':
            return CourseMaterial.objects.filter(course_id=course_id)
        if user.role == 'TEACHER':
            return CourseMaterial.objects.filter(course_id=course_id, course__instructor=user)
        return CourseMaterial.objects.none()
    
    def create(self, request, *args, **kwargs):
        course_id = self.kwargs.get('course_id')
        try:
            course = Course.objects.get(id=course_id)
        except Course.DoesNotExist:
            return Response({'error': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if request.user.role != 'ADMIN' and course.instructor != request.user:
            return Response(
                {'error': 'You do not have permission to upload materials to this course'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        if 'file' not in request.FILES:
            return Response(
                {'error': 'File is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        file = request.FILES['file']
        
        max_size = 500 * 1024 * 1024
        if file.size > max_size:
            return Response(
                {'error': f'File size exceeds {max_size // (1024*1024)}MB limit'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        material_type = request.data.get('material_type', 'OTHER')
        
        if file.name:
            ext = file.name.split('.')[-1].lower()
            video_extensions = ['mp4', 'webm', 'mov', 'avi', 'mkv', 'flv', 'wmv', 'm4v', '3gp', 'mpg', 'mpeg']
            image_extensions = ['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'svg']
            audio_extensions = ['mp3', 'wav', 'aac', 'ogg', 'm4a', 'flac', 'wma']
            
            if ext in video_extensions:
                material_type = 'VIDEO'
            elif ext in image_extensions:
                material_type = 'IMAGE'
            elif ext in audio_extensions:
                material_type = 'AUDIO'
            elif ext == 'pdf':
                material_type = 'PDF'
            elif ext in ['ppt', 'pptx']:
                material_type = 'SLIDE'
            elif ext in ['doc', 'docx']:
                material_type = 'DOC'
        
        data = request.data.copy()
        data['course'] = course.id
        data['uploaded_by'] = request.user.id
        data['material_type'] = material_type
        
        serializer = self.get_serializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        serializer.save(course=course, uploaded_by=request.user)
        
        enrollments = Enrollment.objects.filter(course=course, status='ACTIVE')
        for enrollment in enrollments:
            send_notification(
                recipient_user=enrollment.student.user,
                title='📚 New Course Material Uploaded',
                message=f'New {material_type.lower()} "{data.get("title")}" has been uploaded to {course.title}.',
                notification_type='SYSTEM_ALERT',
                link=f'/courses/{course.id}'
            )
        
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class CourseMaterialDetailView(generics.RetrieveDestroyAPIView):
    queryset = CourseMaterial.objects.all()
    serializer_class = CourseMaterialSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.role == 'ADMIN':
            return CourseMaterial.objects.all()
        if user.role == 'TEACHER':
            return CourseMaterial.objects.filter(course__instructor=user)
        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
            except StudentProfile.DoesNotExist:
                return CourseMaterial.objects.none()
            year, semester = get_student_course_level(student)
            return CourseMaterial.objects.filter(
                course__enrollments__student=student,
                course__enrollments__status__in=COURSE_ACCESS_ENROLLMENT_STATUSES,
                course__year=year,
                course__semester=semester,
                is_visible=True,
            ).distinct()
        return CourseMaterial.objects.none()

    def patch(self, request, *args, **kwargs):
        material = self.get_object()
        if request.user.role not in ('ADMIN', 'TEACHER') or (
            request.user.role == 'TEACHER' and material.course.instructor_id != request.user.id
        ):
            return Response(
                {'error': 'Only the course teacher can change material visibility'},
                status=status.HTTP_403_FORBIDDEN,
            )
        is_visible = request.data.get('is_visible')
        if not isinstance(is_visible, bool):
            return Response(
                {'error': 'is_visible must be a boolean'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        material.is_visible = is_visible
        material.save(update_fields=['is_visible'])
        return Response(CourseMaterialSerializer(material, context={'request': request}).data)

    def destroy(self, request, *args, **kwargs):
        material = self.get_object()
        if request.user.role != 'ADMIN' and material.uploaded_by != request.user:
            return Response(
                {'error': 'You do not have permission to delete this material'},
                status=status.HTTP_403_FORBIDDEN
            )

        # Delete the file from storage (Cloudinary). A failure here must not
        # stop the database record from being deleted.
        if material.file:
            try:
                material.file.delete(save=False)
            except Exception as e:
                logger.warning(f"Could not delete material file from storage: {e}")

        material.delete()
        return Response({'message': 'Material deleted successfully'}, status=status.HTTP_200_OK)


class EnrollmentView(generics.ListCreateAPIView):
    serializer_class = EnrollmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        user = self.request.user
        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
            except StudentProfile.DoesNotExist:
                return Enrollment.objects.none()
            year, semester = get_student_course_level(student)
            return Enrollment.objects.filter(
                student=student,
                course__year=year,
                course__semester=semester,
            )
        elif user.role == 'TEACHER':
            return Enrollment.objects.filter(course__instructor=user)
        elif user.role == 'REGISTRAR':
            return Enrollment.objects.all()
        elif user.role == 'DEPT_HEAD':
            try:
                department = user.headed_department
                return Enrollment.objects.filter(course__department=department)
            except:
                return Enrollment.objects.none()
        elif user.role in ['ADMIN']:
            return Enrollment.objects.all()
        return Enrollment.objects.none()
    
    def create(self, request, *args, **kwargs):
        if request.user.role != 'STUDENT':
            return Response({'error': 'Only students can enroll'}, status=status.HTTP_403_FORBIDDEN)
        
        course_id = request.data.get('course')
        if not course_id:
            return Response({'error': 'Course is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            student = StudentProfile.objects.get(user=request.user)
        except StudentProfile.DoesNotExist:
            return Response({'error': 'Student profile not found'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            course = Course.objects.get(id=course_id)
        except (Course.DoesNotExist, TypeError, ValueError):
            return Response({'error': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)

        if not course_matches_student_level(student, course):
            return Response(
                {'error': 'You can only enroll in courses for your current year and semester.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        existing_enrollment = Enrollment.objects.filter(
            student=student,
            course=course,
        ).first()
        if existing_enrollment and existing_enrollment.status == 'COMPLETED':
            serializer = self.get_serializer(existing_enrollment)
            return Response(serializer.data, status=status.HTTP_200_OK)
        
        if not student.is_enrolled:
            return Response({'error': 'Your account is not activated. Please contact registrar.'}, 
                          status=status.HTTP_400_BAD_REQUEST)

        config = RegistrationConfig.objects.filter(is_active=True).order_by('-created_at').first()
        if config and not StudentSemesterRegistration.objects.filter(
            student=student,
            academic_year=config.academic_year,
            semester=config.semester,
        ).exists():
            return Response(
                {'error': 'Complete semester registration before enrolling in courses.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if (
            Decimal(str(student.cgpa)) < Decimal('1.75')
            and course.year > student.get_current_year()
        ):
            return Response(
                {'error': 'CGPA below 1.75: you must retake your current year before advancing.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if existing_enrollment and existing_enrollment.status in COURSE_ACCESS_ENROLLMENT_STATUSES:
            serializer = self.get_serializer(existing_enrollment)
            return Response(serializer.data, status=status.HTTP_200_OK)

        if course.department and course.department.name.strip().casefold() != student.department.strip().casefold():
            return Response({'error': 'You can only enroll in courses within your department'}, 
                          status=status.HTTP_400_BAD_REQUEST)
        
        if student.payment_status != 'VERIFIED':
            return Response({'error': 'Payment not verified'}, status=status.HTTP_400_BAD_REQUEST)
        
        if not course.is_approved:
            return Response({'error': 'Course is not approved yet'}, status=status.HTTP_400_BAD_REQUEST)
        
        if course.enrolled_count >= course.capacity:
            return Response({'error': 'Course is full'}, status=status.HTTP_400_BAD_REQUEST)
        
        if existing_enrollment:
            existing_enrollment.status = 'ACTIVE'
            existing_enrollment.save(update_fields=['status'])
            enrollment = existing_enrollment
        else:
            enrollment = Enrollment.objects.create(student=student, course=course, status='ACTIVE')
        serializer = self.get_serializer(enrollment)
        response_status = status.HTTP_200_OK if existing_enrollment else status.HTTP_201_CREATED
        return Response(serializer.data, status=response_status)


class CourseApprovalView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def post(self, request, course_id):
        if request.user.role not in ['DEPT_HEAD', 'ADMIN']:
            return Response({'error': 'Permission denied'}, status=status.HTTP_403_FORBIDDEN)
        
        try:
            course = Course.objects.get(id=course_id)
        except Course.DoesNotExist:
            return Response({'error': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if request.user.role == 'DEPT_HEAD':
            try:
                if course.department != request.user.headed_department:
                    return Response({'error': 'You can only approve courses in your department'}, 
                                  status=status.HTTP_403_FORBIDDEN)
            except:
                return Response({'error': 'You are not assigned to any department'}, 
                              status=status.HTTP_403_FORBIDDEN)
        
        action = request.data.get('action')
        if action == 'approve':
            course.is_approved = True
            course.approved_by = request.user
            course.save()
            
            if course.instructor:
                send_notification(
                    recipient_user=course.instructor,
                    title='✅ Course Approved',
                    message=f'Your course "{course.title}" has been approved.',
                    notification_type='COURSE_APPROVED'
                )
            
            return Response({'message': 'Course approved successfully'})
        elif action == 'reject':
            course.is_active = False
            course.save()
            return Response({'message': 'Course rejected'})
        
        return Response({'error': 'Invalid action'}, status=status.HTTP_400_BAD_REQUEST)


class DeptStudentListView(generics.ListAPIView):
    serializer_class = EnrollmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        user = self.request.user
        if user.role != 'DEPT_HEAD':
            return Enrollment.objects.none()
        try:
            department = user.headed_department
            if department:
                return Enrollment.objects.filter(
                    course__department=department,
                    status='ACTIVE'
                ).select_related('student__user', 'course')
            return Enrollment.objects.none()
        except:
            return Enrollment.objects.none()


class DeptCourseListView(generics.ListCreateAPIView):
    serializer_class = CourseSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Course.objects.filter(is_active=True)

        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
                year, semester = get_student_course_level(student)
                if student.is_enrolled:
                    queryset = queryset.filter(
                        department__name=student.department,
                        is_approved=True,
                        year=year,
                        semester=semester,
                    )
                else:
                    return Course.objects.none()
            except StudentProfile.DoesNotExist:
                return Course.objects.none()

        elif user.role == 'TEACHER':
            queryset = queryset.filter(instructor=user)

        elif user.role == 'DEPT_HEAD':
            try:
                department = user.headed_department
                queryset = queryset.filter(department=department)
            except:
                pass

        return queryset.order_by('course_code')

    def create(self, request, *args, **kwargs):
        if request.user.role not in ['TEACHER', 'ADMIN', 'DEPT_HEAD']:
            return Response(
                {'error': 'Only teachers, admins, and department heads can create courses'},
                status=status.HTTP_403_FORBIDDEN
            )

        data = request.data.copy()

        if request.user.role == 'DEPT_HEAD':
            try:
                department = request.user.headed_department
                if department:
                    data['department'] = department.id
                    data['is_approved'] = True
                    data['approved_by'] = request.user.id
            except:
                pass

        if request.user.role == 'ADMIN':
            data['is_approved'] = True

        # ✅ Respect the instructor from the payload.
        instructor_id = data.get('instructor') or request.user.id

        serializer = self.get_serializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        course = serializer.save(instructor_id=instructor_id)
        if request.user.role in ['DEPT_HEAD', 'ADMIN']:
            course.is_approved = True
            course.approved_by = request.user
            course.save(update_fields=['is_approved', 'approved_by'])
        return Response(serializer.data, status=status.HTTP_201_CREATED)

class StartLiveClassView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def post(self, request, course_id):
        if request.user.role != 'TEACHER':
            return Response({'error': 'Only teachers can start live classes'}, status=status.HTTP_403_FORBIDDEN)

        with transaction.atomic():
            try:
                course = Course.objects.select_for_update().get(id=course_id)
            except Course.DoesNotExist:
                return Response({'error': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)

            if course.instructor != request.user:
                return Response({'error': 'You do not own this course'}, status=status.HTTP_403_FORBIDDEN)

            started = not course.is_live
            if started:
                course.is_live = True
                course.save(update_fields=['is_live'])

                enrollments = Enrollment.objects.filter(
                    course=course,
                    status='ACTIVE',
                ).select_related('student__user')
                for enrollment in enrollments:
                    send_notification(
                        recipient_user=enrollment.student.user,
                        title='Live Class Started',
                        message=f'The live class for {course.title} has started! Join now.',
                        notification_type='LIVE_CLASS_STARTED',
                        link=f'/live-class/{course.id}'
                    )

        return Response({
            'message': 'Live class started successfully' if started else 'Live class is already active',
            'course_id': course.id,
            'is_live': course.is_live
        }, status=status.HTTP_200_OK)


class EndLiveClassView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, course_id):
        if request.user.role != 'TEACHER':
            return Response({'error': 'Only teachers can end live classes'}, status=status.HTTP_403_FORBIDDEN)

        with transaction.atomic():
            try:
                course = Course.objects.select_for_update().get(id=course_id)
            except Course.DoesNotExist:
                return Response({'error': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)

            if course.instructor != request.user:
                return Response({'error': 'You do not own this course'}, status=status.HTTP_403_FORBIDDEN)

            if course.is_live:
                course.is_live = False
                course.save(update_fields=['is_live'])

        return Response({
            'message': 'Live class ended successfully',
            'course_id': course.id,
            'is_live': course.is_live,
        }, status=status.HTTP_200_OK)


# ============= ASSIGNMENT VIEWS WITH VIDEO SUPPORT =============

class AssignmentListView(generics.ListCreateAPIView):
    serializer_class = AssignmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        course_id = self.kwargs.get('course_id')
        user = self.request.user
        
        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
                year, semester = get_student_course_level(student)
                if Enrollment.objects.filter(
                    student=student,
                    course_id=course_id,
                    course__year=year,
                    course__semester=semester,
                    status__in=COURSE_ACCESS_ENROLLMENT_STATUSES,
                ).exists():
                    return Assignment.objects.filter(course_id=course_id, is_visible=True)
                return Assignment.objects.none()
            except StudentProfile.DoesNotExist:
                return Assignment.objects.none()
        
        return Assignment.objects.filter(course_id=course_id)
    
    def create(self, request, *args, **kwargs):
        course_id = self.kwargs.get('course_id')
        try:
            course = Course.objects.get(id=course_id)
        except Course.DoesNotExist:
            return Response({'error': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if request.user.role != 'ADMIN' and course.instructor != request.user:
            return Response(
                {'error': 'You do not have permission to create assignments for this course'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        data = request.data.copy()
        data['course'] = course.id
        data['created_by'] = request.user.id
        data.setdefault('is_visible', True)
        
        if 'video_attachment' in request.FILES:
            video_file = request.FILES['video_attachment']
            max_size = 500 * 1024 * 1024
            if video_file.size > max_size:
                return Response(
                    {'error': f'Video file size exceeds {max_size // (1024*1024)}MB limit'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            data['video_attachment'] = video_file
            data['assignment_type'] = 'VIDEO'
        
        if 'attachment' in request.FILES:
            data['attachment'] = request.FILES['attachment']
        
        if request.data.get('link_url'):
            data['link_url'] = request.data.get('link_url')
            if not data.get('assignment_type') or data.get('assignment_type') == 'DOCUMENT':
                data['assignment_type'] = 'LINK'
        
        serializer = self.get_serializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        serializer.save(course=course, created_by=request.user)
        
        enrollments = Enrollment.objects.filter(course=course, status='ACTIVE')
        for enrollment in enrollments:
            send_notification(
                recipient_user=enrollment.student.user,
                title='📝 New Assignment Posted',
                message=f'New assignment "{data.get("title")}" has been posted for {course.title}. Due: {data.get("due_date")}',
                notification_type='SYSTEM_ALERT',
                link=f'/courses/{course.id}'
            )
        
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class AssignmentDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = Assignment.objects.all()
    serializer_class = AssignmentSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = Assignment.objects.all()
        if self.request.user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=self.request.user)
            except StudentProfile.DoesNotExist:
                return Assignment.objects.none()
            year, semester = get_student_course_level(student)
            return queryset.filter(
                is_visible=True,
                course__enrollments__student=student,
                course__enrollments__status__in=COURSE_ACCESS_ENROLLMENT_STATUSES,
                course__year=year,
                course__semester=semester,
            ).distinct()
        return queryset

    def patch(self, request, *args, **kwargs):
        assignment = self.get_object()
        if request.user.role not in ('ADMIN', 'TEACHER') or (
            request.user.role == 'TEACHER'
            and assignment.course.instructor_id != request.user.id
        ):
            return Response(
                {'error': 'Only the course teacher can change assignment visibility'},
                status=status.HTTP_403_FORBIDDEN,
            )
        is_visible = request.data.get('is_visible')
        if not isinstance(is_visible, bool):
            return Response(
                {'error': 'is_visible must be a boolean'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        assignment.is_visible = is_visible
        assignment.save(update_fields=['is_visible'])
        return Response(AssignmentSerializer(assignment, context={'request': request}).data)

    def update(self, request, *args, **kwargs):
        assignment = self.get_object()
        if request.user.role not in ('ADMIN', 'TEACHER') or (
            request.user.role == 'TEACHER'
            and assignment.course.instructor_id != request.user.id
        ):
            return Response(
                {'error': 'Only the course teacher can update this assignment'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().update(request, *args, **kwargs)
    
    def destroy(self, request, *args, **kwargs):
        assignment = self.get_object()
        if request.user.role != 'ADMIN' and assignment.created_by != request.user:
            return Response(
                {'error': 'You do not have permission to delete this assignment'},
                status=status.HTTP_403_FORBIDDEN
            )
        return super().destroy(request, *args, **kwargs)


class AssignmentSubmissionView(generics.ListCreateAPIView):
    serializer_class = AssignmentSubmissionSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        assignment_id = self.kwargs.get('assignment_id')
        user = self.request.user
        
        queryset = AssignmentSubmission.objects.filter(assignment_id=assignment_id)
        
        if user.role == 'STUDENT':
            try:
                student = StudentProfile.objects.get(user=user)
                queryset = queryset.filter(
                    student=student,
                    assignment__is_visible=True,
                    assignment__course__enrollments__student=student,
                    assignment__course__enrollments__status__in=COURSE_ACCESS_ENROLLMENT_STATUSES,
                ).distinct()
            except StudentProfile.DoesNotExist:
                return AssignmentSubmission.objects.none()
        
        return queryset
    
    def create(self, request, *args, **kwargs):
        assignment_id = self.kwargs.get('assignment_id')
        
        try:
            assignment = Assignment.objects.get(id=assignment_id)
        except Assignment.DoesNotExist:
            return Response({'error': 'Assignment not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if request.user.role != 'STUDENT':
            return Response({'error': 'Only students can submit assignments'}, status=status.HTTP_403_FORBIDDEN)

        if not assignment.is_visible:
            return Response({'error': 'Assignment not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if timezone.now() > assignment.due_date:
            return Response({'error': 'Assignment submission deadline has passed'}, 
                          status=status.HTTP_400_BAD_REQUEST)
        
        try:
            student = StudentProfile.objects.get(user=request.user)
        except StudentProfile.DoesNotExist:
            return Response({'error': 'Student profile not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if AssignmentSubmission.objects.filter(assignment=assignment, student=student).exists():
            return Response({'error': 'You have already submitted this assignment'}, 
                          status=status.HTTP_400_BAD_REQUEST)
        
        data = request.data.copy()
        data['assignment'] = assignment.id
        data['student'] = student.id
        
        if 'submission_video' in request.FILES:
            video_file = request.FILES['submission_video']
            max_size = 500 * 1024 * 1024
            if video_file.size > max_size:
                return Response(
                    {'error': f'Video file size exceeds {max_size // (1024*1024)}MB limit'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            data['submission_video'] = video_file
            data['submission_type'] = 'VIDEO'
        
        if 'submission_file' in request.FILES:
            file = request.FILES['submission_file']
            if file.size > 50 * 1024 * 1024:
                return Response({'error': 'File size exceeds 50MB limit'}, 
                              status=status.HTTP_400_BAD_REQUEST)
            data['submission_file'] = file
            if not data.get('submission_type') or data.get('submission_type') == 'VIDEO':
                data['submission_type'] = 'FILE'
        
        if request.data.get('submission_link'):
            data['submission_link'] = request.data.get('submission_link')
            if not data.get('submission_type') or data.get('submission_type') in ['FILE', 'VIDEO']:
                data['submission_type'] = 'LINK'
        
        if request.data.get('submission_text'):
            data['submission_text'] = request.data.get('submission_text')
            if not data.get('submission_type') or data.get('submission_type') in ['FILE', 'VIDEO', 'LINK']:
                data['submission_type'] = 'TEXT'
        
        if not any([
            data.get('submission_file'), 
            data.get('submission_video'), 
            data.get('submission_text'), 
            data.get('submission_link')
        ]):
            return Response(
                {'error': 'Please provide a submission (file, video, text, or link)'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        serializer = self.get_serializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        serializer.save(assignment=assignment, student=student)
        
        send_notification(
            recipient_user=assignment.created_by,
            title='📄 Assignment Submitted',
            message=f'Student {student.user.full_name} has submitted "{assignment.title}"',
            notification_type='SYSTEM_ALERT',
            link=f'/teacher/courses/{assignment.course.id}'
        )
        
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class GradeAssignmentView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def post(self, request, submission_id):
        if request.user.role not in ['TEACHER', 'ADMIN']:
            return Response({'error': 'Permission denied'}, status=status.HTTP_403_FORBIDDEN)
        
        try:
            submission = AssignmentSubmission.objects.get(id=submission_id)
        except AssignmentSubmission.DoesNotExist:
            return Response({'error': 'Submission not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if request.user.role != 'ADMIN' and submission.assignment.created_by != request.user:
            return Response(
                {'error': 'You do not have permission to grade this submission'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        marks = request.data.get('marks_obtained')
        feedback = request.data.get('feedback', '')
        
        if marks is None:
            return Response({'error': 'Marks are required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            marks = float(marks)
            if marks < 0 or marks > float(submission.assignment.total_marks):
                return Response(
                    {'error': f'Marks must be between 0 and {submission.assignment.total_marks}'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        except:
            return Response({'error': 'Invalid marks value'}, status=status.HTTP_400_BAD_REQUEST)
        
        submission.marks_obtained = marks
        submission.feedback = feedback
        submission.graded_by = request.user
        submission.graded_at = timezone.now()
        submission.save()
        
        send_notification(
            recipient_user=submission.student.user,
            title='✅ Assignment Graded',
            message=f'Your submission for "{submission.assignment.title}" has been graded. Marks: {marks}/{submission.assignment.total_marks}',
            notification_type='GRADE_RELEASED',
            link=f'/courses/{submission.assignment.course.id}'
        )
        
        return Response({
            'message': 'Assignment graded successfully',
            'marks_obtained': marks,
            'feedback': feedback
        })


class StudentCourseMaterialsView(generics.ListAPIView):
    serializer_class = CourseMaterialSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        course_id = self.kwargs.get('course_id')
        user = self.request.user
        
        if user.role != 'STUDENT':
            return CourseMaterial.objects.none()
        
        try:
            student = StudentProfile.objects.get(user=user)
            year, semester = get_student_course_level(student)
            if Enrollment.objects.filter(
                student=student,
                course_id=course_id,
                course__year=year,
                course__semester=semester,
                status__in=COURSE_ACCESS_ENROLLMENT_STATUSES,
            ).exists():
                return CourseMaterial.objects.filter(course_id=course_id, is_visible=True)
            return CourseMaterial.objects.none()
        except StudentProfile.DoesNotExist:
            return CourseMaterial.objects.none()


class StudentCourseAssignmentsView(generics.ListAPIView):
    """Get assignments for a student enrolled in a course"""
    serializer_class = AssignmentSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        course_id = self.kwargs.get('course_id')
        user = self.request.user
        
        if user.role != 'STUDENT':
            return Assignment.objects.none()
        
        try:
            student = StudentProfile.objects.get(user=user)
            year, semester = get_student_course_level(student)
            if Enrollment.objects.filter(
                student=student, 
                course_id=course_id, 
                course__year=year,
                course__semester=semester,
                status__in=COURSE_ACCESS_ENROLLMENT_STATUSES
            ).exists():
                return Assignment.objects.filter(
                    course_id=course_id,
                    is_visible=True,
                ).order_by('due_date')
            return Assignment.objects.none()
        except StudentProfile.DoesNotExist:
            return Assignment.objects.none()
    
    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)
        
        result = []
        try:
            student = StudentProfile.objects.get(user=request.user)
            for assignment_data in serializer.data:
                assignment_id = assignment_data['id']
                has_submitted = AssignmentSubmission.objects.filter(
                    assignment_id=assignment_id,
                    student=student
                ).exists()
                
                submission = AssignmentSubmission.objects.filter(
                    assignment_id=assignment_id,
                    student=student
                ).first()
                
                assignment_data['has_submitted'] = has_submitted
                assignment_data['submission_id'] = submission.id if submission else None
                assignment_data['submission_status'] = 'submitted' if has_submitted else 'pending'
                assignment_data['submitted_at'] = submission.submitted_at.isoformat() if submission and submission.submitted_at else None
                assignment_data['marks_obtained'] = float(submission.marks_obtained) if submission and submission.marks_obtained is not None else None
                assignment_data['feedback'] = submission.feedback if submission else ''
                
                result.append(assignment_data)
        except StudentProfile.DoesNotExist:
            pass
        
        return Response(result)


class StudentAssignmentSubmissionView(generics.CreateAPIView):
    serializer_class = AssignmentSubmissionSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def create(self, request, *args, **kwargs):
        assignment_id = self.kwargs.get('assignment_id')
        
        if request.user.role != 'STUDENT':
            return Response({'error': 'Only students can submit assignments'}, status=status.HTTP_403_FORBIDDEN)
        
        try:
            assignment = Assignment.objects.get(id=assignment_id)
        except Assignment.DoesNotExist:
            return Response({'error': 'Assignment not found'}, status=status.HTTP_404_NOT_FOUND)

        if not assignment.is_visible:
            return Response({'error': 'Assignment not found'}, status=status.HTTP_404_NOT_FOUND)
        
        try:
            student = StudentProfile.objects.get(user=request.user)
        except StudentProfile.DoesNotExist:
            return Response({'error': 'Student profile not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if not course_matches_student_level(student, assignment.course):
            return Response(
                {'error': 'You can only submit work for courses in your current year and semester.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        if not Enrollment.objects.filter(student=student, course=assignment.course, status='ACTIVE').exists():
            return Response({'error': 'You are not enrolled in this course'}, status=status.HTTP_403_FORBIDDEN)
        
        if timezone.now() > assignment.due_date:
            return Response({'error': 'Assignment submission deadline has passed'}, 
                          status=status.HTTP_400_BAD_REQUEST)
        
        if AssignmentSubmission.objects.filter(assignment=assignment, student=student).exists():
            return Response({'error': 'You have already submitted this assignment'}, 
                          status=status.HTTP_400_BAD_REQUEST)
        
        data = request.data.copy()
        data['assignment'] = assignment.id
        data['student'] = student.id
        
        if 'submission_video' in request.FILES:
            video_file = request.FILES['submission_video']
            max_size = 500 * 1024 * 1024
            if video_file.size > max_size:
                return Response(
                    {'error': f'Video file size exceeds {max_size // (1024*1024)}MB limit'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            data['submission_video'] = video_file
            data['submission_type'] = 'VIDEO'
        
        if 'submission_file' in request.FILES:
            file = request.FILES['submission_file']
            if file.size > 50 * 1024 * 1024:
                return Response({'error': 'File size exceeds 50MB limit'}, 
                              status=status.HTTP_400_BAD_REQUEST)
            data['submission_file'] = file
            if not data.get('submission_type'):
                data['submission_type'] = 'FILE'
        
        if request.data.get('submission_link'):
            data['submission_link'] = request.data.get('submission_link')
            if not data.get('submission_type'):
                data['submission_type'] = 'LINK'
        
        if request.data.get('submission_text'):
            data['submission_text'] = request.data.get('submission_text')
            if not data.get('submission_type'):
                data['submission_type'] = 'TEXT'
        
        if not any([
            data.get('submission_file'), 
            data.get('submission_video'), 
            data.get('submission_text'), 
            data.get('submission_link')
        ]):
            return Response(
                {'error': 'Please provide a submission (file, video, text, or link)'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        serializer = self.get_serializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        serializer.save(assignment=assignment, student=student)
        
        send_notification(
            recipient_user=assignment.created_by,
            title='📄 Assignment Submitted',
            message=f'Student {student.user.full_name} has submitted "{assignment.title}"',
            notification_type='SYSTEM_ALERT',
            link=f'/teacher/courses/{assignment.course.id}'
        )
        
        return Response(serializer.data, status=status.HTTP_201_CREATED)
        # Add this class to courses/views.py

class StudentAssignmentResultsView(APIView):
    """Get assignment results for the logged-in student"""
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        try:
            student = StudentProfile.objects.get(user=request.user)
        except StudentProfile.DoesNotExist:
            return Response([], status=status.HTTP_200_OK)
        
        # Get all assignment submissions for this student
        submissions = AssignmentSubmission.objects.filter(
            student=student
        ).select_related('assignment', 'assignment__course')
        
        results = []
        for submission in submissions:
            results.append({
                'id': submission.id,
                'title': submission.assignment.title,
                'course_id': submission.assignment.course_id,
                'course_title': submission.assignment.course.title,
                'course_code': submission.assignment.course.course_code,
                'total_marks': float(submission.assignment.total_marks),
                'marks_obtained': float(submission.marks_obtained) if submission.marks_obtained is not None else None,
                'feedback': submission.feedback or '',
                'submitted_at': submission.submitted_at.isoformat() if submission.submitted_at else None,
                'due_date': submission.assignment.due_date.isoformat() if submission.assignment.due_date else None,
                'is_graded': submission.marks_obtained is not None,
            })
        
        return Response(results, status=status.HTTP_200_OK)
 # courses/views.py - ADD COURSE GRADE VIEW

class CourseGradeView(APIView):
    """Get student's grade for a specific course"""
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request, course_id):
        user = request.user
        
        if user.role != 'STUDENT':
            return Response({'error': 'Only students can view course grades'}, 
                          status=status.HTTP_403_FORBIDDEN)
        
        try:
            student = StudentProfile.objects.get(user=user)
            enrollment = Enrollment.objects.get(
                student=student,
                course_id=course_id
            )
            
            # Update grade if needed
            enrollment.update_course_grade()
            
            return Response({
                'course_id': enrollment.course.id,
                'course_code': enrollment.course.course_code,
                'course_title': enrollment.course.title,
                'credit_hours': enrollment.course.credit_hours,
                'total_marks_obtained': float(enrollment.total_marks_obtained) if enrollment.total_marks_obtained else 0,
                'total_marks_possible': float(enrollment.total_marks_possible) if enrollment.total_marks_possible else 0,
                'percentage': float(enrollment.percentage_score) if enrollment.percentage_score else 0,
                'grade_letter': enrollment.grade_letter or 'NON',
                'grade_points': float(enrollment.grade_points) if enrollment.grade_points else 0,
                'status': enrollment.status,
                'cgpa': float(student.cgpa) if student.cgpa else 0,
            })
            
        except StudentProfile.DoesNotExist:
            return Response({'error': 'Student profile not found'}, status=status.HTTP_404_NOT_FOUND)
        except Enrollment.DoesNotExist:
            return Response({'error': 'Not enrolled in this course'}, status=status.HTTP_404_NOT_FOUND)


class StudentAllCourseGradesView(APIView):
    """Get all course grades for a student"""
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        user = request.user
        
        if user.role != 'STUDENT':
            return Response({'error': 'Only students can view grades'}, 
                          status=status.HTTP_403_FORBIDDEN)
        
        try:
            student = StudentProfile.objects.get(user=user)
        except StudentProfile.DoesNotExist:
            return Response({'error': 'Student profile not found'}, status=status.HTTP_404_NOT_FOUND)
        
        enrollments = Enrollment.objects.filter(
            student=student
        ).select_related('course')

        grade_breakdowns = build_assessment_grade_breakdowns(
            (enrollment.course_id, enrollment.student_id)
            for enrollment in enrollments
        )
        
        results = []
        for enrollment in enrollments:
            enrollment.update_course_grade()
            assessment_grades = grade_breakdowns[
                (enrollment.course_id, enrollment.student_id)
            ]
            
            results.append({
                'course_id': enrollment.course.id,
                'course_code': enrollment.course.course_code,
                'course_title': enrollment.course.title,
                'credit_hours': enrollment.course.credit_hours,
                'total_marks_obtained': float(enrollment.total_marks_obtained) if enrollment.total_marks_obtained else 0,
                'total_marks_possible': float(enrollment.total_marks_possible) if enrollment.total_marks_possible else 0,
                'percentage': float(enrollment.percentage_score) if enrollment.percentage_score else 0,
                'grade_letter': enrollment.grade_letter or 'NON',
                'grade_points': float(enrollment.grade_points) if enrollment.grade_points else 0,
                'status': enrollment.status,
                'assessment_grades': {
                    category: {
                        'obtained': float(values['obtained']),
                        'possible': float(values['possible']),
                    }
                    for category, values in assessment_grades.items()
                },
            })

        student.update_cgpa()
        
        return Response({
            'student_name': student.user.full_name,
            'student_id': student.student_id,
            'department': student.department,
            'year': student.year,
            'semester': student.current_semester,
            'cgpa': float(student.cgpa) if student.cgpa else 0,
            'semester_gpa': float(student.calculate_semester_gpa()),
            'total_credits': student.total_credits,
            'courses': results
        })       
 # courses/views.py - ADD TEACHER COURSE GRADES

class TeacherCourseGradesView(APIView):
    """Get all student grades for a specific course (Teacher only)"""
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request, course_id):
        user = request.user
        
        if user.role not in ['TEACHER', 'ADMIN', 'DEPT_HEAD']:
            return Response({'error': 'Permission denied'}, 
                          status=status.HTTP_403_FORBIDDEN)
        
        try:
            course = Course.objects.get(id=course_id)
        except Course.DoesNotExist:
            return Response({'error': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)
        
        # Check if teacher owns this course
        if user.role == 'TEACHER' and course.instructor != user:
            return Response({'error': 'You are not the instructor for this course'}, 
                          status=status.HTTP_403_FORBIDDEN)
        
        enrollments = Enrollment.objects.filter(
            course=course
        ).select_related('student__user')

        from decimal import Decimal

        grade_breakdowns = build_assessment_grade_breakdowns(
            (course.id, enrollment.student_id) for enrollment in enrollments
        )

        results = []
        from utils.grading import calculate_grade

        for enrollment in enrollments:
            grade_breakdown = grade_breakdowns[(course.id, enrollment.student_id)]
            total_obtained = sum(
                (category['obtained'] for category in grade_breakdown.values()),
                Decimal('0'),
            )
            total_possible = sum(
                (category['possible'] for category in grade_breakdown.values()),
                Decimal('0'),
            )
            serialized_grade_breakdown = {
                category: {
                    'obtained': float(values['obtained']),
                    'possible': float(values['possible']),
                }
                for category, values in grade_breakdown.items()
            }
            percentage = (
                total_obtained / total_possible * Decimal('100')
                if total_possible
                else None
            )
            grade_info = calculate_grade(percentage) if percentage is not None else {
                'letter': 'NON',
                'gpa': 0.0,
            }

            results.append({
                'enrollment_id': enrollment.id,
                'student_id': enrollment.student.id,
                'student_name': enrollment.student.user.full_name,
                'student_email': enrollment.student.user.email,
                'student_number': enrollment.student.student_id,
                'total_marks_obtained': float(total_obtained),
                'total_marks_possible': float(total_possible),
                'percentage': round(float(percentage), 2) if percentage is not None else 0,
                'grade_letter': grade_info['letter'],
                'grade_points': float(grade_info['gpa']),
                'status': enrollment.status,
                'result_submitted_to_department': enrollment.result_submitted_to_department,
                'assessment_grades': serialized_grade_breakdown,
            })
        
        # Calculate class statistics
        completed = [r for r in results if r['status'] == 'COMPLETED']
        if completed:
            avg_percentage = sum(r['percentage'] for r in completed) / len(completed)
            grade_distribution = {}
            for r in completed:
                grade = r['grade_letter']
                grade_distribution[grade] = grade_distribution.get(grade, 0) + 1
        else:
            avg_percentage = 0
            grade_distribution = {}
        
        return Response({
            'course_id': course.id,
            'course_code': course.course_code,
            'course_title': course.title,
            'total_students': enrollments.count(),
            'completed_students': len(completed),
            'average_percentage': round(avg_percentage, 2),
            'grade_distribution': grade_distribution,
            'students': results
        })       


class TeacherEditCourseResultView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, enrollment_id):
        if getattr(request.user, 'role', None) != 'TEACHER':
            return Response(
                {'error': 'Only the assigned teacher can edit course results'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            enrollment = Enrollment.objects.select_related(
                'course', 'student'
            ).get(pk=enrollment_id, course__instructor=request.user)
        except Enrollment.DoesNotExist:
            return Response(
                {'error': 'Enrollment not found for one of your courses'},
                status=status.HTTP_404_NOT_FOUND,
            )

        category = request.data.get('category')
        if category not in ('quiz', 'mid', 'final', 'assignment'):
            return Response(
                {'error': 'Choose quiz, mid, final, or assignment'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if 'marks_obtained' not in request.data:
            return Response(
                {'error': 'marks_obtained is required; use null to clear the result'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raw_obtained = request.data.get('marks_obtained')
        if raw_obtained is None:
            result_override = {'cleared': True}
        else:
            try:
                obtained = Decimal(str(raw_obtained))
            except (InvalidOperation, TypeError, ValueError):
                return Response(
                    {'error': 'marks_obtained must be a valid number or null'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not obtained.is_finite() or obtained < 0:
                return Response(
                    {'error': 'marks_obtained must be a non-negative number'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            pair = (enrollment.course_id, enrollment.student_id)
            current_breakdown = build_assessment_grade_breakdowns([pair])[pair][category]
            possible = current_breakdown['possible']
            if possible <= 0:
                try:
                    possible = Decimal(str(request.data.get('possible_marks')))
                except (InvalidOperation, TypeError, ValueError):
                    return Response(
                        {'error': 'possible_marks is required when the category has no recorded marks'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if not possible.is_finite() or possible <= 0:
                    return Response(
                        {'error': 'possible_marks must be a positive number'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            if obtained > possible:
                return Response(
                    {'error': f'marks_obtained cannot exceed {possible}'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            result_override = {
                'obtained': str(obtained),
                'possible': str(possible),
            }

        with transaction.atomic():
            enrollment.assessment_grade_overrides = {
                **enrollment.assessment_grade_overrides,
                category: result_override,
            }
            enrollment.result_submitted_to_department = False
            enrollment.result_submitted_at = None
            enrollment.result_submitted_by = None
            enrollment.result_sent_to_registrar = False
            enrollment.result_sent_at = None
            enrollment.result_sent_by = None
            enrollment.save(update_fields=[
                'assessment_grade_overrides',
                'result_submitted_to_department',
                'result_submitted_at',
                'result_submitted_by',
                'result_sent_to_registrar',
                'result_sent_at',
                'result_sent_by',
            ])
            enrollment.update_course_grade()
            from certificates.models import Certificate
            Certificate.objects.filter(
                enrollment=enrollment,
                is_published=True,
            ).update(is_published=False)

        return Response({
            'message': (
                'Result cleared. The course must be graded again before submission.'
                if raw_obtained is None
                else 'Result updated. The result must be resubmitted for approval.'
            ),
            'enrollment_id': enrollment.id,
        })


class CourseAIChatView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get_accessible_course(self, request, course_id):
        user = request.user
        if user.role not in ('STUDENT', 'TEACHER'):
            return None, Response(
                {'error': 'Only students and teachers can use course AI'},
                status=status.HTTP_403_FORBIDDEN,
            )

        course = Course.objects.filter(id=course_id).first()
        if not course:
            return None, Response(
                {'error': 'Course not found'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if user.role == 'TEACHER':
            if course.instructor_id != user.id:
                return None, Response(
                    {'error': 'You are not the instructor for this course'},
                    status=status.HTTP_403_FORBIDDEN,
                )
        else:
            student = StudentProfile.objects.filter(user=user).first()
            matches_level = student and course_matches_student_level(student, course)
            enrolled = matches_level and Enrollment.objects.filter(
                student=student,
                course=course,
                status__in=COURSE_ACCESS_ENROLLMENT_STATUSES,
            ).exists()
            approved_course = (
                matches_level
                and course.is_approved
                and course.department_id
                and course.department.name == student.department
            )
            if not enrolled and not approved_course:
                return None, Response(
                    {'error': 'You do not have access to this course'},
                    status=status.HTTP_403_FORBIDDEN,
                )
        return course, None

    def get(self, request, course_id):
        course, error_response = self.get_accessible_course(request, course_id)
        if error_response:
            return error_response

        conversation_id = request.query_params.get('conversation_id')
        conversations = CourseAIConversation.objects.filter(
            user=request.user,
            course=course,
        )
        if conversation_id:
            if not conversation_id.isdecimal():
                return Response(
                    {'error': 'Chat conversation not found'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            conversation = conversations.filter(id=conversation_id).first()
            if not conversation:
                return Response(
                    {'error': 'Chat conversation not found'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            return Response({
                'id': conversation.id,
                'title': conversation.title,
                'messages': conversation.messages,
                'updated_at': conversation.updated_at,
            })

        return Response([
            {
                'id': conversation.id,
                'title': conversation.title,
                'updated_at': conversation.updated_at,
            }
            for conversation in conversations[:50]
        ])

    def post(self, request, course_id):
        user = request.user
        course, error_response = self.get_accessible_course(request, course_id)
        if error_response:
            return error_response

        conversation = None
        conversation_id = request.data.get('conversation_id')
        if conversation_id is not None:
            if (
                isinstance(conversation_id, bool)
                or not str(conversation_id).isdecimal()
            ):
                return Response(
                    {'error': 'Chat conversation not found'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            conversation = CourseAIConversation.objects.filter(
                id=conversation_id,
                user=user,
                course=course,
            ).first()
            if not conversation:
                return Response(
                    {'error': 'Chat conversation not found'},
                    status=status.HTTP_404_NOT_FOUND,
                )

        text = request.data.get('message')
        is_legacy_request = text is None
        if text is not None:
            if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                return Response(
                    {'error': 'Message text must contain 1 to 4000 characters'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            stored_messages = conversation.messages if conversation else []
            messages = [
                {
                    'role': 'user' if message.get('role') == 'user' else 'model',
                    'content': message['content'],
                }
                for message in stored_messages
            ]
            messages.append({'role': 'user', 'content': text.strip()})
        else:
            messages = request.data.get('messages')
        if (
            not isinstance(messages, list)
            or not messages
            or (is_legacy_request and len(messages) > 20)
        ):
            return Response({'error': 'Provide up to 20 messages ending with a user message'}, status=status.HTTP_400_BAD_REQUEST)

        for message in messages:
            if not isinstance(message, dict) or message.get('role') not in ('user', 'model'):
                return Response({'error': 'Each message must have a valid role and text'}, status=status.HTTP_400_BAD_REQUEST)
            text = message.get('content')
            if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                return Response({'error': 'Message text must contain 1 to 4000 characters'}, status=status.HTTP_400_BAD_REQUEST)
        if messages[-1]['role'] != 'user':
            return Response({'error': 'The latest message must be from the user'}, status=status.HTTP_400_BAD_REQUEST)

        if not settings.GEMINI_API_KEY:
            return Response({'error': 'ODEMS AI is not configured. Set GEMINI_API_KEY on the backend.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        endpoint = (
            'https://generativelanguage.googleapis.com/v1beta/models/'
            f'{settings.GEMINI_MODEL}:generateContent'
        )
        prompt_messages = messages[-10:]
        contents = [
            {
                'role': message['role'],
                'parts': [{'text': message['content'].strip()}],
            }
            for message in prompt_messages
        ]
        try:
            response = requests.post(
                endpoint,
                headers={'x-goog-api-key': settings.GEMINI_API_KEY},
                json={
                    'systemInstruction': {
                        'parts': [{
                            'text': (
                                'You are ODEMS AI, a helpful educational assistant. '
                                'Welcome the learner warmly, explain concepts clearly, '
                                'and keep answers relevant to the course. Do not claim '
                                'to be a human instructor. '
                                f"Course: {course.course_code} — {course.title}. "
                                f"Course description: {course.description or 'Not provided'}"
                            ),
                        }],
                    },
                    'contents': contents,
                    'generationConfig': {'maxOutputTokens': 2048, 'temperature': 0.4},
                },
                timeout=(5, 25),
            )
            response.raise_for_status()
            data = response.json()
        except requests.Timeout:
            logger.warning('Gemini course chat timed out for course %s', course_id)
            return Response({'error': 'ODEMS AI took too long to respond. Please try again.'}, status=status.HTTP_504_GATEWAY_TIMEOUT)
        except requests.HTTPError as error:
            upstream_status = error.response.status_code if error.response is not None else None
            provider_message = ''
            if error.response is not None:
                try:
                    provider_error = error.response.json().get('error', {})
                    if isinstance(provider_error, dict):
                        provider_message = provider_error.get('message', '')
                except (ValueError, AttributeError):
                    pass
            if not isinstance(provider_message, str):
                provider_message = ''
            if settings.GEMINI_API_KEY:
                provider_message = provider_message.replace(settings.GEMINI_API_KEY, '[redacted]')
            logger.warning(
                'Gemini course chat returned HTTP %s for course %s: %s',
                upstream_status or 'unknown',
                course_id,
                provider_message or 'no provider message',
            )
            if upstream_status in (401, 403):
                return Response(
                    {'error': 'Gemini denied access. Check that GEMINI_API_KEY is valid and has access to the Generative Language API.'},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            if upstream_status == 429:
                return Response(
                    {'error': 'ODEMS AI has reached its Gemini usage limit. Try again later or check the API quota.'},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            if upstream_status in (400, 404):
                if provider_message:
                    return Response(
                        {'error': f'Gemini rejected the request: {provider_message}'},
                        status=status.HTTP_502_BAD_GATEWAY,
                    )
                return Response(
                    {'error': 'Gemini rejected the request. Check the API key, model, and request configuration.'},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
            return Response(
                {'error': 'ODEMS AI is temporarily unavailable. Please try again.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except requests.RequestException:
            logger.exception('Gemini course chat request failed for course %s', course_id)
            return Response({'error': 'ODEMS AI is temporarily unavailable. Please try again.'}, status=status.HTTP_502_BAD_GATEWAY)
        except ValueError:
            logger.exception('Gemini returned invalid JSON for course %s', course_id)
            return Response({'error': 'ODEMS AI returned an invalid response. Please try again.'}, status=status.HTTP_502_BAD_GATEWAY)

        try:
            answer = data['candidates'][0]['content']['parts'][0]['text'].strip()
        except (KeyError, IndexError, TypeError):
            logger.error('Gemini response did not contain text for course %s', course_id)
            return Response({'error': 'ODEMS AI did not return a text answer. Please try again.'}, status=status.HTTP_502_BAD_GATEWAY)
        if not answer:
            return Response({'error': 'ODEMS AI returned an empty answer. Please try again.'}, status=status.HTTP_502_BAD_GATEWAY)

        conversation_messages = [
            {
                'role': 'user' if message['role'] == 'user' else 'assistant',
                'content': message['content'].strip(),
            }
            for message in messages
        ]
        conversation_messages.append({'role': 'assistant', 'content': answer})
        first_question = next(
            message['content']
            for message in conversation_messages
            if message['role'] == 'user'
        )
        if conversation is None:
            conversation = CourseAIConversation(
                user=user,
                course=course,
                title=first_question[:200],
            )
        conversation.messages = conversation_messages[-100:]
        conversation.save()
        return Response({
            'answer': answer,
            'conversation': {
                'id': conversation.id,
                'title': conversation.title,
                'updated_at': conversation.updated_at,
            },
        })