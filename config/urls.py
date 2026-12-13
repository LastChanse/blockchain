from django.contrib import admin
from django.urls import path, include
from django.contrib.auth import views as auth_views
from django.shortcuts import redirect
from django.conf import settings

def smart_login_redirect(request):
    if request.user.is_authenticated:
        # ЕСЛИ МЫ НА УЗЛЕ КЛИНИКИ: все (и врачи, и пациенты) остаются в интерфейсе клиники
        if settings.NODE_ROLE == 'clinic':
            return redirect('clinic-index')
        
        # ЕСЛИ МЫ НА ПОРТАЛЕ: врачи идут в клинику, пациенты остаются на портале
        else:
            if hasattr(request.user, 'doctor_profile') or request.user.is_superuser:
                return redirect('clinic-index')
            else:
                return redirect('portal-index')
    
    # Если не аутентифицирован — редиректим на клинику для входа
    return redirect('clinic-index')

urlpatterns = [
    path("admin/", admin.site.urls),
    
    # Logout доступен всем (чтобы можно было выйти откуда угодно)
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/redirect/", smart_login_redirect, name="smart-redirect"),
]

# === РАЗДЕЛЕНИЕ ЗОН ОТВЕТСТВЕННОСТИ ===
if settings.NODE_ROLE == 'portal':
    # Портал: только регистрация
    urlpatterns += [
        path("portal/", include("portal.urls")),
    ]
else:
    # Клиники: вход + интерфейс
    urlpatterns += [
        path("accounts/login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
        path("clinic/", include("clinic.urls")),
    ]