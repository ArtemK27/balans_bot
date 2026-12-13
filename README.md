# balans_bot v2 — Telegram-бот + Mini App для учёта общих расходов

Мультигрупповой Telegram-бот и Telegram Mini App для учёта расходов компаний друзей и семей в поездках. Каждая Telegram-группа полностью изолирована со своими поездками, участниками, правами и архивом.

## Возможности

- **Быстрый ввод в чате:** `/a <сумма> <описание>` и кириллическая `/а` (поддержка `5664,50`, `5664р`, выражений `1200+350` и подписи к фото чека — бот ставит реакцию 👍 без лишнего шума).
- **Telegram Mini App:** 5 экранов — Обзор (балансы и блок «Кто кому должен» с копированием суммы), Лента трат (поиск, фильтр, просмотр фото чека), Форма траты (4 режима деления + живой предпросмотр + черновик в `localStorage`), Участники (периоды участия и управление для админа), Архив закрытых поездок с выгрузкой автономного `balans.html`.
- **4 режима распределения трат:**
  1. Автоматически по активным семьям на дату траты (`by_family_auto`).
  2. Выборочно по отмеченным семьям (`selected`).
  3. Произвольные веса (`custom_weights`).
  4. Точные суммы (`exact_amounts`).
- **Целочисленная математика и ACID:** 0 `float` в расчётах (копейки и сотые доли `persons_x100`), метод наибольших остатков (нулевой дисбаланс), SQLite WAL + `synchronous=FULL` + `BEGIN IMMEDIATE`, optimistic locking (`version`, `periods_version`), `idempotency_key`, `soft-delete`.
- **Автобэкапы и переезд за 3 минуты:** ежедневный онлайн-снимок БД (`conn.backup()`) → `.db.gz` → ротация 14 дней → отправка в Telegram (`BACKUP_CHAT_ID`) + ручная команда `/backup`.

## Стек

- **Backend + Bot:** Python 3.13, `FastAPI`, `aiogram 3` (polling), `aiosqlite` (SQLite WAL), версионируемые SQL-миграции (`migrations/*.sql`).
- **Frontend (Mini App):** `Preact` + `TypeScript` + `Vite`.
- **Инфраструктура:** multi-stage Docker-образ (собирается в GitHub Actions → `ghcr.io/artemk27/balans_bot:latest`), общий `Caddy` с авто-HTTPS Let's Encrypt. Рассчитано на слабый VPS (1 ГБ RAM, 5 ГБ диска — Node.js на сервере не нужен).

## Документация

- **[docs/DEPLOY.md](docs/DEPLOY.md)** — развёртывание на чистом VPS за 3–5 минут, обновление, настройка `@BotFather`, восстановление из `.db.gz` и памятка для ИИ-агента.
- **[docs/DATABASE.md](docs/DATABASE.md)** — реляционная ER-диаграмма, разбор всех 8 таблиц на примере поездки, гарантии ACID и отличия от старого бота v1.
- **[docs/SPEC.md](docs/SPEC.md)** — техническое задание и бизнес-логика.
- **[docs/ROADMAP.md](docs/ROADMAP.md)** — поэтапный план развития.
- **[AGENTS.md](AGENTS.md)** — инженерные правила проекта.

## Основные команды бота

| Команда | Кто может | Назначение |
|---|---|---|
| `/start [название]` | Админ группы | Начать новую поездку |
| `/end` | Админ группы | Завершить активную поездку (архив, режим чтения) |
| `/join <доля>` | Участник | Присоединиться к поездке (например, `/join 2` или `/join 2.5`) |
| `/leave` | Участник | Выйти из поездки (новые общие траты перестают начисляться) |
| `/a <сумма> <описание>` | Участник | Добавить трату (также `/а`, `1200+350`, подпись к фото чека) |
| `/status` | Участник | Балансы, «Кто кому должен» и кнопка открытия Mini App |
| `/balans` | Участник | Выгрузить автономный HTML-отчёт `balans.html` |
| `/app` | Участник | Ссылка на Mini App для текущей группы |
| `/backup` | Владелец (в ЛС) | Внеочередной онлайн-бэкап БД в `.db.gz` |

## Локальная разработка и тесты

```bash
# Backend (Python 3.13)
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"   # Linux/macOS: .venv/bin/pip install -e ".[dev]"
ruff check backend tests
pytest -v

# Frontend (Node 22)
cd frontend
npm ci
npx tsc --noEmit
npm run build
```

При `git push` в `master` запускается workflow [.github/workflows/build.yml](.github/workflows/build.yml): прогоняет `ruff`, `pytest`, `tsc`, `vite build`, собирает Docker-образ и публикует его в `ghcr.io/artemk27/balans_bot:latest`.
