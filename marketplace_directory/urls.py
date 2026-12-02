from django.urls import path
from .views import CandidateList, ListingDecision, DirectorySearch

urlpatterns = [
    path("directory/", DirectorySearch.as_view()),
    path("candidates/", CandidateList.as_view()),
    path("candidates/<int:pk>/decision/", ListingDecision.as_view()),
]
