"""Сторона оператора: список заказов, статусы, ответы клиенту."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import clock
from .channels import whatsapp
from .config import Settings
from .db import session_scope
from .dialog.texts import STATUS_NOTIFY
from .models import Conversation, Message, Order

STATUSES = {"new", "accepted", "done", "cancelled"}
NEXT = {"new": {"accepted", "cancelled"}, "accepted": {"done", "cancelled"}, "done": set(), "cancelled": set()}


def _order(o: Order) -> dict:
    return {
        "id": o.id, "code": o.group_code, "status": o.status, "restaurant": o.restaurant.name, "branch": o.branch_address,
        "fulfilment": o.fulfilment, "zone": o.zone, "address": o.address, "desired_at": clock.local(o.desired_at).isoformat(),
        "payment": o.payment, "people": o.people, "comment": o.comment, "items_total": o.items_total,
        "delivery_free": o.delivery_free, "courier_from": o.courier_from, "contact": o.contact, "channel": o.channel,
        "conversation_id": o.conversation_id, "created_at": clock.local(o.created_at).isoformat(),
        "items": [{"id": i.item_id, "name": i.name, "price": i.price_kzt, "qty": i.qty, "sum": i.price_kzt * i.qty} for i in o.items],
    }


def list_orders(status: str = "", limit: int = 200) -> list[dict]:
    with session_scope() as s:
        q = select(Order).options(selectinload(Order.items), selectinload(Order.restaurant)).order_by(Order.id.desc()).limit(limit)
        if status:
            q = q.where(Order.status == status)
        return [_order(o) for o in s.scalars(q)]


def set_status(settings: Settings, order_id: int, status: str) -> dict:
    """Меняет статус и сообщает клиенту. Недопустимые переходы отклоняются."""
    with session_scope() as s:
        o = s.scalar(select(Order).where(Order.id == order_id).options(selectinload(Order.items), selectinload(Order.restaurant)))
        if o is None:
            raise LookupError("Заказ не найден")
        if status not in NEXT[o.status]:
            raise ValueError(f"Нельзя сменить статус «{o.status}» на «{status}»")
        o.status = status
        text = STATUS_NOTIFY[o.lang][status].format(code=f"{o.group_code} ({o.restaurant.name})")
        s.add(Message(conversation_id=o.conversation_id, role="bot", text=text, created_at=clock.now()))
        data, channel, contact = _order(o), o.channel, o.contact
    if channel == "whatsapp":
        whatsapp.send(settings, contact, text)
    return data


def help_requests() -> list[dict]:
    with session_scope() as s:
        convs = s.scalars(select(Conversation).where(Conversation.needs_operator).order_by(Conversation.updated_at.desc()).limit(50))
        return [{"id": c.id, "channel": c.channel, "contact": c.external_id, "updated_at": clock.local(c.updated_at).isoformat()} for c in convs]


def transcript(conversation_id: int) -> list[dict]:
    with session_scope() as s:
        rows = s.scalars(select(Message).where(Message.conversation_id == conversation_id).order_by(Message.id.desc()).limit(100))
        return [{"id": m.id, "role": m.role, "text": m.text, "at": clock.local(m.created_at).isoformat()} for m in reversed(list(rows))]


def reply(settings: Settings, conversation_id: int, text: str, close: bool = False) -> dict:
    with session_scope() as s:
        c = s.get(Conversation, conversation_id)
        if c is None:
            raise LookupError("Диалог не найден")
        if text:
            s.add(Message(conversation_id=c.id, role="operator", text=text, created_at=clock.now()))
        if close:
            c.needs_operator = False
        channel, contact = c.channel, c.external_id
    sent = channel == "web" or bool(text) and whatsapp.send(settings, contact, text)
    return {"ok": True, "delivered": bool(sent)}
