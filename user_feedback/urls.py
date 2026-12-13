from django.urls import path

from user_feedback import views

# One generic endpoint for saving any experiment's feedback.
urlpatterns = [
    path("submit/", views.submit, name="user-feedback-submit"),
    path("opt-out/", views.opt_out, name="user-feedback-opt-out"),
    path("shown/", views.shown, name="user-feedback-shown"),
    path("page-events/", views.page_events, name="user-feedback-page-events"),
]
