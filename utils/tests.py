from django.test import SimpleTestCase

from utils.grading import calculate_grade, calculate_grade_from_mark


class EthiopianGradingScaleTests(SimpleTestCase):
    def test_examples_follow_the_ethiopian_grade_scale(self):
        self.assertEqual(calculate_grade(87.5)['letter'], 'A')
        self.assertEqual(calculate_grade(87.5)['gpa'], 4.0)
        self.assertEqual(calculate_grade(72.0)['letter'], 'B')
        self.assertEqual(calculate_grade(72.0)['gpa'], 3.0)
        self.assertEqual(calculate_grade(35.0)['letter'], 'Fx')
        self.assertEqual(calculate_grade(35.0)['gpa'], 0.0)

    def test_grade_band_boundaries_are_inclusive(self):
        expected = (
            (90, 'A+'),
            (85, 'A'),
            (80, 'A-'),
            (75, 'B+'),
            (70, 'B'),
            (65, 'B-'),
            (60, 'C+'),
            (50, 'C'),
            (45, 'C-'),
            (40, 'D'),
            (35, 'Fx'),
            ('34.99', 'F'),
        )
        for score, letter in expected:
            with self.subTest(score=score):
                self.assertEqual(calculate_grade(score)['letter'], letter)

    def test_zero_is_a_real_failing_grade_and_missing_score_is_non(self):
        self.assertEqual(calculate_grade(0)['letter'], 'F')
        self.assertEqual(calculate_grade(0)['status'], 'FAIL')
        self.assertEqual(calculate_grade(None)['letter'], 'NON')
        self.assertEqual(calculate_grade_from_mark(0, 100)['letter'], 'F')
