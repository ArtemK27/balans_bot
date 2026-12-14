# Архитектура базы данных `balans_bot` v2

БД работает на **SQLite** (один файл `balans.db`) с чистым `aiosqlite` без тяжёлого ORM. Схема версионируется через SQL-миграции в папке [migrations/](../migrations/) ([001_init.sql](../migrations/001_init.sql), [002_hardening.sql](../migrations/002_hardening.sql), [003_review_and_inactivity.sql](../migrations/003_review_and_inactivity.sql)), которые применяются атомарно при старте приложения.

---

## 1. Реляционная ER-диаграмма

```mermaid
erDiagram
    groups {
        INTEGER id PK
        INTEGER telegram_chat_id UK
        TEXT title
        TEXT default_timezone
        INTEGER created_at
    }

    trips {
        INTEGER id PK
        INTEGER group_id FK
        TEXT name
        TEXT status "active | closed"
        TEXT timezone
        INTEGER created_by_user_id
        INTEGER start_at
        INTEGER end_at "NULL if active"
        INTEGER inactivity_reminder_days "0 = disabled, default 5"
        INTEGER inactivity_reminded_at "NULL until reminded"
    }

    trip_members {
        INTEGER id PK
        INTEGER trip_id FK
        INTEGER user_id "UK with trip_id"
        TEXT display_name
        INTEGER created_at
        INTEGER periods_version "optimistic lock"
    }

    member_periods {
        INTEGER id PK
        INTEGER trip_member_id FK
        INTEGER persons_x100 "2.5 -> 250"
        INTEGER start_at "inclusive ["
        INTEGER end_at "exclusive ) or NULL"
    }

    expenses {
        INTEGER id PK
        INTEGER trip_id FK
        INTEGER payer_member_id FK
        INTEGER created_by_user_id
        INTEGER amount_kopecks
        TEXT description
        INTEGER spent_at
        TEXT split_mode "auto | selected | custom | exact"
        INTEGER needs_review "0 or 1"
        INTEGER version "optimistic lock"
        TEXT idempotency_key "UK with trip_id"
        TEXT idempotency_fingerprint
        INTEGER source_chat_id "UK with source_message_id"
        INTEGER source_message_id
        INTEGER created_at
        INTEGER updated_at
        INTEGER deleted_at "soft-delete"
        INTEGER deleted_by_user_id
    }

    expense_shares {
        INTEGER id PK
        INTEGER expense_id FK
        INTEGER trip_member_id FK
        INTEGER weight_x100 "nullable"
        INTEGER amount_kopecks "nullable"
    }

    expense_receipts {
        INTEGER id PK
        INTEGER expense_id FK "UK"
        INTEGER trip_id FK
        TEXT photo_file_id "Telegram file_id"
        TEXT fetch_status
        TEXT raw_qr
        TEXT fn
        TEXT fd
        TEXT fp
        INTEGER receipt_at
        INTEGER total_kopecks
        TEXT merchant_name
        TEXT raw_json
        INTEGER created_at
    }

    schema_migrations {
        TEXT version PK
        INTEGER applied_at
    }

    groups ||--o{ trips : "has trips (max 1 active)"
    trips ||--o{ trip_members : "has families"
    trip_members ||--o{ member_periods : "has intervals [start, end)"
    trips ||--o{ expenses : "has expenses"
    trip_members ||--o{ expenses : "pays (payer_member_id)"
    expenses ||--o{ expense_shares : "manual splits"
    trip_members ||--o{ expense_shares : "receives share"
    expenses ||--o| expense_receipts : "optional receipt/photo"
    trips ||--o{ expense_receipts : "fiscal dedup scope"
```

---

## 2. Назначение каждой таблицы

### `schema_migrations`
Журнал применённых миграций (`version`, `applied_at`). При старте контейнера приложение сверяет файлы `migrations/*.sql` с этой таблицей и накатывает только новые файлы в транзакции.

### `groups`
Изолирует Telegram-группы. Все поездки привязаны к внутреннему `groups.id`, а не напрямую к `telegram_chat_id`. Если Telegram переводит обычную группу в супергруппу (`migrate_to_chat_id`), обновляется одна строка в `groups` — история поездок не теряется.

### `trips`
Поездки внутри группы (`status IN ('active', 'closed')`). Частичный уникальный индекс `idx_trips_one_active_per_group` (`WHERE status = 'active'`) на уровне БД гарантирует не более одной активной поездки в группе. Закрытые поездки доступны только для чтения (архив). Поля `inactivity_reminder_days` (0 = выключено, по умолчанию 5) и `inactivity_reminded_at` управляют разовым тихим напоминанием при простое поездки.

### `trip_members`
Реестр семей в конкретной поездке (`UNIQUE(trip_id, user_id)`). Отделяет **личность и имя семьи** от **интервалов её участия**:
- Имя семьи хранится в одном месте.
- Участник может оплатить трату, даже если в этот день сам не участвует в делении (например, уехал раньше или купил бронь до своего заезда).
- `periods_version` реализует optimistic locking для редактирования периодов семьи админом (защита от затирания `/leave`).

### `member_periods`
Интервалы участия семьи в общих тратах (`by_family_auto`) в виде непересекающихся полуинтервалов `[start_at, end_at)`:
- `persons_x100` — размер семьи в целых сотых (`2.0 → 200`, `2.5 → 250`, `3.0 → 300`).
- Семья участвует в авто-трате в момент `spent_at`, если `start_at <= spent_at AND (end_at IS NULL OR spent_at < end_at)`.
- Если семья приехала позже, уехала раньше или изменила состав в середине поездки — это просто последовательность непересекающихся строк `member_periods`.
- Серверная транзакция запрещает правку периодов, если хоть одна активная `by_family_auto`-трата остаётся с 0 участников.

### `expenses`
Все траты поездки. Деньги хранятся строго в целых копейках (`amount_kopecks INTEGER`).
- `payer_member_id` (кто заплатил) и `created_by_user_id` (кто внёс запись) разделены — можно вносить траты за другого участника.
- `version` — optimistic locking при редактировании (`409 Conflict` при одновременной правке).
- `idempotency_key` + `idempotency_fingerprint` — защита от дублей при плохом интернете в Mini App и от конфликта переиспользованного ключа.
- `source_chat_id` + `source_message_id` — защита от дублей команды `/a` из Telegram (корректно работает и после миграции группы в супергруппу).
- `deleted_at`, `deleted_by_user_id` — мягкое удаление (`soft-delete`) вместо физического `DELETE`.
- `needs_review` — флаг `0/1` «Требует уточнения» (выставляется из `/a ... ?` или в Mini App).

### `expense_shares`
Фиксированные доли или суммы для ручных режимов (`selected`, `custom_weights`, `exact_amounts`). Для автоматического режима `by_family_auto` строки сюда не пишутся — доли вычисляются динамически из `member_periods`.

### `expense_receipts`
Прикреплённые чеки (`UNIQUE(expense_id)`). В MVP хранит только Telegram `photo_file_id` (0 байт на диске VPS — фото подгружается через Telegram API при просмотре в Mini App). Поля `raw_qr`, `fn`, `fd`, `fp` и частичный уникальный индекс `UNIQUE(trip_id, fn, fd, fp) WHERE fn IS NOT NULL` подготовлены под будущий QR-сканер чеков (54-ФЗ).

---

## 3. Пример расчёта по таблицам

Пусть в поездке участвуют 3 семьи:
- **Семья А** (`persons_x100 = 200`, доля `2`) — с начала поездки (`10:00`).
- **Семья Б** (`persons_x100 = 300`, доля `3`) — с начала поездки (`10:00`).
- **Семья В** (`persons_x100 = 200`, доля `2`) — присоединилась позже (`11:00`).

Траты в режиме `by_family_auto`:
1. `10:15` — Семья А оплатила продукты на `10 000 ₽`. В этот момент активны только А (2) и Б (3) → делится `2 : 3` (`4 000 ₽` на А, `6 000 ₽` на Б, `0 ₽` на В).
2. `11:30` — Семья В оплатила отель на `21 000 ₽`. В этот момент активны все трое `2 : 3 : 2` (7 частей) → `6 000 ₽` на А, `9 000 ₽` на Б, `6 000 ₽` на В.

Итоговые балансы (`Оплачено − Доля`):
- **Семья А:** `10 000 − (4 000 + 6 000) = 0 ₽`
- **Семья Б:** `0 − (6 000 + 9 000) = −15 000 ₽`
- **Семья В:** `21 000 − (0 + 6 000) = +15 000 ₽`
- **Перевод:** Семья Б → Семья В: `15 000 ₽`.

Если сумма не делится нацело (например, `100 ₽` на троих), лишняя копейка распределяется детерминированно по методу наибольших остатков — сумма балансов всегда равна ровно `0,00 ₽`.

---

## 4. Гарантии ACID и конкурентности

- `PRAGMA journal_mode=WAL` — читатели не блокируют писателей и наоборот.
- `PRAGMA synchronous=FULL` — подтверждённые транзакции не теряются при аварийном отключении VPS.
- `PRAGMA foreign_keys=ON` и `PRAGMA busy_timeout=5000` на обоих соединениях.
- Два выделенных соединения: пишущее (все записи через единый `asyncio.Lock` и явный `BEGIN IMMEDIATE`) и читающее (`PRAGMA query_only=ON`, `BEGIN DEFERRED` для согласованного снимка).

---

## 5. Отличия от старого бота v1 (`data/balans.db`)

В старом боте было 3 рабочие таблицы (`trips`, `members`, `spendings` + оставшаяся после ручной правки `members_old`).

| Аспект | Старый бот v1 | Новый бот v2 | Зачем изменили |
|---|---|---|---|
| **Типы чисел** | `REAL` (`float`) для денег и долей | `INTEGER` (`amount_kopecks`, `persons_x100`) | Нулевой риск ошибок округления `float` и «исчезающих» копеек. |
| **Группы** | `chat_id` дублировался в 3 таблицах | Отдельная таблица `groups` | Миграция группы в супергруппу обновляет одну строку без потери поездок. |
| **Участники** | Одна таблица `members` | `trip_members` + `member_periods` | История состава семьи по датам, единое имя семьи, возможность оплатить трату неактивным участником. |
| **Режимы деления** | Текстовое поле `distribution` | `split_mode` + `expense_shares` | 4 полноценных режима распределения со ссылочной целостностью. |
| **Целостность** | Без `FOREIGN KEY` и `UNIQUE` | `foreign_keys=ON`, `CHECK`, уникальные индексы | БД сама блокирует 2 активные поездки, битые ссылки и отрицательные суммы. |
| **Гонки и сбои** | Нет защиты от дублей, физический `DELETE` | `idempotency_key` + fingerprint, `version`, `periods_version`, `soft-delete` | Устойчивость к плохому мобильному интернету и одновременным правкам. |
| **Чеки** | Не было | `expense_receipts` | Фото чека хранится по `photo_file_id` (0 байт на VPS) + готов задел под QR 54-ФЗ. |
| **Миграции** | Ручное переименование таблиц | `schema_migrations` + `migrations/*.sql` | Автоматическое и безопасное обновление схемы при старте контейнера. |
