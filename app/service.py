"""Связывает всё вместе: каталог, парсер, диалог, хранение и заказы."""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from . import clock
from .config import Settings, get_settings
from .db import Base, engine, session_scope
from .delivery import Delivery
from .dialog.manager import Dialog, OrderDraft, _Turn
from .dialog.quick import quick_replies
from .dialog.state import Line, State
from .dialog.texts import tr
from .importer import import_menu
from .menu import Catalog
from .models import Cart, CartItem, Conversation, Message, Order, OrderItem, Restaurant
from .parser.llm import ClaudeParser, HybridParser
from .parser.rules import RuleParser
from .parser.schema import Context
from .recommend import Recommender
from .schedule import Schedule

log = logging.getLogger("mk.service")
MAX_TEXT = 1000


@dataclass
class Reply:
    text: str
    conversation_id: int
    cart: list[dict]
    pending: str
    order_code: str = ""
    duplicate: bool = False
    message_id: int = 0
    quick: list[str] = field(default_factory=list)


class BotService:
    def __init__(self, settings: Settings | None = None, claude: ClaudeParser | None = None):
        self.settings = settings or get_settings()
        Base.metadata.create_all(engine())
        with session_scope() as s:
            report = import_menu(s, self.settings.menu_xlsx)
            log.info("Меню: %s позиций, %s ресторанов, %s адресов", report.items, report.restaurants, report.branches)
        with session_scope() as s:
            self.catalog = Catalog.load(s)
        self.schedule = Schedule(self.catalog)
        self.delivery = Delivery(self.catalog)
        self.recommender = Recommender(self.catalog, self.schedule)
        self.dialog = Dialog(self.catalog, self.schedule, self.delivery, self.recommender)
        if claude is None and self.settings.anthropic_api_key:
            claude = ClaudeParser(self.settings)
        self.parser = HybridParser(RuleParser(self.catalog), claude)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._hits: dict[str, deque] = defaultdict(deque)
        self._guard = threading.Lock()

    # ---------- вход ----------
    def handle(self, channel: str, external_id: str, text: str, sid: str | None = None) -> Reply:
        key = f"{channel}:{external_id}"
        with self._guard:
            lock = self._locks[key]
        with lock:  # два быстрых сообщения подряд обрабатываем по очереди
            return self._handle(channel, external_id, text, sid, key)

    def _handle(self, channel: str, external_id: str, text: str, sid: str | None, key: str) -> Reply:
        now = clock.now()
        text = (text or "").replace("\x00", "").strip()
        with session_scope() as s:
            if sid and s.scalar(select(Message.id).where(Message.external_sid == sid)):
                return Reply("", 0, [], "", duplicate=True)  # WhatsApp повторил доставку того же сообщения
            conv = s.scalar(select(Conversation).where(Conversation.channel == channel, Conversation.external_id == external_id))
            if conv is None:
                conv = Conversation(channel=channel, external_id=external_id, lang="ru", state={}, created_at=now, updated_at=now)
                s.add(conv)
                s.flush()
            lang = conv.lang
            if not self._allow(key):
                return Reply(tr(lang, "rate"), conv.id, [], "")
            s.add(Message(conversation_id=conv.id, role="client", text=text[:4000], external_sid=sid, created_at=now))
            state = self._load_state(s, conv)
            if not text:
                return self._finish(s, conv, state, tr(lang, "no_text"), now)
            if len(text) > MAX_TEXT:
                return self._finish(s, conv, state, tr(lang, "too_long"), now)

            parsed = self.parser.parse(text, self._context(state, lang, now))
            lang = conv.lang = parsed.lang or lang
            status = self._order_status(s, conv.id, state.last_code)
            turn = _Turn(self.dialog, state, parsed, lang, now, channel, status)
            result = turn.run()
            code = ""
            if result.needs_operator:
                conv.needs_operator = True
            state = result.state
            if result.orders:
                code = self._save_orders(s, conv, state, result.orders, result.order_time, now)
                done = turn.order_text(code, result.orders, result.order_time)
                result.text = "\n\n".join(x for x in (result.text, done) if x)
                state = state.reset()
                state.last_code = code
            return self._finish(s, conv, state, result.text or tr(lang, "ask_what"), now, code, parsed)

    def allow_address(self, ip: str) -> bool:
        """Общий предел на один IP: новый session_id не обходит защиту от спама."""
        with self._guard:
            return self._allow(f"ip:{ip}", self.settings.rate_limit_per_minute * 5)

    def _finish(self, s: Session, conv: Conversation, state: State, text: str, now, code: str = "", parsed=None) -> Reply:
        self._save_state(s, conv, state)
        conv.updated_at = now
        msg = Message(conversation_id=conv.id, role="bot", text=text, created_at=now,
                      parsed=parsed.model_dump(exclude_defaults=True) if parsed else None, parser=parsed.source if parsed else None)
        s.add(msg)
        s.flush()
        return Reply(text, conv.id, self.cart_view(state), state.pending, code, message_id=msg.id, quick=quick_replies(conv.lang, state))

    def _allow(self, key: str, limit: int | None = None) -> bool:
        limit = limit or self.settings.rate_limit_per_minute
        hits, t = self._hits[key], time.monotonic()
        while hits and t - hits[0] > 60:
            hits.popleft()
        if len(hits) >= limit:
            return False
        hits.append(t)
        return True

    def _context(self, st: State, lang: str, now) -> Context:
        lines = [x for ls in st.carts.values() for x in ls] or ([x for x in st.props[st.cur].lines] if st.props else [])
        options = sum(len(x.item_ids) for x in st.sections) if st.sections else 0
        if not options and st.pending == "proposal":
            options = len(st.props)
        if st.pending in ("afsona", "branch"):
            options = 2
        return Context(pending=st.pending, lang=lang, last_bot=st.last_bot, has_cart=bool(st.carts), has_proposal=bool(st.props),
                       options_count=options, known_dishes=[self.catalog.get(x.item_id).title for x in lines], hour=now.hour)

    # ---------- хранение ----------
    def _load_state(self, s: Session, conv: Conversation) -> State:
        try:
            state = State.model_validate(conv.state or {})
        except ValueError:
            log.warning("Состояние диалога %s устарело, начинаю новое", conv.id)
            state = State()
        carts = s.scalars(select(Cart).where(Cart.conversation_id == conv.id).order_by(Cart.position)
                          .options(selectinload(Cart.items), selectinload(Cart.restaurant)))
        state.carts = {c.restaurant.name: [Line(item_id=i.item_id, qty=i.qty) for i in c.items if i.item_id in self.catalog.items]
                       for c in carts}
        state.carts = {r: ls for r, ls in state.carts.items() if ls}
        return state

    def _save_state(self, s: Session, conv: Conversation, state: State) -> None:
        conv.state = state.model_dump(mode="json", exclude={"carts"}, exclude_defaults=True)
        old = list(s.scalars(select(Cart.id).where(Cart.conversation_id == conv.id)))
        if old:
            s.execute(delete(CartItem).where(CartItem.cart_id.in_(old)))
            s.execute(delete(Cart).where(Cart.id.in_(old)))
            s.expire_all()
        ids = {r.name: r.id for r in s.scalars(select(Restaurant))}
        for n, (rest, lines) in enumerate(state.carts.items()):
            s.add(Cart(conversation_id=conv.id, restaurant_id=ids[rest], position=n,
                       items=[CartItem(item_id=x.item_id, qty=x.qty) for x in lines]))
        s.flush()

    def cart_view(self, st: State) -> list[dict]:
        out = []
        for rest, lines in st.carts.items():
            items = [{"id": x.item_id, "name": self.catalog.get(x.item_id).title, "qty": x.qty, "price": self.catalog.get(x.item_id).price,
                      "sum": self.catalog.get(x.item_id).price * x.qty} for x in lines]
            out.append({"restaurant": rest, "items": items, "total": sum(i["sum"] for i in items)})
        return out

    # ---------- заказы ----------
    def _save_orders(self, s: Session, conv: Conversation, st: State, drafts: list[OrderDraft], at, now) -> str:
        ids = {r.name: r.id for r in s.scalars(select(Restaurant))}
        saved: list[Order] = []
        for d in drafts:
            # цены ещё раз берём из каталога и сверяем сумму перед записью
            items = [OrderItem(item_id=i.id, name=i.name, price_kzt=self.catalog.get(i.id).price, qty=q) for i, q in d.lines]
            total = sum(i.price_kzt * i.qty for i in items)
            if total != d.subtotal:
                raise RuntimeError(f"Сумма заказа не сошлась: {total} != {d.subtotal}")
            order = Order(
                group_code="", conversation_id=conv.id, restaurant_id=ids[d.restaurant], branch_address=d.branch,
                fulfilment=st.fulfilment, zone=st.zone or None if st.fulfilment == "delivery" else None,
                address=st.address if st.fulfilment == "delivery" else None, desired_at=at, payment=st.payment,
                people=st.people or None, comment="; ".join(st.comments) or None, items_total=total,
                delivery_free=d.delivery_free, courier_from=d.courier_from, contact=conv.external_id, channel=conv.channel,
                lang=conv.lang, created_at=now, items=items,
            )
            s.add(order)
            saved.append(order)
        s.flush()
        code = f"MK-{saved[0].id:04d}"
        for o in saved:
            o.group_code = code
        s.flush()
        return code

    @staticmethod
    def _order_status(s: Session, conv_id: int, code: str) -> str:
        if not code:
            return ""
        return s.scalar(select(Order.status).where(Order.conversation_id == conv_id, Order.group_code == code).limit(1)) or ""
