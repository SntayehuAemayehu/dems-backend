# dems-backend/certificates/urls.py
from django.urls import path
from .views import (
    CertificateDownloadView,
    CertificateVerifyView,
    MyCertificatesView,
    MyTranscriptsView,
    RegistrarGenerateCertificateView,
    RegistrarGenerateTranscriptView,
    RegistrarTranscriptEligibleView,
    TranscriptDownloadView,
)

urlpatterns = [
    path('', MyCertificatesView.as_view(), name='my-certificates'),
    path('transcripts/', MyTranscriptsView.as_view(), name='my-transcripts'),
    path('transcripts/<int:transcript_id>/download/', TranscriptDownloadView.as_view(), name='transcript-download'),
    path('registrar/transcripts/eligible/', RegistrarTranscriptEligibleView.as_view(), name='registrar-eligible-transcripts'),
    path('students/<int:student_id>/transcript/generate/', RegistrarGenerateTranscriptView.as_view(), name='registrar-generate-transcript'),
    path('enrollments/<int:enrollment_id>/generate/', RegistrarGenerateCertificateView.as_view(), name='registrar-generate-certificate'),
    path('<str:certification_id>/download/', CertificateDownloadView.as_view(), name='certificate-download'),
    path('verify/<str:certification_id>/', CertificateVerifyView.as_view(), name='certificate-verify'),
]