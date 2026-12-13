# Развёртывание, обновление и восстановление `balans_bot` v2

Всё состояние бота — это файл переменных окружения (`.env.test` / `.env.prod`) и один файл SQLite БД (`balans.db`). Сборка фронтенда и образа выполняется в GitHub Actions, поэтому на VPS нужен только Docker.

---

## 1. Подготовка в Telegram (`@BotFather`)

1. Создайте бота командой `/newbot` и сохраните `BOT_TOKEN`.
2. Отключите Privacy Mode (нужно для кириллической команды `/а` и подписей к фото):
   - `/setprivacy` → выберите бота → `Disable`.
3. Зарегистрируйте Mini App (Direct Link):
   - `/newapp` → выберите бота → укажите URL вашего домена (например, `https://example.duckdns.org`) → задайте короткое имя `MINI_APP_SHORT_NAME` (например, `balans_bot`).
4. Добавьте бота в целевую Telegram-группу (желательно с правами администратора для стабильной проверки `getChatMember` и реакций).
5. Узнайте свой личный `chat_id` (например, через `@userinfobot`) — это будет `BACKUP_CHAT_ID` для ежедневных бэкапов и команды `/backup` в личке. **Обязательно один раз напишите боту `/start` в личку**, иначе Telegram не разрешит ему присылать вам бэкапы.

---

## 2. Развёртывание на чистом VPS с нуля (3–5 минут)

Минимальные требования: Ubuntu 22.04/24.04, 1 ГБ RAM (+ 512 МБ swap), 5 ГБ диска, открытые порты `80` и `443`.

### Шаг 1. Домен и Docker
1. Направьте A-запись вашего домена (например, на DuckDNS) на IP нового VPS.
2. Установите Docker и Docker Compose plugin (если ещё не установлены):
   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker "$USER"
   # Перезайдите по SSH, чтобы группа docker применилась
   ```

### Шаг 2. Клонирование репозитория и конфиг
```bash
sudo mkdir -p /home/docker
sudo chown "$USER:$USER" /home/docker
git clone https://github.com/ArtemK27/balans_bot.git /home/docker/balans_v2
cd /home/docker/balans_v2
```

Создайте `.env.test` (или `.env.prod` для продакшена) на основе `.env.example`:
```bash
cp .env.example .env.test
nano .env.test
```

Ключевые переменные:
```env
BOT_TOKEN=<токен_от_BotFather>
BACKUP_CHAT_ID=<ваш_личный_telegram_user_id>
MINI_APP_SHORT_NAME=<short_name_из_newapp>
MINI_APP_BASE_URL=https://<ваш_домен>
DEFAULT_TIMEZONE=Asia/Vladivostok
BACKUP_RETENTION_DAYS=14
BACKUP_HOUR_UTC=3
BACKUP_MINUTE_UTC=0
LOG_LEVEL=INFO
```

Проверьте домены в `Caddyfile` и при необходимости отредактируйте их под свой домен.

### Шаг 3. Восстановление БД из бэкапа (если переезжаете со старого VPS)
Если запускаете с нуля — пропустите этот шаг, база и таблицы создадутся автоматически.

Если переносите данные со старого сервера:
```bash
mkdir -p /home/docker/balans_v2/data-test
# Убедитесь, что рядом нет старых -wal и -shm!
rm -f /home/docker/balans_v2/data-test/balans.db*
gzip -dc /путь/к/balans_YYYYMMDD_HHMMSSZ.db.gz > /home/docker/balans_v2/data-test/balans.db
```

### Шаг 4. Запуск и проверка
```bash
cd /home/docker/balans_v2
docker compose pull
docker compose up -d
```

Проверка через 5–10 секунд (Caddy сам получит TLS-сертификат Let's Encrypt):
```bash
docker compose ps
curl -fsS https://<ваш_домен>/health
```
Ожидаемый ответ:
```json
{"status":"ok","db":true,"bot_polling":true}
```

---

## 3. Штатное обновление на VPS

### Как обновления попадают в образ
1. Вы делаете `git push` в ветку `master` на GitHub.
2. GitHub Actions ([.github/workflows/build.yml](../.github/workflows/build.yml)) прогоняет линтер, `pytest`, проверку TypeScript и сборку Vite.
3. При успехе собирается Docker-образ и пушится в `ghcr.io/artemk27/balans_bot:latest` (пакет публичный, `docker login` на VPS не нужен).

### Команды на VPS (15–20 секунд)
```bash
cd /home/docker/balans_v2
git pull --ff-only          # если менялись compose.yaml или Caddyfile
docker compose pull
docker compose up -d
```
Новые SQL-миграции из `migrations/` применяются автоматически и атомарно при старте контейнера.

---

## 4. Бэкапы и аварийное восстановление (Runbook)

### Как работают бэкапы
- **Автоматически:** каждый день в `BACKUP_HOUR_UTC:BACKUP_MINUTE_UTC` (по умолчанию `03:00 UTC`) через SQLite Online Backup API (`conn.backup()` — без остановки бота и без риска получить битую копию WAL).
- **Вручную:** отправьте `/backup` в личку боту от аккаунта `BACKUP_CHAT_ID`.
- Архивы `.db.gz` хранятся в двух местах: локально в `data-test/backups/` (ротация 14 дней) и в вашем Telegram-чате.

### Восстановление из `.db.gz` на работающем VPS
```bash
cd /home/docker/balans_v2

# 1. Остановить контейнер бота (Caddy можно не трогать)
docker compose stop balans-test

# 2. На всякий случай сохранить текущую папку данных
tar -czf data-test-safety-backup.tar.gz data-test

# 3. Удалить старую БД ВМЕСТЕ с -wal и -shm и распаковать архив
# (через временный контейнер, если файлы в data-test принадлежат root)
docker run --rm -v /home/docker/balans_v2/data-test:/app/data alpine sh -c '
  set -e
  rm -f /app/data/balans.db /app/data/balans.db-wal /app/data/balans.db-shm
  gzip -dc /app/data/backups/balans_YYYYMMDD_HHMMSSZ.db.gz > /app/data/balans.db
'

# 4. Запустить контейнер и проверить здоровье
docker compose up -d balans-test
sleep 5
curl -fsS https://<ваш_домен>/health
```

> **Критично:** никогда не оставляйте старые файлы `balans.db-wal` и `balans.db-shm` рядом с восстановленным `balans.db` — при запуске SQLite попытается накатить старый WAL поверх новой базы и повредит её.

---

## 5. Диагностика и полезные команды

```bash
# Статус контейнеров и healthcheck
docker compose ps

# Последние логи бота
docker compose logs --tail=100 -f balans-test

# Логи Caddy (проблемы с HTTPS / доменом)
docker compose logs --tail=100 caddy

# Проверка потребления RAM и места на диске
docker stats --no-stream
free -m
df -h /
```

Если `/health` возвращает `503`:
- `"db": false` — проблема с доступом к SQLite или повреждением транзакции (смотрите логи `balans-test`).
- `"bot_polling": false` — упала фоновая задача `aiogram` polling (обычно из-за неверного `BOT_TOKEN`, конфликта двух запущенных инстансов одного бота или долгого обрыва сети).

---

## 6. Памятка для ИИ-агента (при деплое и сопровождении)

Если вы поручаете деплой, перенос или диагностику ИИ-агенту, вот ключевые ограничения этого проекта:

1. **Не собирать фронтенд и Docker-образ на VPS.** VPS ограничен 1 ГБ RAM; сборка идёт исключительно в GitHub Actions → `ghcr.io/artemk27/balans_bot:latest`. На VPS только `docker compose pull && docker compose up -d`.
2. **Не трогать старый legacy-контур** `/home/docker/balans_bot` и его `balans.db` без явного указания пользователя. Новый стек v2 живёт отдельно в `/home/docker/balans_v2`.
3. **Не коммитить секреты и данные:** `.env*`, токены, `*.db`, `*.db.gz`, бэкапы не должны попадать в Git (репозиторий публичный).
4. **Перед любой операцией с БД на сервере** сначала делать страховочную копию (`tar` или `BackupService`), а при восстановлении из `.db.gz` всегда останавливать контейнер и удалять `-wal` / `-shm`.
5. **Проверять результат по факту:** после каждого обновления или восстановления проверять `docker compose ps` (`healthy`), ответ `curl https://<domain>/health` (`200 OK`, `db: true`, `bot_polling: true`) и `PRAGMA integrity_check`.
6. **Один процесс на контур:** `--workers 1` обязателен, так как сериализация записей SQLite и polling `aiogram` рассчитаны на один процесс.
