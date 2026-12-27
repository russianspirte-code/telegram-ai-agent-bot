# Telegram-бот с AI-агентом

Telegram-бот на Python, который ведёт диалог с клиентами по заданному системному промпту через LLM, хранит статусы клиентов и историю переписки в SQLite, даёт администратору команды `/ask`, `/clients`, `/broadcast` и автоматически отправляет повторные касания клиентам, которые перестали отвечать.

## Возможности

- **Диалоги по промпту.** Каждое текстовое сообщение клиента сохраняется в историю, последние `HISTORY_LIMIT` сообщений вместе с системным промптом отправляются в модель, ответ сохраняется и уходит клиенту.
- **Любой OpenAI-совместимый LLM API.** Достаточно указать `LLM_BASE_URL`, `LLM_MODEL` и `LLM_API_KEY` (OpenAI, OpenRouter, DeepSeek, vLLM и др.). Есть таймаут и обработка сетевых и HTTP-ошибок: при сбое клиент получает вежливое сообщение, бот продолжает работать.
- **Статусы клиентов в БД.** `new` → `active` → `warm` → `closed` (подробнее ниже).
- **Админ-команды** только для ID из `ADMIN_IDS`.
- **Планировщик касаний** на APScheduler: раз в `FOLLOWUP_CHECK_INTERVAL_MINUTES` минут находит клиентов, которые молчат дольше `FOLLOWUP_DELAY_HOURS`, и отправляет им одно напоминание.
- **Деплой на VPS** через Docker Compose, база хранится в volume.

## Архитектура

```
telegram-ai-agent-bot/
├── bot/
│   ├── config.py          # настройки из .env (pydantic-settings)
│   ├── db.py              # aiosqlite: таблицы clients и messages
│   ├── llm.py             # асинхронный httpx-клиент к /chat/completions
│   ├── scheduler.py       # APScheduler: автоматические касания
│   ├── main.py            # сборка Dispatcher, запуск polling и планировщика
│   └── handlers/
│       ├── client.py      # /start, /reset, диалог клиента с агентом
│       └── admin.py       # /ask, /clients, /broadcast, /status, /help_admin
├── tests/
│   └── test_bot.py        # pytest + pytest-asyncio
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

Поток сообщения клиента:

1. `handlers/client.py` создаёт или обновляет запись клиента, переводит его в `active`, сбрасывает флаг касания и сохраняет сообщение.
2. `db.get_history()` возвращает последние сообщения диалога.
3. `llm.complete()` отправляет системный промпт и историю в `POST {LLM_BASE_URL}/chat/completions`.
4. Ответ модели сохраняется в историю и отправляется клиенту (длинные ответы делятся на части до 4096 символов).

### Таблицы

`clients`

| Поле | Описание |
| --- | --- |
| `user_id` | Telegram ID клиента |
| `username`, `full_name` | Имя пользователя и имя в Telegram |
| `status` | `new`, `active`, `warm` или `closed` |
| `created_at` | Когда клиент впервые написал |
| `last_contact_at` | Время последнего сообщения клиента |
| `followup_sent` | `1`, если автоматическое касание уже отправлено |

`messages`: `id`, `user_id`, `role` (`user` / `assistant`), `content`, `created_at`.

### Статусы

| Статус | Когда ставится |
| --- | --- |
| `new` | Клиент нажал `/start`, но ещё ничего не написал |
| `active` | Клиент писал в диалог |
| `warm` | Клиент долго молчал, бот отправил ему касание |
| `closed` | Диалог закрыт администратором (`/status`) или клиент заблокировал бота |

Если клиент со статусом `warm` снова пишет, он возвращается в `active`, и касание в будущем может быть отправлено ещё раз.

## Команды

Клиент:

| Команда | Действие |
| --- | --- |
| `/start` | Приветствие и регистрация клиента |
| `/reset` | Очистить историю диалога |
| любой текст | Ответ AI-агента с учётом истории |

Администратор (`ADMIN_IDS`):

| Команда | Действие |
| --- | --- |
| `/ask <вопрос>` | Задать вопрос LLM напрямую, без истории диалога |
| `/clients [статус]` | Список клиентов и количество по статусам; можно отфильтровать: `/clients warm` |
| `/broadcast <текст>` | Рассылка клиентам со статусом `active` с паузой между отправками и статистикой доставки |
| `/status <user_id> <статус>` | Вручную изменить статус клиента |
| `/help_admin` | Список админ-команд |

## Запуск локально

Требуется Python 3.11+.

```bash
git clone https://github.com/russianspirte-code/telegram-ai-agent-bot.git
cd telegram-ai-agent-bot
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

cp .env.example .env
# заполните BOT_TOKEN, ADMIN_IDS и LLM_API_KEY

python -m bot.main
```

## Деплой на VPS (Docker)

```bash
git clone https://github.com/russianspirte-code/telegram-ai-agent-bot.git
cd telegram-ai-agent-bot
cp .env.example .env
nano .env

docker compose up -d --build
docker compose logs -f bot
```

Обновление:

```bash
git pull
docker compose up -d --build
```

База лежит в `./data/bot.db` на хосте и сохраняется при пересборке контейнера. Контейнер перезапускается автоматически (`restart: unless-stopped`).

## Переменные окружения

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `BOT_TOKEN` | — | Токен бота от @BotFather |
| `ADMIN_IDS` | пусто | ID администраторов через запятую |
| `LLM_API_KEY` | пусто | Ключ LLM API |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | Базовый URL OpenAI-совместимого API |
| `LLM_MODEL` | `gpt-4o-mini` | Название модели |
| `LLM_TIMEOUT_SECONDS` | `30` | Таймаут запроса к LLM |
| `SYSTEM_PROMPT` | промпт консультанта | Системный промпт агента |
| `HISTORY_LIMIT` | `20` | Сколько последних сообщений передавать модели |
| `DB_PATH` | `data/bot.db` | Путь к файлу SQLite |
| `FOLLOWUP_DELAY_HOURS` | `24` | Через сколько часов молчания отправлять касание |
| `FOLLOWUP_CHECK_INTERVAL_MINUTES` | `30` | Как часто проверять неактивных клиентов |
| `FOLLOWUP_TEXT` | текст напоминания | Текст автоматического касания |

## Тесты

```bash
pip install -r requirements-dev.txt
pytest -v
```

Тесты покрывают создание клиентов и смену статусов, историю диалога, выбор кандидатов для касаний и их отправку, LLM-клиент с подменёнными HTTP-ответами (успех, HTTP 500, таймаут, некорректный ответ), фильтр администратора и подсчёт доставки рассылки. Реальные токены и сеть для тестов не нужны.
