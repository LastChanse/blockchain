# Blockchain консорциум клиник

Django + PostgreSQL: портал пациента и три узла клиник с обменом цепочками по HTTP.

## Навигация

1. [Архитектура](#1-архитектура)
2. [Требования](#2-требования)
3. [Быстрый старт](#3-быстрый-старт)
4. [Структура проекта](#4-структура-проекта)
5. [Docker: команды](#5-docker-команды)
6. [Тесты и сценарии](#6-тесты-и-сценарии)
7. [API](#7-api)

---

## 1. Архитектура

| Сервис | Роль | URL | БД |
|---|---|---|---|
| portal | регистрация, список клиник | http://localhost:8080 | portal |
| node0  | узел клиники 0 | http://localhost:8081 | node0 |
| node1  | узел клиники 1 | http://localhost:8082 | node1 |
| node2  | узел клиники 2 | http://localhost:8083 | node2 |
| db     | PostgreSQL 16 (4 БД) | внутренняя сеть `db:5432` | — |

- Один `postgres:16-alpine`, четыре БД (`portal`, `node0..2`) создаются из `docker/initdb/01-databases.sql` при первом старте тома.
- Портал синхронизирует пользователей во все узлы: `POST /clinic/internal/users`.
- Узлы синхронизируют цепочки: `sync_chain` → `GET /clinic/network/height`, `GET /clinic/network/blocks`, `POST /clinic/network/blocks`.
- Внутренние вызовы защищены заголовком `X-Internal-Token` (значение `INTERNAL_SYNC_TOKEN` из `.env`).

## 2. Требования

- Docker Desktop (Windows/macOS/Linux) с Docker Compose v2.
- PowerShell 5+ (Windows) или bash (Linux/macOS).
- Свободные порты `8080..8083`.

## 3. Быстрый старт

Из корня проекта:

ВНИМАНИЕ СЛЕДУЮЩУЮ КОМАНДУ ВЫПОЛНЯТЬ ТОЛЬКО ПРИ ОТСУТСТВИИ У ВАС СВОЕГО ФАЙЛА `.env`

```powershell
copy .env.example .env
```

Сборка и запуск

Для разработки
ВНИМАНИЕ ПЕРЕД ПЕРЕСБОРКОЙ ПРОВЕРЬ НЕ ПРИМЕНИЛИСЬ ЛИ ИЗМЕНЕНИЯ ИЗ КОДА АВТОМАТИЧЕСКИ

```powershell
docker compose build --no-cache
```

Для запуска на сервере

```powershell
docker compose up -d
docker compose ps
```


Ожидаемо: 5 контейнеров в состоянии `running` (db — `healthy`).

Проверка в браузере:
- портал — http://localhost:8080/portal/
- клиника 0 — http://localhost:8081/clinic/
- клиника 1 — http://localhost:8082/clinic/
- клиника 2 — http://localhost:8083/clinic/

Регистрация и вход: зарегистрируйтесь на портале (`/portal/register/`), затем войдите с теми же учётными данными в любой клинике. Пользователь синхронизируется во все узлы автоматически.

## 4. Структура проекта

```
blockchain-dev/
│
├── clinic/                              # Приложение «Клиника»
│   ├── migrations/
│   ├── templates/clinic/
│   ├── management/commands/sync_chain.py
│   ├── internal_views.py                # POST /internal/users
│   ├── network_views.py                 # /network/height, /network/blocks
│   ├── models.py                        # ChainBlock, DoctorProfile
│   ├── services.py                      # цепочка, валидация, sync-хелперы
│   ├── urls.py
│   └── views.py
│
├── config/                              # Настройки Django
│   ├── settings.py
│   ├── urls.py
│   └── wsgi.py
│
├── portal/                              # Приложение «Портал пациента»
│   ├── migrations/
│   ├── templates/portal/
│   ├── models.py                        # Clinic
│   ├── urls.py
│   └── views.py
│
├── scripts/                             # PowerShell-утилиты
│   ├── generate_nodes.py
│   ├── rebuild.ps1
│   ├── restart.ps1
│   ├── stop.ps1
│   ├── start.ps1
│   └── reset.ps1
│
├── static/                              # CSS, JS
│   ├── css/style.css
│   └── js/{api.js,crypto.js}
│
├── docker/initdb/01-databases.sql
├── .env.example
├── docker-compose.yml
├── Dockerfile
├── manage.py
├── README.md
├── API.md
└── requirements.txt
```

## 5. Docker: команды

Все команды — из корня проекта.

| Задача | Команда |
|---|---|
| Первый запуск / после правки `.py`, `Dockerfile`, `requirements.txt` | `.\scripts\rebuild.ps1` |
| Перезапуск без пересборки (после правки `.env`) | `.\scripts\restart.ps1` |
| Остановить | `.\scripts\stop.ps1` |
| Запустить обратно | `.\scripts\start.ps1` |
| Полный сброс (данные пропадут) | `.\scripts\reset.ps1` |
| Логи всех сервисов | `docker compose logs -f --tail=100` |
| Логи одного сервиса | `docker compose logs -f portal` |
| Статус | `docker compose ps` |
| Shell Django на портале | `docker compose exec portal python manage.py shell` |
| Shell Django на узле | `docker compose exec node0 python manage.py shell` |
| psql в БД узла | `docker compose exec db psql -U clinic -d node0` |
| Список БД | `docker compose exec db psql -U clinic -d portal -c "\l"` |

Правило: правка `.py`/`Dockerfile`/`requirements.txt` → `rebuild.ps1`. Правка `.env` → `restart.ps1`. Правка `docker-compose.yml` → `docker compose up -d`.

Для итеративной разработки без пересборки добавьте в `docker-compose.yml` для `portal` и узлов:

```yaml
    volumes:
      - .:/app
```

## 6. Тесты и сценарии

Все команды — из корня проекта. `TOKEN` ниже — значение `INTERNAL_SYNC_TOKEN` из `.env` (по умолчанию `change-me-internal-token`).

### 1. Слом хэша отображается

Ломаем `payload` блока `index=1` **на `node0`** и показываем, что `validate_chain()` возвращает `False`.

```powershell
docker compose exec node0 python manage.py shell -c "from clinic.models import ChainBlock; b=ChainBlock.objects.get(index=1); p=dict(b.payload); p['diagnosis']='TAMPERED'; b.payload=p; b.save(); print('payload changed ->', b.payload)"

docker compose exec node0 python manage.py shell -c "from clinic import services; print('valid after tamper:', services.validate_chain())"
```

**Ожидаемо:**

```
payload changed -> {'diagnosis': 'TAMPERED', 'patient_name': 'test123'}
valid after tamper: (False, {'index': 1, 'error': 'Хэш блока не совпадает! В БД: 47a005a2..., Пересчитан: cf9d2b87...'})
```

Также видно в UI: `/clinic/blocks/` — блок помечен `BROKEN`, `/clinic/network/` — общая картина.

---

### 2. Восстановление хэша

Чиним `node0`: удаляем повреждённый блок и забираем эталонный `index=1` у живого пира (`node1`), затем `add_block_from_dict` пересчитывает/фиксирует блок.

```powershell
docker compose exec node0 python manage.py shell -c "import requests; from django.conf import settings; from clinic.models import ChainBlock; from clinic import services; h={'X-Internal-Token': settings.INTERNAL_SYNC_TOKEN}; r=requests.get('http://node1:8000/clinic/network/blocks', params={'from':1}, headers=h).json(); good=r['blocks'][0]; ChainBlock.objects.filter(index=1).delete(); services.add_block_from_dict(good); print('restored block1, valid:', services.validate_chain())"
```

**Ожидаемо:**

```
restored block1, valid: (True, None)
```

> Если чините `node1` — поменяйте хост-источник на `http://node0:8000` и выполняйте команду в контейнере `node1`.

---

### 3. При упавшем лидере записи не добавляются

Останавливаем лидера, пытаемся создать запись на фолловере — получаем ошибку пересылки, блок **не создаётся**, цепочка фолловера остаётся валидной.

```powershell
docker compose stop node0
```

```powershell
docker compose exec node1 python manage.py shell -c "from django.contrib.auth.models import User; from clinic import services; u=User.objects.first(); services.add_block(u, 'medical_record', {'patient_name': u.username, 'diagnosis': 'test'})"
```

```powershell
docker compose exec node1 python manage.py shell -c "from clinic import services; print('node1 pending:', services.list_pending()); print('node1 valid:', services.validate_chain()); print('node1 height:', services.local_height())"
```

**Ожидаемо:**

```
ValueError: Лидер недоступен. Создание записей временно невозможно.
exit status 1
node1 pending: []
node1 valid: (True, None)
node1 height: N   # не выросло
```

### 4. При упавшем фолловере система работает
Останавливаем одну из нод (не лидера). Запись создается, кворум достигается, блок добавляется.

* Останавливаем фолловера (например, node2)
```powershell
docker compose stop node2
```

* Создаем запись на лидере (node0). 
```powershell
docker compose exec node0 python manage.py shell -c "
from django.db import transaction
from django.contrib.auth.models import User
from clinic import services
import time

u = User.objects.first()
with transaction.atomic():
    res = services.add_block(u, 'medical_record', {'patient_name': u.username, 'diagnosis': 'test_offline_follower'})
    print('Block created, index:', res.index)

# Даем 1.5 секунды на асинхронную сетевую рассылку и обработку голосов от node1
time.sleep(1.5)

print('node0 valid:', services.validate_chain())
print('node0 height:', services.local_height())
print('node0 pending:', services.list_pending()) # Должно быть пусто, кворум достигнут
"
```

* Возвращаем ноду в строй
```powershell
docker compose start node2
```

**Ожидаемо:**

```
Block created, index: 14
node0 valid: (True, None)
node0 height: 14
node0 pending: []
```


### 5. Обрезание цепочки с конца (диапазон)

Удаляем несколько последних блоков на `node0`, показываем, что `validate_chain()` всё ещё `True` (цепочка связна, просто короче), но высота уменьшилась. Затем догоняем у живого пира `node1` все недостающие блоки.

```powershell
docker compose exec node0 python manage.py shell -c "from clinic.models import ChainBlock; from clinic import services; cutoff=services.local_height()-2; ChainBlock.objects.filter(index__gt=cutoff).delete(); print('node0 height:', services.local_height()); print('valid:', services.validate_chain())"

docker compose exec node0 python manage.py shell -c "import requests; from django.conf import settings; from clinic import services; h={'X-Internal-Token': settings.INTERNAL_SYNC_TOKEN}; from_idx=services.local_height()+1; r=requests.get('http://node1:8000/clinic/network/blocks', params={'from':from_idx}, headers=h).json(); [services.add_block_from_dict(b) for b in r['blocks']]; print('node0 height restored:', services.local_height()); print('valid:', services.validate_chain())"
```

**Ожидаемо:**

```
node0 height: N-3
valid: (True, None)
node0 height restored: N
valid: (True, None)
```

---

### 6. Обрезание цепочки до определённого блока (диапазон)

Оставляем на `node0` только блоки с `index <= 1`, остальные удаляем. `validate_chain()` остаётся `True` (цепочка связна), но высота падает. Затем догоняем у живого пира `node1` все блоки с `index >= 2`.

```powershell
docker compose exec node0 python manage.py shell -c "from clinic.models import ChainBlock; from clinic import services; ChainBlock.objects.filter(index__gt=1).delete(); print('node0 height:', services.local_height()); print('valid:', services.validate_chain())"

docker compose exec node0 python manage.py shell -c "import requests; from django.conf import settings; from clinic import services; h={'X-Internal-Token': settings.INTERNAL_SYNC_TOKEN}; from_idx=services.local_height()+1; r=requests.get('http://node1:8000/clinic/network/blocks', params={'from':from_idx}, headers=h).json(); [services.add_block_from_dict(b) for b in r['blocks']]; print('node0 height restored:', services.local_height()); print('valid:', services.validate_chain())"
```

**Ожидаемо:**

```
node0 height: 1
valid: (True, None)
node0 height restored: N
valid: (True, None)
```

---

### 7. Подмена самого хэша (без изменения данных)

Меняем поле `hash` блока `index=1` на `"0"*64`, **не трогая** `payload` и `content_hash`. `validate_chain()` возвращает `False` с ошибкой несовпадения хэша. Затем восстанавливаем блок из живого пира `node1`.

```powershell
docker compose exec node0 python manage.py shell -c "from clinic.models import ChainBlock; from clinic import services; b=ChainBlock.objects.get(index=1); b.hash='0'*64; b.save(); print('hash tampered ->', b.hash); print('valid:', services.validate_chain())"

docker compose exec node0 python manage.py shell -c "import requests; from django.conf import settings; from clinic.models import ChainBlock; from clinic import services; h={'X-Internal-Token': settings.INTERNAL_SYNC_TOKEN}; r=requests.get('http://node1:8000/clinic/network/blocks', params={'from':1}, headers=h).json(); good=r['blocks'][0]; ChainBlock.objects.filter(index=1).delete(); services.add_block_from_dict(good); print('restored block1, valid:', services.validate_chain())"
```

**Ожидаемо:**

```
hash tampered -> 0000000000000000000000000000000000000000000000000000000000000000
valid: (False, {'index': 1, 'error': 'Хэш блока не совпадает! В БД: 00000000..., Пересчитан: 47a005a2...'})
restored block1, valid: (True, None)
```

## 7. API

Полное описание эндпоинтов, форматов запросов/ответов и кодов ошибок — в [API.md](API.md).