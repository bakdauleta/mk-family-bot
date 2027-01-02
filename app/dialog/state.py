"""Состояние диалога. Хранится в базе, поэтому перезапуск сервера не стирает контекст."""
from __future__ import annotations

from pydantic import BaseModel, Field


class Line(BaseModel):
    item_id: str
    qty: int


class ProposalState(BaseModel):
    restaurant: str
    lines: list[Line]
    total: int
    people: int
    low_budget: bool = False  # дороже бюджета: показан как минимально возможный


class Section(BaseModel):
    """Список вариантов, из которых клиент должен выбрать."""

    query: str
    qty: int = 0
    item_ids: list[str]


class Upsell(BaseModel):
    restaurant: str
    item_id: str
    qty: int
    fits: bool = True
    free_delivery: bool = False  # предложили, чтобы доставка стала бесплатной


class State(BaseModel):
    # предпочтения
    people: int = 0
    budget: int = 0
    budget_per_person: bool = False
    budget_ok: int = 0  # сумма, на которую клиент согласился сверх бюджета
    cuisines: list[str] = Field(default_factory=list)
    restaurants: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    part_n: int = 0  # «трое не едят мясо»: у скольких гостей своё ограничение
    part_exclude: list[str] = Field(default_factory=list)
    want: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(default_factory=list)  # блюда, которые клиент просил не предлагать
    allergy: bool = False
    company: bool = False
    pref_asked: bool = False
    # подбор
    props: list[ProposalState] = Field(default_factory=list)
    cur: int = 0
    seen: list[str] = Field(default_factory=list)
    replace_cart: bool = False  # «пересобери»: принятый набор заменит корзину
    cap: int = 0  # потолок после «подешевле»
    sections: list[Section] = Field(default_factory=list)
    # корзины: ресторан -> позиции (таблицы carts и cart_items)
    carts: dict[str, list[Line]] = Field(default_factory=dict)
    origin: dict[str, str] = Field(default_factory=dict)  # proposal | manual
    undo: dict[str, list[Line]] | None = None
    # допродажа
    upsell: Upsell | None = None
    upsell_done: bool = False
    declined: list[str] = Field(default_factory=list)
    # оформление
    fulfilment: str = ""
    zone: str = ""
    address: str = ""
    branches: dict[str, str] = Field(default_factory=dict)
    time_iso: str = ""
    time_asap: bool = False
    time_checked: bool = False
    soonest_iso: str = ""  # самое раннее время, которое уже назвали клиенту
    suggested_iso: str = ""
    asked_iso: str = ""  # время, в которое закрыто: вернём его, если клиент сменит доставку на самовывоз
    day_hint: int = 0
    payment: str = ""
    comments: list[str] = Field(default_factory=list)
    # ход разговора
    pending: str = ""
    last_bot: str = ""
    last_items: list[str] = Field(default_factory=list)
    last_code: str = ""
    warned_closed: list[str] = Field(default_factory=list)
    warned_big: bool = False
    allergy_noted: bool = False  # предупреждение про аллергию уже показали
    warned_multi: bool = False
    fails: int = 0

    @property
    def budget_total(self) -> int:
        if self.budget_per_person:
            return self.budget * self.people if self.people else 0
        return self.budget

    @property
    def total_items(self) -> int:
        return sum(len(v) for v in self.carts.values())

    def reset(self) -> "State":
        """Новый заказ в том же диалоге. Помним только то, от чего клиент уже отказался, и номер прошлого заказа."""
        return State(last_code=self.last_code, declined=self.declined, exclude=self.exclude if self.allergy else [],
                     allergy=self.allergy)
