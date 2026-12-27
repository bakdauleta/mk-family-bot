"""WhatsApp через Twilio: проверка подписи, разбивка длинных ответов, исходящие сообщения."""
from __future__ import annotations

import logging
from urllib.parse import quote
from xml.sax.saxutils import escape

from twilio.request_validator import RequestValidator

from ..config import Settings

log = logging.getLogger("mk.whatsapp")
LIMIT = 1500  # у WhatsApp через Twilio предел 1600 символов на сообщение


def split_message(text: str, limit: int = LIMIT) -> list[str]:
    """Режет длинный ответ по абзацам, чтобы не разорвать строку с ценой."""
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for block in text.split("\n\n"):
        while len(block) > limit:
            cut = block.rfind("\n", 0, limit)
            cut = cut if cut > 0 else limit
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(block[:cut])
            block = block[cut:].lstrip("\n")
        if len(cur) + len(block) + 2 > limit and cur:
            parts.append(cur)
            cur = block
        else:
            cur = f"{cur}\n\n{block}" if cur else block
    if cur:
        parts.append(cur)
    return parts


def twiml(text: str) -> str:
    body = "".join(f"<Message>{escape(p)}</Message>" for p in split_message(text)) if text else ""
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>'


def signature_ok(settings: Settings, url: str, form: dict, signature: str) -> bool:
    if not settings.twilio_validate_signature:
        return True
    if not settings.twilio_auth_token:
        return False
    return RequestValidator(settings.twilio_auth_token).validate(url, form, signature or "")


def join_link(settings: Settings) -> str:
    """Ссылка, которая открывает WhatsApp с уже вписанным кодом песочницы."""
    number = settings.twilio_whatsapp_from.replace("whatsapp:", "").replace("+", "").strip()
    if not number:
        return ""
    if settings.twilio_sandbox_code:
        return f"https://wa.me/{number}?text={quote('join ' + settings.twilio_sandbox_code)}"
    return f"https://wa.me/{number}"


def send(settings: Settings, to: str, text: str) -> bool:
    """Исходящее сообщение (статус заказа, ответ оператора). Без ключей просто пишет в лог."""
    if not (settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_whatsapp_from):
        log.info("Twilio не настроен, сообщение клиенту не отправлено")
        return False
    from twilio.rest import Client

    sender = settings.twilio_whatsapp_from
    sender = sender if sender.startswith("whatsapp:") else f"whatsapp:{sender}"
    try:
        client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        for part in split_message(text):
            client.messages.create(from_=sender, to=to, body=part)
        return True
    except Exception as exc:  # ошибка Twilio не должна ломать смену статуса
        log.warning("Twilio не принял сообщение: %s", type(exc).__name__)
        return False
