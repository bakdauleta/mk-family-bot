"""Что парсер извлекает из сообщения клиента.

Здесь нет цен и готовых ответов: парсер только понимает намерение и параметры.
Всё, что он нашёл, дальше проверяет код по базе.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

INTENTS = (
    "greeting", "thanks", "bye", "recommend", "order_dish", "remove_dish", "replace_dish", "set_qty", "accept", "reject",
    "confirm", "clear", "show_cart", "cheaper", "other_option", "discount", "injection", "operator", "question",
    "choose_option", "offtopic",
)
CUISINES = ("asian", "japanese", "kazakh", "uzbek", "turkish", "fastfood", "european", "coffee", "bakery")
EXCLUDES = ("spicy", "dairy", "nuts", "meat", "chicken", "beef", "lamb", "horse", "fish", "seafood", "pork", "gluten", "egg",
            "mushroom", "honey", "sesame", "soy", "sugar")
WANTS = ("spicy", "not_spicy_ok", "chicken", "beef", "lamb", "horse", "fish", "seafood", "veg", "soup", "breakfast", "dessert",
         "kids", "no_preference")
TOPICS = ("", "hours", "address", "delivery", "composition", "spicy", "halal", "price", "menu", "payment", "restaurants",
          "portion", "calories", "order_status", "who_are_you", "min_time", "discounts", "booking", "rating", "no_data", "several")
# Вопросы, которые часто задают вместе с заказом: «плов и самсу, а доставка сколько?». Отвечаем и продолжаем заказ.
SIDE_TOPICS = ("delivery", "min_time", "payment", "hours", "address", "halal", "discounts", "several")
RESTAURANTS = ("Taksim Fast Food", "Wok Point", "Friday", "NAN Cakes&Bakes", "AFSONA", "Afsona Family", "Sarqyt",
               "Traveler's Coffee")
AFSONA_ANY = "AFSONA_ANY"  # клиент сказал просто «Афсона», а их две


MAX_QTY = 1000  # столько порций одного блюда принимаем в заказ


def is_limit(key: str) -> bool:
    """Ограничение из списка или любой другой продукт словом гостя: «аллергия на киви» → "=киви"."""
    return key in EXCLUDES or bool(re.fullmatch(r"=[а-яё]{3,20}", key))


class Dish(BaseModel):
    query: str = ""
    qty: int = 0  # 0 = клиент не назвал количество
    restaurant: str = ""
    cut: bool = False  # просили больше предела: диалог скажет об этом вслух

    @model_validator(mode="before")
    @classmethod
    def _too_many(cls, data):
        if isinstance(data, dict) and isinstance(data.get("qty"), (int, float)) and data["qty"] > MAX_QTY:
            return {**data, "cut": True}
        return data

    @field_validator("qty")
    @classmethod
    def _qty(cls, v: int) -> int:
        return max(0, min(int(v), MAX_QTY))


class TimeRef(BaseModel):
    kind: Literal["", "asap", "clock", "relative"] = ""
    hour: int = -1
    minute: int = 0
    day: int = 0  # 0 сегодня, 1 завтра, 2 послезавтра, -1 вчера
    minutes: int = 0  # для relative
    explicit_part: bool = False  # клиент сам сказал «утра», «вечера» или назвал час 13-23


class Parsed(BaseModel):
    lang: Literal["ru", "kk", ""] = ""
    intents: list[str] = Field(default_factory=list)
    people: int = 0
    budget: int = 0
    budget_per_person: bool = False
    cuisines: list[str] = Field(default_factory=list)
    restaurants: list[str] = Field(default_factory=list)
    unknown_restaurant: str = ""
    dishes: list[Dish] = Field(default_factory=list)
    remove: list[Dish] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    allow: list[str] = Field(default_factory=list)  # «можно острое»: снять ограничение
    want: list[str] = Field(default_factory=list)
    part_n: int = 0  # «нас 8, трое не едят мясо»: у скольких гостей ограничение
    part_exclude: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(default_factory=list)  # «не хочу плов»: это блюдо больше не предлагать
    allergy: bool = False
    fulfilment: Literal["", "delivery", "pickup"] = ""
    zone: Literal["", "city", "suburb"] = ""
    address: str = ""
    time: TimeRef = Field(default_factory=TimeRef)
    payment: Literal["", "cash", "card", "kaspi"] = ""
    options: list[int] = Field(default_factory=list)
    topic: str = ""
    topic_dish: str = ""
    ask: list[str] = Field(default_factory=list)  # «там есть орехи?»: о каком продукте в блюде спрашивают
    comment: str = ""
    company: bool = False
    add_to: bool = False  # «добавь», «ещё»: дополнить текущий набор, а не начать новый
    only: bool = False  # «только плов»: оставить названное, остального не надо
    other_city: str = ""  # просят доставить в другой город
    source: str = "rules"
    sure: bool = False  # парсер правил разобрал сообщение целиком, AI не нужен

    def has(self, *intents: str) -> bool:
        return any(i in self.intents for i in intents)

    def add(self, intent: str) -> None:
        if intent not in self.intents:
            self.intents.append(intent)

    def clean(self) -> "Parsed":
        """Выбрасывает всё, что не из разрешённых списков: ответу модели не доверяем."""
        self.intents = [i for i in dict.fromkeys(self.intents) if i in INTENTS]
        self.cuisines = [c for c in dict.fromkeys(self.cuisines) if c in CUISINES]
        self.exclude = [c for c in dict.fromkeys(self.exclude) if is_limit(c)]
        self.part_exclude = [c for c in dict.fromkeys(self.part_exclude) if is_limit(c)]
        self.part_n = self.part_n if self.part_exclude and 0 < self.part_n <= 1000 else 0
        self.allow = [c for c in dict.fromkeys(self.allow) if c in EXCLUDES]
        self.want = [c for c in dict.fromkeys(self.want) if c in WANTS]
        self.avoid = [a.strip()[:40] for a in dict.fromkeys(self.avoid) if len(a.strip()) > 2][:10]
        self.restaurants = [r for r in dict.fromkeys(self.restaurants) if r in RESTAURANTS or r == AFSONA_ANY]
        self.ask = [c for c in dict.fromkeys(self.ask) if is_limit(c) and c != "spicy"]
        if self.ask:  # вопрос о составе не должен попасть в корзину
            self.topic = "composition"
            if self.allergy:  # «с непереносимостью молока подойдёт?»: это ещё и ограничение на весь разговор
                self.exclude += [a for a in self.ask if a not in self.exclude]
            if self.dishes and not self.topic_dish:
                self.topic_dish = self.dishes[0].query
            self.dishes = []
            self.intents = [i for i in self.intents if i != "order_dish"]
            self.add("question")
        self.topic = self.topic if self.topic in TOPICS else ""
        self.people = self.people if 0 < self.people <= 100_000 else 0
        self.budget = self.budget if 0 < self.budget <= 100_000_000 else 0
        self.options = [o for o in self.options if 0 < o <= 50][:20]
        self.dishes = [d for d in self.dishes if d.query.strip()][:15]
        self.remove = [d for d in self.remove if d.query.strip()][:15]
        if "breakfast" in self.want and (self.people or self.budget) and self.dishes and all(d.query.strip().lower() == "кофе" for d in self.dishes):
            self.dishes = []  # «позавтракать до 4000, кофе обязательно»: кофе войдёт в завтрак
            self.intents = [i for i in self.intents if i != "order_dish"]
            self.add("recommend")
        for d in self.dishes + self.remove:
            d.query = d.query.strip()[:80]
            if d.restaurant not in RESTAURANTS and d.restaurant != AFSONA_ANY:
                d.restaurant = ""
        self.address = self.address.strip()[:250]
        self.comment = self.comment.strip()[:250]
        self.unknown_restaurant = self.unknown_restaurant.strip()[:40]
        self.topic_dish = self.topic_dish.strip()[:80]
        self.other_city = self.other_city.strip()[:40]
        t = self.time
        t.day = max(-1, min(t.day, 30))
        if t.kind == "clock" and not (0 <= t.hour <= 24 and 0 <= t.minute < 60):
            self.time = TimeRef()
        if t.kind == "relative" and not (0 < t.minutes <= 7 * 24 * 60):
            self.time = TimeRef()
        return self


class Context(BaseModel):
    """Что нужно знать о диалоге, чтобы понять короткий ответ вроде «5» или «да»."""

    pending: str = ""
    lang: str = "ru"
    last_bot: str = ""
    has_cart: bool = False
    has_proposal: bool = False
    options_count: int = 0
    known_dishes: list[str] = Field(default_factory=list)  # что сейчас в корзине или предложении
    hour: int = 12
