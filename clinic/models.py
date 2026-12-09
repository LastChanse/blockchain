from django.conf import settings
from django.db import models


class ChainBlock(models.Model):
    patient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="chain_blocks",
        null=True,
        blank=True
    )
    index = models.PositiveIntegerField(unique=True) 
    timestamp = models.CharField(max_length=64)
    prev_hash = models.CharField(max_length=64)
    hash = models.CharField(max_length=64)
    type = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=64, blank=True, default="")
    payload = models.JSONField(default=dict)

    class Meta:
        ordering = ("index",)


class DoctorProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="doctor_profile",
    )
    patients = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="assigned_doctors",
    )


class PendingBlock(models.Model):
    """Блок, предложенный лидером и ожидающий подтверждений."""
    STATUS_PENDING = "pending"
    STATUS_CONFIRMED = "confirmed"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = (
        (STATUS_PENDING, "pending"),
        (STATUS_CONFIRMED, "confirmed"),
        (STATUS_REJECTED, "rejected"),
    )

    index = models.PositiveIntegerField(unique=True)
    type = models.CharField(max_length=64, default="medical_record")
    timestamp = models.CharField(max_length=64)
    prev_hash = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=64, blank=True, default="")
    payload = models.JSONField(default=dict)
    hash = models.CharField(max_length=64)

    proposed_by = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    approvals = models.JSONField(default=list)
    rejections = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("index",)

class LogEntry(models.Model):
    """Запись лога для отладки распределенной системы."""
    LEVEL_CHOICES = [
        ('info', 'Info'),
        ('warning', 'Warning'),
        ('error', 'Error'),
        ('success', 'Success'),
    ]
    CATEGORY_CHOICES = [
        ('auth', 'Authentication'),
        ('sync', 'Synchronization'),
        ('block', 'Blockchain'),
        ('consensus', 'Consensus'),
        ('network', 'Network'),
        ('system', 'System'),
    ]
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    level = models.CharField(max_length=10, choices=LEVEL_CHOICES, default='info')
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, db_index=True)
    node_id = models.CharField(max_length=64, db_index=True)
    message = models.TextField()
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['-timestamp', 'category']),
            models.Index(fields=['node_id', 'category']),
        ]

    def __str__(self):
        return f"[{self.level.upper()}] {self.node_id}: {self.message[:50]}"