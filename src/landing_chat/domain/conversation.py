from dataclasses import dataclass, replace

from .delivery import DeliveryState


@dataclass(frozen=True)
class VisitorContact:
    name: str
    email: str | None = None


@dataclass(frozen=True)
class Message:
    chat: int
    text: str
    direction: str
    status: DeliveryState | None
    request_id: str | None = None
    id: int | None = None


@dataclass(frozen=True)
class Conversation:
    id: int
    contact: VisitorContact
    topic: int | None = None

    def append(self, text, request_id=None):
        if not text.strip():
            raise ValueError("empty message")
        visitor = request_id is not None
        return Message(
            self.id,
            text,
            "visitor" if visitor else "owner",
            DeliveryState.PENDING if visitor else None,
            request_id,
        )

    def bind(self, topic):
        if self.topic is not None and self.topic != topic:
            raise ValueError("conversation already has a topic")
        return replace(self, topic=topic)
