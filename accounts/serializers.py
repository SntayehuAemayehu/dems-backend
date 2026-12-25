# accounts/serializers.py - COMPLETE FIXED VERSION WITH DEPARTMENT HEAD SERIALIZERS

from rest_framework import serializers
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from .models import (
    User,
    StudentProfile,
    PendingStudentRegistration,
    TeacherProfile,
    Department,
    RegistrationConfig,
)


# ============= USER SERIALIZER =============

class UserSerializer(serializers.ModelSerializer):
    student_profile = serializers.SerializerMethodField()
    teacher_profile = serializers.SerializerMethodField()
    profile_picture = serializers.SerializerMethodField()
    
    class Meta:
        model = User
        fields = ['id', 'email', 'full_name', 'phone', 'role', 'profile_picture', 'is_active', 'date_joined', 'student_profile', 'teacher_profile']
        read_only_fields = ['id', 'email', 'role', 'date_joined', 'is_active']
    
    def get_profile_picture(self, obj):
        if not obj.profile_picture:
            return None
        request = self.context.get('request')
        if request:
            return request.build_absolute_uri(obj.profile_picture.url)
        return obj.profile_picture.url
    
    def get_student_profile(self, obj):
        try:
            student_record = obj.student_profile
        except StudentProfile.DoesNotExist:
            try:
                student_record = obj.pending_student_registration
            except PendingStudentRegistration.DoesNotExist:
                return None
        return StudentProfileSerializer(student_record, context=self.context).data
    
    def get_teacher_profile(self, obj):
        try:
            # ✅ PASS CONTEXT HERE (This was missing!)
            return TeacherProfileSerializer(obj.teacher_profile, context=self.context).data
        except:
            return None


# ============= REGISTER SERIALIZER =============

class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True, validators=[validate_password])
    confirm_password = serializers.CharField(write_only=True, required=True)
    department = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    registration_type = serializers.ChoiceField(choices=StudentProfile.REGISTRATION_TYPE_CHOICES, default='FRESH')
    year = serializers.IntegerField(required=False, min_value=1)
    semester = serializers.IntegerField(required=False, min_value=1)
    
    class Meta:
        model = User
        fields = ['email', 'full_name', 'phone', 'password', 'confirm_password', 'department', 'registration_type', 'year', 'semester']
    
    def validate(self, attrs):
        if attrs['password'] != attrs['confirm_password']:
            raise serializers.ValidationError({"password": "Password fields didn't match."})
        department_value = attrs.get('department', '')
        registration_type = attrs.get('registration_type', 'FRESH')
        if registration_type == 'FRESH':
            attrs['department'] = ''
            attrs['year'] = 1
            attrs['semester'] = 1
            return attrs
        if not department_value:
            raise serializers.ValidationError({"department": "Department is required for students."})
            
        department = None
            
        try:
            dept_id = int(department_value)
            department = Department.objects.filter(id=dept_id).first()
            if department:
                attrs['department'] = department.name
        except (ValueError, TypeError):
            pass
            
        if not department:
            department = Department.objects.filter(name__iexact=department_value).first()
            if department:
                attrs['department'] = department.name
            
        if not department:
            available = Department.objects.values_list('name', flat=True)
            available_list = ', '.join(list(available))
            raise serializers.ValidationError({
                "department": f"Department '{department_value}' does not exist. Available departments: {available_list}"
            })

        if not attrs.get('year'):
            raise serializers.ValidationError({"year": "Year is required for non-freshman students."})
        if not attrs.get('semester'):
            raise serializers.ValidationError({"semester": "Semester is required for non-freshman students."})
        
        return attrs
    
    def create(self, validated_data):
        validated_data.pop('confirm_password')
        department_name = validated_data.pop('department', '')
        registration_type = validated_data.pop('registration_type', 'FRESH')
        year = validated_data.pop('year', 1)
        semester = validated_data.pop('semester', 1)
        phone = validated_data.get('phone', '')
        validated_data['role'] = 'STUDENT'
        
        with transaction.atomic():
            user = User.objects.create_user(is_active=True, **validated_data)
            if phone:
                user.phone = phone
                user.save(update_fields=['phone'])
            PendingStudentRegistration.objects.create(
                user=user,
                department=department_name,
                registration_type=registration_type,
                year=year if registration_type == 'SENIOR' else 1,
                current_semester=semester if registration_type == 'SENIOR' else 1,
                payment_status='PENDING',
                documents_submitted=False,
                documents_status='NOT_SUBMITTED',
            )

        return user


# ============= LOGIN SERIALIZER =============

class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField()
    
    def validate(self, attrs):
        email = attrs.get('email')
        password = attrs.get('password')
        
        user = authenticate(request=self.context.get('request'), username=email, password=password)
        
        if not user:
            raise serializers.ValidationError("Invalid email or password")
        
        if not user.is_active:
            raise serializers.ValidationError("Account is disabled")
        
        attrs['user'] = user
        return attrs


class StudentUserSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'email', 'full_name', 'phone', 'role']


# ============= STUDENT PROFILE SERIALIZER =============

class StudentProfileSerializer(serializers.ModelSerializer):
    user = StudentUserSummarySerializer(read_only=True)
    can_access_services = serializers.SerializerMethodField()
    can_upload_documents = serializers.SerializerMethodField()
    registration_period_open = serializers.SerializerMethodField()
    required_documents = serializers.SerializerMethodField()
    
    class Meta:
        model = StudentProfile
        fields = [
            'id', 'user', 'student_id', 'date_of_birth', 'gender', 'address',
            'enrollment_date', 'year', 'current_semester', 'department', 'program',
            'national_id_number', 'registration_document',
            'cgpa', 'total_credits', 'payment_status', 'documents_verified',
            'is_enrolled', 'leaderboard_visible', 'grade_8_certificate', 'grade_12_certificate',
            'transcript', 'other_documents', 'documents_submitted',
            'documents_status', 'documents_rejection_reason',
            'documents_verified_at', 'registration_complete', 'registration_type',
            'registration_year', 'registration_semester', 'registration_deadline',
            'activated_at', 'activated_by', 'can_access_services', 
            'can_upload_documents', 'registration_period_open', 'required_documents'
        ]
    
    def get_can_access_services(self, obj):
        return obj.payment_status == 'VERIFIED' and obj.is_enrolled
    
    def get_can_upload_documents(self, obj):
        return (
            obj.payment_status == 'VERIFIED'
            and not obj.is_enrolled
            and not obj.documents_verified
            and obj.documents_status not in ['PENDING', 'APPROVED']
        )
    
    def get_registration_period_open(self, obj):
        from django.utils import timezone
        try:
            config = RegistrationConfig.objects.filter(is_active=True).latest('created_at')
            today = timezone.now().date()
            return config.registration_start_date <= today <= config.registration_end_date
        except RegistrationConfig.DoesNotExist:
            return False
    
    def get_required_documents(self, obj):
        try:
            config = RegistrationConfig.objects.filter(is_active=True).latest('created_at')
            required = []
            if config.require_grade_8:
                required.append('grade_8_certificate')
            if config.require_grade_12:
                required.append('grade_12_certificate')
            if config.require_transcript:
                required.append('transcript')
            if config.require_other_documents:
                required.append('other_documents')
            return required
        except RegistrationConfig.DoesNotExist:
            return ['grade_8_certificate', 'grade_12_certificate', 'transcript']


# ============= TEACHER PROFILE SERIALIZER =============

class TeacherProfileSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    
    class Meta:
        model = TeacherProfile
        fields = ['id', 'user', 'employee_id', 'department', 'qualification', 'specialization', 'joining_date', 'is_verified']


# ============= DEPARTMENT SERIALIZER =============

class DepartmentSerializer(serializers.ModelSerializer):
    head_name = serializers.SerializerMethodField()
    student_count = serializers.SerializerMethodField()
    
    class Meta:
        model = Department
        fields = [
            'id', 'name', 'code', 'description', 'head', 'head_name',
            'established_year', 'duration_years', 'semesters_per_year',
            'placement_min_cgpa', 'placement_capacity', 'student_count',
        ]
        extra_kwargs = {
            'head': {'required': False, 'allow_null': True},
            'description': {'required': False, 'allow_blank': True},
            'established_year': {'required': False, 'allow_null': True},
            'duration_years': {'required': False, 'allow_null': True, 'min_value': 1, 'max_value': 5},
            'semesters_per_year': {'required': False, 'allow_null': True, 'min_value': 1, 'max_value': 3},
            'placement_min_cgpa': {'required': False, 'min_value': 0, 'max_value': 4},
            'placement_capacity': {'required': False, 'min_value': 0},
        }
    
    def get_head_name(self, obj):
        return obj.head.full_name if obj.head else None
    
    def get_student_count(self, obj):
        return StudentProfile.objects.filter(department=obj.name).count()


# ============= REGISTRATION CONFIG SERIALIZER =============

class RegistrationConfigSerializer(serializers.ModelSerializer):
    updated_by_name = serializers.SerializerMethodField()
    
    class Meta:
        model = RegistrationConfig
        fields = '__all__'
        read_only_fields = ['created_at', 'updated_at']
    
    def get_updated_by_name(self, obj):
        return obj.updated_by.full_name if obj.updated_by else None


# ============= DEPARTMENT HEAD SERIALIZERS =============

# accounts/serializers.py - REPLACE Lines 265-290 with:

class DeptHeadCourseSerializer(serializers.ModelSerializer):
    instructor_name = serializers.CharField(source='instructor.full_name', read_only=True)
    department_name = serializers.CharField(source='department.name', read_only=True)
    enrolled_count = serializers.SerializerMethodField() # <--- FIXED

    class Meta:
        from courses.models import Course
        model = Course
        fields = ['id', 'course_code', 'title', 'description', 'credit_hours', 
                  'semester', 'capacity', 'instructor', 'instructor_name',
                  'department', 'department_name', 'is_active', 'is_approved',
                  'enrolled_count', 'created_at']

    def get_enrolled_count(self, obj):
        # Safely count enrollments without crashing if none exist
        return obj.enrollments.count() if hasattr(obj, 'enrollments') else 0
    
# accounts/serializers.py - UPDATE DeptHeadTeacherListSerializer

class DeptHeadTeacherListSerializer(serializers.ModelSerializer):
    """Serializer for Department Head teacher list"""
    full_name = serializers.SerializerMethodField()
    email = serializers.SerializerMethodField()
    
    class Meta:
        model = TeacherProfile
        fields = ['id', 'full_name', 'email', 'department', 'employee_id', 'qualification', 'specialization', 'is_verified']
    
    def get_full_name(self, obj):
        return obj.user.full_name if obj.user else None
    
    def get_email(self, obj):
        return obj.user.email if obj.user else None

class DeptHeadStudentListSerializer(serializers.ModelSerializer):
    """Serializer for Department Head student list"""
    full_name = serializers.SerializerMethodField()
    email = serializers.SerializerMethodField()
    
    class Meta:
        model = StudentProfile
        fields = ['id', 'full_name', 'email', 'student_id', 'year', 'department', 'payment_status', 
                  'documents_verified', 'is_enrolled', 'cgpa', 'enrollment_date']
    
    def get_full_name(self, obj):
        return obj.user.full_name if obj.user else None
    
    def get_email(self, obj):
        return obj.user.email if obj.user else None


# accounts/serializers.py - REPLACE Lines 293-316 with:

class DeptHeadFinalExamSerializer(serializers.ModelSerializer):
    """Serializer for Department Head final exam list"""
    course_title = serializers.CharField(source='course.title', read_only=True)
    course_code = serializers.CharField(source='course.course_code', read_only=True)
    department_name = serializers.CharField(source='course.department.name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.full_name', read_only=True)
    
    class Meta:
        from exams.models import Exam
        model = Exam
        fields = ['id', 'title', 'description', 'course', 'course_title', 'course_code',
                  'department_name', 'duration_minutes', 'start_time', 'end_time',
                  'total_marks', 'passing_mark', 'is_published', 'proctoring_enabled',
                  'created_by', 'created_by_name', 'created_at']