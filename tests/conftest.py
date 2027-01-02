"""Общая подготовка тестов.

Каждый ответ бота автоматически сверяется с исходным Excel, который читается отдельно от кода бота:
любая строка с блюдом должна содержать существующее название и верную цену.
"""
from __future__ import annotations

import os
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="mk-tests-")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", f"sqlite:///{_tmp}/test.db")
os.environ.update(ANTHROPIC_API_KEY="", GEMINI_API_KEY="", OPERATOR_TOKEN="test-operator-token", TWILIO_AUTH_TOKEN="test-twilio-token",
                  PUBLIC_BASE_URL="https://bot.example", RATE_LIMIT_PER_MINUTE="100000", TWILIO_ACCOUNT_SID="", TWILIO_WHATSAPP_FROM="")

import openpyxl  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import clock  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import Base, engine, session_scope  # noqa: E402
from app.dialog.state import State  # noqa: E402
from app.models import Conversation  # noqa: E402
from app.service import BotService  # noqa: E402

XLSX = Path(__file__).resolve().parent.parent / "data" / "MK_Family_menu_database.xlsx"
DAY = "2026-12-28 14:00"  # понедельник, все рестораны открыты


@pytest.fixture(scope="session")
def excel() -> dict[str, dict]:
    """Меню напрямую из Excel, без импортера бота."""
    ws = openpyxl.load_workbook(XLSX, data_only=True)["menu"]
    rows = list(ws.iter_rows(values_only=True))
    return {r[0]: dict(zip(rows[0], r)) for r in rows[1:]}


@pytest.fixture(scope="session")
def service() -> BotService:
    if engine().dialect.name != "sqlite":
        Base.metadata.drop_all(engine())
    return BotService(get_settings())


@pytest.fixture(autouse=True)
def _day():
    clock.set_fixed(datetime.fromisoformat(DAY))
    yield
    clock.set_fixed(None)


LINE = re.compile(r"^• (\d+) × (.+?)(?: \(([\d.,]+ (?:г|мл|л))\))?(?:, (?:острое|ащы))?(?:, (?:примерно )?на \d+ чел\.|, (?:шамамен )?\d+ адамға(?: арналған)?)? — ([\d ]+) ₸", re.M)
OPTION = re.compile(r"^\d+\) (.+?)(?: \(([\d.,]+ (?:г|мл|л))\))?(?:, (?:острое|ащы))?(?: — |: \*)([\d ]+) ₸", re.M)
SUM = re.compile(r"(?:Сумма|Сомасы): ([\d ]+) ₸")


class Chat:
    def __init__(self, svc: BotService, excel: dict, channel: str = "web"):
        self.svc, self.excel, self.channel = svc, excel, channel
        self.sid = uuid.uuid4().hex
        self.last = None
        self.log: list[str] = []
        self.prices: dict[str, set[int]] = {}
        for r in excel.values():
            self.prices.setdefault(r["name"].lower(), set()).add(int(r["price_kzt"]))

    def at(self, when: str) -> "Chat":
        clock.set_fixed(datetime.fromisoformat(when))
        return self

    def __call__(self, *messages: str) -> str:
        for m in messages:
            self.last = self.svc.handle(self.channel, self.sid, m)
            self.last.text = self.last.text.replace("\u00a0", " ")
            self.log.append(f"> {m}\n{self.last.text}")
            self.verify(self.last.text)
        return self.last.text

    @property
    def state(self) -> State:
        """Что бот запомнил в этом диалоге."""
        with session_scope() as s:
            return State.model_validate(s.scalar(select(Conversation.state).where(Conversation.external_id == self.sid)) or {})

    # ---------- автоматическая сверка каждого ответа ----------
    def verify(self, text: str) -> None:
        assert text.strip(), "Бот промолчал"
        for qty, name, _size, price in LINE.findall(text):
            assert name.lower() in self.prices, f"Блюда «{name}» нет в базе"
            value = int(price.replace(" ", ""))
            assert value % int(qty) == 0 and value // int(qty) in self.prices[name.lower()], f"Неверная цена: {name} {price}"
        for name, _size, price in OPTION.findall(text):
            if name.startswith("пр. "):
                continue
            assert name.lower() in self.prices, f"Блюда «{name}» нет в базе"
            assert int(price.replace(" ", "")) in self.prices[name.lower()], f"Неверная цена: {name} {price}"
        for cart in self.last.cart:
            total = 0
            for i in cart["items"]:
                row = self.excel[i["id"]]
                assert row["restaurant"] == cart["restaurant"]
                assert i["price"] == int(row["price_kzt"])
                total += i["price"] * i["qty"]
            assert cart["total"] == total

    # ---------- удобства ----------
    @property
    def pending(self) -> str:
        return self.last.pending

    @property
    def cart(self) -> dict[str, dict[str, int]]:
        return {c["restaurant"]: {i["name"]: i["qty"] for i in c["items"]} for c in self.last.cart}

    @property
    def total(self) -> int:
        return sum(c["total"] for c in self.last.cart)

    def proposal(self) -> tuple[list[tuple[int, str]], int]:
        """Состав и сумма последнего предложенного набора."""
        text = self.last.text
        lines = [(int(q), n) for q, n, _s, _p in LINE.findall(text)]
        total = sum(int(p.replace(" ", "")) for _q, _n, _s, p in LINE.findall(text))
        shown = re.search(r"(?:Итого|Барлығы): \*([\d ]+) ₸\*", text)
        assert shown and int(shown[1].replace(" ", "")) == total, "Итог не равен сумме строк"
        return lines, total

    def finish(self, how: str = "самовывоз", extra: tuple[str, ...] = ()) -> str:
        """Доводит заказ до конца, отвечая на вопросы бота."""
        answers = {"proposal": "беру", "low_budget": "да", "upsell": "нет", "fulfilment": how, "zone": "в городе",
                   "address": "Абая 10, кв 5", "branch": "1", "time": "как можно скорее", "time_suggest": "да", "payment": "каспи",
                   "confirm": "подтверждаю", "pref": "без разницы", "budget_over": "да", "people": "2", "choice": "1", "afsona": "1"}
        for m in extra:
            self(m)
        for _ in range(15):
            if self.last.order_code:
                return self.last.order_code
            assert self.pending in answers, f"Диалог остановился: {self.last.text}"
            self(answers[self.pending])
        raise AssertionError("Заказ не оформился: " + "\n".join(self.log[-4:]))


@pytest.fixture
def chat(service, excel) -> Chat:
    return Chat(service, excel)


@pytest.fixture
def new_chat(service, excel):
    return lambda channel="web": Chat(service, excel, channel)
