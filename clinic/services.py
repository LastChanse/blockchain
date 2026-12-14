from datetime import datetime, timezone
import hashlib
import requests
import threading


from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction

from core import Block, BlockHeader
from core.block import canonical_json

from . import logger as log
from .models import ChainBlock, DoctorProfile, PendingBlock

GENESIS_PREV_HASH = "0" * 64


class _ForwardedResult:
    """Фиктивный объект, чтобы views.py думал, что блок создан локально."""
    def __init__(self, index):
        self.index = index
        self.status = 'pending'

def is_leader() -> bool:
    return settings.NODE_ID == getattr(settings, "LEADER_ID", "")


def leader_url() -> str | None:
    if is_leader():
        return None
    leader_id = getattr(settings, "LEADER_ID", "")
    for peer in getattr(settings, "PEERS", []):
        if leader_id and leader_id in peer:
            return peer.rstrip("/")
    return None


def quorum_size() -> int:
    return int(getattr(settings, "QUORUM", 2))

@transaction.atomic
def _ensure_genesis():
    if ChainBlock.objects.exists():
        return
    
    # Фиксированный timestamp для детерминированного genesis
    fixed_timestamp = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc).isoformat()
    
    header = BlockHeader(prev_hash=GENESIS_PREV_HASH, type="genesis", timestamp=fixed_timestamp)
    block = Block(index=0, header=header, payload={"msg": "genesis"})
    
    ChainBlock.objects.create(
        patient=None,
        index=0,
        timestamp=block.header.timestamp,
        prev_hash=block.header.prev_hash,
        hash=block.hash,
        type=block.header.type,
        payload=block.payload,
        content_hash=block.header.content_hash,
    )


@transaction.atomic
def add_block(patient, type_, payload, content_hash=""):
    _ensure_genesis()

    block_payload = dict(payload) if payload else {}
    if patient:
        block_payload["patient_username"] = patient.username

    last = ChainBlock.objects.select_for_update().order_by("-index").first()
    next_index = last.index + 1

    # Защита от гонки при двойном клике
    if PendingBlock.objects.filter(index=next_index).exists():
        raise ValueError(f"Блок #{next_index} уже находится в процессе согласования. Подождите пару секунд.")

    header = BlockHeader(prev_hash=last.hash, type=type_)
    block = Block(index=next_index, header=header, payload=block_payload)

    log.log_block('create', index=block.index, details={
        'type': type_,
        'patient': patient.username if patient else None,
        'is_leader': is_leader(),
    })

    if is_leader():
        pending = PendingBlock.objects.create(
            index=block.index,
            type=block.header.type,
            timestamp=block.header.timestamp,
            prev_hash=block.header.prev_hash,
            hash=block.hash,
            payload=block.payload,
            content_hash=block.header.content_hash,
            proposed_by=settings.NODE_ID,
            approvals=[settings.NODE_ID],
            status='pending'
        )

        log.log_block('pending', index=block.index, details={
            'status': 'awaiting_consensus',
            'approvals': [settings.NODE_ID],
        })

        # Рассылаем propose только после успешного коммита транзакции
        transaction.on_commit(lambda b=block: _broadcast_propose(b))
        return pending
    else:
        # === МЫ НЕ ЛИДЕР. ПЕРЕСЫЛАЕМ ЗАПРОС ЛИДЕРУ ===
        leader_url_val = leader_url()
        if not leader_url_val:
            raise ValueError("Не удалось определить адрес лидера для пересылки записи.")
        
        payload_to_send = dict(payload) if payload else {}
        if patient:
            payload_to_send["patient_username"] = patient.username
            
        data_to_send = {
            "patient_id": patient.id if patient else None,
            "patient_username": patient.username if patient else None,
            "type": type_,
            "payload": payload_to_send,
            "content_hash": content_hash
        }
        
        log.log_network('POST', f"{leader_url_val}/clinic/internal/propose_record", details={'action': 'forward_to_leader'})
        
        try:
            response = log.network_request(
                'POST',
                f"{leader_url_val}/clinic/internal/propose_record",
                json=data_to_send,
                headers={"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN},
                timeout=5
            )
            res_data = response.json()
            if response.status_code == 200 and res_data.get("ok"):
                log.log_block('pending', index=res_data.get("index"), details={'forwarded_to': leader_url_val})
                # Возвращаем фиктивный объект, чтобы views.py успешно сделал redirect
                return _ForwardedResult(res_data.get("index"))
            else:
                raise ValueError(f"Ошибка на лидере: {res_data.get('error', 'Unknown error')}")
        except requests.exceptions.ConnectionError as e:
            log.log_network('POST', f"{leader_url_val}/clinic/internal/propose_record", success=False, details={'error': 'leader_unreachable'})
            raise ValueError("Лидер недоступен. Создание записей временно невозможно.")
        except requests.exceptions.Timeout:
            log.log_network('POST', f"{leader_url_val}/clinic/internal/propose_record", success=False, details={'error': 'leader_timeout'})
            raise ValueError("Лидер не отвечает (таймаут соединения). Попробуйте позже.")
        except requests.exceptions.RequestException as e:
            log.log_network('POST', f"{leader_url_val}/clinic/internal/propose_record", success=False, details={'error': str(e)})
            raise ValueError(f"Ошибка связи с лидером: {type(e).__name__}")
        except ValueError:
            raise
        except Exception as e:
            log.log_network('POST', f"{leader_url_val}/clinic/internal/propose_record", success=False, details={'error': str(e)})
            raise ValueError(f"Не удалось переслать запись лидеру: {e}")
        
def _broadcast_propose(block):
    """Лидер рассылает propose всем нодам из PEERS."""
    data = {
        "index": block.index,
        "prev_hash": block.header.prev_hash,
        "type": block.header.type,
        "timestamp": block.header.timestamp,
        "content_hash": block.header.content_hash,
        "payload": block.payload,
        "hash": block.hash,
        "proposed_by": settings.NODE_ID
    }

    def send_to_peer(peer):
        try:
            log.network_request(
                'POST',
                f"{peer.rstrip('/')}/clinic/network/propose",
                json=data,
                headers={"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN},
                timeout=5
            )
        except Exception as e:
            log.log_network(
                'POST',
                f"{peer.rstrip('/')}/clinic/network/propose",
                success=False,
                details={'error': str(e)}
            )

    threads = []
    for peer in getattr(settings, "PEERS", []):
        if settings.NODE_ID in peer:
            continue  # Не отправляем сами себе
        t = threading.Thread(target=send_to_peer, args=(peer,), daemon=True)
        t.start()
        threads.append(t)


def process_vote(index: int, node_id: str, vote: bool, reason: str = ""):
    if not is_leader():
        raise PermissionError("Только лидер может собирать голоса")

    with transaction.atomic():
        try:
            p = PendingBlock.objects.select_for_update().get(index=index)
        except PendingBlock.DoesNotExist:
            return False, "Pending block not found"

        if p.status != 'pending':
            if p.status == 'confirmed':
                return True, "Already confirmed"
            return False, f"Block is already {p.status}"

        if vote:
            if node_id not in p.approvals:
                p.approvals = list(p.approvals) + [node_id]
                p.save(update_fields=["approvals"])
        else:
            p.rejections = list(p.rejections) + [{"node_id": node_id, "reason": reason}]
            p.status = 'rejected'
            p.save(update_fields=["rejections", "status"])
            return False, f"Rejected by {node_id}: {reason}"

        current_approvals = len(p.approvals)
        required_quorum = quorum_size()

        if current_approvals >= required_quorum:
            log.log_consensus('quorum_reached', block_index=index, details={'approvals': p.approvals})
            _do_finalize_pending(p)
            _broadcast_finalize(index)

        return True, None


def finalize_pending(index: int):
    """Вызывается фолловером после получения finalize от лидера."""
    with transaction.atomic():
        try:
            p = PendingBlock.objects.select_for_update().get(index=index)
        except PendingBlock.DoesNotExist:
            return False, "Pending block not found"

        # Если блок уже подтверждён — это успех (идемпотентность), а не ошибка!
        if p.status == 'confirmed':
            return True, "Already confirmed"
            
        # Если блок был отклонён — тогда да, это ошибка
        if p.status == 'rejected':
            return False, f"Block is already rejected"

        _do_finalize_pending(p)
    return True, None


def _do_finalize_pending(p: PendingBlock):
    """Внутренний helper: переносит PendingBlock в ChainBlock."""
    patient_username = p.payload.get("patient_username")
    patient = None
    if patient_username:
        try:
            patient = User.objects.get(username=patient_username)
        except User.DoesNotExist:
            pass

    if not ChainBlock.objects.filter(index=p.index).exists():
        ChainBlock.objects.create(
            patient=patient,
            index=p.index,
            timestamp=p.timestamp,
            prev_hash=p.prev_hash,
            hash=p.hash,
            type=p.type,
            payload=p.payload,
            content_hash=p.content_hash,
        )
    
    p.status = 'confirmed'
    p.save(update_fields=["status"])

    log.log_block('finalize', index=p.index, details={'consensus': True})


def _broadcast_finalize(index: int):
    """Лидер уведомляет все ноды, что блок зафиксирован."""
    def send_to_peer(peer):
        try:
            log.network_request(
                'POST',
                f"{peer.rstrip('/')}/clinic/network/finalize",
                json={"index": index},
                headers={"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN},
                timeout=5
            )
        except Exception as e:
            log.log_network(
                'POST',
                f"{peer.rstrip('/')}/clinic/network/finalize",
                success=False,
                details={'error': str(e)}
            )

    threads = []
    for peer in getattr(settings, "PEERS", []):
        if settings.NODE_ID in peer:
            continue
        t = threading.Thread(target=send_to_peer, args=(peer,), daemon=True)
        t.start()
        threads.append(t)


# === Прочие функции ===


def _recompute(b):
    body = {
        "index": b.index,
        "prev_hash": b.prev_hash,
        "type": b.type,
        "timestamp": b.timestamp,
        "content_hash": b.content_hash,
        "payload": b.payload,
    }
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def build_records_view(user=None):
    """
    Возвращает записи с учётом прав:
    - Суперпользователь: все записи
    - Врач: записи только своих пациентов
    - Пациент: только свои записи
    - Без user: пустой список (безопасность)
    """
    if not user:
        return []

    all_blocks = list(ChainBlock.objects.all().order_by("index"))
    by_index = {b.index: b for b in all_blocks}
    records = []

    for b in all_blocks:
        if b.type != "medical_record":
            continue

        block_patient_id = b.patient_id
        block_username = b.payload.get("patient_username")

        # СУПЕРПОЛЬЗОВАТЕЛЬ — видит всё
        if user.is_superuser:
            pass

        # ВРАЧ — видит записи только своих пациентов
        elif is_doctor(user):
            try:
                profile = user.doctor_profile
                if not profile.patients.filter(pk=block_patient_id).exists():
                    continue
            except DoctorProfile.DoesNotExist:
                continue

        # ПАЦИЕНТ — видит только свои записи
        else:
            if block_patient_id != user.id and block_username != user.username:
                continue

        recomputed = _recompute(b)
        match = "OK" if b.hash == recomputed else "BROKEN"
        if b.index == 0:
            prev_link = "-"
        else:
            prev = by_index.get(b.index - 1)
            prev_link = "OK" if prev and b.prev_hash == prev.hash else "BROKEN"
        
        records.append({
            "patient_name": b.payload.get("patient_name"),
            "diagnosis": b.payload.get("diagnosis"),
            "index": b.index,
            "hash_short": f"{b.hash[:12]}...",
            "hash_full": b.hash,
            "recomputed_short": f"{recomputed[:12]}...",
            "match": match,
            "prev_link": prev_link,
        })
    
    return records


def is_doctor(user):
    return DoctorProfile.objects.filter(user=user).exists()


def get_or_create_doctor(user):
    profile, _ = DoctorProfile.objects.get_or_create(user=user)
    return profile

def list_available_patients(doctor_user):
    profile = get_or_create_doctor(doctor_user)
    return User.objects.filter(doctor_profile__isnull=True).exclude(
        assigned_doctors=profile
    ).order_by("username")


def assign_patient(doctor_user, patient_id):
    profile = get_or_create_doctor(doctor_user)
    profile.patients.add(User.objects.get(pk=patient_id))


def list_doctor_patients(doctor_user):
    profile = DoctorProfile.objects.filter(user=doctor_user).first()
    return list(profile.patients.all()) if profile else []


def validate_chain():
    blocks = list(ChainBlock.objects.all().order_by("index"))
    if not blocks:
        return True, None
    by_index = {b.index: b for b in blocks}
    for b in blocks:
        if b.index > 0 and (b.index - 1) not in by_index:
            error_info = {"index": b.index, "error": f"Пропущен предыдущий блок (ожидался индекс {b.index - 1})"}
            log.log_block('validate', index=b.index, success=False, details=error_info)
            return False, error_info
        recomputed = _recompute(b)
        if b.hash != recomputed:
            error_info = {"index": b.index, "error": f"Хэш блока не совпадает! В БД: {b.hash[:8]}..., Пересчитан: {recomputed[:8]}..."}
            log.log_block('validate', index=b.index, success=False, details=error_info)
            return False, error_info
        if b.index > 0:
            prev = by_index[b.index - 1]
            if b.prev_hash != prev.hash:
                error_info = {"index": b.index, "error": f"Ссылка на предыдущий блок неверна!"}
                log.log_block('validate', index=b.index, success=False, details=error_info)
                return False, error_info
        if b.type == "medical_record" and b.content_hash:
            recomputed_content_hash = hashlib.sha256(
                canonical_json(b.payload).encode("utf-8")
            ).hexdigest()
            if b.content_hash != recomputed_content_hash:
                error_info = {"index": b.index, "error": "Хэш содержимого записи не совпадает!"}
                log.log_block('validate', index=b.index, success=False, details=error_info)
                return False, error_info

    log.log_block('validate', index=blocks[-1].index, success=True, details={'total_blocks': len(blocks)})
    return True, None


def local_height():
    last = ChainBlock.objects.order_by("-index").first()
    return last.index if last else -1


def local_last_hash():
    last = ChainBlock.objects.order_by("-index").first()
    return last.hash if last else GENESIS_PREV_HASH


def validate_incoming_block(data):
    _ensure_genesis()

    required = ("index", "prev_hash", "type", "timestamp", "content_hash", "payload", "hash")
    for field in required:
        if field not in data:
            return False, f"missing field: {field}"

    try:
        index = int(data["index"])
    except (TypeError, ValueError):
        return False, "index is not an integer"

    try:
        header = BlockHeader(
            prev_hash=data["prev_hash"],
            type=data["type"],
            timestamp=data["timestamp"],
            content_hash=data["content_hash"],
        )
        block = Block(index=index, header=header, payload=data["payload"])
        computed_hash = block.compute_hash()
    except Exception as e:
        return False, f"cannot rebuild block: {e}"

    if computed_hash != data["hash"]:
        return False, f"hash mismatch: sent={data['hash'][:12]}…, computed={computed_hash[:12]}…"

    if data["type"] == "medical_record" and data["content_hash"]:
        recomputed_ch = hashlib.sha256(
            canonical_json(data["payload"]).encode("utf-8")
        ).hexdigest()
        if data["content_hash"] != recomputed_ch:
            return False, "content_hash mismatch: payload подменён"

    expected_index = local_height() + 1
    if index != expected_index:
        return False, f"index gap: expected {expected_index}, got {index}"

    expected_prev = local_last_hash()
    if data["prev_hash"] != expected_prev:
        return False, f"prev_hash mismatch: expected {expected_prev[:12]}…, got {data['prev_hash'][:12]}…"

    return True, None


def add_block_from_dict(data):
    _ensure_genesis()
    
    patient_username = data.get("payload", {}).get("patient_username")
    patient = None
    if patient_username:
        try:
            patient = User.objects.get(username=patient_username)
        except User.DoesNotExist:
            log.log_block('receive', index=data.get("index"), success=False, details={
                'reason': 'patient_not_found',
                'username': patient_username,
            })

    result = ChainBlock.objects.create(
        patient=patient,
        index=int(data["index"]),
        timestamp=data["timestamp"],
        prev_hash=data["prev_hash"],
        hash=data["hash"],
        type=data["type"],
        payload=data["payload"],
        content_hash=data["content_hash"],
    )

    log.log_block('receive', index=result.index, details={
        'patient': patient_username,
        'type': data["type"],
    })
    return result


# === Статус pending (для UI) ===

def list_pending():
    return [
        {
            "index": p.index,
            "status": p.status,
            "type": p.type,
            "proposed_by": p.proposed_by,
            "approvals": p.approvals,
            "rejections": p.rejections,
            "approvals_count": len(p.approvals),
            "quorum": quorum_size(),
        }
        for p in PendingBlock.objects.filter(status=PendingBlock.STATUS_PENDING).order_by("index")
    ]


# === Старые функции (оставляем для обратной совместимости с sync_chain и т.п.) ===

@transaction.atomic
def confirm_pending(index: int, node_id: str) -> tuple[bool, str | None]:
    try:
        p = PendingBlock.objects.select_for_update().get(index=index)
    except PendingBlock.DoesNotExist:
        return False, "no pending for this index"

    if p.status != PendingBlock.STATUS_PENDING:
        return False, f"pending is {p.status}"

    if node_id not in p.approvals:
        p.approvals = list(p.approvals) + [node_id]
        p.save(update_fields=["approvals"])

    if len(p.approvals) >= quorum_size():
        patient_username = p.payload.get("patient_username")
        patient = None
        if patient_username:
            try:
                patient = User.objects.get(username=patient_username)
            except User.DoesNotExist:
                pass

        if not ChainBlock.objects.filter(index=p.index).exists():
            ChainBlock.objects.create(
                patient=patient,
                index=p.index,
                timestamp=p.timestamp,
                prev_hash=p.prev_hash,
                hash=p.hash,
                type=p.type,
                payload=p.payload,
                content_hash=p.content_hash,
            )
        p.status = PendingBlock.STATUS_CONFIRMED
        p.save(update_fields=["status"])
    return True, None


@transaction.atomic
def reject_pending(index: int, node_id: str, reason: str) -> tuple[bool, str | None]:
    try:
        p = PendingBlock.objects.select_for_update().get(index=index)
    except PendingBlock.DoesNotExist:
        return False, "no pending for this index"

    if p.status != PendingBlock.STATUS_PENDING:
        return False, f"pending is {p.status}"

    p.rejections = list(p.rejections) + [{"node_id": node_id, "reason": reason}]
    p.status = PendingBlock.STATUS_REJECTED
    p.save(update_fields=["rejections", "status"])
    return True, None