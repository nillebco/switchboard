import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Protocol, runtime_checkable


@dataclass
class IncomingMessage:
    transport: str
    sender: str
    recipient: str
    text: str | None
    message_id: str
    timestamp: int
    group_id: str | None
    sender_name: str = ""
    group_name: str = ""
    raw: dict = field(default_factory=dict)

    def to_redis_fields(self) -> dict[str, str]:
        return {
            "transport": self.transport,
            "sender": self.sender,
            "sender_name": self.sender_name,
            "recipient": self.recipient,
            "text": self.text or "",
            "message_id": self.message_id,
            "timestamp": str(self.timestamp),
            "group_id": self.group_id or "",
            "group_name": self.group_name,
            "raw": json.dumps(self.raw),
        }

    @classmethod
    def from_redis_fields(cls, fields: dict) -> "IncomingMessage":
        def field(name: str, default: str = "") -> str:
            value = fields.get(name.encode(), default.encode())
            return value.decode()

        return cls(
            transport=field("transport"),
            sender=field("sender"),
            sender_name=field("sender_name"),
            recipient=field("recipient"),
            text=field("text") or None,
            message_id=field("message_id"),
            timestamp=_parse_timestamp(field("timestamp")),
            group_id=field("group_id") or None,
            group_name=field("group_name"),
            raw=json.loads(field("raw", "{}")),
        )


@runtime_checkable
class MessageQueue(Protocol):
    async def publish(self, message: IncomingMessage) -> None: ...
    async def subscribe(self, group: str, consumer: str, handler: Callable[[IncomingMessage], Any]) -> None: ...


class NullQueue:
    async def publish(self, message: IncomingMessage) -> None:
        pass

    async def subscribe(self, group: str, consumer: str, handler: Callable[[IncomingMessage], Any]) -> None:
        pass


def _parse_timestamp(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        return int(datetime.fromisoformat(value).timestamp())
