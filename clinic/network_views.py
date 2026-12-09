import json

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from . import services
from .models import ChainBlock


def _check_token(request):
    return request.headers.get("X-Internal-Token", "") == settings.INTERNAL_SYNC_TOKEN


@require_GET
def network_height(request):
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    return JsonResponse({
        "node_id": settings.NODE_ID,
        "height": services.local_height(),
        "last_hash": services.local_last_hash(),
        "is_leader": services.is_leader(),
        "leader_id": getattr(settings, "LEADER_ID", ""),
        "quorum": services.quorum_size(),
    })


@csrf_exempt
@require_http_methods(["GET", "POST"])
def network_blocks(request):
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)

    if request.method == "GET":
        try:
            from_index = int(request.GET.get("from", "0"))
        except ValueError:
            return JsonResponse({"error": "from must be integer"}, status=400)
        qs = ChainBlock.objects.filter(index__gte=from_index).order_by("index")
        blocks = [
            {
                "index": b.index,
                "prev_hash": b.prev_hash,
                "type": b.type,
                "timestamp": b.timestamp,
                "content_hash": b.content_hash,
                "payload": b.payload,
                "hash": b.hash,
            }
            for b in qs
        ]
        return JsonResponse({"blocks": blocks})

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)

    ok, err = services.validate_incoming_block(data)
    if not ok:
        return JsonResponse({"ok": False, "error": err}, status=400)

    services.add_block_from_dict(data)
    return JsonResponse({"ok": True, "index": data["index"]})


@csrf_exempt
@require_POST
def network_propose(request):
    """Лидер предлагает блок."""
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)

    ok, err = services.validate_incoming_block(data)
    if not ok:
        return JsonResponse({"ok": False, "error": err}, status=400)

    try:
        # Создаем PendingBlock вручную
        from .models import PendingBlock
        if PendingBlock.objects.filter(index=int(data["index"])).exists():
            return JsonResponse({"ok": False, "error": "pending already exists"}, status=409)
        
        pending = PendingBlock.objects.create(
            index=int(data["index"]),
            type=data["type"],
            timestamp=data["timestamp"],
            prev_hash=data["prev_hash"],
            hash=data["hash"],
            payload=data["payload"],
            content_hash=data["content_hash"],
            proposed_by=data.get("proposed_by") or settings.NODE_ID,
            approvals=[settings.NODE_ID],
            status="pending"
        )
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)

    return JsonResponse({"ok": True, "index": pending.index})


@csrf_exempt
@require_POST
def network_confirm(request):
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)
    ok, err = services.confirm_pending(int(data["index"]), node_id=settings.NODE_ID)
    if not ok:
        return JsonResponse({"ok": False, "error": err}, status=400)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_POST
def network_reject(request):
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)
    ok, err = services.reject_pending(
        int(data["index"]),
        node_id=settings.NODE_ID,
        reason=data.get("reason", "no reason"),
    )
    if not ok:
        return JsonResponse({"ok": False, "error": err}, status=400)
    return JsonResponse({"ok": True})


@require_GET
def network_pending(request):
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    return JsonResponse({"pending": services.list_pending()})

@csrf_exempt
@require_POST
def internal_propose_record(request):
    """Внутренний эндпоинт ТОЛЬКО для лидера. Принимает данные от фолловеров."""
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    if not services.is_leader():
        return JsonResponse({"error": "only leader accepts records"}, status=403)
        
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)
        
    patient = None
    if data.get("patient_id"):
        try:
            patient = User.objects.get(pk=data["patient_id"])
        except User.DoesNotExist:
            return JsonResponse({"error": "patient not found"}, status=400)
    
    # === ЭТАП 1: Передаем payload с patient_username ===
    payload = data.get("payload", {})
    if data.get("patient_username"):
        payload["patient_username"] = data["patient_username"]
            
    try:
        res = services.add_block(
            patient=patient,
            type_=data["type"],
            payload=payload,
            content_hash=data.get("content_hash", "")
        )
        return JsonResponse(res)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=400)