import hashlib
import secrets
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from ..application.conversations import Rejected
from ..application.ports import Unavailable
from ..domain.conversation import VisitorContact


class Message(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    request_id: UUID
    text: str = Field(min_length=1, max_length=3200)
    captcha_token: str | None = Field(default=None, max_length=2048)


class Start(Message):
    name: str = Field(min_length=1, max_length=100)
    email: EmailStr | None = None


class Receipt(BaseModel):
    id: int
    status: Literal["pending", "delivered"]


class HistoryEntry(BaseModel):
    id: int
    text: str
    direction: Literal["visitor", "owner"]
    status: Literal["pending", "delivered"] | None


def http_application(
    conversations,
    secure_cookie,
    initialize,
    close,
    *,
    cors_allowed_origins: tuple[str, ...] = (),
):

    @asynccontextmanager
    async def lifespan(app):
        try:
            initialize()
            yield
        finally:
            close()

    app = FastAPI(lifespan=lifespan)
    if cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
            expose_headers=["Retry-After"],
        )
    cookie = "__Host-chat" if secure_cookie else "chat"

    @app.middleware("http")
    async def private(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Unavailable)
    async def unavailable(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    def session(request, response=None):
        token = request.cookies.get(cookie)
        if not token:
            if response is None:
                raise HTTPException(428, "initialize_session")
            token = secrets.token_urlsafe(32)
            response.set_cookie(
                cookie,
                token,
                max_age=31536000,
                httponly=True,
                secure=secure_cookie,
                samesite="strict",
            )
        return hashlib.sha256(token.encode()).hexdigest()

    async def accept(data, request, first):
        sid = session(request)
        contact = VisitorContact(data.name, data.email) if first else None
        try:
            msg = await conversations.submit(
                sid,
                request.client.host,
                str(data.request_id),
                data.text,
                contact,
                data.captcha_token,
            )
        except Rejected as exc:
            code = str(exc)
            status = {
                "chat_exists": 409,
                "request_id_conflict": 409,
                "no_chat": 404,
                "captcha_required": 403,
                "rate_limited": 429,
            }[code]
            headers = {"Retry-After": "60"} if status == 429 else None
            raise HTTPException(status, code, headers=headers) from exc
        return {"id": msg.id, "status": msg.status}

    @app.get("/api/messages", response_model=list[HistoryEntry])
    def history(
        request: Request, response: Response, after: Annotated[int, Query(ge=0)] = 0
    ):
        sid = session(request, response)
        return [
            {"id": m.id, "text": m.text, "direction": m.direction, "status": m.status}
            for m in conversations.history(sid, after)
        ]

    @app.post("/api/chats", status_code=202, response_model=Receipt)
    async def start(data: Start, request: Request):
        return await accept(data, request, True)

    @app.post("/api/messages", status_code=202, response_model=Receipt)
    async def append(data: Message, request: Request):
        return await accept(data, request, False)

    return app
