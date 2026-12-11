from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.contrib.auth.models import User
from django.contrib import messages
from django.http import HttpResponseForbidden

import requests

from . import services
from .models import DoctorProfile, ChainBlock, LogEntry, PendingBlock


def _require_doctor(user):
    if not services.is_doctor(user):
        raise PermissionDenied


def _node_meta():
    """Общие поля о текущем узле и консенсусе."""
    peers = [p for p in getattr(settings, "PEERS", []) if p]
    return {
        "node_id": settings.NODE_ID,
        "node_role": settings.NODE_ROLE,
        "is_leader": settings.NODE_ID == getattr(settings, "LEADER_ID", ""),
        "leader_id": getattr(settings, "LEADER_ID", ""),
        "quorum": getattr(settings, "QUORUM", 2),
        "total_nodes": 1 + len(peers),
    }


def index(request):
    ctx = _node_meta()
    ctx.update({
        "local_height": services.local_height(),
        "last_hash": services.local_last_hash(),
    })
    return render(request, "clinic/index.html", ctx)


@login_required
def data(request):
    is_valid, error_info = services.validate_chain()

    if request.method == "POST":
        patient_name = request.POST.get("patient_name")
        try:
            target_patient = User.objects.get(username=patient_name)
        except User.DoesNotExist:
            return render(request, "clinic/data.html", {
                "records": services.build_records_view(request.user),
                "is_valid": is_valid,
                "error_info": error_info,
                "error": f"Пациент с именем {patient_name} не найден"
            })

        try:
            doctor_profile = request.user.doctor_profile
        except DoctorProfile.DoesNotExist:
            return render(request, "clinic/data.html", {
                "records": services.build_records_view(request.user),
                "is_valid": is_valid,
                "error_info": error_info,
                "error": "У текущего пользователя нет профиля врача",
            })

        if not doctor_profile.patients.filter(pk=target_patient.pk).exists():
            return render(request, "clinic/data.html", {
                "records": services.build_records_view(request.user),
                "is_valid": is_valid,
                "error_info": error_info,
                "error": f"Пациент {patient_name} не закреплён за вами",
            })

        payload = {
            "patient_name": patient_name,
            "diagnosis": request.POST.get("diagnosis"),
        }
        
        try:
            if services.is_leader():
                services.add_block(target_patient, "medical_record", payload)
                messages.success(request, "Запись успешно добавлена в блокчейн!")
            else:
                services.add_block(target_patient, "medical_record", payload)
                next_index = services.local_height() + 1
                messages.warning(
                    request, 
                    f"Запись #{next_index} отправлена на согласование лидеру ({settings.LEADER_ID}). "
                    "Она появится в цепочке после достижения кворума."
                )
        except ValueError as e:
            messages.error(request, str(e))
            
        return redirect(request.path)

    return render(request, "clinic/data.html", {
        "records": services.build_records_view(request.user),
        "is_valid": is_valid,
        "error_info": error_info,
    })


@login_required
def blocks(request):
    """Просмотр всей цепочки (все типы блоков)."""
    if not (request.user.is_superuser or hasattr(request.user, 'doctor_profile')):
        raise PermissionDenied("Доступ запрещён")
    
    all_blocks = list(ChainBlock.objects.all().order_by("index"))
    is_valid, error_info = services.validate_chain()
    
    # Обрабатываем блоки: скрываем payload для чужих медицинских записей
    blocks_data = []
    for b in all_blocks:
        payload = b.payload
        
        # Если это медицинская запись и пользователь не суперпользователь
        if b.type == "medical_record" and not request.user.is_superuser:
            # Проверяем, имеет ли врач право видеть этого пациента
            if hasattr(request.user, 'doctor_profile'):
                profile = request.user.doctor_profile
                # Если пациент не закреплён за врачом — скрываем payload
                if b.patient_id and not profile.patients.filter(pk=b.patient_id).exists():
                    payload = {"[скрыто]": "медицинские данные защищены"}
                elif not b.patient_id:
                    # Если patient_id отсутствует (старые блоки), тоже скрываем
                    payload = {"[скрыто]": "медицинские данные защищены"}
            else:
                # На всякий случай, если нет профиля врача
                payload = {"[скрыто]": "медицинские данные защищены"}
        
        blocks_data.append({
            "index": b.index,
            "type": b.type,
            "timestamp": b.timestamp,
            "hash": b.hash,
            "prev_hash": b.prev_hash,
            "content_hash": b.content_hash,
            "payload": payload,
            "patient_id": b.patient_id,
        })
    
    return render(request, "clinic/blocks.html", {
        "blocks": blocks_data,
        "is_valid": is_valid,
        "error_info": error_info,
    })


@login_required
def doctor_list(request):
    if not hasattr(request.user, 'doctor_profile'):
        raise PermissionDenied("Доступ запрещён")
    
    _require_doctor(request.user)
    return render(request, "clinic/doctor_list.html", {
        "patients": services.list_available_patients(request.user),
        "mine": services.list_doctor_patients(request.user),
    })


@login_required
def doctor_assign(request, patient_id):
    _require_doctor(request.user)
    if request.method == "POST":
        if request.user.doctor_profile.patients.filter(pk=patient_id).exists():
            return redirect("clinic-doctor-list")
        services.assign_patient(request.user, patient_id)
        sync_doctor_patients_to_clinics(request.user)
        return redirect("clinic-doctor-list")
    return render(request, "clinic/doctor_assign.html", {"patient_id": patient_id})


# ---------- Страница «Сеть» ----------

def _peers():
    return [p.rstrip("/") for p in getattr(settings, "PEERS", []) if p]


def _headers():
    token = getattr(settings, "INTERNAL_SYNC_TOKEN", "")
    return {"X-Internal-Token": token} if token else {}


def _url(base, path):
    return f"{base}/clinic/network{path}"


def _fetch_peer_height(base):
    r = requests.get(_url(base, "/height"), headers=_headers(), timeout=3)
    r.raise_for_status()
    return r.json()


def _fetch_peer_blocks(base, since=0):
    r = requests.get(
        _url(base, "/blocks"),
        params={"from": since},
        headers=_headers(),
        timeout=3,
    )
    r.raise_for_status()
    return r.json()


def _post_block(base, block):
    r = requests.post(
        _url(base, "/blocks"),
        json=block,
        headers=_headers(),
        timeout=3,
    )
    try:
        data = r.json()
    except ValueError:
        data = {"raw": r.text}
    data["status_code"] = r.status_code
    return data


def _collect_peers_info():
    infos = []
    for peer in _peers():
        try:
            info = _fetch_peer_height(peer)
            infos.append({
                "peer": peer,
                "online": True,
                "node_id": info.get("node_id"),
                "height": info.get("height"),
                "last_hash": info.get("last_hash"),
            })
        except requests.RequestException as exc:
            infos.append({"peer": peer, "online": False, "error": str(exc)})
    return infos



@login_required
def network(request):
    """Отображает статус сети, соседей и визуализацию блокчейна."""
    if not request.user.is_superuser:
        raise PermissionDenied("Доступ запрещён")
    
    peers_info = _collect_peers_info()

    # Получаем подтверждённые блоки (финальные)
    confirmed_blocks = ChainBlock.objects.all().order_by('index')
    confirmed_indexes = set(confirmed_blocks.values_list('index', flat=True))

    # Показываем только те pending-блоки, которых ещё нет в ChainBlock
    pending_blocks = PendingBlock.objects.exclude(index__in=confirmed_indexes).order_by('index')

    # Собираем единую цепочку без дубликатов
    all_blocks = []
    for b in confirmed_blocks:
        css_class = 'genesis' if b.index == 0 else 'confirmed'
        all_blocks.append({
            'index': b.index,
            'type': b.type,
            'hash': b.hash,
            'status': 'confirmed',
            'approvals': '',
            'css_class': css_class,
        })
    for p in pending_blocks:
        css_class = 'rejected' if p.status == 'rejected' else 'pending'
        all_blocks.append({
            'index': p.index,
            'type': p.type,
            'hash': p.hash,
            'status': p.status,
            'approvals': len(p.approvals),
            'css_class': css_class,
        })

    # Сортируем по индексу
    all_blocks.sort(key=lambda x: x['index'])

    ctx = _node_meta()
    ctx.update({
        "peers_info": peers_info,
        "local_height": services.local_height(),
        "peer_nodes_setting": settings.PEERS,
        "pending": services.list_pending(),
        "all_blocks": all_blocks,
    })
    return render(request, "clinic/network.html", ctx)

def sync_doctor_patients_to_clinics(doctor_user):
    """Отправляет актуальный список пациентов врача на все клиники."""
    from clinic.models import DoctorProfile
    
    try:
        profile = DoctorProfile.objects.get(user=doctor_user)
        # Собираем username всех прикрепленных пациентов
        patient_usernames = list(profile.patients.values_list('username', flat=True))
    except DoctorProfile.DoesNotExist:
        patient_usernames = []

    payload = {
        "doctor_username": doctor_user.username,
        "patient_usernames": patient_usernames,
    }
    headers = {"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN}
    peers = getattr(settings, "PEERS", [])
    
    for peer_url in peers:
        try:
            requests.post(
                f"{peer_url}/clinic/internal/sync_doctor_patients",
                json=payload, 
                headers=headers, 
                timeout=5,
            )
        except requests.RequestException:
            pass


def debug_logs(request):
    """Страница просмотра логов (только в DEBUG режиме)."""
    if not settings.DEBUG:
        return HttpResponseForbidden("Debug logs are only available in DEBUG mode")
    
    # Фильтры из GET-параметров
    category = request.GET.get('category', '')
    level = request.GET.get('level', '')
    node_id = request.GET.get('node_id', '')
    search = request.GET.get('search', '')
    limit = int(request.GET.get('limit', '200'))
    
    qs = LogEntry.objects.all()
    if category:
        qs = qs.filter(category=category)
    if level:
        qs = qs.filter(level=level)
    if node_id:
        qs = qs.filter(node_id=node_id)
    if search:
        qs = qs.filter(message__icontains=search)
    
    logs = qs[:limit]
    
    # Получаем уникальные значения для фильтров
    all_categories = LogEntry.objects.values_list('category', flat=True).distinct()
    all_nodes = LogEntry.objects.values_list('node_id', flat=True).distinct()
    
    context = {
        'logs': logs,
        'category': category,
        'level': level,
        'node_id': node_id,
        'search': search,
        'limit': limit,
        'all_categories': all_categories,
        'all_nodes': all_nodes,
        'total_count': LogEntry.objects.count(),
    }
    return render(request, 'clinic/debug_logs.html', context)