from urllib.parse import quote

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from .auth import require_api_key
from .. import config
from ..queue import IncomingMessage
from ..transports import whatsapp

router = APIRouter(prefix="/messages", dependencies=[Depends(require_api_key)])


@router.get("")
async def list_recent_messages(
    transport: str | None = None,
    sender: str | None = None,
    group: str | None = None,
    query: str | None = None,
    limit: int = 10,
    include_raw: bool = False,
):
    if limit <= 0 or limit > 50:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 50")
    if transport and transport not in {"signal", "telegram", "whatsapp"}:
        raise HTTPException(
            status_code=400,
            detail="transport must be signal, telegram, or whatsapp",
        )

    redis = aioredis.from_url(config.REDIS_URL, decode_responses=False)
    try:
        rows = await redis.xrevrange("switchboard:incoming", count=1000)
    finally:
        await redis.aclose()

    matched_count = 0
    messages = []
    for stream_id, fields in rows:
        message = IncomingMessage.from_redis_fields(fields)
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
        if len(messages) < limit:
            messages.append(
                _message_summary(_decode_stream_id(stream_id), message, include_raw)
            )

    return {"matched": matched_count, "messages": messages}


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
