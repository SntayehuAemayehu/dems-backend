from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from accounts.models import StudentProfile
from analytics.models import GamificationEvent
from courses.models import AssignmentSubmission, Enrollment
from exams.models import ExamAttempt


class GamificationEngine:
    point_system = {
        'course_enrollment': 50,
        'course_completion': 200,
        'exam_passed': 100,
        'exam_excellent': 150,
        'exam_perfect': 500,
        'assignment_submitted': 30,
        'assignment_excellent': 80,
        'daily_login': 20,
    }

    badge_system = {
        'beginner': {'points': 100, 'icon': '🌱', 'title': 'Beginner Learner'},
        'active': {'points': 500, 'icon': '📚', 'title': 'Active Learner'},
        'dedicated': {'points': 1000, 'icon': '🎯', 'title': 'Dedicated Learner'},
        'excellent': {'points': 2000, 'icon': '⭐', 'title': 'Excellent Learner'},
        'scholar': {'points': 5000, 'icon': '🎓', 'title': 'Academic Scholar'},
        'master': {'points': 10000, 'icon': '🏆', 'title': 'Learning Master'},
    }

    levels = [
        (100, 1, 'Novice'),
        (500, 2, 'Explorer'),
        (1000, 3, 'Achiever'),
        (2500, 4, 'Scholar'),
        (5000, 5, 'Expert'),
        (10000, 6, 'Master'),
    ]

    def _sync_student_activity(self, student):
        events = []
        enrollments = Enrollment.objects.filter(
            student=student, status__in=['ACTIVE', 'COMPLETED']
        ).select_related('course').only('id', 'status', 'course__title')
        for enrollment in enrollments:
            events.append(GamificationEvent(
                student=student,
                event_type='COURSE_ENROLLMENT',
                points=self.point_system['course_enrollment'],
                source_key=f'enrollment:{enrollment.id}:started',
                details={'title': f'Enrolled: {enrollment.course.title}', 'type': 'course'},
            ))
            if enrollment.status == 'COMPLETED':
                events.append(GamificationEvent(
                    student=student,
                    event_type='COURSE_COMPLETION',
                    points=self.point_system['course_completion'],
                    source_key=f'enrollment:{enrollment.id}:completed',
                    details={'title': f'Completed: {enrollment.course.title}', 'type': 'course'},
                ))

        attempts = ExamAttempt.objects.filter(
            student=student, status__in=['SUBMITTED', 'GRADED']
        ).select_related('exam').only(
            'id', 'passed', 'percentage', 'exam__title',
        )
        for attempt in attempts:
            if attempt.passed:
                events.append(GamificationEvent(
                    student=student,
                    event_type='EXAM_PASSED',
                    points=self.point_system['exam_passed'],
                    source_key=f'exam-attempt:{attempt.id}:passed',
                    details={'title': f'Passed exam: {attempt.exam.title}', 'type': 'exam'},
                ))
            if attempt.percentage is not None and attempt.percentage >= 80:
                events.append(GamificationEvent(
                    student=student,
                    event_type='EXAM_EXCELLENT',
                    points=self.point_system['exam_excellent'],
                    source_key=f'exam-attempt:{attempt.id}:excellent',
                    details={'title': f'Excellent exam: {attempt.exam.title}', 'type': 'exam'},
                ))
            if attempt.percentage is not None and attempt.percentage >= 100:
                events.append(GamificationEvent(
                    student=student,
                    event_type='EXAM_PERFECT',
                    points=self.point_system['exam_perfect'],
                    source_key=f'exam-attempt:{attempt.id}:perfect',
                    details={'title': f'Perfect score: {attempt.exam.title}', 'type': 'exam'},
                ))

        submissions = AssignmentSubmission.objects.filter(
            student=student
        ).select_related('assignment').only(
            'id', 'marks_obtained', 'assignment__title',
            'assignment__total_marks',
        )
        for submission in submissions:
            events.append(GamificationEvent(
                student=student,
                event_type='ASSIGNMENT_SUBMITTED',
                points=self.point_system['assignment_submitted'],
                source_key=f'assignment-submission:{submission.id}:submitted',
                details={'title': f'Submitted: {submission.assignment.title}', 'type': 'assignment'},
            ))
            total_marks = submission.assignment.total_marks
            if (
                submission.marks_obtained is not None
                and total_marks
                and submission.marks_obtained / total_marks >= 0.8
            ):
                events.append(GamificationEvent(
                    student=student,
                    event_type='ASSIGNMENT_EXCELLENT',
                    points=self.point_system['assignment_excellent'],
                    source_key=f'assignment-submission:{submission.id}:excellent',
                    details={'title': f'Excellent work: {submission.assignment.title}', 'type': 'assignment'},
                ))

        GamificationEvent.objects.bulk_create(events, ignore_conflicts=True)

    def record_daily_login(self, student, login_date=None):
        login_date = login_date or timezone.localdate()
        _, created = GamificationEvent.objects.get_or_create(
            source_key=f'daily-login:{student.id}:{login_date.isoformat()}',
            defaults={
                'student': student,
                'event_type': 'DAILY_LOGIN',
                'points': self.point_system['daily_login'],
                'details': {'type': 'login', 'title': 'Daily login'},
            },
        )
        return created

    def _calculate_total_points(self, student):
        return self._points_for_students([student]).get(student.id, 0)

    def _points_for_students(self, students):
        students = list(students)
        for student in students:
            self._sync_student_activity(student)
        totals = GamificationEvent.objects.filter(
            student_id__in=[student.id for student in students]
        ).values('student_id').annotate(total=Sum('points'))
        return {row['student_id']: row['total'] or 0 for row in totals}

    def get_student_profile(self, student):
        total_points = self._calculate_total_points(student)
        return {
            'student_id': student.id,
            'name': student.user.full_name,
            'total_points': total_points,
            'rank': self._get_rank(student, total_points),
            'level': self._get_level(total_points),
            'badges': self._get_badges(total_points),
            'login_streak': self._get_login_streak(student),
            'achievements': self._get_recent_achievements(student),
            'next_level_points': self._get_next_level_points(total_points),
            'progress_to_next_level': self._get_progress_percentage(total_points),
        }

    def _get_badges(self, total_points):
        return [
            {
                'id': badge_id,
                'title': config['title'],
                'icon': config['icon'],
                'points_required': config['points'],
                'earned': total_points >= config['points'],
                'points_remaining': max(config['points'] - total_points, 0),
            }
            for badge_id, config in self.badge_system.items()
        ]

    def _get_level(self, total_points):
        for threshold, level, name in self.levels:
            if total_points < threshold:
                return {'level': level, 'name': name, 'total_points': threshold}
        return {'level': 6, 'name': 'Master', 'total_points': 10000}

    def _eligible_students(self):
        return StudentProfile.objects.filter(
            is_enrolled=True, leaderboard_visible=True
        ).select_related('user')

    def _get_rank(self, student, total_points):
        students = list(self._eligible_students())
        if not student.leaderboard_visible:
            return {
                'rank': None,
                'total_students': len(students),
                'percentile': None,
            }
        points_by_student = self._points_for_students(students)
        rank = 1 + sum(points > total_points for points in points_by_student.values())
        return {
            'rank': rank,
            'total_students': len(points_by_student),
            'percentile': round(rank / len(points_by_student) * 100, 1) if points_by_student else None,
        }

    def _get_login_streak(self, student):
        dates = set(
            timezone.localtime(event.created_at).date()
            for event in GamificationEvent.objects.filter(
                student=student, event_type='DAILY_LOGIN'
            ).only('created_at')
        )
        today = timezone.localdate()
        current_streak = 0
        day = today if today in dates else today - timedelta(days=1)
        while day in dates:
            current_streak += 1
            day -= timedelta(days=1)

        best_streak = 0
        streak = 0
        previous_day = None
        for date in sorted(dates):
            streak = streak + 1 if previous_day and date == previous_day + timedelta(days=1) else 1
            best_streak = max(best_streak, streak)
            previous_day = date

        return {
            'current_streak': current_streak,
            'best_streak': best_streak,
            'description': 'Keep it going!' if current_streak else 'Log in today to start a streak.',
        }

    def _get_recent_achievements(self, student):
        events = GamificationEvent.objects.filter(student=student).exclude(
            event_type='DAILY_LOGIN'
        )[:6]
        return [
            {
                'type': event.details.get('type', event.event_type.lower()),
                'title': event.details.get('title', event.get_event_type_display()),
                'date': timezone.localtime(event.created_at).date().isoformat(),
                'points': event.points,
            }
            for event in events
        ]

    def _get_next_level_points(self, total_points):
        return next(
            (threshold for threshold, _, _ in self.levels if total_points < threshold),
            10000,
        )

    def _get_progress_percentage(self, total_points):
        next_level_points = self._get_next_level_points(total_points)
        previous_thresholds = [
            threshold for threshold, _, _ in self.levels
            if threshold <= total_points
        ]
        current_level_points = previous_thresholds[-1] if previous_thresholds else 0
        if total_points >= 10000:
            return 100
        return round(
            (total_points - current_level_points)
            / (next_level_points - current_level_points) * 100,
            1,
        )

    def get_leaderboard(self, department=None, semester=None, limit=20, search=None):
        students = self._eligible_students()
        if department:
            students = students.filter(department__iexact=department)
        if semester:
            students = students.filter(current_semester=semester)

        students = list(students)
        points_by_student = self._points_for_students(students)
        entries = []
        student_numbers = {}
        for student in students:
            points = points_by_student.get(student.id, 0)
            student_numbers[student.id] = (student.student_id or '').casefold()
            entries.append({
                'student_id': student.id,
                'name': student.user.full_name,
                'student_number': (
                    f'••••{student.student_id[-4:]}'
                    if student.student_id else ''
                ),
                'department': student.department,
                'semester': student.current_semester,
                'points': points,
                'level': self._get_level(points)['name'],
                'cgpa': float(student.cgpa or 0),
            })

        entries.sort(key=lambda entry: (-entry['points'], entry['name'].casefold()))
        previous_points = None
        current_rank = 0
        for index, entry in enumerate(entries):
            if entry['points'] != previous_points:
                current_rank = index + 1
                previous_points = entry['points']
            entry['rank'] = current_rank

        if search:
            term = search.casefold().strip()
            entries = [
                entry for entry in entries
                if term in entry['name'].casefold()
                or term in (entry['department'] or '').casefold()
                or term in student_numbers[entry['student_id']]
            ]
        return entries[:max(1, min(int(limit), 100))]


gamification_engine = GamificationEngine()
