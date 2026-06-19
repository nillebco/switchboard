import json
import logging

from fastapi import APIRouter, HTTPException, Request, status

from ...queue import MessageQueue
from ...transports.viber import normalize_webhook, verify_signature

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/viber")


@router.post("")
async def handle_viber_webhook(request: Request):
    raw = await request.body()
    signature = request.headers.get("X-Viber-Content-Signature")
    if not verify_signature(raw, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Viber signature")

    body = json.loads(raw or b"{}")
    incoming = normalize_webhook(body)
    if incoming is None:
        return {"status": "ignored"}

    queue: MessageQueue = request.app.state.queue
    await queue.publish(incoming)
    logger.info("viber webhook queued: %s from %s", incoming.message_id, incoming.sender)
    return {"status": "ok"}
