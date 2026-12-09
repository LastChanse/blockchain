import json
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.conf import settings
from .models import DoctorProfile

@csrf_exempt
@require_POST
def sync_user(request):
    token = request.headers.get("X-Internal-Token", "")
    if token != settings.INTERNAL_SYNC_TOKEN:
        return JsonResponse({"error": "forbidden"}, status=403)

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)

    username = (data.get("username") or "").strip()
    password_hash = data.get("password_hash") or ""
    is_doctor = data.get("is_doctor", False)
    
    if not username or not password_hash:
        return JsonResponse({"error": "username and password_hash required"}, status=400)

    user, created = User.objects.update_or_create(
        username=username,
        defaults={"password": password_hash}
    )
    
    # === Создаем DoctorProfile, если пользователь — врач ===
    if is_doctor:
        DoctorProfile.objects.get_or_create(user=user)

    return JsonResponse({"ok": True, "created": created, "username": username, "is_doctor": is_doctor})

@csrf_exempt
@require_POST
def sync_doctor_patients(request):
    """Синхронизирует список пациентов, прикрепленных к врачу."""
    token = request.headers.get("X-Internal-Token", "")
    if token != settings.INTERNAL_SYNC_TOKEN:
        return JsonResponse({"error": "forbidden"}, status=403)

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)

    doctor_username = data.get("doctor_username")
    patient_usernames = data.get("patient_usernames", [])

    if not doctor_username:
        return JsonResponse({"error": "doctor_username required"}, status=400)

    try:
        doctor = User.objects.get(username=doctor_username)
        profile, _ = DoctorProfile.objects.get_or_create(user=doctor)
        
        # Очищаем текущий список и добавляем актуальный
        profile.patients.clear()
        for p_username in patient_usernames:
            try:
                patient = User.objects.get(username=p_username)
                profile.patients.add(patient)
            except User.DoesNotExist:
                # Пациент еще не синхронизирован на эту ноду, пропускаем
                pass
        
        return JsonResponse({"ok": True, "synced_count": len(patient_usernames)})
        
    except User.DoesNotExist:
        return JsonResponse({"error": "doctor not found"}, status=404)