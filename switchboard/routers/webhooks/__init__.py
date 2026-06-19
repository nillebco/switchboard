from fastapi import APIRouter

from .viber import router as viber_router
from .whatsapp import router as whatsapp_router

router = APIRouter(prefix="/webhooks")
router.include_router(viber_router)
router.include_router(whatsapp_router)
