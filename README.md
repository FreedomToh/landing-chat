# Чат лендинга с владельцем Telegram

## Запуск

В закрытой супергруппе включите темы. Назначьте бота администратором с правом управления темами. Передайте CHAT_BOT_TOKEN, CHAT_OWNER_ID, CHAT_GROUP_ID (целое со знаком), CHAT_RMQ_PASSWORD (случайная URL-safe строка) и CHAT_CAPTCHA_SECRET (Cloudflare Turnstile) через окружение. Для локального HTTP задайте CHAT_SECURE_COOKIE=false. Для публичного сайта используйте HTTPS и проксируйте /api/ на 127.0.0.1:8000. Включайте обработку X-Forwarded-For только от доверенного обратного прокси, который перезаписывает этот заголовок. По умолчанию API использует IP непосредственного клиента.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose up -d --build
uv sync --locked --group test
uv run --no-sync python -m unittest discover -v
```

Окружение процесса служит единственным источником секретов. Оставляйте тома chat и broker при пересоздании сервисов. Запускайте один воркер на бота.

## Структура приложения

Пакет `landing_chat` находится в `src/landing_chat/`. Слой `domain` хранит правила диалога и доставки. Сценарии в `application` задают границы транзакций и обращаются к хранилищу и внешним сервисам через порты. Входные адаптеры находятся в `entrypoints`, реализации портов — в `infrastructure`. Зависимости обоих процессов собирает `bootstrap.py`.

Для запуска отдельных процессов после `uv sync --locked` используйте следующие команды в разных терминалах с общим CHAT_DB.

```powershell
uv run --locked uvicorn landing_chat.bootstrap:create_app --factory --host 0.0.0.0
uv run --locked python -m landing_chat.run_worker
```

Для отдельной проверки настоящего брокера запустите RabbitMQ в тестовом Compose-проекте, дождитесь готовности порта 5672 и выполните следующую команду с теми же переменными окружения. Скрипт использует тестовую замену Telegram.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
Get-Content -Raw tests/integration/broker_check.py | docker compose run --rm -T --build worker python -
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

Владелец отвечает текстом внутри темы. Команда /delete удаляет историю из SQLite. При потере подтверждения Telegram возможен повтор в группе. Тему можно удалить вручную.

## Живая интеграционная проверка

Используйте отдельный тестовый Compose-проект, бота, группу и аккаунт владельца. Тест останавливает RabbitMQ и пересоздаёт контейнеры проекта. Передайте CHAT_TEST_API_ID, CHAT_TEST_API_HASH и CHAT_TEST_SESSION (авторизованная Telethon StringSession) через окружение. CHAT_TEST_URL по умолчанию равен http://localhost:8000. С запущенным тестовым стеком и COMPOSE_DISABLE_ENV_FILE=1 выполните `uv run --group test python -m unittest tests.e2e.live_test -v`. В тестовой группе останется тема прогона.
