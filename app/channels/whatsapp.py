"""Исходящие в WhatsApp: выбор подключённого канала. 360dialog в d360.py, Meta Cloud API в meta.py, Twilio здесь."""
from __future__ import annotations

import logging
from urllib.parse import quote
from xml.sax.saxutils import escape

from twilio.request_validator import RequestValidator

from ..config import Settings
from . import d360, meta
from .split import split_message

log = logging.getLogger("mk.whatsapp")


def twiml(text: str) -> str:
    body = "".join(f"<Message>{escape(p)}</Message>" for p in split_message(text)) if text else ""
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>'


def signature_ok(settings: Settings, url: str, form: dict, signature: str) -> bool:
    if not settings.twilio_validate_signature:
        return True
    if not settings.twilio_auth_token:
        return False
    return RequestValidator(settings.twilio_auth_token).validate(url, form, signature or "")


def provider(settings: Settings) -> str:
    return "360dialog" if d360.ready(settings) else "meta" if meta.ready(settings) else "twilio" if settings.twilio_auth_token else "off"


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
    if d360.ready(settings):
        return d360.send(settings, to, text)
    if meta.ready(settings):
        return meta.send(settings, to, text)
    if not (settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_whatsapp_from):
        log.info("WhatsApp не подключён, сообщение клиенту не отправлено")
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
