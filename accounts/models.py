# accounts/models.py - COMPLETE FIXED VERSION
from django_ask_ai import AskMixin
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin, BaseUserManager
from django.db import models
from django.utils import timezone
from django.conf import settings 
from decimal import Decimal
from datetime import timedelta
from cloudinary_storage.storage import RawMediaCloudinaryStorage


def pending_registration_expiry():
    return timezone.now() + timedelta(days=3)


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('Email is required')
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user
    
    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)
        extra_fields.setdefault('role', 'ADMIN')
        return self.create_user(email, password, **extra_fields)


class User(AskMixin, AbstractBaseUser, PermissionsMixin):
    ROLE_CHOICES = [
        ('STUDENT', 'Student'),
        ('TEACHER', 'Teacher'),
        ('ADMIN', 'Administrator'),
        ('FINANCE', 'Finance Officer'),
        ('REGISTRAR', 'Registrar'),
        ('DEPT_HEAD', 'Department Head'),
    ]
    
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=255)
    phone = models.CharField(max_length=20, blank=True)
    profile_picture = models.ImageField(upload_to='profiles/', null=True, blank=True)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='STUDENT')
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)
    last_login = models.DateTimeField(null=True, blank=True)
    # Add these fields for password reset
    password_reset_token = models.CharField(max_length=100, null=True, blank=True)
    password_reset_token_created = models.DateTimeField(null=True, blank=True)
    objects = UserManager()
    
    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['full_name']
    
    def __str__(self):
        return f"{self.full_name} ({self.email})"


class StudentProfile(AskMixin, models.Model):
    GENDER_CHOICES = [
        ('MALE', 'Male'),
        ('FEMALE', 'Female'),
        ('OTHER', 'Other'),
    ]
    
    PAYMENT_STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('VERIFIED', 'Verified'),
        ('REJECTED', 'Rejected'),
        ('OVERDUE_LOCKED', 'Overdue - Locked'),
    ]
    
    REGISTRATION_TYPE_CHOICES = [
        ('FRESH', 'Fresh Student'),
        ('SENIOR', 'Senior Student'),
    ]
    ask_exclude = ['face_embedding', 'face_reference_image', 'password_reset_token']

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='student_profile')
    student_id = models.CharField(max_length=50, unique=True, null=True, blank=True, default=None)
    national_id_number = models.CharField(max_length=100, null=True, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, null=True, blank=True)
    address = models.TextField(blank=True)
    enrollment_date = models.DateField(default=timezone.now)
    year = models.PositiveSmallIntegerField(default=1)
    current_semester = models.IntegerField(default=1)
    department = models.CharField(max_length=100, blank=True)
    program = models.CharField(max_length=100, blank=True)
    
    # ============ ACADEMIC FIELDS ============
    cgpa = models.DecimalField(max_digits=3, decimal_places=2, default=0.00)
    total_credits = models.IntegerField(default=0)
    
    payment_status = models.CharField(max_length=20, default='PENDING', choices=PAYMENT_STATUS_CHOICES)
    documents_verified = models.BooleanField(default=False)
    is_enrolled = models.BooleanField(default=False)
    leaderboard_visible = models.BooleanField(default=True)
    registration_type = models.CharField(max_length=10, choices=REGISTRATION_TYPE_CHOICES, default='FRESH')
    
    # Document fields
    grade_8_certificate  = models.FileField(upload_to='student_documents/grade8/', storage=RawMediaCloudinaryStorage(), null=True, blank=True)
    grade_12_certificate = models.FileField(upload_to='student_documents/grade12/', storage=RawMediaCloudinaryStorage(), null=True, blank=True)
    transcript           = models.FileField(upload_to='student_documents/transcripts/', storage=RawMediaCloudinaryStorage(), null=True, blank=True)
    other_documents      = models.FileField(upload_to='student_documents/other/', storage=RawMediaCloudinaryStorage(), null=True, blank=True)
    registration_document = models.FileField(upload_to='student_documents/registration/', storage=RawMediaCloudinaryStorage(), null=True, blank=True)
    documents_submitted = models.BooleanField(default=False)
    DOCUMENTS_STATUS_CHOICES = [
        ('NOT_SUBMITTED', 'Not Submitted'),
        ('PENDING', 'Pending Review'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    ]
    documents_status = models.CharField(
        max_length=20,
        choices=DOCUMENTS_STATUS_CHOICES,
        default='NOT_SUBMITTED',
    )
    documents_rejection_reason = models.TextField(blank=True, default='')
    documents_verified_at = models.DateTimeField(null=True, blank=True)
    registration_complete = models.BooleanField(default=False)
    
    # Payment schedule tracking
    current_payment_schedule_id = models.IntegerField(null=True, blank=True)
    notification_sent = models.BooleanField(default=False)
    
    # Registration period fields
    registration_year = models.IntegerField(null=True, blank=True)
    registration_semester = models.CharField(max_length=10, null=True, blank=True)
    registration_deadline = models.DateField(null=True, blank=True)
    
    # Activation tracking
    activated_at = models.DateTimeField(null=True, blank=True)
    activated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='activated_students')
    
    # ============ FACE VERIFICATION FIELDS ============
    face_embedding = models.JSONField(null=True, blank=True, help_text="128-d vector representing the student's face")
    face_enrolled = models.BooleanField(default=False)
    face_enrolled_at = models.DateTimeField(null=True, blank=True)
    face_reference_image = models.ImageField(upload_to='face_references/', null=True, blank=True)
    face_verification_failures = models.IntegerField(default=0)
    face_last_verified_at = models.DateTimeField(null=True, blank=True)
    face_verification_history = models.JSONField(default=list, blank=True)
    profile_photo_updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-enrollment_date']
    
    def __str__(self):
        return f"Student: {self.user.full_name} - {self.student_id}"
    
    def get_current_year(self):
        """Get current year based on semester (1-2 = Year 1, 3-4 = Year 2, etc.)"""
        if self.current_semester:
            return (self.current_semester + 1) // 2
        return 0
    
    def update_cgpa(self):
        """Calculate and update CGPA based on all completed courses"""
        from courses.models import Enrollment
        
        enrollments = Enrollment.objects.filter(
            student=self,
            status='COMPLETED',
            percentage_score__isnull=False,
        ).select_related('course')

        total_quality_points = Decimal('0.00')
        total_credits = 0
        
        for enrollment in enrollments:
            credits = enrollment.course.credit_hours or 0
            if credits <= 0:
                continue
            total_quality_points += Decimal(str(enrollment.grade_points)) * credits
            total_credits += credits
        
        if total_credits > 0:
            self.cgpa = (
                total_quality_points / Decimal(total_credits)
            ).quantize(Decimal('0.01'))
        else:
            self.cgpa = Decimal('0.00')
        self.total_credits = total_credits
        self.save(update_fields=['cgpa', 'total_credits'])
        return self.cgpa

    def calculate_semester_gpa(self, year=None, semester=None):
        from courses.models import Enrollment

        if year is None:
            year = self.get_current_year() or self.year
        if semester is None:
            semester = '1' if self.current_semester % 2 else '2'

        enrollments = Enrollment.objects.filter(
            student=self,
            status='COMPLETED',
            percentage_score__isnull=False,
            course__year=year,
            course__semester=str(semester),
        ).select_related('course')
        quality_points = Decimal('0.00')
        total_credits = 0
        for enrollment in enrollments:
            credits = enrollment.course.credit_hours or 0
            if credits <= 0:
                continue
            quality_points += Decimal(str(enrollment.grade_points)) * credits
            total_credits += credits

        if not total_credits:
            return Decimal('0.00')
        return (quality_points / Decimal(total_credits)).quantize(Decimal('0.01'))
    
    # ✅ FIXED: This function is now properly inside the StudentProfile class
    def get_overall_grade_summary(self):
        """Get overall grade summary for all courses"""
        from courses.models import Enrollment

        enrollments = Enrollment.objects.filter(student=self)
        results = []
        total_marks_obtained = 0
        total_marks_possible = 0

        for enrollment in enrollments:
            enrollment.update_course_grade()
            summary = enrollment.get_grade_summary()
            results.append(summary)

            if enrollment.total_marks_obtained:
                total_marks_obtained += float(enrollment.total_marks_obtained)

            if enrollment.total_marks_possible:
                total_marks_possible += float(enrollment.total_marks_possible)

        overall_percentage = 0
        if total_marks_possible > 0:
            overall_percentage = (
                total_marks_obtained / total_marks_possible
            ) * 100

        from utils.grading import calculate_grade
        grade_result = calculate_grade(overall_percentage)

        if isinstance(grade_result, tuple):
            overall_letter, overall_points = grade_result
        else:
            overall_letter, overall_points = grade_result, 0.0

        return {
            'student_name': self.user.full_name,
            'student_id': self.student_id,
            'department': self.department,
            'cgpa': float(self.cgpa),
            'total_credits': self.total_credits,
            'total_marks_obtained': round(total_marks_obtained, 2),
            'total_marks_possible': round(total_marks_possible, 2),
            'overall_percentage': round(overall_percentage, 2),
            'overall_grade': overall_letter,
            'overall_grade_points': round(overall_points, 2),
            'courses': results,
            'completed_courses': len([
                r for r in results if r['status'] == 'COMPLETED'
            ]),
            'active_courses': len([
                r for r in results if r['status'] == 'ACTIVE'
            ]),
        }
     
class PendingStudentRegistration(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='pending_student_registration',
    )
    student_id = models.CharField(max_length=50, unique=True, null=True, blank=True, default=None)
    national_id_number = models.CharField(max_length=100, null=True, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=10, choices=StudentProfile.GENDER_CHOICES, null=True, blank=True)
    address = models.TextField(blank=True)
    enrollment_date = models.DateField(default=timezone.now)
    year = models.PositiveSmallIntegerField(default=1)
    current_semester = models.IntegerField(default=1)
    department = models.CharField(max_length=100, blank=True)
    program = models.CharField(max_length=100, blank=True)
    cgpa = models.DecimalField(max_digits=3, decimal_places=2, default=0.00)
    total_credits = models.IntegerField(default=0)
    payment_status = models.CharField(
        max_length=20,
        default='PENDING',
        choices=StudentProfile.PAYMENT_STATUS_CHOICES,
    )
    documents_verified = models.BooleanField(default=False)
    is_enrolled = models.BooleanField(default=False)
    leaderboard_visible = models.BooleanField(default=True)
    registration_type = models.CharField(
        max_length=10,
        choices=StudentProfile.REGISTRATION_TYPE_CHOICES,
        default='FRESH',
    )
    grade_8_certificate = models.FileField(
        upload_to='student_documents/grade8/',
        storage=RawMediaCloudinaryStorage(),
        null=True,
        blank=True,
    )
    grade_12_certificate = models.FileField(
        upload_to='student_documents/grade12/',
        storage=RawMediaCloudinaryStorage(),
        null=True,
        blank=True,
    )
    transcript = models.FileField(
        upload_to='student_documents/transcripts/',
        storage=RawMediaCloudinaryStorage(),
        null=True,
        blank=True,
    )
    other_documents = models.FileField(
        upload_to='student_documents/other/',
        storage=RawMediaCloudinaryStorage(),
        null=True,
        blank=True,
    )
    registration_document = models.FileField(
        upload_to='student_documents/registration/',
        storage=RawMediaCloudinaryStorage(),
        null=True,
        blank=True,
    )
    documents_submitted = models.BooleanField(default=False)
    documents_status = models.CharField(
        max_length=20,
        choices=StudentProfile.DOCUMENTS_STATUS_CHOICES,
        default='NOT_SUBMITTED',
    )
    documents_rejection_reason = models.TextField(blank=True, default='')
    documents_verified_at = models.DateTimeField(null=True, blank=True)
    registration_complete = models.BooleanField(default=False)
    notification_sent = models.BooleanField(default=False)
    registration_year = models.IntegerField(null=True, blank=True)
    registration_semester = models.CharField(max_length=10, null=True, blank=True)
    registration_deadline = models.DateField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='activated_pending_students',
    )
    registered_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=pending_registration_expiry, db_index=True)

    class Meta:
        ordering = ['expires_at']
        verbose_name = 'pending student registration'
        verbose_name_plural = 'pending student registrations'

    def __str__(self):
        return f'{self.user.email} - expires {self.expires_at:%Y-%m-%d %H:%M}'

    @property
    def is_expired(self):
        return self.expires_at <= timezone.now()


def get_student_record_for_user(user):
    try:
        return user.student_profile
    except StudentProfile.DoesNotExist:
        try:
            return user.pending_student_registration
        except PendingStudentRegistration.DoesNotExist:
            return None


class TeacherProfile(AskMixin, models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='teacher_profile')
    employee_id = models.CharField(max_length=50, unique=True, null=True, blank=True)
    department = models.CharField(max_length=100, blank=True)
    qualification = models.TextField(blank=True)
    specialization = models.CharField(max_length=200, blank=True)
    joining_date = models.DateField(default=timezone.now)
    is_verified = models.BooleanField(default=False)
    
    def __str__(self):
        return f"Teacher: {self.user.full_name}"


class Department(AskMixin, models.Model):
    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(max_length=10, unique=True)
    head = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='headed_department')
    description = models.TextField(blank=True)
    established_year = models.IntegerField(null=True, blank=True)
    duration_years = models.PositiveSmallIntegerField(null=True, blank=True)
    semesters_per_year = models.PositiveSmallIntegerField(null=True, blank=True)
    placement_min_cgpa = models.DecimalField(max_digits=3, decimal_places=2, default=Decimal('1.75'))
    placement_capacity = models.PositiveIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True, null=True)
    
    def __str__(self):
        return self.name


class DepartmentPlacement(models.Model):
    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    ]

    student = models.OneToOneField(
        StudentProfile,
        on_delete=models.CASCADE,
        related_name='department_placement',
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    assigned_department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_placements',
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_department_placements',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f"{self.student} - {self.status}"


class DepartmentPlacementChoice(models.Model):
    placement = models.ForeignKey(
        DepartmentPlacement,
        on_delete=models.CASCADE,
        related_name='choices',
    )
    department = models.ForeignKey(Department, on_delete=models.CASCADE)
    rank = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ['rank']
        constraints = [
            models.UniqueConstraint(
                fields=['placement', 'department'],
                name='uniq_placement_department_choice',
            ),
            models.UniqueConstraint(
                fields=['placement', 'rank'],
                name='uniq_placement_choice_rank',
            ),
        ]

    def __str__(self):
        return f"{self.placement.student} - {self.rank}. {self.department.code}"


class RegistrationConfig(models.Model):
    """Configuration for registration periods and document requirements"""
    SEMESTER_CHOICES = [
        ('1', 'Semester 1'),
        ('2', 'Semester 2'),
        ('3', 'Summer'),
    ]
    
    registration_start_date = models.DateField()
    registration_end_date = models.DateField()
    semester = models.CharField(max_length=2, choices=SEMESTER_CHOICES, default='1')
    academic_year = models.CharField(max_length=10)
    
    require_grade_8 = models.BooleanField(default=True)
    require_grade_12 = models.BooleanField(default=True)
    require_transcript = models.BooleanField(default=True)
    require_other_documents = models.BooleanField(default=False)
    
    is_active = models.BooleanField(default=True)
    max_students_per_department = models.IntegerField(default=100)
    allow_senior_registration = models.BooleanField(default=True)
    allow_fresh_registration = models.BooleanField(default=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    
    class Meta:
        ordering = ['-created_at']
    
    def __str__(self):
        return f"{self.academic_year} - Semester {self.semester}"


class StudentSemesterRegistration(models.Model):
    student = models.ForeignKey(
        StudentProfile,
        on_delete=models.CASCADE,
        related_name='semester_registrations',
    )
    payment_proof = models.ForeignKey(
        'payments.PaymentProof',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='semester_registrations',
    )
    academic_year = models.CharField(max_length=10)
    semester = models.CharField(max_length=2)
    year_of_study = models.PositiveSmallIntegerField()
    current_semester = models.PositiveSmallIntegerField()
    cgpa_at_registration = models.DecimalField(max_digits=3, decimal_places=2)
    is_retake = models.BooleanField(default=False)
    registered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-registered_at']
        constraints = [
            models.UniqueConstraint(
                fields=['student', 'academic_year', 'semester'],
                name='uniq_student_term_reg',
            ),
        ]

    def __str__(self):
        return f"{self.student} - {self.academic_year} Semester {self.semester}"


# Add to your models.py
# accounts/models.py - UPDATE PasswordResetOTP

class PasswordResetOTP(models.Model):
    """Model for storing password reset OTPs"""
    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='reset_otps')
    email = models.EmailField()
    otp = models.CharField(max_length=6)
    verification_token = models.CharField(max_length=100)
    is_used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)  # ADD THIS
    expires_at = models.DateTimeField()
    
    def is_valid(self):
        from django.utils import timezone
        return not self.is_used and timezone.now() <= self.expires_at
    
    def __str__(self):
        return f"{self.email} - {self.otp} - {self.created_at}"