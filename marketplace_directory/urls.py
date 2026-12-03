from django.urls import path
from .views import CandidateList, ListingDecision, DirectorySearch

urlpatterns = [
    path("directory/", DirectorySearch.as_view()),
    path("candidates/", CandidateList.as_view()),
    path("candidates/<int:pk>/decision/", ListingDecision.as_view()),
]

from .demand import RecordDemand, DemandSummary
urlpatterns += [
    path("demand/", RecordDemand.as_view()),
    path("demand/summary/", DemandSummary.as_view()),
]

from .research import ResearchIntake
urlpatterns += [path("research/intake/", ResearchIntake.as_view())]

from .reporting import SalesEvidence
urlpatterns += [path("demand/sales-report/", SalesEvidence.as_view())]
