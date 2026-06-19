from urllib.parse import quote
import logging

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from .auth import require_api_key
from .. import config
from ..queue import IncomingMessage
from ..transports import signal, whatsapp

router = APIRouter(prefix="/messages", dependencies=[Depends(require_api_key)])
logger = logging.getLogger(__name__)


@router.get("")
async def list_recent_messages(
    transport: str | None = None,
    sender: str | None = None,
    group: str | None = None,
    query: str | None = None,
    limit: int = 10,
    include_raw: bool = False,
    include_system: bool = False,
    include_status: bool = False,
):
    if limit <= 0 or limit > 50:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 50")
    if transport and transport not in {"signal", "telegram", "viber", "whatsapp"}:
        raise HTTPException(
            status_code=400,
            detail="transport must be signal, telegram, viber, or whatsapp",
        )

    redis = aioredis.from_url(config.REDIS_URL, decode_responses=False)
    try:
        rows = await redis.xrevrange("switchboard:incoming", count=1000)
    finally:
        await redis.aclose()

    loaded_messages = [
        (_decode_stream_id(stream_id), IncomingMessage.from_redis_fields(fields))
        for stream_id, fields in rows
    ]
    identity_maps = await _load_identity_maps(loaded_messages)

    matched_count = 0
    matched_messages = []
    for stream_id, message in loaded_messages:
        _enrich_message_identity(message, identity_maps)
        if message.transport == "whatsapp":
            if not include_system and whatsapp.is_system_message(message.raw):
                continue
            if not include_status and whatsapp.is_status_broadcast(message.raw):
                continue
        if transport and message.transport != transport:
            continue
        if sender and not _matches_text(
            sender, message.sender, message.sender_name
        ):
            continue
        if group and not _matches_text(group, message.group_id or "", message.group_name):
            continue
        if query and not _matches_text(
            query,
            message.transport,
            message.sender,
            message.sender_name,
            message.group_id or "",
            message.group_name,
            message.text or "",
        ):
            continue

        matched_count += 1
        matched_messages.append((stream_id, message))

    matched_messages.sort(key=lambda item: item[1].timestamp, reverse=True)
    return {
        "matched": matched_count,
        "messages": [
            _message_summary(stream_id, message, include_raw)
            for stream_id, message in matched_messages[:limit]
        ],
    }


@router.get("/{message_ref}/attachments")
async def list_message_attachments(message_ref: str):
    message = await _load_message(message_ref)
    return {
        "message_id": message.message_id,
        "stream_id": message_ref if "-" in message_ref else None,
        "transport": message.transport,
        "attachments": _attachments_for(message),
    }


@router.get("/{message_ref}/attachments/{attachment_index}")
async def get_message_attachment(message_ref: str, attachment_index: int):
    message = await _load_message(message_ref)
    if message.transport != "whatsapp":
        raise HTTPException(status_code=501, detail=f"Attachment download is not implemented for {message.transport}")

    try:
        attachment = await whatsapp.download_attachment(message.raw, attachment_index)
    except IndexError:
        raise HTTPException(status_code=404, detail="Attachment not found")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not download attachment: {exc}") from exc

    filename = quote(attachment.filename)
    return Response(
        content=attachment.content,
        media_type=attachment.content_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


def _attachments_for(message: IncomingMessage) -> list[dict]:
    if message.transport == "whatsapp":
        return [attachment.__dict__ for attachment in whatsapp.list_attachments(message.raw)]
    return []


def _message_summary(
    stream_id: str, message: IncomingMessage, include_raw: bool
) -> dict:
    summary = {
        "stream_id": stream_id,
        "message_id": message.message_id,
        "transport": message.transport,
        "sender": message.sender,
        "sender_name": message.sender_name,
        "recipient": message.recipient,
        "reply_transport": message.transport,
        "reply_recipient": message.group_id or message.sender,
        "text": message.text,
        "timestamp": message.timestamp,
        "group_id": message.group_id,
        "group_name": message.group_name,
    }
    if include_raw:
        summary["raw"] = message.raw
    return summary


def _matches_text(needle: str, *values: str) -> bool:
    normalized_needle = needle.casefold()
    return any(normalized_needle in value.casefold() for value in values if value)


async def _load_identity_maps(
    messages: list[tuple[str, IncomingMessage]],
) -> dict[str, dict[str, str]]:
    maps: dict[str, dict[str, str]] = {}
    needs_signal_contacts = any(
        message.transport == "signal" and not message.sender_name
        for _stream_id, message in messages
    )
    needs_whatsapp_contacts = any(
        message.transport == "whatsapp" and not message.sender_name
        for _stream_id, message in messages
    )
    needs_whatsapp_groups = any(
        message.transport == "whatsapp" and message.group_id and not message.group_name
        for _stream_id, message in messages
    )

    if needs_signal_contacts:
        try:
            maps["signal_contacts"] = _identity_map(await signal.list_contacts())
        except Exception:
            logger.warning("Could not resolve Signal contact names", exc_info=True)

    if needs_whatsapp_contacts:
        try:
            maps["whatsapp_contacts"] = _identity_map(await whatsapp.list_contacts())
        except Exception:
            logger.warning("Could not resolve WhatsApp contact names", exc_info=True)
    if needs_whatsapp_groups:
        try:
            maps["whatsapp_groups"] = _identity_map(await whatsapp.list_groups())
        except Exception:
            logger.warning("Could not resolve WhatsApp group names", exc_info=True)

    return maps


def _identity_map(items: list[dict]) -> dict[str, str]:
    resolved = {}
    for item in items:
        name = item.get("name") or item.get("FullName") or item.get("PushName") or ""
        if not isinstance(name, str) or not name.strip():
            continue
        for key in _identity_keys(item.get("id") or item.get("number") or ""):
            resolved[key] = name.strip()
    return resolved


def _identity_keys(value: object) -> set[str]:
    if not isinstance(value, str) or not value.strip():
        return set()
    identifier = value.strip()
    keys = {identifier}
    bare = identifier.split("@", 1)[0].split(":", 1)[0].lstrip("+")
    if bare:
        keys.update({bare, f"+{bare}", f"{bare}@s.whatsapp.net"})
    return keys


def _enrich_message_identity(
    message: IncomingMessage, identity_maps: dict[str, dict[str, str]]
) -> None:
    if not message.sender_name:
        sender_map = identity_maps.get(f"{message.transport}_contacts", {})
        for key in _identity_keys(message.sender):
            if key in sender_map:
                message.sender_name = sender_map[key]
                break

    if message.group_id and not message.group_name:
        group_map = identity_maps.get(f"{message.transport}_groups", {})
        for key in _identity_keys(message.group_id):
            if key in group_map:
                message.group_name = group_map[key]
                break


def _decode_stream_id(stream_id) -> str:
    if isinstance(stream_id, bytes):
        return stream_id.decode()
    return str(stream_id)


async def _load_message(message_ref: str) -> IncomingMessage:
    redis = aioredis.from_url(config.REDIS_URL, decode_responses=False)
    try:
        if "-" in message_ref:
            rows = await redis.xrange("switchboard:incoming", min=message_ref, max=message_ref, count=1)
            if rows:
                return IncomingMessage.from_redis_fields(rows[0][1])
        else:
            rows = await redis.xrevrange("switchboard:incoming", count=1000)
            for _entry_id, fields in rows:
                if fields.get(b"message_id", b"").decode() == message_ref:
                    return IncomingMessage.from_redis_fields(fields)
    finally:
        await redis.aclose()

    raise HTTPException(status_code=404, detail="Message not found")
