# Разработка

## Структура кода

```
clinic/                 # приложение «Узел клиники»
├── models.py           # ChainBlock, PendingBlock, DoctorProfile, LogEntry
├── services.py         # создание блоков, консенсус, валидация, sync-хелперы
├── network_views.py    # /network/height, /network/blocks, /network/propose, /network/vote
├── internal_views.py   # /internal/users (синхронизация пользователей с порталом)
├── views.py            # пользовательские страницы клиники
└── management/commands/sync_chain.py

portal/                 # приложение «Портал пациента»
├── models.py           # Clinic
└── views.py            # регистрация, список клиник

config/                 # настройки Django (settings.py, urls.py)
static/js/crypto.js     # клиентское шифрование (ключи пациента)
core/                   # Block, BlockHeader, canonical_json (общая логика блокчейна)
```

## Ключевые модули

### `clinic/services.py`

Содержит всю логику работы с цепочкой:

*   `_ensure_genesis()` — создаёт genesis-блок, если цепочка пуста.
*   `add_block(patient, type_, payload, content_hash)` — создаёт новый блок. Если узел — лидер, создаёт `PendingBlock` и рассылает `propose`; если нет — пересылает запрос лидеру.
*   `validate_incoming_block(data)` — проверяет блок, пришедший от пира (обязательные поля, индекс, хеш, `content_hash`).
*   `is_leader()`, `leader_url()`, `quorum_size()` — хелперы консенсуса.

### `clinic/models.py`

*   `ChainBlock` — зафиксированный блок (индекс, `prev_hash`, `hash`, `type`, `payload`, `content_hash`).
*   `PendingBlock` — блок, предложенный лидером и ожидающий голосов (`status`, `approvals`, `rejections`).
*   `LogEntry` — запись лога для отладки распределённой системы (категории: `sync`, `consensus`, `block` и т.д.).

### `clinic/network_views.py`

Эндпоинты для обмена между узлами. Все защищены `X-Internal-Token`. Подробное описание запросов и ответов — в [`API.md`](../API.md).
