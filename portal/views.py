from django.contrib.auth.models import User
import requests
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.contrib.auth.decorators import login_required

from clinic import logger as log
from clinic.services import get_or_create_doctor
from clinic.services import build_records_view
from config import settings
from portal.models import Clinic

def index(request):
    return render(request, "portal/index.html")

def apply(request):
    return render(request, "portal/apply.html")

def register(request):
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        role = request.POST.get("role", "patient")
        
        if not username or not password:
            return render(request, "portal/register.html",
                          {"error": "Заполните логин и пароль"})
        if role not in ("patient", "doctor"):
            return render(request, "portal/register.html",
                          {"error": "Неизвестная роль"})
        try:
            with transaction.atomic():
                user = User.objects.create_user(username=username, password=password)
                if role == "doctor":
                    get_or_create_doctor(user)
        except IntegrityError:
            log.log_auth('register', username, success=False, details={'reason': 'user_exists'})
            return render(request, "portal/register.html",
                          {"error": "Пользователь уже существует"})
        
        log.log_auth('register', username, success=True, details={'role': role})

        sync_user_to_clinics(user)
        return redirect("login")
    return render(request, "portal/register.html")

@login_required
def data(request):
    # Пациент просто смотрит свои данные
    records = build_records_view(request.user)
    return render(request, "portal/data.html", {"records": records})

def sync_user_to_clinics(user):
    is_doctor = hasattr(user, 'doctor_profile')
    
    payload = {
        "username": user.username,
        "password_hash": user.password,
        "is_doctor": is_doctor,
    }
    headers = {"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN}
    
    peers = getattr(settings, "PEERS", [])
    
    for peer_url in peers:
        try:
            requests.post(
                f"{peer_url}/clinic/internal/users",
                json=payload, 
                headers=headers, 
                timeout=5,
            )
        except requests.RequestException as e:
            pass