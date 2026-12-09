import json
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.conf import settings
from clinic.models import DoctorProfile
from clinic import logger as log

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
        log.log_auth('sync_user', username, success=False, details={'reason': 'missing_fields'})
        return JsonResponse({"error": "username and password_hash required"}, status=400)

    user, created = User.objects.update_or_create(
        username=username,
        defaults={"password": password_hash}
    )
    
    if is_doctor:
        DoctorProfile.objects.get_or_create(user=user)
    
    log.log_auth('sync_user', username, success=True, details={
        'created': created, 
        'is_doctor': is_doctor,
    })

    return JsonResponse({"ok": True, "created": created, "username": username, "is_doctor": is_doctor})


@csrf_exempt
@require_POST
def sync_doctor_patients(request):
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
        log.log_sync('receive', data_type='doctor_patients', success=False, details={'reason': 'missing_doctor'})
        return JsonResponse({"error": "doctor_username required"}, status=400)

    try:
        doctor = User.objects.get(username=doctor_username)
        profile, _ = DoctorProfile.objects.get_or_create(user=doctor)
        
        profile.patients.clear()
        synced = []
        for p_username in patient_usernames:
            try:
                patient = User.objects.get(username=p_username)
                profile.patients.add(patient)
                synced.append(p_username)
            except User.DoesNotExist:
                pass
        
        log.log_sync('receive', data_type='doctor_patients', success=True, details={
            'doctor': doctor_username,
            'synced': synced,
            'total_sent': len(patient_usernames),
        })
        
        return JsonResponse({"ok": True, "synced_count": len(synced)})
    except User.DoesNotExist:
        log.log_sync('receive', data_type='doctor_patients', success=False, details={
            'doctor': doctor_username,
            'reason': 'doctor_not_found',
        })
        return JsonResponse({"error": "doctor not found"}, status=404)