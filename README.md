# Landing page chat with a Telegram account owner

## Setup

Enable topics in a private supergroup. Make the bot an administrator with permission to manage topics. Set `CHAT_BOT_TOKEN`, `CHAT_OWNER_ID`, `CHAT_GROUP_ID` (a signed integer), `CHAT_RMQ_PASSWORD` (a random URL-safe string), and `CHAT_CAPTCHA_SECRET` (Cloudflare Turnstile) in the environment. For local HTTP, set `CHAT_SECURE_COOKIE=false`. For a public site, use HTTPS and proxy `/api/` to `127.0.0.1:8000`. Only honor `X-Forwarded-For` from a trusted reverse proxy that overwrites the header. By default, the API uses the IP address of the client that connects directly to it.

The process environment is the only source of secrets. Before running any Compose command in each terminal, set `COMPOSE_DISABLE_ENV_FILE=1`: use `$env:COMPOSE_DISABLE_ENV_FILE = '1'` in PowerShell or `export COMPOSE_DISABLE_ENV_FILE=1` in a POSIX shell. Run one worker per bot.

### MongoDB (default)

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose up -d --build
uv sync --locked
uv run --locked pytest -q --tb=short
```

Keep the `mongodb` and `broker` volumes when recreating the services.

### SQLite on a single machine

For a small deployment, use SQLite instead of MongoDB. Docker Compose v2.28.1 or later is recommended for the override because it requires `!reset` support for `depends_on`.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose -f compose.yaml -f compose.sqlite.yaml up -d --build
docker compose -f compose.yaml -f compose.sqlite.yaml logs -f api worker
```

Without the `mongo` profile, this setup does not start MongoDB. The API and the worker share a single `/data/chat.sqlite` file in the persistent `sqlite` volume. SQLite is supported only on a single machine with a local volume, not on NFS or any other shared network drive. The outbox and RabbitMQ are still required. In SQLite mode, the broker is only accessible on the internal network and uses a separate `sqlite_broker` volume so that jobs from MongoDB mode are not processed against a different database.

For all subsequent commands (`ps`, `logs`, `stop`, `down`, `up`, and so on), pass both `-f` options in the same order and use the same Compose project name. When switching modes, stop the old stack with `down` using its set of Compose files, without `-v`. Switching modes does not transfer history or pending deliveries. If you are migrating an active database, let pending deliveries finish and make a backup first. See below for offline migration from SQLite.

## Application structure

The `landing_chat` package is in `src/landing_chat/`. The `domain` layer contains the rules for conversations and delivery. Use cases in `application` define transaction boundaries and access storage and external services through ports. Inbound adapters are in `entrypoints`, and port implementations are in `infrastructure`. `bootstrap.py` wires up the dependencies for both processes.

After `uv sync --locked`, run the following commands in separate terminals to start the two processes independently. Set the same `CHAT_STORAGE` in both environments: `mongo` (the default) with a shared `CHAT_MONGO_URI` pointing to an accessible replica set, or `sqlite` with a shared `CHAT_SQLITE_PATH`. SQLite defaults to `chat.sqlite` relative to the process working directory. Prefer an absolute path so the API and the worker open the same local file even if they run from different directories. The worker needs RabbitMQ in both modes. When running manually with independent databases, use `CHAT_AMQP_URL` to give each one a different RabbitMQ virtual host so they do not share a queue.

```powershell
uv run --locked uvicorn landing_chat.bootstrap:create_app --factory --host 0.0.0.0
uv run --locked python -m landing_chat.run_worker
```

To check the broker, use a separate Compose project with MongoDB and RabbitMQ. Do not start the regular worker in that project: the test consumes the queue itself and uses a test double for Telegram. Set the environment variables as described above before starting. Wait for `check_port_listener` to succeed before running the `run` command.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose -p landing-chat-broker up -d --wait mongodb rabbitmq
docker compose -p landing-chat-broker exec -T rabbitmq rabbitmq-diagnostics -q check_port_listener 5672
docker compose -p landing-chat-broker run --rm --no-deps --build -T -v "${PWD}/tests:/app/tests:ro" worker uv run --locked pytest -q tests/integration/broker_check.py
```

## Landing page integration

Prefer serving the API under the landing page origin using `/api/*`. If the landing page and API use different origins on the same site, set `CORS_ALLOWED_HOSTS` on the API to a semicolon-separated list of exact landing page hosts or origins:

```sh
export CORS_ALLOWED_HOSTS='example.com;www.example.com;http://localhost:5173'
```

A bare host assumes HTTPS. Include the scheme and any non-default port when needed. Wildcards, paths, and query strings are not accepted. An unset or empty list leaves CORS disabled. For cross-origin calls, use `credentials: "include"` on every request. `SameSite=Strict` still applies: a landing page on a different site should proxy `/api/*` through its own origin rather than rely on CORS alone.

Before enabling the form, wait for the first `GET /api/messages` request to complete. The response sets an HttpOnly cookie that lasts one year. An empty array means the visitor can start a conversation. If several new tabs initialize at the same time, serialize the initial GET requests in the browser.

| Route | Request | Success response |
| --- | --- | --- |
| POST /api/chats | JSON with name (1–100), optional email, text (1–3200), and request_id (UUID) | 202, id and status |
| POST /api/messages | JSON with text and request_id | 202, id and status |
| GET /api/messages?after=0 | after is the last received id, defaulting to 0 | Up to 100 records in id order |

Generate one UUID per submission and reuse it for network retries. The history fields are `id`, `text`, `direction` (`visitor` or `owner`), and `status` (`pending`, `delivered`, or `null` for an owner reply). Poll for new messages every two seconds. If a page is full, request the next one immediately. To refresh the status of a previously received record, fetch its page again.

`422` indicates invalid fields, `428` means the cookie needs to be initialized, `404` means there is no current conversation, and `409` indicates an operation conflict. If you get `403 captcha_required`, show Turnstile and retry the request with `captcha_token`. In a rolling 60-second window, CAPTCHA is required after four accepted messages from the session or twelve from the IP address. The hard limits are 12 and 40, respectively. On `429`, honor `Retry-After`. On `503`, retry later with the same UUID.

For the visitor to see a response, the owner must select “Reply” on a message in the topic. Messages posted to the topic without replying stay private and do not appear on the site. The `/delete` command deletes the history from the selected data store and works in the topic even without replying to a message. If a Telegram acknowledgment is lost, a duplicate may appear in the group. The topic can be deleted manually.

## Live integration check

Use a dedicated test Compose project in MongoDB mode (without the override), along with a dedicated bot, group, and owner account. The test stops RabbitMQ and recreates the project containers. Set `COMPOSE_PROJECT_NAME` to the name of the running test stack. Set `CHAT_TEST_API_ID`, `CHAT_TEST_API_HASH`, and `CHAT_TEST_SESSION` (an authorized Telethon StringSession) in the environment. `CHAT_TEST_URL` defaults to `http://localhost:8000`. With the test stack running and `COMPOSE_DISABLE_ENV_FILE=1` set, run `uv run --locked pytest -v tests/e2e/live_check.py`. The topic created during the run remains in the test group.

## MongoDB and migration from SQLite

The base Compose configuration starts MongoDB as a single-node replica set named `rs0`. The API and the worker connect to it over the internal Compose network. Do not publish ports `27017` and `5672` on a public server. The `mongodb` volume preserves the data when the container is recreated under the same project name. Removing the volume deletes the database. To recover from disk loss, you need a separate MongoDB backup.

The offline SQLite-to-MongoDB import requires a SQLite database with a compatible schema. Stop the API and the worker before importing. If they are running with the SQLite override, set `COMPOSE_DISABLE_ENV_FILE=1` and stop them with `docker compose -f compose.yaml -f compose.sqlite.yaml stop api worker`. Use the same Compose project name as before. In the example, replace the volume name with that of the existing volume containing `chat.sqlite` (use `docker volume ls` to find it). The import reads the file and transfers the history, associations, polling offset, and pending deliveries into an empty MongoDB database in a single transaction.

```powershell
$env:COMPOSE_DISABLE_ENV_FILE = '1'
docker compose stop api worker
docker compose up -d --wait mongodb
docker compose build api worker
$legacyVolume = 'pythonproject_chat'
docker compose run --rm --no-deps -v "${legacyVolume}:/legacy:ro" api python -m landing_chat.migrate_sqlite /legacy/chat.sqlite
if ($LASTEXITCODE -eq 0) { docker compose up -d }
```

The SQLite HTTP integration tests run without external services. To run the same scenarios against MongoDB, set `CHAT_TEST_MONGO_URI` to the address of a separate replica set reachable from the host. If this variable is not set, pytest skips only the MongoDB variants. Each test uses a temporary database.