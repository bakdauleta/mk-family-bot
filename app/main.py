"""HTTP-слой: веб-чат, вебхук WhatsApp, API меню и заказов, страница оператора."""
from __future__ import annotations

import hmac
import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import operator as ops
from .channels import d360, meta, whatsapp
from .config import get_settings
from .db import session_scope
from .dialog.quick import quick_replies
from .dialog.texts import tr
from .models import Conversation, MenuItem, Message
from .service import BotService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("mk.http")
STATIC = Path(__file__).parent / "static"

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.bot = BotService()
    log.info("Парсер: %s", app.state.bot.parser.status.mode)
    if d360.ready(get_settings()):
        d360.register(get_settings())
    else:
        meta.subscribe(get_settings())
    yield


app = FastAPI(title="MK Family AI Bot", version="1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def bot(request: Request) -> BotService:
    return request.app.state.bot


# ---------- веб-чат ----------
class ChatIn(BaseModel):
    session_id: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    text: str = Field(max_length=4000)


@app.post("/api/chat")
def chat(body: ChatIn, request: Request, svc: BotService = Depends(bot)) -> dict:
    if not svc.allow_address(request.client.host if request.client else "?"):
        raise HTTPException(429, "Слишком много сообщений. Подождите минуту")
    try:
        r = svc.handle("web", body.session_id, body.text)
    except Exception:
        log.exception("Ошибка обработки сообщения")
        return {"reply": tr("ru", "error"), "cart": [], "state": "error", "quick": [], "order_code": "", "lang": "ru", "message_id": 0}
    with session_scope() as s:
        lang = s.scalar(select(Conversation.lang).where(Conversation.id == r.conversation_id)) or "ru"
    return {"reply": r.text, "cart": r.cart, "state": r.pending, "quick": r.quick, "order_code": r.order_code,
            "lang": lang, "message_id": r.message_id}


SESSION = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


@app.get("/api/chat/{session_id}/messages")
def chat_messages(session_id: str, after: int = 0, svc: BotService = Depends(bot)) -> dict:
    """История диалога (after=0) или новое от оператора после сообщения с номером after."""
    if not SESSION.match(session_id):
        raise HTTPException(400, "Некорректный session_id")
    with session_scope() as s:
        conv = s.scalar(select(Conversation).where(Conversation.channel == "web", Conversation.external_id == session_id))
        if conv is None:
            return {"messages": [], "cart": [], "quick": []}
        rows = list(s.scalars(select(Message).where(Message.conversation_id == conv.id, Message.id > after).order_by(Message.id).limit(200)))
        state = svc._load_state(s, conv)
        return {"messages": [{"id": m.id, "role": m.role, "text": m.text} for m in rows], "cart": svc.cart_view(state),
                "quick": quick_replies(conv.lang, state)}


# ---------- WhatsApp: Meta Cloud API ----------
@app.get("/webhooks/meta")
def meta_verify(mode: str = Query("", alias="hub.mode"), token: str = Query("", alias="hub.verify_token"),
                challenge: str = Query("", alias="hub.challenge", max_length=200)) -> Response:
    if not meta.verify_ok(get_settings(), mode, token):
        raise HTTPException(403, "Проверочное слово не совпало с META_VERIFY_TOKEN")
    return Response(challenge, media_type="text/plain")


def _answer(svc: BotService, m: meta.Incoming, via_360: bool = False) -> None:
    try:
        r = svc.handle("whatsapp", m.contact, m.text, m.message_id)
        text, quick = r.text, r.quick
    except Exception:
        log.exception("Ошибка обработки сообщения WhatsApp")
        text, quick = tr("ru", "error"), []
    if via_360:
        d360.send(get_settings(), m.contact, text)
    else:
        meta.send(get_settings(), m.contact, text, quick)


@app.post("/webhooks/meta")
async def meta_webhook(request: Request, tasks: BackgroundTasks, x_hub_signature_256: str = Header(default="")) -> dict:
    """Отвечаем сразу, а сообщение разбираем после ответа: иначе Meta решит, что мы не приняли, и пришлёт его ещё раз."""
    settings, body = get_settings(), await request.body()
    if not meta.signature_ok(settings, body, x_hub_signature_256):
        raise HTTPException(403, "Подпись Meta не прошла проверку")
    try:
        payload = json.loads(body)
        found = meta.incoming(payload, settings.meta_phone_number_id)
        meta.delivery(payload)
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(400, "Непонятный формат уведомления") from None
    meta.status["received"] += len(found)
    for m in found:
        tasks.add_task(_answer, bot(request), m)
    return {"ok": True}


# ---------- WhatsApp: песочница 360dialog ----------
@app.post("/webhooks/360dialog/{secret}", include_in_schema=False)
async def d360_webhook(secret: str, request: Request, tasks: BackgroundTasks) -> dict:
    if not d360.secret_ok(get_settings(), secret):
        raise HTTPException(403, "Неизвестный отправитель")
    try:
        payload = await request.json()
        found = meta.incoming(payload)
        meta.delivery(payload, d360.status)
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(400, "Непонятный формат уведомления") from None
    d360.status["received"] += len(found)
    for m in found:
        tasks.add_task(_answer, bot(request), m, True)
    return {"ok": True}


# ---------- WhatsApp: Twilio ----------
@app.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request, x_twilio_signature: str = Header(default="")) -> Response:
    settings = get_settings()
    form = {k: str(v) for k, v in (await request.form()).items()}
    base = settings.public_base_url.rstrip("/") or f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('host', '')}"
    if not whatsapp.signature_ok(settings, base + request.url.path, form, x_twilio_signature):
        raise HTTPException(403, "Подпись Twilio не прошла проверку")
    sender, text = form.get("From", ""), form.get("Body", "")
    if not sender:
        raise HTTPException(400, "Нет отправителя")
    from starlette.concurrency import run_in_threadpool

    try:
        r = await run_in_threadpool(bot(request).handle, "whatsapp", sender, text, form.get("MessageSid") or None)
        answer = r.text
    except Exception:
        log.exception("Ошибка обработки сообщения WhatsApp")
        answer = tr("ru", "error")
    return Response(whatsapp.twiml(answer), media_type="application/xml")


# ---------- меню ----------
@app.get("/api/restaurants")
def restaurants(svc: BotService = Depends(bot)) -> list[dict]:
    return [{"name": r.name, "cuisine": r.cuisine, "positions": len(svc.catalog.of(r.name)),
             "branches": [{"address": b.address, "opens": b.opens, "closes": b.closes} for b in r.branches]}
            for r in svc.catalog.restaurants.values()]


@app.get("/api/menu/search")
def menu_search(q: str = Query(min_length=2, max_length=80), restaurant: str = "", limit: int = Query(20, ge=1, le=50),
                svc: BotService = Depends(bot)) -> list[dict]:
    if restaurant and restaurant not in svc.catalog.restaurants:
        raise HTTPException(404, "Такого ресторана нет в группе MK Family")
    return [{"id": i.id, "restaurant": i.restaurant, "category": i.category, "name": i.name, "price_kzt": i.price, "portion": i.portion,
             "composition": i.composition} for i, _ in svc.catalog.search(q, [restaurant] if restaurant else None, limit)]


# ---------- оператор ----------
def operator_only(authorization: str = Header(default="")) -> None:
    token = get_settings().operator_token
    if not token:
        raise HTTPException(503, "Страница оператора выключена: задайте OPERATOR_TOKEN")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Неверный пароль оператора")


class StatusIn(BaseModel):
    status: str


class ReplyIn(BaseModel):
    text: str = Field(default="", max_length=1500)
    close: bool = False


@app.get("/api/orders", dependencies=[Depends(operator_only)])
def orders(status: str = "") -> list[dict]:
    if status and status not in ops.STATUSES:
        raise HTTPException(400, "Неизвестный статус")
    return ops.list_orders(status)


@app.patch("/api/orders/{order_id}", dependencies=[Depends(operator_only)])
def order_status(order_id: int, body: StatusIn) -> dict:
    try:
        return ops.set_status(get_settings(), order_id, body.status)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@app.get("/api/help", dependencies=[Depends(operator_only)])
def help_list() -> list[dict]:
    return ops.help_requests()


@app.get("/api/conversations/{conversation_id}", dependencies=[Depends(operator_only)])
def conversation(conversation_id: int) -> list[dict]:
    return ops.transcript(conversation_id)


@app.post("/api/conversations/{conversation_id}/reply", dependencies=[Depends(operator_only)])
def conversation_reply(conversation_id: int, body: ReplyIn) -> dict:
    try:
        return ops.reply(get_settings(), conversation_id, body.text.strip(), body.close)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


# ---------- служебное ----------
@app.get("/health")
def health(svc: BotService = Depends(bot)) -> JSONResponse:
    with session_scope() as s:
        items = s.scalar(select(func.count()).select_from(MenuItem)) or 0
    st, settings = svc.parser.status, get_settings()
    provider = whatsapp.provider(settings)
    ok = items == len(svc.catalog.items) and items > 0
    return JSONResponse({"ok": ok, "menu_items": items, "restaurants": len(svc.catalog.restaurants),
                         "parser": {"mode": st.mode, "calls": st.calls, "failures": st.failures, "last_error": st.last_error.split(":")[0], "last_ms": st.last_ms},
                         "whatsapp": {"provider": provider, **(d360.status if provider == "360dialog" else meta.status if provider == "meta" else {})}}, status_code=200 if ok else 503)


@app.get("/api/config")
def public_config() -> dict:
    return {"whatsapp_url": whatsapp.join_link(get_settings()), "sandbox": bool(get_settings().twilio_sandbox_code)}


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "chat.html")


@app.get("/privacy", include_in_schema=False)
def privacy_page() -> FileResponse:
    return FileResponse(STATIC / "privacy.html")


@app.get("/operator", include_in_schema=False)
def operator_page() -> FileResponse:
    return FileResponse(STATIC / "operator.html")
