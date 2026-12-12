from io import BytesIO
import html

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.certificate_service import certificate_service
from django.utils import timezone


def generate_transcript_pdf(student, enrollments, transcript_id):
    buffer = BytesIO()
    navy = colors.HexColor('#102a43')
    gold = colors.HexColor('#b49137')
    document = SimpleDocTemplate(
        buffer,
        pagesize=landscape(letter),
        rightMargin=0.65 * inch,
        leftMargin=0.65 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'TranscriptTitle',
        parent=styles['Title'],
        fontName='Helvetica-Bold',
        fontSize=20,
        textColor=navy,
        alignment=1,
        spaceAfter=8,
    )
    body_style = ParagraphStyle(
        'TranscriptBody',
        parent=styles['Normal'],
        fontSize=9,
        textColor=navy,
        leading=12,
    )
    header_style = ParagraphStyle(
        'TranscriptTableHeader',
        parent=body_style,
        fontName='Helvetica-Bold',
        fontSize=8,
        textColor=colors.white,
        alignment=1,
    )

    story = [
        Paragraph('MEKDELA AMBA UNIVERSITY', title_style),
        Paragraph('OFFICIAL CONSOLIDATED ACADEMIC TRANSCRIPT', title_style),
        Paragraph(
            f"<b>Student:</b> {html.escape(student.user.full_name)}"
            f" &nbsp;&nbsp; <b>Student ID:</b> {html.escape(student.student_id or 'N/A')}"
            f" &nbsp;&nbsp; <b>Department:</b> {html.escape(student.department or 'N/A')}",
            body_style,
        ),
        Spacer(1, 12),
    ]

    rows = [[
        Paragraph(label, header_style)
        for label in ('YEAR', 'SEMESTER', 'ACADEMIC YEAR', 'COURSE CODE', 'COURSE TITLE', 'CREDITS', 'SCORE', 'GRADE', 'GPA')
    ]]
    total_quality_points = 0.0
    total_credits = 0

    for enrollment in enrollments:
        course = enrollment.course
        grade = certificate_service._grade_calculation(enrollment)
        credits = course.credit_hours or 0
        total_quality_points += grade['gpa'] * credits
        total_credits += credits
        score = (
            f'{float(enrollment.total_marks_obtained):.2f} / '
            f'{float(enrollment.total_marks_possible):.2f}'
            if enrollment.total_marks_obtained is not None and enrollment.total_marks_possible
            else f'{float(enrollment.percentage_score):.2f}%'
        )
        rows.append([
            str(course.year or 'N/A'),
            str(course.semester or 'N/A'),
            str(course.academic_year or 'N/A'),
            Paragraph(html.escape(course.course_code), body_style),
            Paragraph(html.escape(course.title), body_style),
            str(credits),
            score,
            grade['letter'],
            f"{grade['gpa']:.2f}",
        ])

    table = Table(
        rows,
        colWidths=[0.55 * inch, 0.65 * inch, 1.05 * inch, 0.95 * inch, 3.2 * inch, 0.55 * inch, 1.1 * inch, 0.55 * inch, 0.55 * inch],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), navy),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#d9dee7')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (0, 1), (2, -1), 'CENTER'),
        ('ALIGN', (5, 1), (-1, -1), 'CENTER'),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    story.append(table)
    story.append(Spacer(1, 12))

    cumulative_gpa = total_quality_points / total_credits if total_credits else 0
    story.append(Paragraph(
        f'<b>Total completed courses:</b> {len(enrollments)}'
        f' &nbsp;&nbsp; <b>Total credits:</b> {total_credits}'
        f' &nbsp;&nbsp; <b>Cumulative GPA:</b> {cumulative_gpa:.2f}',
        body_style,
    ))
    story.append(Spacer(1, 20))
    story.append(Paragraph(
        f'Issued {timezone.now().strftime("%B %d, %Y")} · Transcript ID: {html.escape(transcript_id)}',
        body_style,
    ))
    story.append(Spacer(1, 20))
    story.append(Paragraph('______________________________ &nbsp;&nbsp;&nbsp;&nbsp; Registrar', body_style))

    document.build(story)
    pdf = buffer.getvalue()
    buffer.close()
    return pdf
