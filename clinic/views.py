from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.contrib.auth.models import User
from django.contrib import messages
from django.http import HttpResponseForbidden

import requests

from . import services
from .models import DoctorProfile, ChainBlock, LogEntry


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
                "records": services.build_records_view(),
                "is_valid": is_valid,
                "error_info": error_info,
                "error": f"Пациент с именем {patient_name} не найден"
            })

        try:
            doctor_profile = request.user.doctor_profile
        except DoctorProfile.DoesNotExist:
            return render(request, "clinic/data.html", {
                "records": services.build_records_view(None),
                "is_valid": is_valid,
                "error_info": error_info,
                "error": "У текущего пользователя нет профиля врача",
            })

        if not doctor_profile.patients.filter(pk=target_patient.pk).exists():
            return render(request, "clinic/data.html", {
                "records": services.build_records_view(None),
                "is_valid": is_valid,
                "error_info": error_info,
                "error": f"Пациент {patient_name} не закреплён за вами",
            })

        payload = {
            "patient_name": patient_name,
            "diagnosis": request.POST.get("diagnosis"),
        }
        
        # --- ИСПРАВЛЕННЫЙ БЛОК ЛОГИКИ ---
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
        "records": services.build_records_view(),
        "is_valid": is_valid,
        "error_info": error_info,
    })


@login_required
def blocks(request):
    """Просмотр всей цепочки (все типы блоков)."""
    all_blocks = list(ChainBlock.objects.all().order_by("index"))
    is_valid, error_info = services.validate_chain()
    return render(request, "clinic/blocks.html", {
        "blocks": all_blocks,
        "is_valid": is_valid,
        "error_info": error_info,
    })


@login_required
def doctor_list(request):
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


def _broadcast_last_block():
    last = services._last_global()
    if last is None:
        return [{"peer": "—", "error": "локальная цепочка пуста"}]

    block = {
        "index": last.index,
        "prev_hash": last.prev_hash,
        "type": last.type,
        "timestamp": last.timestamp,
        "content_hash": last.content_hash,
        "payload": last.payload,
        "hash": last.hash,
    }
    results = []
    for peer in _peers():
        try:
            results.append({"peer": peer, **_post_block(peer, block)})
        except requests.RequestException as exc:
            results.append({"peer": peer, "status_code": None, "error": str(exc)})
    return results


def _sync_from_peers():
    local_index = services.local_height()
    report = []
    for peer in _peers():
        rep = {"peer": peer, "accepted": 0, "errors": []}
        try:
            info = _fetch_peer_height(peer)
            peer_height = int(info.get("height", -1))
            if peer_height <= local_index:
                report.append(rep)
                continue
            data = _fetch_peer_blocks(peer, since=local_index + 1)
            for block in data.get("blocks", []):
                ok, err = services.validate_incoming_block(block)
                if not ok:
                    rep["errors"].append({"index": block.get("index"), "error": err})
                    break
                services.add_block_from_dict(block)
                rep["accepted"] += 1
                local_index = block["index"]
        except requests.RequestException as exc:
            rep["errors"].append({"error": str(exc)})
        report.append(rep)
    return report


def _classify_error(text: str) -> str:
    """Грубая классификация ошибки для UI."""
    if not text:
        return "прочее"
    t = text.lower()
    if "timeout" in t or "timed out" in t:
        return "тайм-аут"
    if "mismatch" in t or "prev_hash" in t or "content_hash" in t or "hash" in t:
        return "некорректный блок / подмена"
    if "forbidden" in t or "token" in t:
        return "нет доступа (токен)"
    if "connection" in t or "refused" in t:
        return "узел недоступен"
    return "прочее"


@login_required
def network(request):
    peers_info = _collect_peers_info()
    sync_report = None
    broadcast_report = None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "sync":
            sync_report = _sync_from_peers()
        elif action == "broadcast_last":
            broadcast_report = _broadcast_last_block()

    if sync_report is not None:
        peers_info = _collect_peers_info()

    # обогащаем отчёты типом ошибки для шаблона
    if sync_report:
        for r in sync_report:
            for e in r.get("errors", []):
                e["kind"] = _classify_error(e.get("error", ""))
    if broadcast_report:
        for r in broadcast_report:
            r["kind"] = _classify_error(r.get("error", ""))

    ctx = _node_meta()
    ctx.update({
        "peers_info": peers_info,
        "sync_report": sync_report,
        "broadcast_report": broadcast_report,
        "local_height": services.local_height(),
        "peer_nodes_setting": settings.PEERS,
        "pending": services.list_pending(),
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