import json

from django.conf import settings
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from . import services
from . import logger as log
from .models import ChainBlock, PendingBlock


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


# === КОНСЕНСУС: ШАГ 2 — фолловер получает propose и голосует ===

@csrf_exempt
@require_POST
def network_propose(request):
    """Лидер предлагает блок. Фолловер валидирует и шлет vote лидеру."""
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)

    ok, err = services.validate_incoming_block(data)
    if not ok:
        log.log_consensus('vote_reject', block_index=data.get("index"), details={'reason': err})
        _send_vote_to_leader(data["index"], False, err)
        return JsonResponse({"ok": False, "error": err}, status=400)

    try:
        if PendingBlock.objects.filter(index=int(data["index"])).exists():
            # Уже есть (возможно, дубль запроса) — считаем что валидно и голосуем
            _send_vote_to_leader(data["index"], True, "")
            return JsonResponse({"ok": True, "index": int(data["index"]), "existed": True})

        pending = PendingBlock.objects.create(
            index=int(data["index"]),
            type=data["type"],
            timestamp=data["timestamp"],
            prev_hash=data["prev_hash"],
            hash=data["hash"],
            payload=data["payload"],
            content_hash=data["content_hash"],
            proposed_by=data.get("proposed_by") or settings.NODE_ID,
            approvals=[],
            rejections=[],
            status="pending"
        )
        log.log_consensus('propose', block_index=pending.index, details={'status': 'validated_locally'})
    except Exception as e:
        log.log_consensus('vote_reject', block_index=data.get("index"), details={'reason': str(e)})
        return JsonResponse({"ok": False, "error": str(e)}, status=400)

    _send_vote_to_leader(data["index"], True, "")
    return JsonResponse({"ok": True, "index": pending.index})


def _send_vote_to_leader(index: int, vote: bool, reason: str):
    """Отправляет голос лидеру."""
    leader_id = getattr(settings, "LEADER_ID", "")
    for peer in getattr(settings, "PEERS", []):
        if leader_id and leader_id in peer:
            try:
                log.network_request(
                    'POST',
                    f"{peer.rstrip('/')}/clinic/network/vote",
                    json={
                        "index": index,
                        "vote": vote,
                        "reason": reason,
                        "node_id": settings.NODE_ID,
                    },
                    headers={"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN},
                    timeout=5
                )
            except Exception as e:
                log.log_network(
                    'POST',
                    f"{peer.rstrip('/')}/clinic/network/vote",
                    success=False,
                    details={'error': str(e)}
                )
            break


# === КОНСЕНСУС: ШАГ 3 — лидер принимает голоса ===

@csrf_exempt
@require_POST
def network_vote(request):
    """Только лидер принимает голоса и считает кворум."""
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    if not services.is_leader():
        return JsonResponse({"error": "only leader can collect votes"}, status=403)

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)

    try:
        ok, err = services.process_vote(
            index=int(data["index"]),
            node_id=data.get("node_id", "unknown"),
            vote=bool(data.get("vote")),
            reason=data.get("reason", ""),
        )
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)

    if not ok:
        log.log_consensus(
            'vote_reject' if not data.get("vote") else 'vote_approve',
            block_index=data.get("index"),
            node_id=data.get("node_id"),
            details={'reason': err}
        )
        return JsonResponse({"ok": False, "error": err}, status=400)

    log.log_consensus(
        'vote_approve' if data.get("vote") else 'vote_reject',
        block_index=data.get("index"),
        node_id=data.get("node_id")
    )
    return JsonResponse({"ok": True})


@csrf_exempt
@require_POST
def network_finalize(request):
    """Лидер уведомляет, что кворум достигнут. Фолловер фиксирует блок."""
    if not _check_token(request):
        return JsonResponse({"error": "forbidden"}, status=403)

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "bad json"}, status=400)

    index = int(data["index"])
    
    # Если блок уже в цепочке — всё ок, не ошибка
    if ChainBlock.objects.filter(index=index).exists():
        return JsonResponse({"ok": True, "status": "already_confirmed"})

    ok, err = services.finalize_pending(index)

    if not ok:
        # Если уже подтверждён или не найден — тоже считаем успехом
        if "already" in err.lower() or "not found" in err.lower():
            return JsonResponse({"ok": True, "status": "already_done"})
        return JsonResponse({"ok": False, "error": err}, status=400)

    log.log_block('finalize', index=index, details={'received_finalize': True})
    return JsonResponse({"ok": True, "status": "confirmed"})


# === Старые эндпоинты (для обратной совместимости) ===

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
        return JsonResponse({"ok": True, "index": res.index})
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=400)