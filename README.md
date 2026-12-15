# Чат лендинга с владельцем Telegram

## Запуск

В закрытой супергруппе включите темы. Назначьте бота администратором с правом управления темами. Передайте CHAT_BOT_TOKEN, CHAT_OWNER_ID, CHAT_GROUP_ID (целое со знаком), CHAT_RMQ_PASSWORD (случайная URL-safe строка) и CHAT_CAPTCHA_SECRET (Cloudflare Turnstile) через окружение. Для локального HTTP задайте CHAT_SECURE_COOKIE=false. Для публичного сайта используйте HTTPS и проксируйте /api/ на 127.0.0.1:8000. Включайте обработку X-Forwarded-For только от доверенного обратного прокси, который перезаписывает этот заголовок. По умолчанию API использует IP непосредственного клиента.

Окружение процесса служит единственным источником секретов. Перед любой командой Compose в каждом терминале задайте `COMPOSE_DISABLE_ENV_FILE=1`: в PowerShell — `$env:COMPOSE_DISABLE_ENV_FILE = '1'`, в POSIX shell — `export COMPOSE_DISABLE_ENV_FILE=1`. Запускайте один воркер на бота.

### MongoDB (по умолчанию)

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose up -d --build
uv sync --locked
uv run --locked pytest -q --tb=short
```

Оставляйте тома `mongodb` и `broker` при пересоздании сервисов.

### SQLite на одной машине

Для небольшого развёртывания вместо MongoDB используйте SQLite. Для override рекомендуется Docker Compose v2.28.1 или новее (нужна поддержка `!reset` для `depends_on`).

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose -f compose.yaml -f compose.sqlite.yaml up -d --build
docker compose -f compose.yaml -f compose.sqlite.yaml logs -f api worker
```

Без профиля `mongo` этот вариант не запускает MongoDB. API и воркер используют один файл `/data/chat.sqlite` в постоянном томе `sqlite`. SQLite поддерживается только на одной машине с локальным томом, не на NFS и не на другом общем сетевом диске. Outbox и RabbitMQ по-прежнему нужны. В режиме SQLite брокер доступен только во внутренней сети и использует отдельный том `sqlite_broker`, чтобы задания MongoDB не обрабатывались для другой базы.

Для всех следующих команд (`ps`, `logs`, `stop`, `down`, `up` и т. д.) передавайте оба `-f` в том же порядке и используйте то же имя Compose-проекта. При переключении остановите прежний стек командой `down` с его набором файлов, без `-v`. Переключение само по себе не переносит историю и ожидающие доставки. Если нужен переход с действующей базы, сначала завершите ожидающие доставки и сохраните резервную копию. Для офлайн-переноса из SQLite см. ниже.

## Структура приложения

Пакет `landing_chat` находится в `src/landing_chat/`. Слой `domain` хранит правила диалога и доставки. Сценарии в `application` задают границы транзакций и обращаются к хранилищу и внешним сервисам через порты. Входные адаптеры находятся в `entrypoints`, реализации портов — в `infrastructure`. Зависимости обоих процессов собирает `bootstrap.py`.

Для запуска отдельных процессов после `uv sync --locked` используйте следующие команды в разных терминалах. В обоих окружениях задайте одинаковый `CHAT_STORAGE`: `mongo` (по умолчанию) с одним `CHAT_MONGO_URI` доступного replica set или `sqlite` с одним `CHAT_SQLITE_PATH`. По умолчанию SQLite использует `chat.sqlite` относительно рабочего каталога процесса. Лучше задать абсолютный путь, чтобы API и воркер открывали один и тот же локальный файл даже из разных каталогов. В обоих режимах воркеру нужен RabbitMQ. При ручном запуске с независимыми базами задавайте им разные RabbitMQ vhost через `CHAT_AMQP_URL`, чтобы не делить очередь.

```powershell
uv run --locked uvicorn landing_chat.bootstrap:create_app --factory --host 0.0.0.0
uv run --locked python -m landing_chat.run_worker
```

Для проверки брокера используйте отдельный Compose-проект с MongoDB и RabbitMQ. Не запускайте в нём обычный воркер: тест сам читает очередь и использует тестовую замену Telegram. Перед запуском передайте переменные окружения как описано выше. Перед `run` дождитесь успешного выполнения `check_port_listener`.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose -p landing-chat-broker up -d --wait mongodb rabbitmq
docker compose -p landing-chat-broker exec -T rabbitmq rabbitmq-diagnostics -q check_port_listener 5672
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

Чтобы посетитель увидел ответ, владелец выбирает «Ответить» на сообщение внутри темы. Обычные записи в теме остаются личными заметками и не попадают на сайт. Команда `/delete` удаляет историю из выбранного хранилища и работает в теме даже без Reply. При потере подтверждения Telegram возможен повтор в группе. Тему можно удалить вручную.

## Живая интеграционная проверка

Используйте отдельный тестовый Compose-проект в режиме MongoDB (без override), бота, группу и аккаунт владельца. Тест останавливает RabbitMQ и пересоздаёт контейнеры проекта. Задайте `COMPOSE_PROJECT_NAME` с именем запущенного тестового стека. Передайте CHAT_TEST_API_ID, CHAT_TEST_API_HASH и CHAT_TEST_SESSION (авторизованная Telethon StringSession) через окружение. CHAT_TEST_URL по умолчанию равен http://localhost:8000. С запущенным тестовым стеком и COMPOSE_DISABLE_ENV_FILE=1 выполните `uv run --locked pytest -v tests/e2e/live_check.py`. В тестовой группе останется тема прогона.

## MongoDB и переход с SQLite

Базовый Compose запускает MongoDB в одноузловом replica set `rs0`; API и воркер подключаются к нему по внутренней сети Compose. На публичном сервере не публикуйте порты `27017` и `5672`. Том mongodb сохраняет данные при пересоздании контейнера с тем же именем проекта. Удаление тома удаляет базу. Для восстановления после потери диска нужна отдельная резервная копия MongoDB.

Существующий офлайн-импорт SQLite → MongoDB рассчитан на SQLite-базу совместимой схемы. Остановите API и воркер до импорта. Если они запущены через SQLite override, остановите их командой `docker compose -f compose.yaml -f compose.sqlite.yaml stop api worker` после установки `COMPOSE_DISABLE_ENV_FILE=1`. Используйте прежнее имя Compose-проекта. В примере замените имя тома на имя существующего тома с `chat.sqlite` (его можно увидеть через `docker volume ls`). Импорт читает файл и переносит историю, привязки, позицию опроса и ожидающие доставки в пустую базу MongoDB одной транзакцией.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose stop api worker
docker compose up -d --wait mongodb
docker compose build api worker
$legacyVolume = 'pythonproject_chat'
docker compose run --rm --no-deps -v "${legacyVolume}:/legacy:ro" api python -m landing_chat.migrate_sqlite /legacy/chat.sqlite
if ($LASTEXITCODE -eq 0) { docker compose up -d }
```

HTTP-интеграционные тесты на SQLite запускаются без внешних сервисов. Для тех же сценариев на MongoDB задайте `CHAT_TEST_MONGO_URI` с адресом отдельного replica set, доступного с хоста. Без этой переменной pytest пропускает только варианты MongoDB. Каждый тест использует временную базу.