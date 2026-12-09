import hashlib

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction

from core import Block, BlockHeader
from core.block import canonical_json

from . import logger as log
from .models import ChainBlock, DoctorProfile, PendingBlock

GENESIS_PREV_HASH = "0" * 64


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


def _last_global():
    return ChainBlock.objects.order_by("-index").first()


@transaction.atomic
def _ensure_genesis():
    if ChainBlock.objects.exists():
        return
    header = BlockHeader(prev_hash=GENESIS_PREV_HASH, type="genesis")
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
    header = BlockHeader(prev_hash=last.hash, type=type_)
    block = Block(index=last.index + 1, header=header, payload=block_payload)
    
    log.log_block('create', index=block.index, details={
        'type': type_,
        'patient': patient.username if patient else None,
        'is_leader': is_leader(),
    })
    
    if is_leader():
        result = ChainBlock.objects.create(
            patient=patient,
            index=block.index,
            timestamp=block.header.timestamp,
            prev_hash=block.header.prev_hash,
            hash=block.hash,
            type=block.header.type,
            payload=block.payload,
            content_hash=block.header.content_hash,
        )
        log.log_block('finalize', index=block.index, details={'direct_write': True})
        return result
    else:
        if PendingBlock.objects.filter(index=block.index).exists():
            log.log_block('reject', index=block.index, details={'reason': 'already_pending'})
            raise ValueError(f"Блок #{block.index} уже ожидает подтверждения.")
            
        result = PendingBlock.objects.create(
            index=block.index,
            type=block.header.type,
            timestamp=block.header.timestamp,
            prev_hash=block.header.prev_hash,
            hash=block.hash,
            payload=block.payload,
            content_hash=block.header.content_hash,
            proposed_by=settings.NODE_ID,
            approvals=[settings.NODE_ID],
            status="pending"
        )
        log.log_block('pending', index=block.index, details={'status': 'awaiting_consensus'})
        return result


def list_blocks(patient=None):
    qs = ChainBlock.objects.all().order_by("index")
    if patient:
        # === Фильтруем по username из payload ИЛИ по patient_id ===
        qs = qs.filter(payload__patient_username=patient.username) | qs.filter(patient=patient)
    return list(qs)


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


def build_records_view(patient=None):
    all_blocks = list(ChainBlock.objects.all().order_by("index"))
    by_index = {b.index: b for b in all_blocks}
    records = []
    for b in all_blocks:
        if b.type != "medical_record":
            continue
        
        # === Фильтрация по username из payload ===
        if patient:
            block_username = b.payload.get("patient_username")
            # Показываем запись, если username совпадает ИЛИ patient_id совпадает (для старых записей)
            if block_username != patient.username and b.patient_id != patient.id:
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


def list_all_patients():
    return User.objects.filter(doctor_profile__isnull=True).order_by("username")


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


# ---------- PENDING / КОНСЕНСУС ----------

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
        # === Восстанавливаем patient при подтверждении ===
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