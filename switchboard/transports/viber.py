import hashlib
import hmac
import logging
import time
from typing import Any

import httpx

from .. import config
from ..queue import IncomingMessage

logger = logging.getLogger(__name__)

_BASE_URL = "https://chatapi.viber.com/pa"


def _headers() -> dict[str, str]:
    if not config.VIBER_AUTH_TOKEN:
        raise RuntimeError("VIBER_AUTH_TOKEN not configured")
    return {"X-Viber-Auth-Token": config.VIBER_AUTH_TOKEN}


def _sender() -> dict[str, str]:
    sender = {"name": config.VIBER_SENDER_NAME or "Switchboard"}
    if config.VIBER_SENDER_AVATAR:
        sender["avatar"] = config.VIBER_SENDER_AVATAR
    return sender


async def send(recipient: str, message: str) -> None:
    payload = {
        "receiver": recipient,
        "type": "text",
        "sender": _sender(),
        "text": message,
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{_BASE_URL}/send_message",
            headers=_headers(),
            json=payload,
            timeout=15,
        )
        resp.raise_for_status()
    _raise_viber_error(resp.json())


async def ensure_webhook() -> None:
    if not config.VIBER_AUTH_TOKEN or not config.VIBER_WEBHOOK_URL:
        return

    payload = {
        "url": config.VIBER_WEBHOOK_URL,
        "event_types": ["message", "subscribed", "unsubscribed", "conversation_started"],
        "send_name": True,
        "send_photo": False,
    }
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{_BASE_URL}/set_webhook",
                headers=_headers(),
                json=payload,
                timeout=10,
            )
            resp.raise_for_status()
            _raise_viber_error(resp.json())
            logger.info("viber webhook registered: %s", config.VIBER_WEBHOOK_URL)
        except Exception:
            logger.warning("Failed to register Viber webhook", exc_info=True)


def verify_signature(raw_body: bytes, signature: str | None) -> bool:
    if not config.VIBER_AUTH_TOKEN:
        return True
    if not signature:
        return False
    expected = hmac.new(
        config.VIBER_AUTH_TOKEN.encode(),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def normalize_webhook(body: dict[str, Any]) -> IncomingMessage | None:
    event = body.get("event")
    if event == "webhook":
        return None
    if event not in {"message", "conversation_started"}:
        return None

    user = body.get("sender") if event == "message" else body.get("user")
    if not isinstance(user, dict):
        return None

    message = body.get("message") if isinstance(body.get("message"), dict) else {}
    text = _message_text(message, body)
    message_token = body.get("message_token")

    return IncomingMessage(
        transport="viber",
        sender=str(user.get("id", "")),
        sender_name=str(user.get("name", "")),
        recipient=config.VIBER_SENDER_NAME or "@viber-bot",
        text=text,
        message_id=str(message_token or ""),
        timestamp=_timestamp(body.get("timestamp")),
        group_id=None,
        group_name="",
        raw=body,
    )


def _message_text(message: dict[str, Any], body: dict[str, Any]) -> str | None:
    text = message.get("text")
    if isinstance(text, str):
        return text
    if body.get("event") == "conversation_started":
        context = body.get("context")
        return str(context) if context else None
    return None


def _timestamp(value: Any) -> int:
    try:
        timestamp = int(value)
    except (TypeError, ValueError):
        return int(time.time())
    if timestamp > 10_000_000_000:
        return timestamp // 1000
    return timestamp


def _raise_viber_error(data: dict[str, Any]) -> None:
    if data.get("status") in (None, 0):
        return
    raise RuntimeError(f"Viber API error {data.get('status')}: {data.get('status_message')}")
