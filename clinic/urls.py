from django.conf import settings

from django.urls import path
from . import views, internal_views, network_views

urlpatterns = [
    path("", views.index, name="clinic-index"),
    path("data/", views.data, name="clinic-data"),
    path("blocks/", views.blocks, name="clinic-blocks"),
    path("doctor/", views.doctor_list, name="clinic-doctor-list"),
    path("doctor/assign/<int:patient_id>/", views.doctor_assign, name="clinic-doctor-assign"),
    path("internal/users", internal_views.sync_user, name="internal-sync-user"),
    path("internal/sync_doctor_patients", internal_views.sync_doctor_patients, name="internal-sync-doctor-patients"),

    path("network/", views.network, name="clinic-network"),
    path('network/height', network_views.network_height, name='network_height'),
    path('network/blocks', network_views.network_blocks, name='network_blocks'),
    path('network/propose', network_views.network_propose, name='network_propose'),
    path('network/vote', network_views.network_vote, name='network_vote'),
    path('network/finalize', network_views.network_finalize, name='network_finalize'),
    path('network/pending', network_views.network_pending, name='network_pending'),
    path('internal/propose_record', network_views.internal_propose_record, name='internal_propose_record'),
    path('network/confirm', network_views.network_confirm, name='network-confirm'),
    path('network/reject', network_views.network_reject, name='network-reject'),
]

if settings.DEBUG:
    urlpatterns += [
        path('debug/logs/', views.debug_logs, name='debug-logs'),
    ]