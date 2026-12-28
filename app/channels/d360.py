"""WhatsApp через песочницу 360dialog, официального партнёра WhatsApp.

Формат сообщений такой же, как у Meta Cloud API, поэтому разбор входящих общий с meta.py.
Песочница пишет только на номер, с которого получен ключ, и принимает не больше 25 запросов на отправку.
Поэтому каждый ответ бота уходит одним сообщением.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re

import httpx

from ..config import Settings
from .split import split_message

log = logging.getLogger("mk.d360")
TEXT_LIMIT = 4000  # предел WhatsApp 4096 символов
LIMIT_REACHED = 429

status = {"received": 0, "sent": 0, "failed": 0, "last_error": "", "webhook": "", "delivery": ""}


def ready(settings: Settings) -> bool:
    return bool(settings.d360_api_key)


def secret(settings: Settings) -> str:
    """Песочница не подписывает уведомления, поэтому в адресе вебхука есть секрет. Он считается из ключа и нигде не хранится."""
    return hmac.new(settings.d360_api_key.encode(), b"webhook", hashlib.sha256).hexdigest()[:32]


def secret_ok(settings: Settings, value: str) -> bool:
    return ready(settings) and hmac.compare_digest(value.encode(), secret(settings).encode())


def _headers(settings: Settings) -> dict:
    return {"D360-API-KEY": settings.d360_api_key, "Content-Type": "application/json"}


def register(settings: Settings) -> bool:
    """Сообщает песочнице адрес бота при запуске, чтобы не настраивать его руками."""
    base = settings.public_base_url.rstrip("/") or (f"https://{settings.railway_public_domain}" if settings.railway_public_domain else "")
    if not ready(settings) or not base.startswith("https://"):
        return False
    try:
        r = httpx.post(f"{settings.d360_base_url}/v1/configs/webhook", json={"url": f"{base}/webhooks/360dialog/{secret(settings)}"},
                       headers=_headers(settings), timeout=15)
        status["webhook"] = "ok" if r.is_success else f"error {r.status_code}"
    except httpx.HTTPError as exc:
        status["webhook"] = f"error {type(exc).__name__}"
    log.info("Вебхук 360dialog: %s", status["webhook"])
    return status["webhook"] == "ok"


def _recipient(contact: str) -> dict:
    who = contact.removeprefix("whatsapp:")
    return {"recipient": who[3:]} if who.startswith("id:") else {"to": re.sub(r"\D", "", who)}


def send(settings: Settings, contact: str, text: str) -> bool:
    """Ошибка отправки не должна ломать заказ, поэтому исключений здесь нет."""
    if not ready(settings) or not text:
        return False
    for part in split_message(text, TEXT_LIMIT):
        try:
            r = httpx.post(f"{settings.d360_base_url}/v1/messages",
                           json={"messaging_product": "whatsapp", "recipient_type": "individual", **_recipient(contact), "type": "text", "text": {"body": part}},
                           headers=_headers(settings), timeout=15)
            code = "" if r.is_success else "429: закончился лимит песочницы" if r.status_code == LIMIT_REACHED else str(r.status_code)
        except httpx.HTTPError as exc:
            code = type(exc).__name__
        if code:
            status["failed"] += 1
            status["last_error"] = code
            log.warning("360dialog не принял сообщение: %s", code)
            return False
    status["sent"] += 1
    status["last_error"] = ""
    return True
