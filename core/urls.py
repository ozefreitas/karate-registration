from django.urls import path, include
from django.urls import path
from . import views

from rest_framework import routers


router = routers.DefaultRouter()
router.register(r'categories', views.CategoriesViewSet, basename='categories')
# router.register(r'request_acount', views.RequestedAcountViewSet, basename='request-acount')
router.register(r'notifications', views.NotificationViewSet, basename='notifications')
router.register(r'monthly_payment_plans', views.MonthlyPaymentPlanViewSet, basename='monthly-payment-plans')
router.register(r'member_validation', views.MemberValidationRequestViewSet, basename='member-validation-requests')
router.register(r'feedback', views.FeedbackViewSet, basename='feedbacks')

urlpatterns = [
    path('', include(router.urls)),
    path("search/", views.GlobalSearchView.as_view(), name="global-search"),
    path("auth/token/", views.CustomTokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("auth/token/refresh/", views.CustomTokenRefreshView.as_view(), name="token_refresh"),
    path("auth/change-password/", views.change_password, name="change_password"),
    path('sign_up/generate_token/', views.sign_up_token, name="generate-token"),
    path('sign_up/get_token_username/', views.get_token_username, name="token-username"),
    path('sign_up/get_token_by_username/', views.get_token_by_username, name="username-token"),
    path('sign_up/register_user/', views.RegisterView.as_view(), name="register-with-token"),
    path('password_recovery/list_requests/', views.get_password_requests, name="password-requests"),
    path('password_recovery/request/', views.RequestPasswordResetView.as_view(), name="request-password-reset"),
    path('password_recovery/generate_url/', views.generate_password_recovery_url, name="generate-password-recovery-url"),
    path(
        'password_recovery/confirm/<uidb64>/<token>/',
        views.PasswordResetConfirmAPI.as_view(),
        name="password_reset_confirm"
    ),
    path('current_season/', views.CurrentSeasonView.as_view(), name="current-season"),
    path('me/', views.UserDetailView.as_view(), name="user-detail"),
    path('logout/', views.LogoutView.as_view(), name="user-logout"),
    path('users/children/', views.UserChildrenView.as_view(), name="user-children"),
    path('users/children/<int:pk>/', views.UserChildDetailView.as_view(), name="user-child-detail"),
    path('users/', views.UsersView.as_view(), name="users"),

    path('club_notifications/', views.NotificationsView.as_view(), name="notifications"),
]
