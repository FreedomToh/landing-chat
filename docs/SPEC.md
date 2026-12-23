# Chat between landing page visitors and the owner via Telegram

## 1. Purpose and scope

The backend for a personal landing page supports two-way text messaging. The visitor writes on the site, and the owner reads and replies in a private Telegram supergroup. Each conversation has its own topic in the group. The landing page developer implements the chat interface.

The main acceptance criterion is that a visitor can send a message, close the tab, receive the owner's reply while away, and see the full conversation when they return in the same browser.

## 2. Messaging scenarios and rules

| Event | Expected behavior |
| --- | --- |
| First message | The API accepts a name, email address, and message text. The name and text are required. The email address only needs a format check. Once validation passes, the backend saves the message and arranges delivery to a new topic. The owner sees the visitor's name and reply email address. |
| Follow-up message | The API uses the secure cookie from the same browser to find the conversation. Subsequent messages go to the same topic, even after the visitor closes the tab. |
| Owner reply | The owner uses Telegram's Reply action on a message in the relevant topic. The backend checks the sender and group, finds the conversation by topic ID, and saves the reply for the visitor. Messages sent in the topic without using Reply remain notes in Telegram and are not visible to the visitor. |
| Two visitors message at the same time | Each visitor has a separate topic and history, even if they enter the same name or email address. The API only allows visitors to read and send messages in the conversation associated with their own session. |
| Returning to the site | With a valid cookie, the visitor receives the history in chronological order. After the cookie is cleared, the next message starts a new conversation. Knowing the email address does not grant access to the previous history. |
| Deletion | The backend handles the `/delete` command only when it comes from the owner in the topic for that conversation. The backend deletes the local history, name, email address, and session association, and cancels pending deliveries. The owner manually deletes the topic and its contents in Telegram. A later message from the old topic does not restore the conversation. |

History is retained until the owner manually deletes it. Both directions support text. The delete command and Telegram service events are not recorded in the history as owner replies.

## 3. Architecture and API

### uv project structure

The application ships as a single installable Python package with two entry points: one for the API process and one for the worker. The distribution name in `pyproject.toml` is `landing-chat`; the import package is `landing_chat`. The target structure is shown below. The top line is the root of the existing repository containing `pyproject.toml`. Source files go directly under its `src/landing_chat/` directory. [uv project structure](https://docs.astral.sh/uv/concepts/projects/init/#applications)

```text
landing-chat/
├── pyproject.toml
├── uv.lock
├── .python-version
├── README.md
├── Dockerfile
├── compose.yaml
├── compose.sqlite.yaml
├── docs/
├── src/
│   └── landing_chat/
│       ├── __init__.py
│       ├── bootstrap.py        # Settings, dependency wiring, and the create_app factory
│       ├── run_worker.py       # Worker process entry point
│       ├── domain/
│       │   ├── conversation.py # Conversation, messages, and rules for appending to history
│       │   └── delivery.py     # Outbound message delivery state and rules
│       ├── application/
│       │   ├── conversations.py # Start conversations, send messages, read history, reply, and delete
│       │   ├── delivery.py      # Outbox publishing and delivery job execution
│       │   └── ports.py         # Contracts for storage, transactions, and external services
│       ├── entrypoints/
│       │   ├── http.py         # FastAPI routes, request and response schemas, and cookies
│       │   ├── telegram.py     # Incoming updates and owner commands
│       │   └── amqp.py         # Job receipt and acknowledgement
│       └── infrastructure/
│           ├── mongodb.py       # Collections, repositories, transactions, outbox, and history
│           ├── rabbitmq.py     # Queue and publishing via aiormq
│           ├── telegram.py     # Topic creation and message delivery via the Bot API
│           └── captcha.py      # CAPTCHA verification client
└── tests/
    ├── unit/                   # Domain and application use cases with test doubles for ports
    ├── integration/            # HTTP, SQLite, MongoDB, and RabbitMQ
    └── e2e/                    # Isolated Compose stack and live Telegram
```

Application subpackages contain `__init__.py`. The `[build-system]` section of `pyproject.toml` defines the build backend for the package under `src/`. The local environment and Docker install the package with `uv sync --locked`. The target launch commands are `uv run uvicorn landing_chat.bootstrap:create_app --factory --host 0.0.0.0` for the API and `uv run python -m landing_chat.run_worker` for the worker. Both processes use the same image. Tests import `landing_chat` from the installed package.

### Domain model (DDD)

The application has one bounded context: **messaging between the visitor and the owner**. HTTP requests, Telegram updates, and RabbitMQ jobs use different input formats but all work with the same conversation model.

| Concept | Responsibilities and invariants |
| --- | --- |
| Conversation (`Conversation`) | The aggregate root has its own ID and brings together the visitor's contact information and messages. Messages are added through the conversation, which determines their order. A conversation can have one associated topic. The topic may not exist yet while the first message is awaiting delivery. |
| Message (`Message`) | An entity with a stable ID, text, author, and position in the conversation. It belongs to one conversation. Retrying a visitor request with the same key within the conversation preserves the message's identity and position. |
| Visitor contact (`VisitorContact`) | A value object containing a name and email address. Two visitors with identical contact information can have different conversations. Access to history is determined by the session association. |
| Outbound message delivery | The delivery state is tied to the visitor's message ID. If delivery has already been confirmed, reprocessing skips sending. An incoming reply from the owner is available in history as soon as it is committed to the selected store. |

To add a message, the repository loads the conversation state needed to enforce its rules. The message position is assigned atomically when the message is saved. History can grow until it is manually deleted, so history queries read records in batches by conversation and position.

### Layers and transaction boundaries

| Layer | Responsibilities |
| --- | --- |
| `domain` | Domain types and behavior. Dependencies are limited to the Python standard library. Rules for adding messages and transitioning delivery state are tested by calling domain methods directly in `pytest`. |
| `application` | Use cases work with the domain and define ports for external operations. For example, the send use case checks the session, enforces limits and the CAPTCHA decision, calls a conversation method, and defines the transaction boundary. |
| `entrypoints` | Inbound adapters translate HTTP, Telegram, and AMQP data into use case calls. They map the use case outcome to the appropriate HTTP error, long polling offset, or AMQP acknowledgement. |
| `infrastructure` | Port implementations for MongoDB, SQLite, RabbitMQ, Telegram, and CAPTCHA. Repositories map records from the selected database to domain types. Database queries, network clients, and provider-specific formats stay in the adapters. |

Import dependencies point from the adapters to `application`, then to `domain`. `bootstrap.py` selects the concrete implementations when each process starts. This makes it possible to test the same use case with a test repository and with each supported store.

- **Sending from the landing page.** The HTTP adapter calls the send use case. The repository and outbox share one Unit of Work and one transaction in the selected store. Publishing to RabbitMQ and calling Telegram happen after the transaction commits. The AMQP adapter acknowledges the job after the processing result is saved.
- **Owner reply.** The Telegram adapter passes the update ID, sender, group, topic, text, and whether the message is an explicit Reply to the application layer. A reference to the topic creation service message does not itself count as a Reply. The use case checks that the owner is authorized to reply, finds the conversation, and atomically saves the message and records the update as processed. After the commit, the adapter advances the long polling offset.
- **Deletion.** In one Unit of Work, the use case deletes the conversation, its history, its associations, and its local jobs. The handler for a previously published job checks that the message still exists before sending.

### Transition from the current modules

The HTTP application currently lives in `main.py` at the repository root, storage and settings are in `storage.py`, and Telegram and RabbitMQ handling is in `worker.py`. In the target structure, routes move to `entrypoints/http.py`, database queries to `infrastructure/mongodb.py`, conversation rules to `domain`, and operation coordination to `application`. Dependency wiring replaces the direct creation of storage and clients inside handlers. The Dockerfile and Compose commands switch to the package entry points in the same change. Tests are organized under `tests/`; the live test runs separately at `tests/e2e/live_check.py`.

### Services

The base Docker Compose configuration runs four services on one host. In SQLite mode, only `api`, `worker`, and `rabbitmq` run.

| Service | Responsibilities |
| --- | --- |
| `api` | A single FastAPI instance under the landing page's domain. It validates requests, saves messages to the selected database, and returns history to the browser. |
| `worker` | Publishes delivery jobs to RabbitMQ and processes the queue via `aiormq`. A separate task receives owner replies through Telegram long polling and writes them directly to the selected database. Telegram polling and incoming reply processing continue when the broker is unavailable. |
| `mongodb` | In MongoDB mode, a single-node replica set stores state in a persistent volume and supports transactions. |
| `rabbitmq` | Holds the delivery queue for messages from the landing page to Telegram. The worker can reach it over the internal Compose network. |

In MongoDB mode, the API and worker connect to MongoDB over the internal Compose network. In SQLite mode, both open the same local file in the persistent `sqlite` volume. SQLite runs on one machine only; do not use NFS or other shared network file systems. Both modes require RabbitMQ and use the same outbox mechanism. Each mode has its own broker volume so that the queue does not contain jobs from the other database. To enable topic creation, the owner enables topics in the supergroup and makes the bot an administrator with permission to manage topics. [Telegram Bot API](https://core.telegram.org/bots/api#createforumtopic)

The backend stores the association between the browser session, the conversation, and the pair of Telegram group and topic IDs. Each message stores its conversation, direction, text, and position, plus a delivery state for messages outbound to Telegram. This lets the backend serve history to the site and resume pending deliveries after a container restart.

### Delivery from the landing page to Telegram

1. The API saves the text and the publishing job in one transaction (transactional outbox). After the transaction commits, it returns a pending delivery status, even if RabbitMQ or Telegram is temporarily unavailable. If the write fails, the API tells the visitor that the message was not accepted.
2. The worker publishes the message ID via `aiormq` as a persistent message to a durable queue. Publishing is complete once the message has been routed successfully and the broker has acknowledged it (publisher confirm). If publishing fails, the worker retries with the same ID. The name, email address, and text are stored in the selected database. [RabbitMQ acknowledgements and confirms](https://www.rabbitmq.com/docs/confirms) · [aiormq documentation](https://github.com/mosquito/aiormq)
3. When the worker receives a job, it checks the conversation and message state in the selected database. A job for a deleted conversation or an already delivered message completes without sending. For a pending message, the worker finds or creates the topic and sends the text, preserving the order within the conversation.
4. After Telegram returns a successful response, the worker records the result in the selected database and acknowledges the job to the broker (consumer acknowledgement). If a temporary error occurs, the job remains available for a delayed retry. If Telegram processed the request but the worker lost the response or exited before saving the result, retrying may create a duplicate in Telegram. The site's history retains one record with the original ID.

### Owner replies and the landing page API

The worker checks the sender, group, and topic of the incoming message. The reply and the Telegram update ID are saved in one transaction before the long polling offset advances. The landing page receives the reply on its next history request. Under normal conditions, it takes no more than five seconds from the owner's reply to its appearance on the site.

The API must support three operations for the landing page developer.

1. Start a conversation with a name, email address, and first message. The response indicates whether the message was accepted, whether CAPTCHA is required, or which fields need correction.
2. Add text to the current conversation. Once the message is saved, the visitor can close the tab. If Telegram is temporarily unavailable, the API returns a pending delivery status and the backend retries on its own, including when it has not yet been able to create the topic.
3. Retrieve the visitor's own history and request messages added since the last message received. Under normal conditions, the owner's reply must appear in the open chat within five seconds. The implementation must account for the combined delay of receiving updates from Telegram and the landing page polling the API.

A browser request retried after a lost connection must refer to the same logical message. Reprocessing an incoming Telegram update must not add a second history entry either. As part of implementation, document the routes, fields, delivery states, and errors for landing page integration.

## 4. Spam prevention and data access

Before creating a topic, the backend validates the fields and enforces rate limits by IP address and browser session. When it detects suspicious activity, the API tells the landing page that CAPTCHA is required. Topic creation and sending are allowed once server-side CAPTCHA verification succeeds and the request is within the rate limits. A typical visitor can start a conversation without CAPTCHA.

The configured Telegram ID identifies the owner. Text from another group, an unknown topic, or a different sender cannot reach the visitor. Reading history and sending messages are tied to the browser session. Server-side retention does not depend on whether the visitor still has the cookie.

## 5. Environment and configuration

The project uses Python 3.14, uv, the version of FastAPI current at implementation time, Pydantic, pydantic-settings, pytest, pytest-asyncio, httpx2 for HTTP tests, RabbitMQ, the `aiormq` AMQP client, and a Telegram library. Python dependency versions are pinned in the lockfile. Local runs and integration checks use the services in `compose.yaml`.

Settings and secrets are supplied through environment variables. The application, tests, and startup instructions must not read or automatically load `.env`. Before invoking Docker Compose in PowerShell, set `$env:COMPOSE_DISABLE_ENV_FILE = '1'` to prevent Compose itself from reading the file. Installing `envskill` is no longer required. [Docker Compose environment variables](https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_disable_env_file)

`CHAT_STORAGE` selects the storage backend: `mongo` (the default) or `sqlite`. For MongoDB, set `CHAT_MONGO_URI` to a reachable replica set. For SQLite, `CHAT_SQLITE_PATH` defaults to `chat.sqlite` relative to the working directory; use the same absolute path for the API and the worker where possible.

Set `COMPOSE_DISABLE_ENV_FILE=1` before startup and keep it set for all subsequent Compose commands. Start the services with:

- MongoDB: `docker compose up -d --build`.
- SQLite: `docker compose -f compose.yaml -f compose.sqlite.yaml up -d --build`. Compose v2.28.1 or later is recommended for `!reset` support in `depends_on`. Without the `mongo` profile, MongoDB does not start. The override sets `CHAT_STORAGE=sqlite` and `CHAT_SQLITE_PATH=/data/chat.sqlite` and mounts the shared local `sqlite` volume for both processes. The SQLite variant does not publish the RabbitMQ port to the host.

For subsequent Compose commands in SQLite mode, pass the same two `-f` options in the same order and keep the same project name. Switching modes does not move data. For a compatible SQLite database, a separate offline import into an empty MongoDB database is available, as described in the [README](../README.md#mongodb-and-migration-from-sqlite).

## 6. Acceptance criteria

| Check | What it verifies |
| --- | --- |
| Installation and entry points | In a clean environment, `landing_chat` can be imported after `uv sync --locked`. Compose services launch the API and worker from the installed package. Domain and application use case unit tests run with in-memory test implementations of the ports. |
| Ruff linting and formatting | From the project root, `ruff check src tests` and `ruff format --check src tests` exit with status 0. Before acceptance, fix all lint and formatting issues in source files and tests, then rerun both checks. |
| Local pytest suite | `uv run --locked pytest -q --tb=short` runs the unit tests and SQLite integration tests. The same HTTP scenarios run against MongoDB when `CHAT_TEST_MONGO_URI` is set. RabbitMQ and live Telegram checks run separately. The agreed success and failure scenarios are covered, including required fields and email format, rate limits and CAPTCHA, session isolation, reply routing, repeated events, Telegram failures, and deletion with a pending delivery. No numerical coverage threshold is specified. |
| Compose startup and restart | Both variants start the API, worker, and RabbitMQ with the supplied settings. In the SQLite variant without the `mongo` profile, MongoDB does not run, and the API and worker use a shared local file. Recreating services with the existing volumes preserves history and restores the queue and pending delivery processing. |
| RabbitMQ outage and recovery | In the test stack, stop the broker, accept a new message, and verify that delivery is pending. While the broker is down, an owner reply in an existing topic is available through the API. After the broker restarts, the new message is delivered to the correct topic without the visitor resubmitting it. |
| Job redelivery | Using a real RabbitMQ broker, redeliver a job with the same ID to the worker after the successful delivery has been recorded. The worker acknowledges it without sending the message again. Separately, check a job that remains in the queue after its conversation is deleted. |
| Automated test with live Telegram | The test sends unique text through the API using a visitor session. A separate test Telegram account configured as the owner finds the message in a topic in the private test group, posts a regular note, and sends an explicit Reply. The test requests history for the same session and verifies the message order, that the note is absent, and that the reply appears within the agreed time limit. |

For the live test, set up a test bot with the required permissions, a private group with topics enabled, and an authorized client session for a separate test account. After setup, the test runs without anyone sending messages manually. Local tests must be runnable separately.

## 7. Implementation decisions

The developer chooses the Telegram libraries for the bot and test account, the CAPTCHA provider, numerical limits, retry intervals, topic names, and specific API routes, within the behavior described above.
