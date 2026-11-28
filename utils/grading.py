# backend/utils/grading.py
# COMPLETE GRADE CALCULATION UTILITY

from decimal import Decimal


def calculate_grade(percentage):
    """
    Calculate letter grade based on percentage
    
    Args:
        percentage: float or Decimal (0-100)
    
    Returns:
        dict: {
            'letter': str (A+, A, B+, B, B-, C+, C, C-, D, F, NON),
            'gpa': float,
            'status': str (PASS/FAIL)
        }
    """
    if percentage is None:
        return {
            'letter': 'NON',
            'gpa': 0.0,
            'status': 'NON'
        }

    score = Decimal(str(percentage))
    grade_bands = (
        (Decimal('90'), 'A+', Decimal('4.00'), 'PASS'),
        (Decimal('85'), 'A', Decimal('4.00'), 'PASS'),
        (Decimal('80'), 'A-', Decimal('3.75'), 'PASS'),
        (Decimal('75'), 'B+', Decimal('3.50'), 'PASS'),
        (Decimal('70'), 'B', Decimal('3.00'), 'PASS'),
        (Decimal('65'), 'B-', Decimal('2.75'), 'PASS'),
        (Decimal('60'), 'C+', Decimal('2.50'), 'PASS'),
        (Decimal('50'), 'C', Decimal('2.00'), 'PASS'),
        (Decimal('45'), 'C-', Decimal('1.75'), 'PASS'),
        (Decimal('40'), 'D', Decimal('1.00'), 'PASS'),
        (Decimal('35'), 'Fx', Decimal('0.00'), 'RETAKE'),
    )
    for threshold, letter, grade_point, result_status in grade_bands:
        if score >= threshold:
            return {
                'letter': letter,
                'gpa': float(grade_point),
                'status': result_status,
            }

    return {
        'letter': 'F',
        'gpa': 0.0,
        'status': 'FAIL',
    }


def calculate_grade_from_mark(marks_obtained, total_marks):
    """
    Calculate grade from obtained marks and total marks
    
    Args:
        marks_obtained: float
        total_marks: float
    
    Returns:
        dict: Grade information
    """
    total = Decimal(str(total_marks))
    if total == 0:
        return {
            'letter': 'NON',
            'gpa': 0.0,
            'status': 'NON',
            'percentage': 0,
        }
    
    percentage = (Decimal(str(marks_obtained)) / total) * Decimal('100')
    grade_info = calculate_grade(percentage)
    grade_info['percentage'] = round(float(percentage), 2)
    grade_info['marks_obtained'] = float(marks_obtained)
    grade_info['total_marks'] = float(total_marks)
    
    return grade_info


# Grade point values for reference
GRADE_POINTS = {
    'A+': Decimal('4.00'),
    'A': Decimal('4.00'),
    'A-': Decimal('3.75'),
    'B+': Decimal('3.50'),
    'B': Decimal('3.00'),
    'B-': Decimal('2.75'),
    'C+': Decimal('2.50'),
    'C': Decimal('2.00'),
    'C-': Decimal('1.75'),
    'D': Decimal('1.00'),
    'Fx': Decimal('0.00'),
    'F': Decimal('0.00'),
    'NON': Decimal('0.00'),
}