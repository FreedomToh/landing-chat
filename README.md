# Чат лендинга с владельцем Telegram

## Запуск

В закрытой супергруппе включите темы. Назначьте бота администратором с правом управления темами. Передайте CHAT_BOT_TOKEN, CHAT_OWNER_ID, CHAT_GROUP_ID (целое со знаком), CHAT_RMQ_PASSWORD (случайная URL-safe строка) и CHAT_CAPTCHA_SECRET (Cloudflare Turnstile) через окружение. Для локального HTTP задайте CHAT_SECURE_COOKIE=false. Для публичного сайта используйте HTTPS и проксируйте /api/ на 127.0.0.1:8000. Включайте обработку X-Forwarded-For только от доверенного обратного прокси, который перезаписывает этот заголовок. По умолчанию API использует IP непосредственного клиента.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose up -d --build
uv sync --locked
uv run --locked pytest -q --tb=short
```

Окружение процесса служит единственным источником секретов. Оставляйте тома mongodb и broker при пересоздании сервисов. Запускайте один воркер на бота.

## Структура приложения

Пакет `landing_chat` находится в `src/landing_chat/`. Слой `domain` хранит правила диалога и доставки. Сценарии в `application` задают границы транзакций и обращаются к хранилищу и внешним сервисам через порты. Входные адаптеры находятся в `entrypoints`, реализации портов — в `infrastructure`. Зависимости обоих процессов собирает `bootstrap.py`.

Для запуска отдельных процессов после `uv sync --locked` используйте следующие команды в разных терминалах с одинаковым CHAT_MONGO_URI доступного replica set.

```powershell
uv run --locked uvicorn landing_chat.bootstrap:create_app --factory --host 0.0.0.0
uv run --locked python -m landing_chat.run_worker
```

Для проверки брокера используйте отдельный Compose-проект с MongoDB и RabbitMQ. Не запускайте в нём обычный воркер: тест сам читает очередь и использует тестовую замену Telegram. Перед запуском передайте переменные окружения как описано выше.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose -p landing-chat-broker up -d --wait mongodb rabbitmq
docker compose -p landing-chat-broker exec -T rabbitmq rabbitmq-diagnostics -q await_startup
docker compose -p landing-chat-broker run --rm --no-deps --build -T -v "${PWD}/tests:/app/tests:ro" worker uv run --locked pytest -q tests/integration/broker_check.py
```

## Подключение лендинга

Перед включением формы дождитесь первого GET /api/messages с того же origin. Ответ устанавливает HttpOnly cookie на год. Пустой массив означает, что можно начать диалог. При одновременной инициализации нескольких новых вкладок сериализуйте первый GET на стороне браузера.

| Маршрут | Запрос | Успех |
| --- | --- | --- |
| POST /api/chats | JSON с name (1–100), необязательным email, text (1–3200) и request_id (UUID) | 202, id и status |
| POST /api/messages | JSON с text, request_id | 202, id и status |
| GET /api/messages?after=0 | after — последний полученный id, по умолчанию 0 | До 100 записей в порядке id |

Генерируйте UUID один раз на отправку и сохраняйте его для сетевых повторов. Поля истории — id, text, direction (visitor или owner), status (pending, delivered или null для ответа владельца). Запрашивайте новые сообщения каждые две секунды. При полной странице сразу запрашивайте следующую. Для обновления статуса ранее полученной записи перечитайте её страницу.

422 означает ошибку полей, 428 требует инициализации cookie, 404 означает отсутствие текущего диалога, 409 — конфликт операции. При 403 captcha_required покажите Turnstile и повторите запрос с captcha_token. За скользящие 60 секунд CAPTCHA требуется после четырёх принятых сообщений сессии или двенадцати с IP. Жёсткие пределы — 12 и 40 соответственно. При 429 учитывайте Retry-After. При 503 повторите запрос позже с прежним UUID.

Владелец отвечает текстом внутри темы. Команда /delete удаляет историю из MongoDB. При потере подтверждения Telegram возможен повтор в группе. Тему можно удалить вручную.

## Живая интеграционная проверка

Используйте отдельный тестовый Compose-проект, бота, группу и аккаунт владельца. Тест останавливает RabbitMQ и пересоздаёт контейнеры проекта. Задайте `COMPOSE_PROJECT_NAME` с именем запущенного тестового стека. Передайте CHAT_TEST_API_ID, CHAT_TEST_API_HASH и CHAT_TEST_SESSION (авторизованная Telethon StringSession) через окружение. CHAT_TEST_URL по умолчанию равен http://localhost:8000. С запущенным тестовым стеком и COMPOSE_DISABLE_ENV_FILE=1 выполните `uv run --locked pytest -v tests/e2e/live_check.py`. В тестовой группе останется тема прогона.

## MongoDB и переход с SQLite

Compose запускает MongoDB в одноузловом replica set rs0 во внутренней сети, без публикации порта на хост. Том mongodb сохраняет данные при пересоздании контейнера с тем же именем проекта. Удаление тома удаляет базу. Для восстановления после потери диска нужна отдельная резервная копия MongoDB.

Если проект уже работал с SQLite, перенесите данные до первого запуска новых API и воркера. Используйте прежнее имя Compose-проекта. Укажите имя существующего тома с chat.sqlite (его можно увидеть через docker volume ls). Импорт читает файл и переносит историю, привязки, позицию опроса и ожидающие доставки в пустую базу MongoDB одной транзакцией.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose stop api worker
docker compose up -d --wait mongodb
docker compose build api worker
$legacyVolume = 'pythonproject_chat'
docker compose run --rm --no-deps -v "${legacyVolume}:/legacy:ro" api python -m landing_chat.migrate_sqlite /legacy/chat.sqlite
if ($LASTEXITCODE -eq 0) { docker compose up -d }
```

Для HTTP-интеграционных тестов задайте `CHAT_TEST_MONGO_URI` с адресом отдельного доступного replica set. Без этой переменной pytest пропускает эти тесты. Каждый тест создаёт и удаляет собственную временную базу. Внешнему Python-процессу нужен доступный с хоста адрес MongoDB.