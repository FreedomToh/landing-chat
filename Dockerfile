FROM ghcr.io/astral-sh/uv:0.13.13 AS uv
FROM python:3.14-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src/ src/
RUN uv sync --locked --no-dev --no-editable
ENV PATH="/app/.venv/bin:$PATH"
CMD ["uvicorn","landing_chat.bootstrap:create_app","--factory","--host","0.0.0.0","--no-proxy-headers"]