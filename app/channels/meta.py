"""WhatsApp напрямую через официальный Meta Cloud API.

Вебхук отвечает Meta сразу, а клиенту бот пишет отдельным запросом. Свободный текст разрешён 24 часа
после последнего сообщения клиента, поэтому первым всегда пишет клиент.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
from dataclasses import dataclass

import httpx

from ..config import Settings
from .split import split_message

log = logging.getLogger("mk.meta")
TEXT_LIMIT = 3500  # предел WhatsApp 4096 символов
BUTTONS_BODY_LIMIT = 1000  # у сообщения с кнопками предел 1024
MAX_BUTTONS, BUTTON_TITLE = 3, 20
NOT_IN_LIST = 131030  # получатель не добавлен в список тестового номера

# Последняя ошибка отправки: видна в /health, чтобы не искать её в логах
status = {"received": 0, "sent": 0, "failed": 0, "last_error": "", "subscribed": "", "delivery": "", "delivery_error": ""}


@dataclass
class Incoming:
    contact: str
    text: str
    message_id: str


def ready(settings: Settings) -> bool:
    return bool(settings.meta_access_token and settings.meta_phone_number_id)


def verify_ok(settings: Settings, mode: str, token: str) -> bool:
    """Проверка адреса вебхука при его подключении в панели Meta."""
    return bool(settings.meta_verify_token) and mode == "subscribe" and hmac.compare_digest(token.encode(), settings.meta_verify_token.encode())


def signature_ok(settings: Settings, body: bytes, header: str) -> bool:
    """Подпись считается по телу запроса байт в байт. Без App Secret вебхук закрыт."""
    if not settings.meta_app_secret:
        return False
    expected = "sha256=" + hmac.new(settings.meta_app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), (header or "").encode())


def subscribe(settings: Settings) -> bool:
    """Подписывает приложение на сообщения аккаунта. Без этого Meta принимает адрес вебхука, но сообщения на него не шлёт."""
    if not (ready(settings) and settings.meta_waba_id):
        return False
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/{settings.meta_waba_id}/subscribed_apps"
    try:
        r = httpx.post(url, headers={"Authorization": f"Bearer {settings.meta_access_token}"}, timeout=15)
        code = 0 if r.is_success else _error_code(r)
    except httpx.HTTPError:
        code = -1
    status["subscribed"] = "ok" if not code else f"error {code}"
    log.info("Подписка на сообщения WhatsApp: %s", status["subscribed"])
    return not code


def _error_code(r: httpx.Response) -> int:
    try:
        return int(r.json()["error"]["code"]) or r.status_code
    except (ValueError, KeyError, TypeError):
        return r.status_code


def _text_of(m: dict) -> str | None:
    """Текст сообщения. Пустая строка: голос, фото и прочее, на что бот просит написать текстом. None: отвечать не нужно."""
    kind = m.get("type")
    if kind == "text":
        return str((m.get("text") or {}).get("body") or "")
    if kind == "interactive":
        body = m.get("interactive") or {}
        return str((body.get("button_reply") or body.get("list_reply") or {}).get("title") or "")
    if kind == "button":
        return str((m.get("button") or {}).get("text") or "")
    return None if kind in ("reaction", "system", "ephemeral") else ""


def incoming(payload: dict, phone_number_id: str = "") -> list[Incoming]:
    """Сообщения клиентов из уведомления Meta. Отчёты о доставке и чужие номера пропускаем."""
    found = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            if change.get("field") != "messages" or not value.get("messages"):
                continue
            number = str((value.get("metadata") or {}).get("phone_number_id") or "")
            if phone_number_id and number != phone_number_id:
                continue
            for m in value["messages"]:
                text = _text_of(m)
                phone, user_id = str(m.get("from") or ""), str(m.get("from_user_id") or "")
                if text is None or not (phone or user_id) or not m.get("id"):
                    continue
                # номер может быть скрыт, если клиент завёл имя пользователя: тогда отвечаем по его ID
                contact = f"whatsapp:+{phone}" if phone.isdigit() else f"whatsapp:id:{user_id or phone}"
                found.append(Incoming(contact, text, str(m["id"])))
    return found


def delivery(payload: dict, status: dict = status) -> None:
    """Отчёты о доставке. WhatsApp может принять ответ, а потом не доставить его: причина приходит только здесь."""
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            for st in (change.get("value") or {}).get("statuses") or []:
                status["delivery"] = str(st.get("status") or "")
                if st.get("status") == "failed":
                    err = (st.get("errors") or [{}])[0]
                    status["delivery_error"] = f"{err.get('code', '?')}: {err.get('title') or err.get('message') or ''}"[:200]
                    log.warning("Сообщение не доставлено: %s", status["delivery_error"])
                elif st.get("status") in ("delivered", "read"):
                    status["delivery_error"] = ""


def _recipients(contact: str) -> list[dict]:
    """Кому отправлять. Тестовый номер иногда хранит номера +7 с лишней восьмёркой, поэтому есть второй вариант записи."""
    who = contact.removeprefix("whatsapp:")
    if who.startswith("id:"):
        return [{"recipient": who[3:]}]
    digits = re.sub(r"\D", "", who)
    extra = [{"to": f"78{digits[1:]}"}] if len(digits) == 11 and digits.startswith("7") else []
    return [{"to": digits}, *extra]


def _bodies(text: str, quick: list[str]) -> list[dict]:
    titles = [q for q in quick if len(q) <= BUTTON_TITLE][:MAX_BUTTONS]
    if not titles:
        return [{"type": "text", "text": {"body": p, "preview_url": False}} for p in split_message(text, TEXT_LIMIT)]
    parts = split_message(text, BUTTONS_BODY_LIMIT)
    buttons = [{"type": "reply", "reply": {"id": f"q{n}", "title": t}} for n, t in enumerate(titles)]
    return [*({"type": "text", "text": {"body": p, "preview_url": False}} for p in parts[:-1]),
            {"type": "interactive", "interactive": {"type": "button", "body": {"text": parts[-1]}, "action": {"buttons": buttons}}}]


def _post(settings: Settings, payload: dict) -> int:
    """Возвращает 0 при успехе или код ошибки Meta."""
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/{settings.meta_phone_number_id}/messages"
    try:
        r = httpx.post(url, json={"messaging_product": "whatsapp", "recipient_type": "individual", **payload},
                       headers={"Authorization": f"Bearer {settings.meta_access_token}"}, timeout=15)
    except httpx.HTTPError as exc:
        log.warning("Meta недоступна: %s", type(exc).__name__)
        return -1
    if r.is_success:
        return 0
    code = _error_code(r)
    log.warning("Meta не приняла сообщение: код %s", code)
    return code


def send(settings: Settings, contact: str, text: str, quick: list[str] | None = None) -> bool:
    """Отправляет ответ клиенту. Ошибка Meta не должна ломать заказ, поэтому исключений здесь нет."""
    if not ready(settings) or not text:
        return False
    options = _recipients(contact)
    for body in _bodies(text, quick or []):
        code = _post(settings, {**options[0], **body})
        if code == NOT_IN_LIST and len(options) > 1:
            options = options[1:]
            code = _post(settings, {**options[0], **body})
        if code:
            status["failed"] += 1
            status["last_error"] = str(code)
            return False
    status["sent"] += 1
    status["last_error"] = ""
    return True
