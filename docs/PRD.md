# Telegram chatbot

## Description

Build a Telegram chatbot that relays messages between the landing page and a single Telegram account.

## Context
The personal landing page needs a way for visitors to communicate directly with the owner of the Telegram account.

## Stack
- Python 3.14
- uv
- FastAPI (latest)
- pydantic-settings
- pydantic
- pytest, pytest-asyncio, httpx2 (for HTTP tests)
- envskill
- A Telegram integration library
- RabbitMQ for message delivery, with aiormq

## Constraints
- Never read `.env`.

## Readiness criteria
The finished backend must:
- Deliver messages from the landing page to the Telegram chat.
- Load the message history for the specific user.
- Protect against fraud and spam.
- Run in a Docker container and provide a local environment for testing and development.
- Have full unit test coverage with pytest and integration tests with Telegram.

## Verification
- The pytest suite passes.
- The container starts successfully.
- The integration tests pass.
