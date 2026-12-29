from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import HouseholdGoalViewSet, HouseholdMemberSettingsViewSet, HouseholdProfileViewSet, MealPlanEntryViewSet, SharedTaskViewSet, ShoppingItemViewSet

from .finance_review_lab_view import HouseholdFinanceReviewLabView

router = DefaultRouter()
router.register("households", HouseholdProfileViewSet, basename="household")
router.register("member-settings", HouseholdMemberSettingsViewSet, basename="household-member-settings")
router.register("tasks", SharedTaskViewSet, basename="household-task")
router.register("shopping", ShoppingItemViewSet, basename="household-shopping")
router.register("goals", HouseholdGoalViewSet, basename="household-goal")
router.register("meals", MealPlanEntryViewSet, basename="household-meal")

urlpatterns = [path("finance-review-lab/", HouseholdFinanceReviewLabView.as_view(), name="household-finance-review-lab")] + router.urls
