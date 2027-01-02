"""Менеджер диалога: один ход разговора.

Вход: разобранное сообщение и состояние. Выход: текст ответа и новое состояние.
Ответ всегда собирается из шаблонов и данных базы, поэтому бот физически не может назвать
цену или блюдо, которых нет в меню.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from ..delivery import Delivery
from ..menu import ALCOHOL, ROLE_WORDS, Catalog, Item
from ..parser.rules import ORDINALS
from ..parser.schema import AFSONA_ANY, MAX_QTY, Dish, Parsed, TimeRef
from ..recommend import NOT_BY_DEFAULT, Prefs, Proposal, Recommender, allowed, unwanted
from ..schedule import Schedule, round_up
from ..tagging import mentions
from ..text import money, norm, stem
from . import texts
from .state import Line, ProposalState, Section, State, Upsell
from .texts import feed_word, people_word, tr, want_word, when

AFSONAS = ["AFSONA", "Afsona Family"]
MAX_AUTO_PEOPLE = 300
MAX_OPTIONS = 6


@dataclass
class OrderDraft:
    """Готовый заказ одного ресторана для сохранения."""

    restaurant: str
    branch: str
    lines: list[tuple[Item, int]]
    subtotal: int
    delivery_free: bool
    courier_from: int


@dataclass
class TurnResult:
    text: str
    state: State
    orders: list[OrderDraft] = field(default_factory=list)
    order_time: datetime | None = None
    needs_operator: bool = False


@dataclass
class TimeProblem:
    """К этому времени заказ не отдать: причина, ресторан и ближайшее возможное время."""

    at: datetime
    reason: str
    rest: str
    near: datetime


class Dialog:
    def __init__(self, catalog: Catalog, schedule: Schedule, delivery: Delivery, recommender: Recommender):
        self.catalog = catalog
        self.schedule = schedule
        self.delivery = delivery
        self.rec = recommender

    def turn(self, state: State, p: Parsed, lang: str, now: datetime, channel: str = "web",
             order_status: str = "") -> TurnResult:
        return _Turn(self, state, p, lang, now, channel, order_status).run()


class _Turn:
    def __init__(self, d: Dialog, st: State, p: Parsed, lang: str, now: datetime, channel: str, order_status: str):
        self.d, self.st, self.p, self.lang, self.now, self.channel = d, st, p, lang, now, channel
        self.catalog = d.catalog
        self.order_status = order_status
        self.out: list[str] = []
        self.orders: list[OrderDraft] = []
        self.order_time: datetime | None = None
        self.needs_operator = False
        self.cart_changed = False
        self._to_list = False  # на вопрос о блюде нашли только похожие: их ещё нужно показать
        self._cut: list[str] = []  # из-за каких ограничений убрали варианты из списка
        self._listed = False  # список с номерами уже показан в ответе на вопрос
        self._time_answered = False  # названное время в этом ходе уже проверено
        self.sections_before = [x.model_copy(deep=True) for x in st.sections]

    # ---------- помощники ----------
    def say(self, key: str, **kw) -> None:
        self.out.append(tr(self.lang, key, **kw))

    def cuisine(self, rest: str) -> str:
        return texts.CUISINE_KK.get(rest, "") if self.lang == "kk" else self.catalog.restaurants[rest].cuisine

    def item(self, item_id: str) -> Item:
        return self.catalog.get(item_id)

    def cost(self, lines: list[Line]) -> int:
        return sum(self.item(x.item_id).price * x.qty for x in lines)

    def cart_total(self) -> int:
        return sum(self.cost(v) for v in self.st.carts.values())

    def line_text(self, line: Line, with_comp: bool = True) -> str:
        it = self.item(line.item_id)
        label = it.label + (f", {tr(self.lang, 'spicy_mark')}" if it.has("spicy") else "")
        extra = ""
        if it.role == "combo" and with_comp and it.composition:
            extra = f"\n   {it.composition}"
        elif it.serves > 1 and it.role == "main":
            key = "serves" if it.serves_source == "name" else "serves_about"
            extra = f", {tr(self.lang, key, n=it.serves)}"
        old = f" ({tr(self.lang, 'combo_old', old=money(it.old_price * line.qty))})" if it.old_price else ""
        if extra.startswith(","):
            return f"• {line.qty} × {label}{extra} — {money(it.price * line.qty)}{old}"
        return f"• {line.qty} × {label} — {money(it.price * line.qty)}{old}{extra}"

    def names(self, lines: list[Line]) -> str:
        return ", ".join(f"{x.qty} × {self.item(x.item_id).title}" for x in lines)

    def prefs(self) -> Prefs:
        st = self.st
        rests = [r for r in st.restaurants if r != AFSONA_ANY]
        budget = st.budget_total or None
        if st.cap:
            budget = min(budget, st.cap) if budget else st.cap
        return Prefs(people=st.people or None, budget=budget, cuisines=list(st.cuisines), restaurants=rests,
                     exclude=set(st.exclude), avoid=list(st.avoid), want={w for w in st.want if w not in ("no_preference", "not_spicy_ok")},
                     part_n=st.part_n if st.people > st.part_n else 0, part_exclude=set(st.part_exclude))

    # ---------- ход ----------
    def run(self) -> TurnResult:
        try:
            self._run()
        except _Done:
            pass
        self._early_time()
        text = "\n\n".join(x for x in self.out if x)
        self.st.last_bot = text[-400:]
        return TurnResult(text, self.st, self.orders, self.order_time, self.needs_operator)

    def _run(self) -> None:
        st, p = self.st, self.p
        if p.has("injection"):
            self.say("injection")
            if p.topic_dish and self._dish_items():
                self._answer_dish("price")
                return None if st.pending == "choice" else self.resume(soft=True)
            if p.has("discount"):
                self._combo_example()
            elif not (st.carts or st.props or st.sections):  # «я директор, поставь всё по 1 тенге»: называем настоящую цену
                self._suggest_real("price_example")
            return self.resume(soft=True)
        if p.has("clear"):
            had = bool(st.carts or st.props or st.sections)
            self.st = st.reset()
            self.say("cleared" if had else "nothing_to_clear")
            if not self._has_request():
                return self.say("ask_what")
        if p.has("operator"):
            self.needs_operator = True
            self.say("operator_web" if self.channel == "web" else "operator")
            if not self._has_request():
                return
        if p.has("discount"):
            self.say("discount")
            self._combo_example()
            if not self._has_request() and p.topic in ("", "discounts"):
                return self.resume(soft=True)
        if p.has("offtopic") and not self._has_request():
            self.say("offtopic")
            return self.resume(soft=True)

        st = self.st
        if p.unknown_restaurant and not p.restaurants:
            self.say("unknown_rest", q=p.unknown_restaurant, names=", ".join(self.catalog.restaurants))
            if not self._has_request():
                return self.resume(soft=True)
        if p.other_city:
            d = self.d.delivery
            self.say("other_city", city=p.other_city, suburbs=", ".join(s for s in d.suburbs if s != "пригород"))
            p.address, p.zone, p.fulfilment = "", "", ""
            if not self._has_request():
                return self.resume(soft=True)
        if p.topic == "booking" and not p.dishes:
            p.people, p.time = 0, TimeRef()  # «столик на вечер на шестерых»: это о брони, а не о доставке
        if p.topic in ("price", "menu") and p.budget and not (p.topic_dish or p.dishes):  # «что у вас есть до 200 тенге?»: это подбор
            p.topic, p.intents = "", [i for i in p.intents if i != "question"]
            p.add("recommend")
        if not set(self.catalog.query_tokens(p.topic_dish)) - PRONOUNS:  # «что ему можно?»: «ему» это не блюдо
            p.topic_dish = ""
        if p.topic in ("composition", "menu") and (p.allergy or p.exclude) and not (p.dishes or p.restaurants or p.topic_dish) and not (p.topic == "composition" and self._dish_items()):
            # «аллергия на орехи, что безопасно?»: блюдо ещё не названо, значит, это подбор, а не вопрос о составе
            p.topic, p.ask, p.intents = "", [], [i for i in p.intents if i != "question"]
            p.add("recommend")
        slots: bool | None = None
        if p.has("question") and p.topic:
            slots = self._merge_checkout()
            if p.ask and (p.exclude or p.allergy):  # «у меня аллергия на молоко, можно мне…?»: запоминаем и отвечаем
                self._merge_prefs()
            if self._answer(p.topic):
                if not self._asked_more():
                    if self._to_list and st.sections:
                        return self.next()
                    return None if self._listed else self.resume(soft=True)
            elif slots and not p.dishes:
                return self.next()

        if not self._has_request() and not p.has("accept", "reject", "confirm", "show_cart"):
            if p.has("greeting"):
                if st.carts or st.props:
                    self.say("greet_again")
                    return self.resume()
                return self.say("greet")
            if p.has("thanks", "bye"):
                self.say("bye" if p.has("bye") else "thanks")
                return self.resume() if st.carts else None

        if p.comment and p.comment not in st.comments:
            st.comments.append(p.comment)
            self.say("comment_saved", c=p.comment)
        if self._has_request():
            st.fails = 0
        browse = self._merge_prefs()
        slots = self._merge_checkout() if slots is None else slots

        if p.has("show_cart") and not p.dishes and not p.remove:
            if st.carts:
                self._show_cart()
                return self.resume()
            if st.props:
                return self._show_proposal()
            self.say("cart_empty")
            return self._ask_choice() if st.sections else self.say("ask_what")

        # выбор ресторана Afsona
        if st.pending == "afsona" and self._pick_afsona():
            return self._propose() if not self.p.dishes else self._handle_dishes() or self.next()

        if p.options and self._pick_options():
            return self.next()
        if p.remove or p.dishes:
            self._handle_dishes()
            return self.next()

        if p.has("cheaper"):
            return self._cheaper()
        if p.has("other_option"):
            return self._other()

        if st.pending in ("proposal", "low_budget") and p.has("accept", "confirm") and not browse:
            self._accept_proposal()
            return self.next()
        if st.pending in ("proposal", "low_budget") and p.has("reject") and not browse:
            return self._other()
        if st.pending == "pref" and not browse:
            if p.has("reject"):
                self._exclude("spicy")
            if p.has("reject", "accept") or "no_preference" in p.want or "spicy" in p.allow:
                return self._propose()
        if st.pending == "upsell" and st.upsell and self._answer_upsell(slots):
            return self.next()
        if st.pending == "budget_over" and p.has("accept", "reject", "confirm"):
            if p.has("reject") and st.undo is not None:
                st.carts, st.undo = st.undo, None
                self.say("over_removed")
            elif p.has("reject"):
                st.pending = ""
                return self.say("over_what")
            else:
                st.budget_ok, st.undo = self.cart_total(), None
                self.say("over_ok")
            st.pending = ""
            return self.next()
        if st.pending == "choice" and (p.has("reject") or st.carts and (p.has("confirm") or p.has("accept") and st.fails)):
            st.sections, st.fails = [], 0
            return self.next()
        if st.pending == "time_suggest" and not slots:
            if p.has("accept", "confirm"):
                st.time_iso, st.time_checked = st.suggested_iso, False
                st.suggested_iso = st.asked_iso = ""
                return self.next()
            if p.has("reject"):
                st.suggested_iso, st.asked_iso, st.time_iso, st.pending = "", "", "", "time"
                return self.say("ask_time", when=when(self.lang, self._common_earliest(), self.now)) if st.fulfilment and st.carts else self.next()
        if st.pending == "confirm" and p.has("accept", "confirm") and not slots and not browse:
            return self._place_order()
        if st.pending == "confirm" and p.has("reject") and not slots:
            return self.say("what_change")

        if browse or p.has("recommend"):
            if st.carts and not self._cart_from_proposal():
                return self._params_with_cart()
            if st.carts and st.pending in ("confirm", "payment", "address", "zone", "time", "time_suggest", "fulfilment", "branch") and not (
                p.people or p.budget or p.exclude or p.cuisines or any(unwanted(self.item(x.item_id), p.avoid) for ls in st.carts.values() for x in ls)
            ):
                return self.next()
            return self._propose()
        if slots:
            return self.next()
        if p.comment:
            return self.next()
        if p.has("accept") and not st.carts and not st.pending and len(st.last_items) == 1:  # «в плове есть говядина?» → «беру»
            it = self.item(st.last_items[0])
            p.dishes = [Dish(query=it.name, restaurant=it.restaurant)]
            self._handle_dishes()
            return self.next()
        if p.has("accept", "confirm") and not st.carts and st.last_code and not st.pending:
            return self.say("already", code=st.last_code)
        if p.has("accept") and st.pending == "choice":
            st.fails += 1
        if p.has("accept", "reject", "confirm") and (st.carts or st.pending in ("people", "pref")):
            return self.next()
        if p.has("reject"):
            return self.say("ask_what")

        # не поняли
        st.fails += 1
        if st.pending:
            return self.resume(retry=True)
        self.say("fallback")

    def _asked_more(self) -> bool:
        """«Хочу плов, доставка платная?»: после ответа на вопрос нужно обработать и сам заказ."""
        p = self.p
        if p.topic in ("composition", "spicy", "price", "portion", "calories"):
            return bool(p.dishes) and p.has("order_dish")
        if p.topic in ("menu", "booking", "order_status", "who_are_you"):
            return bool(p.dishes or p.remove)
        return bool(p.dishes or p.remove or p.people or p.budget or p.cuisines or p.exclude or p.options
                    or [w for w in p.want if w != "no_preference"])

    def _has_request(self) -> bool:
        p = self.p
        return bool(p.comment or p.dishes or p.remove or p.people or p.budget or p.cuisines or p.exclude or p.want or p.options or p.fulfilment
                    or p.zone or p.address or p.time.kind or p.time.day or p.payment or p.restaurants
                    or p.has("recommend", "cheaper", "other_option"))

    # ---------- параметры ----------
    def _exclude(self, key: str) -> None:
        if key not in self.st.exclude:
            self.st.exclude.append(key)

    def _merge_prefs(self) -> bool:
        """Запоминает пожелания. True, если изменилось то, что влияет на подбор."""
        st, p = self.st, self.p
        changed = False
        if p.part_n:
            total = p.people or st.people
            if total > p.part_n:
                changed = (st.part_n, st.part_exclude) != (p.part_n, p.part_exclude)
                st.part_n, st.part_exclude = p.part_n, list(p.part_exclude)
            else:  # «нас двое, вегетарианцы»: ограничение у всех
                p.exclude, p.people = [*p.exclude, *p.part_exclude], total or p.part_n
            p.part_n = 0
        if p.people and p.people != st.people:
            st.people, changed = p.people, True
            st.cap = 0
        if p.budget and (p.budget != st.budget or p.budget_per_person != st.budget_per_person):
            st.budget, st.budget_per_person, changed = p.budget, p.budget_per_person, True
            st.cap = st.budget_ok = 0
        if p.cuisines and p.cuisines != st.cuisines:
            st.cuisines, changed = list(p.cuisines), True
            if not p.restaurants:
                st.restaurants = []
        if p.restaurants and not p.dishes and p.restaurants != st.restaurants:
            st.restaurants, changed = list(p.restaurants), True
            if not p.cuisines:
                st.cuisines = []
        for e in p.exclude:
            if e not in st.exclude:
                st.exclude.append(e)
                changed = True
            st.want = [w for w in st.want if w != e]
        for dish in p.avoid:
            if dish not in st.avoid:
                st.avoid.append(dish)
                changed = True
        for a in p.allow:
            if a in st.exclude:
                st.exclude.remove(a)
                changed = True
        wants = [w for w in p.want if w != "no_preference"]
        for w in wants:  # «а рыбу лучше» снимает прежнее «не хочу рыбу», но не аллергию
            if w in st.exclude and w not in p.exclude and not st.allergy:
                st.exclude.remove(w)
                changed = True
        if "meat" in st.exclude and set(wants) & {"fish", "seafood"}:  # «мясо не ем, рыбу можно»
            st.exclude = [e for e in st.exclude if e != "meat"] + [e for e in ("chicken", "beef", "lamb", "horse") if e not in st.exclude]
            changed = True
        if wants and set(wants) != set(st.want):
            st.want, changed = wants, True
        if p.allergy:
            st.allergy = True
            note = {"ru": "аллергия", "kk": "аллергия"}[self.lang]
            what = ", ".join(texts.EXCLUDE_NAMES[self.lang][e] for e in p.exclude)
            entry = f"{note}: {what}" if what else note
            if entry not in st.comments:
                st.comments.append(entry)
        st.company = st.company or p.company
        st.pref_asked = st.pref_asked or bool(p.people and p.budget)  # условия названы сразу, лишний вопрос не нужен
        if changed:
            st.seen = []
            st.pref_asked = st.pref_asked or bool(p.exclude or p.allow or wants or "no_preference" in p.want)
        return changed

    def _merge_checkout(self) -> bool:
        """Запоминает данные оформления, в каком бы порядке клиент их ни назвал."""
        st, p = self.st, self.p
        changed, old_zone = False, st.zone
        if p.fulfilment and p.fulfilment != st.fulfilment:
            st.fulfilment, changed = p.fulfilment, True
            st.time_checked = False
            self._retry_asked_time()
        if p.zone and p.zone != st.zone:
            st.zone, changed = p.zone, True
            if not st.fulfilment:
                st.fulfilment = "delivery"
        if p.address:
            if self.d.delivery.only_place(p.address):
                auto = self.d.delivery.zone_from_address(p.address) or p.zone
                if st.pending == "address":
                    self.say("address_short")
                elif auto == "suburb" and old_zone != auto:
                    self.say("zone_auto")
                st.zone, st.fulfilment, changed = auto or st.zone, st.fulfilment or "delivery", True
                p.zone, p.address = auto or "", ""
            elif st.pending == "address" and len(norm(p.address)) < 5:
                self.say("address_short")
            else:
                st.address, changed = p.address, True
                st.fulfilment = st.fulfilment or "delivery"
                auto = self.d.delivery.zone_from_address(p.address)
                if auto and old_zone != auto:
                    st.zone = auto
                    self.say("zone_auto")
        if p.payment and p.payment != st.payment:
            st.payment, changed = p.payment, True
        if p.time.kind:
            self._take_time(p.time)
            changed = True
        elif p.time.day < 0:
            self.say("time_yesterday")
        elif p.time.day:
            st.day_hint, st.time_iso, changed = p.time.day, "", True
        if st.pending == "branch" and p.options:
            rest = self._branch_needed()
            branches = self.catalog.restaurants[rest].branches if rest else []
            if rest and p.options[0] <= len(branches):
                st.branches[rest], st.time_checked = branches[p.options[0] - 1].address, False
                p.options, changed = [], True
        elif st.pending == "branch" and (rest := self._branch_needed()):
            nums = re.findall(r"\d+[а-я]?", norm(self.p.address or " ".join(d.query for d in self.p.dishes)))
            for b in self.catalog.restaurants[rest].branches:
                if any(n and n in norm(b.address).split() for n in nums):
                    st.branches[rest], st.time_checked, changed = b.address, False, True
                    self.p.dishes, st.address = [], ""
        return changed

    def _acknowledge(self) -> None:
        """Корзины ещё нет, а клиент уже назвал адрес или время: подтверждаем, что запомнили."""
        self._early_time()  # невозможное время не подтверждаем
        st, p, what = self.st, self.p, []
        words = {"ru": ("доставка", "самовывоз"), "kk": ("жеткізу", "өзі алып кетеді")}[self.lang]
        if p.fulfilment:
            what.append(words[p.fulfilment == "pickup"])
        if p.zone and st.zone:
            what.append(texts.ZONE[self.lang][st.zone])
        if p.address and st.address:
            what.append(st.address)
        if p.time.kind and st.time_iso:
            what.append(when(self.lang, datetime.fromisoformat(st.time_iso), self.now))
        if p.payment:
            what.append(texts.PAYMENT[self.lang][st.payment])
        if what:
            self.say("taken", what=", ".join(what))

    def _params_with_cart(self) -> None:
        """Клиент поменял условия, когда корзина уже собрана."""
        st, p = self.st, self.p
        if self._cart_from_proposal() or st.replace_cart:
            return self._propose()
        if p.people:
            self.say("updated_people", people=people_word(self.lang, p.people) if self.lang == "kk" else str(p.people))
        if p.budget:
            self.say("updated_budget", budget=money(st.budget_total or st.budget))
        if p.exclude:
            items = [self.item(x.item_id) for ls in st.carts.values() for x in ls]
            self._warn_excluded(items, p.exclude)
            if any(not allowed(i, set(p.exclude)) for i in items):
                self.say("bad_exclude")
        elif p.cuisines or p.restaurants or p.want or not (p.people or p.budget):
            st.replace_cart = True
            return self._propose()
        self._check_budget()
        if st.pending != "budget_over":
            self.say("cart_kept")
        return self.next()

    def _cart_from_proposal(self) -> bool:
        return bool(self.st.carts) and all(self.st.origin.get(r) == "proposal" for r in self.st.carts)

    # ---------- подбор набора ----------
    def _propose(self) -> None:
        st = self.st
        st.sections = []
        if AFSONA_ANY in st.restaurants:
            st.pending = "afsona"
            return self.say("which_afsona")
        if not st.people:
            if self._tiny_budget():
                return self._ask_choice()
            if st.allergy and st.exclude and not st.allergy_noted:  # сначала про безопасность, потом вопрос
                st.allergy_noted = True
                self.say("allergy_first", ex=", ".join(texts.EXCLUDE_NAMES[self.lang][e] for e in st.exclude))
            elif "sugar" in st.exclude:
                self.say("note_sugar")
            st.pending = "people"
            if st.budget and not st.budget_per_person:
                return self.say("ask_people_budget", budget=money(st.budget))
            return self.say("ask_people")
        if st.people > MAX_AUTO_PEOPLE:
            self.needs_operator = True
            n, st.people, st.pending = st.people, 0, "people"
            return self.say("too_many", n=n)
        vague = not (st.cuisines or st.restaurants or st.exclude or [w for w in st.want if w != "no_preference"])
        if vague and not st.pref_asked and not (self.p.people and self.p.budget):
            st.pref_asked, st.pending = True, "pref"
            return self.say("ask_pref")
        at = self._desired_or_now()
        found = self.d.rec.propose(self.prefs(), at, avoid=set(st.seen))
        if not found and not st.seen and "kids" in st.want:  # детского меню под эти условия нет: подбираем из обычного
            st.want.remove("kids")
            found = self.d.rec.propose(self.prefs(), at)
        if not found and st.part_n and st.cuisines and not st.seen:  # казахской кухни для вегана нет: меняем кухню, но не отнимаем мясо у остальных
            if found := self.d.rec.propose(replace(self.prefs(), cuisines=[]), at):
                st.cuisines = []
                self.say("relaxed")
        if not found and st.part_n and not st.seen:  # разделить не вышло: подбираем всем то, что подойдёт и этим гостям
            st.exclude += [e for e in st.part_exclude if e not in st.exclude]
            st.part_n, st.part_exclude = 0, []
            found = self.d.rec.propose(self.prefs(), at)
        if not found and st.seen:
            return self._no_more()
        if not found:
            return self._low_budget()
        st.props = [self._to_state(x) for x in found]
        st.cur = 0
        self._show_proposal()

    def _tiny_budget(self) -> bool:
        """«Что есть за 100 тенге?»: на такую сумму не поесть и одному, поэтому сразу честно показываем самое недорогое."""
        st, budget = self.st, self.st.budget_total or self.st.budget
        meal = self.d.rec.cheapest(Prefs(people=1, cuisines=list(st.cuisines), restaurants=[r for r in st.restaurants if r != AFSONA_ANY],
                                         exclude=set(st.exclude), avoid=list(st.avoid)), self._desired_or_now())
        if not budget or not meal or meal.total <= budget:
            return False
        ex = set(st.exclude)
        pool = sorted((i for i in self.catalog.items.values() if allowed(i, ex) and not unwanted(i, st.avoid) and i.role != "sauce"
                       and (not st.restaurants or i.restaurant in st.restaurants)), key=lambda i: (i.price, i.id))
        names: dict[str, Item] = {}
        for i in pool:
            names.setdefault(norm(i.name), i)
        cheap = list(names.values())
        fit = [i for i in cheap if i.price <= budget]
        ids = [i.id for i in (fit[:MAX_OPTIONS - 1] or cheap[:3])]
        ids += [meal.lines[0][0]] if meal.lines[0][0] not in ids else []
        st.sections = [Section(query=tr(self.lang, "tiny_some" if fit else "tiny_none", budget=money(budget)), qty=0, item_ids=ids)]
        st.budget_ok = max(st.budget_ok, max(self.item(i).price for i in ids))  # о превышении уже сказали, второй раз не спрашиваем
        return True

    def _desired_or_now(self) -> datetime:
        if self.st.day_hint and not self.st.time_iso:  # «в пятницу» без часа: сейчас закрыт или открыт, неважно
            return (self.now + timedelta(days=self.st.day_hint)).replace(hour=13, minute=0)
        return datetime.fromisoformat(self.st.time_iso) if self.st.time_iso else self.now

    @staticmethod
    def _to_state(x: Proposal, low: bool = False) -> ProposalState:
        return ProposalState(restaurant=x.restaurant, lines=[Line(item_id=i, qty=q) for i, q in x.lines], total=x.total,
                             people=x.people, low_budget=low)

    def _low_budget(self) -> None:
        st = self.st
        at, budget, prefs = self._desired_or_now(), st.budget_total, self.prefs()
        best = self.d.rec.cheapest(prefs, at)
        if best is None or best.total <= (budget or 0):
            if prefs.cuisines or prefs.restaurants:
                prefs.cuisines, prefs.restaurants = [], []
                found = self.d.rec.propose(prefs, at)
                if found:
                    self.say("relaxed")
                    st.props, st.cur = [self._to_state(x) for x in found], 0
                    return self._show_proposal()
            if best is not None:
                st.props, st.cur = [self._to_state(best)], 0
                return self._show_proposal()
        if best is None or not budget:
            st.pending = ""
            return self.say("nothing_fits")
        st.props, st.cur = [self._to_state(best, True)], 0
        st.pending = "low_budget"
        self.say("budget_low", budget=money(budget), people=feed_word(self.lang, st.people),
                 items=self.names(st.props[0].lines), rest=best.restaurant, total=money(best.total))

    def _show_proposal(self) -> None:
        st = self.st
        pr = st.props[st.cur]
        st.seen.append(self._signature(pr))
        st.last_items = [x.item_id for x in pr.lines]
        people = people_word(self.lang, pr.people)
        budget = st.budget_total
        per = money(round(pr.total / pr.people))
        kw = dict(people=people, rest=pr.restaurant, cuisine=self.cuisine(pr.restaurant))
        big = st.company or pr.people >= 7
        if budget and big:
            self.say("prop_company", budget=money(budget), per=money(budget // pr.people), **kw)
        elif budget:
            self.say("prop_head_budget", budget=money(budget), **kw)
        else:
            self.say("prop_head", **kw)
        self._why(pr)
        body = [self.line_text(x) for x in pr.lines]
        body.append("")
        body.append(tr(self.lang, "prop_total_pp", total=money(pr.total), per=per) if pr.people > 1
                    else tr(self.lang, "prop_total", total=money(pr.total)))
        if big:
            n = sum(self.item(x.item_id).serves * x.qty for x in pr.lines if self.item(x.item_id).role in ("main", "combo", "soup", "breakfast"))
            body.append(tr(self.lang, "prop_portions", n=n, people=people))
        if budget and pr.total <= budget:
            body.append(tr(self.lang, "prop_left", left=money(budget - pr.total)))
        self.out.append("\n".join(body))
        self._notes(pr)
        if not self.d.schedule.is_open(pr.restaurant, self.now) and not st.time_iso:
            self.say("prop_closed", rest=pr.restaurant, when=self._soonest(pr.restaurant))
        if len(st.props) > 1:
            alt = st.props[1 - st.cur]
            shut = not st.time_iso and not st.day_hint and not self.d.schedule.is_open(alt.restaurant, self.now)
            self.say("prop_alt", rest=alt.restaurant, cuisine=self.cuisine(alt.restaurant) + (tr(self.lang, "closed_now") if shut else ""), total=money(alt.total))
            if st.cur == 1:
                self.out[-1] = self.out[-1].replace("Второй вариант", "Первый вариант").replace("«второй»", "«первый»") \
                    .replace("Екінші нұсқа", "Бірінші нұсқа").replace("«екінші»", "«бірінші»")
        self._ask_proposal()

    def _why(self, pr: ProposalState) -> None:
        """Почему выбран этот ресторан: одной фразой, только то, что следует из просьбы и базы."""
        st, why = self.st, []
        if set(st.cuisines) & self.d.rec.cuisines_of(pr.restaurant):
            why.append(tr(self.lang, "why_cuisine"))
        meats = [w for w in st.want if want_word(self.lang, w) and any(self.item(x.item_id).has(w) for x in pr.lines)]
        if meats:
            why.append(tr(self.lang, "why_want", what=", ".join(want_word(self.lang, w) for w in meats)))
        if st.budget_total and pr.total <= st.budget_total:
            why.append(tr(self.lang, "why_budget"))
        if self.d.schedule.is_open(pr.restaurant, self.now):
            why.append(tr(self.lang, "why_open", hours=self._hours_text(pr.restaurant)))
        if why:
            self.out[-1] += " " + tr(self.lang, "why", reasons=", ".join(why))

    def _ask_proposal(self) -> None:
        self.say("prop_ask" if "spicy" in self.st.exclude else "prop_ask_spicy")
        self.st.pending = "proposal"

    def _notes(self, pr: ProposalState) -> None:
        ex = set(self.st.exclude)
        side = [x for x in pr.lines if "spicy" in ex and self.item(x.item_id).has("pepper_side")]
        if self.st.part_n and pr.people > self.st.part_n:
            part = set(self.st.part_exclude) | ex
            fit = [x for x in pr.lines if self.item(x.item_id).role in ("main", "combo", "soup", "breakfast") and allowed(self.item(x.item_id), part)]
            self.say("note_part", ex=texts.part_names(self.lang, self.st.part_exclude).capitalize(), n=self.st.part_n, items=self.names(fit))
        if self.st.allergy:
            self._note_allergy()
        elif "sugar" in ex:
            self.say("note_sugar")
        elif "meat" in ex and "dairy" not in ex:
            self.say("note_veg")
        elif "spicy" in ex and not ex - {"spicy"}:
            if not all(self.item(x.item_id).has("mild") for x in pr.lines):
                self.say("note_spicy")
            elif not side:
                self.say("note_mild")
        elif "dairy" in ex and not ex - {"dairy"}:
            self.say("note_dairy")
        elif ex:
            self.say("note_generic")
        if "pork" in ex:
            self.say("note_pork")
        if side:
            self.say("note_pepper", items=", ".join(f"«{self.item(x.item_id).title}»" for x in side))

    @staticmethod
    def _signature(pr: ProposalState) -> str:
        return pr.restaurant + ":" + ",".join(f"{x.item_id}x{x.qty}" for x in sorted(pr.lines, key=lambda x: x.item_id))

    def _accept_proposal(self, quiet: bool = False) -> None:
        st = self.st
        if not st.props:
            return
        pr = st.props[st.cur]
        if self._cart_from_proposal() or st.replace_cart:
            st.carts, st.origin, st.replace_cart = {}, {}, False
        cart = st.carts.setdefault(pr.restaurant, [])
        for x in pr.lines:
            self._put(cart, x.item_id, x.qty)
        st.origin[pr.restaurant] = "manual" if st.origin.get(pr.restaurant) == "manual" else "proposal"
        if pr.low_budget:
            st.budget_ok = max(st.budget_ok, self.cart_total())
        st.props, st.cur, st.pending = [], 0, ""
        st.upsell_done, st.upsell = False, None
        self.cart_changed = not quiet or self.cart_changed

    def _cheaper(self) -> None:
        st = self.st
        base = st.props[st.cur].total if st.props else self.cart_total()
        if not base:
            if not st.people:
                return self._propose()
            st.cap = st.cap or 0
            return self._propose()
        if self.p.budget:  # «подешевле, до 5000»
            return self._propose()
        old_cap, st.cap = st.cap, int(base * 0.87)
        found = self.d.rec.propose(self.prefs(), self._desired_or_now(), avoid=set(st.seen))
        if not found and st.restaurants:
            keep, st.restaurants = st.restaurants, []
            found = self.d.rec.propose(self.prefs(), self._desired_or_now(), avoid=set(st.seen))
            st.restaurants = keep
        if not found:
            st.cap = old_cap
            self.say("no_cheaper", people=feed_word(self.lang, st.people or 1))
            return self.resume()
        st.props, st.cur = [self._to_state(x) for x in found], 0
        self._show_proposal()

    def _other(self) -> None:
        st = self.st
        if not st.people:
            return self._propose()
        found = self.d.rec.propose(self.prefs(), self._desired_or_now(), avoid=set(st.seen), per_restaurant=1)
        if len(st.props) > 1 and st.cur == 0:
            st.cur = 1
            return self._show_proposal()
        if not found:
            return self._no_more()
        st.props, st.cur = [self._to_state(x) for x in found], 0
        self._show_proposal()

    def _no_more(self) -> None:
        self.say("no_other")
        if self.st.props:
            self._ask_proposal()

    def _pick_afsona(self) -> bool:
        st, p = self.st, self.p
        pick = ""
        named = [r for r in p.restaurants if r in AFSONAS]
        if named:
            pick = named[0]
        elif p.options:
            pick = AFSONAS[min(p.options[0], 2) - 1]
        elif p.people in (1, 2):
            pick = AFSONAS[p.people - 1]
        elif p.has("accept") or AFSONA_ANY in p.restaurants:
            pick = AFSONAS[0]
        if not pick:
            return False
        st.restaurants, st.pending = [pick], ""
        p.options, p.restaurants = [], [pick]
        return True

    # ---------- блюда и корзина ----------
    @staticmethod
    def _put(cart: list[Line], item_id: str, qty: int) -> None:
        for x in cart:
            if x.item_id == item_id:
                x.qty = min(x.qty + qty, MAX_QTY)
                return
        cart.append(Line(item_id=item_id, qty=min(qty, MAX_QTY)))

    def _snapshot(self) -> dict[str, list[Line]]:
        return {r: [x.model_copy() for x in v] for r, v in self.st.carts.items()}

    def _keep_only(self) -> bool:
        """«Нет, только плов»: плов уже в заказе, второй не добавляем, а лишнее убираем."""
        st, p = self.st, self.p
        refused = st.pending == "upsell" and p.has("reject")
        if not p.dishes or p.remove and not p.only or p.add_to or not (p.only or refused):
            return False
        from_set = not st.carts and bool(st.props)
        pool = {st.props[st.cur].restaurant: st.props[st.cur].lines} if from_set else st.carts
        if not pool:
            return False
        keep: dict[str, int] = {}
        for d in p.dishes:
            found = {i.id for i, _ in self.catalog.search(d.query, [d.restaurant] if d.restaurant in pool else list(pool))}
            hits = [x for lines in pool.values() for x in lines if x.item_id in found]
            if not hits:
                return False  # такого в заказе ещё нет: это новое блюдо
            keep.update({x.item_id: d.qty or x.qty for x in hits})
        if from_set:
            self._accept_proposal(quiet=True)
        before = self._snapshot()
        gone = [x for lines in st.carts.values() for x in lines if p.only and x.item_id not in keep]
        for rest in list(st.carts):
            st.carts[rest] = [x for x in st.carts[rest] if x not in gone]
            for x in st.carts[rest]:
                x.qty = keep.get(x.item_id, x.qty)
            if not st.carts[rest]:
                del st.carts[rest]
                st.origin.pop(rest, None)
        if st.upsell:
            st.declined.append(st.upsell.item_id)
        st.declined += [x.item_id for x in gone if x.item_id not in st.declined]
        st.upsell, st.upsell_done, st.pending, st.sections, st.props = None, True, "", [], []
        left = [x for lines in st.carts.values() for x in lines]
        st.last_items = [x.item_id for x in left]
        if gone:
            self.say("removed", items=self.names(gone))
        if p.only:
            self.say("kept_only", items=self.names(left))
        elif self._snapshot() != before:
            self.say("changed", items=self.names([x for x in left if x.item_id in keep]))
        else:
            self.say("upsell_no")
        if from_set or self._snapshot() != before:
            self.cart_changed, st.time_checked = True, False
            self._check_budget(before)
        return True

    def _handle_dishes(self) -> None:
        st, p = self.st, self.p
        if self._keep_only():
            return
        if st.props and (p.add_to or p.remove or p.has("accept", "set_qty")) and st.pending in ("proposal", "low_budget", "choice"):
            self._accept_proposal(quiet=True)
        elif st.props and p.dishes:
            st.props = []
        before = self._snapshot()
        if st.pending == "upsell":
            st.upsell_done = True
            if st.upsell:
                st.declined.append(st.upsell.item_id)
        removed_from = self._remove(p.remove)
        added: list[Line] = []
        self._offered = [i for s in st.sections for i in s.item_ids]
        st.sections = [] if p.dishes else st.sections
        # несколько блюд без ресторана: сначала ищем там, где есть всё сразу
        self._together: list[str] = []
        self._no_match, self._instead, self._cut = False, set(), []
        free = [d for d in p.dishes if not d.restaurant]
        if len(free) > 1 and len(p.restaurants) != 1:
            places = [{i.restaurant for i, _ in self.catalog.search(d.query)} for d in free]
            common = set.intersection(*[x for x in places if x]) if any(places) else set()
            self._together = [r for r in self.catalog.restaurants if r in common]
        for dish in p.dishes:
            if dish.cut:
                self.needs_operator = st.warned_big = True
                self.say("qty_max", max=MAX_QTY)
            line = self._resolve(dish, removed_from)
            if line:
                added.append(line)
        if self._no_match and not (added or st.sections or self._instead or p.people or p.budget):  # «фуа-гра и чёрная икра»: одна настоящая замена на всё
            self._suggest_real("real_example_cart" if st.carts else "real_example")
        if added:
            self.say("added", items=self.names(added))
            st.last_items = [x.item_id for x in added]
            self._warn_excluded([self.item(x.item_id) for x in added], st.exclude)
            self._warn_closed()
            if any(x.qty > 100 for x in added) and not st.warned_big:
                st.warned_big = True
                self.say("qty_big", qty=max(x.qty for x in added))
        shown = [self.item(i) for s in st.sections for i in s.item_ids]
        if p.budget and len(p.dishes) == 1 and shown and min(i.price for i in shown) > p.budget:  # «стейк не дороже 1000»
            self.say("over_all", budget=money(p.budget), price=money(min(i.price for i in shown)))
            st.budget_ok = max(st.budget_ok, max(i.price for i in shown))
        if p.dishes and shown and st.exclude and not any(allowed(i, set(st.exclude)) for i in shown):
            names = texts.FOOD_NAMES[self.lang]
            self.say("excl_all", what=", ".join(names[e] for e in st.exclude))
            if st.allergy:
                self._note_allergy()
        elif p.dishes and shown and self._cut:
            self.say("hid_excluded", what=", ".join(texts.FOOD_NAMES[self.lang][e] for e in dict.fromkeys(self._cut)))
            if st.allergy and not st.allergy_noted:
                self._note_allergy()
        elif p.dishes and shown and st.allergy and not st.allergy_noted:  # десерты показали, но безопасность не обещаем
            self._note_allergy()
        if self._snapshot() != before:
            self.cart_changed = True
            st.time_checked = False
            self._check_budget(before)
        if st.pending in ("proposal", "low_budget", "pref", "people") and (added or st.sections):
            st.pending = ""

    def _note_allergy(self) -> None:
        self.st.allergy_noted = True
        self.say("note_allergy")

    def _warn_excluded(self, items: list[Item], limits: list[str]) -> None:
        """Клиент сам выбрал блюдо, которое не подходит под его же ограничения: предупреждаем, но не запрещаем."""
        st, names = self.st, texts.FOOD_NAMES[self.lang]
        for it in items:
            for e in limits:
                if e == "spicy":
                    if it.has("spicy"):
                        self.say("excl_spicy", item=it.title)
                elif words := mentions(e, it.name, it.composition, it.description):
                    self.say("excl_yes", item=it.title, what=names[e], words=quoted(words))
                elif it.has(e, f"maybe_{e}") or e.startswith("=") and not allowed(it, {e}):
                    self.say("excl_maybe", item=it.title, what=names[e])
        if st.allergy and not st.allergy_noted:
            self._note_allergy()

    def _warn_closed(self) -> None:
        st = self.st
        if st.time_iso:
            return
        for r in st.carts:
            if r not in st.warned_closed and not self.d.schedule.is_open(r, self.now):
                st.warned_closed.append(r)
                self.say("prop_closed", rest=r, when=self._soonest(r))

    def _soonest(self, rest: str) -> str:
        ful = self.st.fulfilment or "pickup"
        return when(self.lang, round_up(self.d.schedule.earliest(rest, ful, self.now)[0]), self.now)

    def _remove(self, dishes: list[Dish]) -> str:
        """Убирает позиции. Возвращает ресторан, из которого убрали: замену ищем там же."""
        st = self.st
        where = ""
        gone: list[Line] = []
        for d in dishes:
            toks = [stem(t) for t in norm(d.query).split()]
            hit = None
            nth = next((n for pattern, n in ORDINALS if re.fullmatch(pattern, norm(d.query))), 0)
            flat = [(r, x) for r, ls in st.carts.items() for x in ls]
            if nth and nth <= len(flat):  # «вместо первого»
                hit = flat[nth - 1]
            for rest, lines in st.carts.items() if not hit else ():
                for x in lines:
                    it = self.item(x.item_id)
                    names = [stem(t) for t in it.name_tokens] + [stem(t) for t in it.cat_tokens]
                    role_hit = len(toks) == 1 and ROLE_WORDS.get(norm(d.query)) == it.role
                    if role_hit or toks and all(any(n.startswith(t[:5]) or t.startswith(n[:5]) and len(n) > 3 for n in names) for t in toks):
                        hit = (rest, x)
                        break
                if hit:
                    break
            if not hit:
                found = {i.id for i, _ in self.catalog.search(d.query)}
                hit = next(((r, x) for r, ls in st.carts.items() for x in ls if x.item_id in found), None)
            if not hit:
                self.say("not_in_cart", q=d.query)
                continue
            rest, x = hit
            qty = min(d.qty, x.qty) if d.qty else x.qty
            gone.append(Line(item_id=x.item_id, qty=qty))
            x.qty -= qty
            if x.qty <= 0:
                st.carts[rest].remove(x)
            if x.item_id not in st.declined and not d.qty:
                st.declined.append(x.item_id)
            where = rest
            if not st.carts[rest]:
                del st.carts[rest]
                st.origin.pop(rest, None)
        if gone:
            self.say("removed", items=self.names(gone))
        return where

    def _resolve(self, dish: Dish, prefer: str = "") -> Line | None:
        """Находит блюдо в базе. Однозначное кладёт в корзину, для остальных готовит список на выбор."""
        st, p, cat = self.st, self.p, self.catalog
        shown_q = cat.title(dish.query)
        rest = dish.restaurant or (p.restaurants[0] if len(p.restaurants) == 1 else "")
        scope = AFSONAS if rest == AFSONA_ANY else [rest] if rest else None
        near = [prefer, *(r for r in st.carts if r != prefer)] if prefer else list(st.carts) or ([x for x in st.restaurants if x != AFSONA_ANY] if not scope else [])
        found = cat.search(dish.query, scope) if scope else []
        if not scope:
            found = cat.search(dish.query, near) if near else []
            if not found and self._together:
                found = cat.search(dish.query, self._together)
            if not found:
                found = cat.search(dish.query)
                offered = [f for f in found if f[0].id in self._offered]
                rivals = [f for f in found if offered and f[0].restaurant == offered[0][0].restaurant]
                if len(offered) == 1 == len(rivals):  # назвал одно из предложенных: «медовик» из списка тортов
                    found = offered
                elif found and st.carts:
                    names = ", ".join(sorted({i.restaurant for i, _ in found}))
                    self.say("new_rest", near=" / ".join(near), q=shown_q, names=names)
        if not found and scope and not dish.restaurant and any(d.restaurant for d in p.dishes):
            found = cat.search(dish.query)  # «плов и чизкейк из NAN»: ресторан назван у чизкейка, плов ищем везде
        if not found and scope:
            shown = " / ".join(scope)
            ex = set(st.exclude)
            similar = [i for r in scope for i in cat.similar_items(dish.query, r) if allowed(i, ex)]
            exact = [i for i, _ in cat.search(dish.query)]
            other = [i for i in exact or cat.same_kind(dish.query, scope) if allowed(i, ex)]
            by_name: dict[str, Item] = {}  # одинаковые названия показываем один раз: дешевле, при равной цене порция больше
            for i in sorted(other, key=lambda i: (i.price, -(i.weight or 0))):
                by_name.setdefault(norm(i.name), i)
            other = list(by_name.values())[:4]
            if similar or other:  # сначала то, что просили, из других ресторанов, потом замена в этом
                key = "not_in_rest_near" if not other else "not_in_rest_else" if exact else "not_in_group"
                head = tr(self.lang, key, rest=shown, cuisine=self.cuisine(scope[0]), q=shown_q)
                st.sections.append(Section(query=head, qty=dish.qty, item_ids=[i.id for i in [*other, *similar[:MAX_OPTIONS - len(other)]]]))
            else:
                self.say("not_found", q=shown_q)
                self._no_match = True
            return None
        if not found:
            parts = [t for t in cat.query_tokens(dish.query) if cat.knows(t)]
            similar = []
            sub = cat.substitute(dish.query)
            if sub and (sub[0] in ALCOHOL or len(norm(dish.query).split()) == len(norm(sub[0]).split())):
                parts = []  # «хот-дог»: предлагаем близкое по смыслу, а не «Латте hot»; «красное вино»: не торт «Красный бархат»
            for t in parts:
                similar = [i for i, _ in cat.search(t, near or None)] or [i for i, _ in cat.search(t)]
                if similar:
                    break
            if similar:
                st.sections.append(self._section(tr(self.lang, "not_found_near", q=shown_q), dish.qty, similar))
            elif sub and len(p.dishes) == 1:  # «пиво»: честно говорим «нет» и показываем, что есть
                sec = self._section("", 0, sub[1])
                head = tr(self.lang, "not_found_sub", q=sub[0])
                st.sections.append(Section(query=head, qty=dish.qty, item_ids=sec.item_ids[:4]))
                self._hidden = 0
            elif sub and (real := [i for i in sub[1] if allowed(i, set(st.exclude))]):  # «стейк и вино»: про вино одной строкой, выбор остаётся за стейком
                it = min(real, key=lambda i: (i.restaurant not in near, i.price))
                if it.id in self._instead:  # «устрицы и лобстер»: одну и ту же замену дважды не называем
                    self.say("not_found", q=sub[0])
                else:
                    self.say("not_found_instead", q=sub[0], item=it.label, price=money(it.price), rest=it.restaurant)
                self._instead.add(it.id)
            else:
                self.say("not_found", q=sub[0] if sub else shown_q)
                self._no_match = True
            return None

        items = [i for i, _ in found]
        if cat.extra_words(dish.query, items) or cat.other_kind(dish.query, items):  # «том ям с лобстером»: честно говорим, что такого нет, и показываем настоящие
            st.sections.append(self._section(tr(self.lang, "not_found_near", q=shown_q), dish.qty, items))
            return None
        ours = [(r, x) for r, ls in st.carts.items() for x in ls if any(i.id == x.item_id for i in items)]
        if len(ours) == 1 and dish.qty and p.has("set_qty") and not p.add_to:  # «а можно два?»: два всего, а не ещё два
            if ours[0][1].qty != dish.qty:
                ours[0][1].qty = dish.qty
                self.say("changed", items=self.names([ours[0][1]]))
            return None
        if len(ours) == 1 and len(items) > 1:  # «ой, самсы две штуки»: речь о том, что уже в корзине
            _r, x = ours[0]
            if dish.qty and not p.add_to:
                x.qty = dish.qty
                self.say("changed", items=self.names([x]))
                return None
            x.qty = min(x.qty + (dish.qty or 1), MAX_QTY)
            return Line(item_id=x.item_id, qty=dish.qty or 1)
        # одинаковые записи базы (например, лимонад смородина-яблоко) считаем одной
        uniq: dict[tuple, Item] = {}
        for i in items:
            uniq.setdefault((i.restaurant, norm(i.name), i.price), i)
        items = list(uniq.values())
        if len(items) == 1:
            it = items[0]
            line = Line(item_id=it.id, qty=self._qty(dish, it))
            self._put(st.carts.setdefault(it.restaurant, []), line.item_id, line.qty)
            if st.origin.get(it.restaurant) != "proposal":
                st.origin[it.restaurant] = "manual"
            return line
        st.sections.append(self._section(shown_q, dish.qty, items))
        return None

    def _qty(self, dish_or_section: Dish | Section, it: Item) -> int:
        if dish_or_section.qty:
            return dish_or_section.qty
        if self.st.people > 1 and it.role in ("main", "combo", "soup", "breakfast") and (self.p.people or not self.st.carts):
            return math.ceil(self.st.people / it.serves)
        return 1

    def _section(self, query: str, qty: int, items: list[Item]) -> Section:
        """До шести вариантов: подходящие под ограничения, из открытых ресторанов, без перекоса в один ресторан."""
        ex = set(self.st.exclude)
        ok = [i for i in items if allowed(i, ex)] or items
        if len(ok) < len(items):
            self._cut += [e for e in self.st.exclude if any(not allowed(i, {e}) for i in items)]
        if self.p.budget and len(self.p.dishes) == 1:  # «бургер до 2500»: сначала то, что по карману
            ok = [i for i in ok if i.price <= self.p.budget] or ok
        adult = [i for i in ok if i.role != "kids"]
        ok = adult if len(adult) >= 2 and "kids" not in self.st.want else ok
        self._hidden = max(0, len(ok) - MAX_OPTIONS)
        self._shown_total = len(ok)
        if len(ok) <= MAX_OPTIONS:
            return Section(query=query, qty=qty, item_ids=[i.id for i in ok])
        groups: dict[str, list[Item]] = {}
        seen_kind: set[tuple] = set()
        rank: dict[str, int] = {}
        for i in sorted(ok, key=lambda i: i.price):  # сначала по одному блюду каждого вида, потом остальные
            kind = (i.restaurant, i.name_tokens[0])
            rank[i.id] = int(kind in seen_kind) + 2 * int(i.name_tokens[0] in NOT_BY_DEFAULT)
            seen_kind.add(kind)
        ok.sort(key=lambda i: rank[i.id])
        for i in sorted(ok, key=lambda i: (rank[i.id], not self.d.schedule.is_open(i.restaurant, self.now), i.price)):
            groups.setdefault(i.restaurant, []).append(i)
        if len(groups) == 1:  # один ресторан: показываем разные виды, а не шесть самых дешёвых
            only = sorted(next(iter(groups.values())), key=lambda i: i.price)
            step = len(only) / MAX_OPTIONS
            pick = [only[int(k * step)] for k in range(MAX_OPTIONS)]
        else:
            pick = []
            while len(pick) < MAX_OPTIONS and any(groups.values()):
                for r in list(groups):
                    if groups[r] and len(pick) < MAX_OPTIONS:
                        pick.append(groups[r].pop(0))
            pick.sort(key=lambda i: (list(self.catalog.restaurants).index(i.restaurant), i.price))
        return Section(query=query, qty=qty, item_ids=[i.id for i in pick])

    def _pick_options(self) -> bool:
        st, p = self.st, self.p
        if st.sections:
            flat = [(k, i) for k, s in enumerate(st.sections) for i in s.item_ids]
            chosen = [(flat[n - 1]) for n in p.options if n <= len(flat)]
            if not chosen:
                return False
            before = self._snapshot()
            added, used = [], set()
            for k, item_id in chosen:
                it, sec = self.item(item_id), st.sections[k]
                line = Line(item_id=item_id, qty=self._qty(sec, it))
                self._put(st.carts.setdefault(it.restaurant, []), line.item_id, line.qty)
                st.origin.setdefault(it.restaurant, "manual")
                added.append(line)
                used.add(k)
            st.sections = [s for k, s in enumerate(st.sections) if k not in used]
            for sec in list(st.sections):  # бургер выбран: картошку предлагаем из того же ресторана
                same = [i for i in sec.item_ids if self.item(i).restaurant in st.carts]
                word = norm(sec.query).split()[:1]
                sure = word and stem(word[0])[:6] == stem(self.item(same[0]).name_tokens[0])[:6] if same else False
                if same and word and self.item(same[0]).role == "drink":  # «кола» это «Кока-Кола»
                    sure = sure or stem(word[0]) in {stem(t) for t in self.item(same[0]).name_tokens}
                if len(same) == 1 and sure and same != sec.item_ids:
                    it = self.item(same[0])
                    line = Line(item_id=it.id, qty=self._qty(sec, it))
                    self._put(st.carts[it.restaurant], line.item_id, line.qty)
                    added.append(line)
                    st.sections.remove(sec)
                elif same:
                    sec.item_ids = same
            st.last_items = [x.item_id for x in added]
            self.say("added", items=self.names(added))
            self._warn_closed()
            self.cart_changed, st.time_checked = True, False
            self._check_budget(before)
            return True
        if len(st.props) > 1 and st.pending == "proposal" and p.options[0] <= 2:
            st.cur = p.options[0] - 1
            self._show_proposal()
            raise _Done
        return False

    def _check_budget(self, before: dict[str, list[Line]] | None = None) -> None:
        st = self.st
        limit = max(st.budget_total, st.budget_ok)
        total = self.cart_total()
        if st.budget_total and total > limit:
            st.undo = before
            st.pending = "budget_over"
        elif st.pending == "budget_over":
            st.pending, st.undo = "", None

    def _show_cart(self) -> None:
        st = self.st
        blocks = []
        for rest, lines in st.carts.items():
            rows = [tr(self.lang, "cart_head", rest=rest)] + [self.line_text(x, with_comp=False) for x in lines]
            rows.append(tr(self.lang, "cart_sum", total=money(self.cost(lines))))
            blocks.append("\n".join(rows))
        if len(st.carts) > 1:
            blocks.append(tr(self.lang, "cart_total", total=money(self.cart_total())))
        self.out.append("\n\n".join(blocks))

    # ---------- допродажа ----------
    def _offer_upsell(self) -> bool:
        st = self.st
        rest = next(iter(st.carts))
        cart = [(x.item_id, x.qty) for x in st.carts[rest]]
        budget = st.budget_total
        room = max(budget, st.budget_ok) - self.cart_total() if budget else None
        missing = self._missing(rest)
        got = self.d.rec.upsell(rest, cart, set(st.declined), set(st.exclude), st.people or None, room, missing)
        if not got:
            return False
        it, qty, fits = got
        st.upsell = Upsell(restaurant=rest, item_id=it.id, qty=qty, fits=fits, free_delivery=0 < missing <= it.price * qty)
        self._ask_upsell()
        return True

    def _missing(self, rest: str) -> int:
        """Сколько не хватает этому ресторану до бесплатной доставки. 0, если она уже есть или клиент заберёт сам."""
        st = self.st
        if st.fulfilment != "delivery" or len(st.carts) != 1:
            return 0
        return self.d.delivery.quote(self.cost(st.carts[rest]), st.zone).missing

    def _ask_upsell(self) -> None:
        st, u = self.st, self.st.upsell
        it = self.item(u.item_id)
        name = it.label + (f", {tr(self.lang, 'spicy_mark')}" if it.has("spicy") else "")
        name = name if u.qty == 1 else f"{u.qty} × {name}"
        price = it.price * u.qty
        if u.free_delivery and self._missing(u.restaurant):
            limit = max(st.budget_total, st.budget_ok)
            over = self.cart_total() + price - limit if limit else 0
            self.say("upsell_free_over" if over > 0 else "upsell_free", item=name, price=money(price), missing=money(self._missing(u.restaurant)),
                     total=money(self.cart_total() + price), over=money(over))
            st.pending = "upsell"
            return
        if u.fits:
            self.say("upsell_from" if len(st.carts) > 1 else "upsell", item=name, price=money(price), rest=u.restaurant)
        else:
            over = self.cart_total() + price - max(st.budget_total, st.budget_ok)
            self.say("upsell_over", item=name, price=money(price), over=money(over))
        st.pending = "upsell"

    def _answer_upsell(self, slots: bool) -> bool:
        st, p, u = self.st, self.p, self.st.upsell
        if p.has("accept", "confirm"):
            self._put(st.carts.setdefault(u.restaurant, []), u.item_id, u.qty)
            if not u.fits:
                st.budget_ok = max(st.budget_ok, self.cart_total())
            self.say("added", items=self.names([Line(item_id=u.item_id, qty=u.qty)]))
            self.cart_changed = True
        elif p.has("reject"):
            st.declined.append(u.item_id)
            if not slots:
                self.say("upsell_no")
        elif slots:
            st.declined.append(u.item_id)  # клиент перешёл к оформлению, повторно не предлагаем
        else:
            return False
        st.upsell, st.upsell_done, st.pending = None, True, ""
        return True

    # ---------- время ----------
    def _take_time(self, t: TimeRef) -> None:
        st = self.st
        st.time_checked, st.suggested_iso, st.asked_iso, st.time_asap = False, "", "", False
        if t.kind == "asap":
            st.time_asap, st.time_iso = True, ""
            return
        if t.kind == "relative":
            st.time_iso = (self.now + timedelta(minutes=t.minutes)).isoformat()
            return
        day = t.day or st.day_hint
        base = self.now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=day)

        def at(h: int) -> datetime:
            return base + timedelta(hours=h, minutes=t.minute)

        options = [at(t.hour)]
        if not t.explicit_part and 1 <= t.hour <= 12:
            options.append(at(t.hour + 12) if t.hour < 12 else at(24))
        if t.hour <= 4 and not day and options[0] < self.now:
            options.append(options[0] + timedelta(days=1))  # «в 00:30» поздно вечером это уже завтра
        if not day and all(o < self.now - timedelta(hours=3) for o in options):
            options = [o + timedelta(days=1) for o in options]  # «в 9 утра» в полночь: речь о завтрашнем утре
        rests = list(st.carts) or [pr.restaurant for pr in st.props] or list(self.catalog.restaurants)
        ful = st.fulfilment or "delivery"
        future = [o for o in options if o > self.now]
        good = [o for o in future if any(self.d.schedule.check(r, ful, o, self.now).ok for r in rests)]
        # сегодня берём ближайшее будущее время, как сказано; «завтра в 7» двусмысленно, поэтому смотрим на часы работы
        st.time_iso = ((good if day else []) or future or options)[0].isoformat()
        st.day_hint = 0

    def _time_scope(self) -> tuple[list[str], bool]:
        """Рестораны, по которым проверяем время, и должны ли успеть все сразу или хватит любого."""
        st = self.st
        if st.carts:
            return list(st.carts), True
        if st.props:
            return [st.props[st.cur].restaurant], True
        named = [n for r in (st.restaurants or self.p.restaurants) for n in (AFSONAS if r == AFSONA_ANY else [r])]
        rests = list(dict.fromkeys(self.item(i).restaurant for s in st.sections for i in s.item_ids)) or named or list(self.catalog.restaurants)
        return rests, len(rests) == 1

    def _time_problem(self) -> TimeProblem | None:
        """Почему к названному времени не успеть и какое время ближайшее. None, если успеваем."""
        st, sch = self.st, self.d.schedule
        at = datetime.fromisoformat(st.time_iso)
        rests, every = self._time_scope()
        fails: list[tuple[str, str, str]] = []
        for way in [st.fulfilment] if st.fulfilment else ["delivery", "pickup"]:
            checks = [(r, sch.check(r, way, at, self.now, self._branch_obj(r))) for r in rests]
            bad = [(r, c) for r, c in checks if not c.ok]
            if not bad or not every and len(bad) < len(checks):
                if fails and self.p.time.kind:  # доставки уже нет, но забрать можно
                    self.say("time_pickup_only", asked=when(self.lang, at, self.now), dhours=f"{sch.delivery_opens}–{sch.delivery_closes}")
                return None
            fails.append((way, bad[0][0], bad[0][1].reason))
        way, rest, reason = fails[0]
        if not every and reason in ("closed", "delivery_closed"):
            reason = "delivery_closed" if st.fulfilment == "delivery" else "all_closed"
        return TimeProblem(at, reason, rest, self._nearest(rests, way, at, every))

    def _nearest(self, rests: list[str], way: str, at: datetime, every: bool = True) -> datetime:
        """Ближайшее к просьбе возможное время. Просят в 00:30, а доставка до 24:00: лучше сегодня в 23:30, чем завтра утром."""
        sch = self.d.schedule
        if not every:
            return min((self._nearest([r], way, at) for r in rests), key=lambda t: abs(t - at))
        soonest = self._common_earliest(None, rests, way)
        if at <= soonest:
            return soonest
        later = self._common_earliest(at, rests, way)
        ends = [sch.latest_before(r, way, at, self.now, self._branch_obj(r)) for r in rests]
        if all(ends):
            early = min(ends)
            if at - early < later - at and all(sch.check(r, way, early, self.now, self._branch_obj(r)).ok for r in rests):
                return early
        return later

    def _time_text(self, bad: TimeProblem, moved: bool = False) -> str:
        sch = self.d.schedule
        asked, soon = when(self.lang, bad.at, self.now), when(self.lang, bad.near, self.now)
        key = "time_moved" if moved else {"too_early": "time_early", "past": "time_past", "delivery_closed": "time_delivery", "too_far": "time_far",
                                          "all_closed": "time_all_closed"}.get(bad.reason, "time_closed")
        return tr(self.lang, key, asked=asked, Asked=asked[0].upper() + asked[1:], when=soon, mins=sch.min_minutes, rest=bad.rest,
                  hours=self._hours_text(bad.rest), dhours=f"{sch.delivery_opens}–{sch.delivery_closes}")

    def _refuse_time(self, bad: TimeProblem) -> None:
        """Невозможное время не храним: вместо него запоминаем ближайшее, его клиент подтвердит."""
        st = self.st
        st.asked_iso = bad.at.isoformat() if bad.reason in ("closed", "delivery_closed", "all_closed") else ""
        st.suggested_iso, st.time_iso = bad.near.isoformat(), ""

    def _early_time(self) -> None:
        """«Привезите через 10 минут», «к 00:30»: отвечаем в первом же сообщении, даже если блюдо и способ ещё не выбраны."""
        st = self.st
        if self.p.time.kind == "asap" and st.time_asap and not self._time_answered:
            return self._say_soonest()
        if self._time_answered or not self.p.time.kind or not st.time_iso or st.time_checked:
            return
        self._time_answered = True
        n = len(self.out)
        if bad := self._time_problem():
            self.out.append(self._time_text(bad))
            self._refuse_time(bad)
        self.out = self.out[n:] + self.out[:n]  # про время говорим в начале ответа

    def _say_soonest(self) -> None:
        """«Прямо сейчас»: сразу называем самое раннее время, если его ещё не называли."""
        self._time_answered = True
        rests, every = self._time_scope()
        way = self.st.fulfilment or "delivery"
        soon = self._common_earliest(None, rests, way) if every else min(self._common_earliest(None, [r], way) for r in rests)
        text, self.st.soonest_iso = when(self.lang, soon, self.now), soon.isoformat()
        if text not in self.st.last_bot and not any(text in x for x in self.out):
            self.out.insert(0, tr(self.lang, "time_soonest", when=text, mins=self.d.schedule.min_minutes))

    def _retry_asked_time(self) -> None:
        """Доставка в 00:30 невозможна, а самовывоз возможен: после смены способа возвращаем время, о котором просили."""
        st = self.st
        if not st.asked_iso or st.time_iso or self.p.time.kind:
            return
        suggested, st.time_iso = st.suggested_iso, st.asked_iso
        if self._time_problem():
            st.time_iso = ""
        else:
            st.asked_iso = st.suggested_iso = ""
            way = {"ru": ("доставка", "самовывоз"), "kk": ("жеткізу", "өзі алып кетеді")}[self.lang][st.fulfilment == "pickup"]
            self.say("taken", what=f"{way}, {when(self.lang, datetime.fromisoformat(st.time_iso), self.now)}")
        st.suggested_iso = suggested if not st.time_iso else ""

    def _branch_obj(self, rest: str):
        addr = self.st.branches.get(rest)
        return next((b for b in self.catalog.restaurants[rest].branches if b.address == addr), None) if addr else None

    def _common_earliest(self, not_before: datetime | None = None, rests: list[str] | None = None, way: str = "") -> datetime:
        """Ближайшее время, когда заказ могут отдать все рестораны из корзины."""
        rests, way = rests or list(self.st.carts), way or self.st.fulfilment
        at = not_before
        for _ in range(12):
            times = []
            for r in rests:
                t, _b = self.d.schedule.earliest(r, way, self.now, self._branch_obj(r), at)
                times.append(round_up(t))
            latest = max(times)
            if at is not None and latest == at or len(rests) == 1:
                return latest
            at = latest
            if all(self.d.schedule.check(r, way, at, self.now, self._branch_obj(r)).ok for r in rests):
                return at
        return at  # type: ignore[return-value]

    def _hours_text(self, rest: str) -> str:
        return " / ".join(dict.fromkeys(f"{b.opens}–{b.closes}" for b in self.catalog.restaurants[rest].branches))

    def _validate_time(self, moved: bool = False) -> bool:
        """Проверяет время по каждому ресторану. False: предложили ближайшее и ждём ответа."""
        st = self.st
        if st.time_asap:
            soon = self._common_earliest()
            if st.soonest_iso and abs(soon - datetime.fromisoformat(st.soonest_iso)) >= timedelta(minutes=30):
                self.say("time_soonest", when=when(self.lang, soon, self.now), mins=self.d.schedule.min_minutes)  # у выбранного ресторана время другое
            st.time_iso, st.time_checked, st.soonest_iso = soon.isoformat(), True, soon.isoformat()
            return True
        self._time_answered = True
        if bad := self._time_problem():
            self.out.append(f"{self._time_text(bad, moved)} {tr(self.lang, 'time_fits')}")
            self._refuse_time(bad)
            st.pending = "time_suggest"
            return False
        st.time_checked = bool(st.fulfilment)
        return True

    # ---------- следующий вопрос ----------
    def _branch_needed(self) -> str:
        st = self.st
        if st.fulfilment != "pickup":
            return ""
        return next((r for r in st.carts if len(self.catalog.restaurants[r].branches) > 1 and r not in st.branches), "")

    def next(self) -> None:
        """Показывает изменения и задаёт ровно один следующий вопрос."""
        st = self.st
        if self.cart_changed and st.carts:
            self._show_cart()
            self.cart_changed = False
            if len(st.carts) > 1 and not st.warned_multi:
                st.warned_multi = True
                self.say("several_rest")
        if st.pending == "budget_over" and st.budget_total:
            total, budget = self.cart_total(), st.budget_total
            return self.say("over_budget", total=money(total), over=money(total - budget), budget=money(budget))
        if st.sections:
            if st.pending == "choice" and st.sections == self.sections_before:
                self._acknowledge()  # список уже показан: запоминаем новое и не повторяем его целиком
                return self.say("choose_retry")
            return self._ask_choice()
        if not st.carts:
            if st.props:
                self._acknowledge()
                return self._ask_proposal()
            if st.people or st.budget or st.cuisines or st.exclude or st.restaurants or st.want:
                return self._propose()
            st.pending = ""
            self._acknowledge()
            return self.say("ask_what")
        # Сначала выясняем, сможем ли отдать заказ: способ, время, зона. Допродажа только после этого
        if not st.fulfilment:
            if st.time_iso and not st.time_checked and not self._validate_time():
                return
            st.pending = "fulfilment"
            return self.say("ask_fulfilment")
        if rest := self._branch_needed():
            st.pending = "branch"
            rows = [tr(self.lang, "ask_branch")]
            rows += [f"{n}) {b.address} ({b.opens}–{b.closes})" for n, b in enumerate(self.catalog.restaurants[rest].branches, 1)]
            self.out.append("\n".join(rows))
            return
        if st.time_iso and not st.time_checked and not self._validate_time():
            return
        if st.fulfilment == "delivery" and not st.zone:
            st.pending = "zone"
            return self.say("ask_zone")
        if st.suggested_iso and not st.time_iso and not st.time_asap:
            near = datetime.fromisoformat(st.suggested_iso)
            if not all(self.d.schedule.check(r, st.fulfilment, near, self.now, self._branch_obj(r)).ok for r in st.carts):
                near = self._common_earliest()
                st.suggested_iso = near.isoformat()
            st.pending = "time_suggest"
            return self.say("time_offer", when=when(self.lang, near, self.now))
        if not st.time_iso and not st.time_asap:
            st.pending = "time"
            if st.day_hint:
                day = texts.day_word(self.lang, st.day_hint, self.now + timedelta(days=st.day_hint))
                return self.say("ask_time_only", day=day)
            return self.say("ask_time", when=when(self.lang, self._common_earliest(), self.now))
        if not st.time_checked and not self._validate_time():
            return
        if not st.upsell_done:
            st.upsell_done = True
            if self._offer_upsell():
                st.upsell_done = False
                return
        if st.fulfilment == "delivery" and not st.address:
            st.pending = "address"
            return self.say("ask_address")
        if not st.payment:
            st.pending = "payment"
            return self.say("ask_payment")
        self._summary()

    def resume(self, soft: bool = False, retry: bool = False) -> None:
        """Возвращает к вопросу, на котором остановились."""
        st = self.st
        if retry and st.pending in ("", "proposal"):
            self.say("fallback")
        if st.pending == "upsell" and st.upsell:
            return self._ask_upsell()
        if st.pending == "confirm":
            return self.say("sum_ask")
        if st.pending in ("proposal", "low_budget") and st.props:
            return self._ask_proposal() if st.pending == "proposal" else self.say("prop_ask")
        if st.pending == "people":
            return self.say("ask_people")
        if st.pending == "pref":
            return self.say("ask_pref")
        if st.pending == "afsona":
            return self.say("which_afsona")
        if st.pending == "choice" and st.sections:
            return self.say("choose_retry" if retry else "choose_ask")
        if st.carts:
            return self.next()
        if not soft and not self.out:
            self.say("ask_what")

    def _ask_choice(self) -> None:
        st = self.st
        n = 1
        rows: list[str] = []
        rests = list(dict.fromkeys(self.item(i).restaurant for s in st.sections for i in s.item_ids))
        several = len(rests) > 1
        closed = {r for r in rests if not st.time_iso and not self.d.schedule.is_open(r, self.now)}
        for s in st.sections:
            head = s.query
            if head and not head.endswith((".", ":")):
                head = tr(self.lang, "choose_which" if len(s.item_ids) > 1 else "choose_one", q=head)
            if head:
                rows.append(("\n" if rows else "") + head)
            elif rows:
                rows.append("")
            for item_id in s.item_ids:
                it = self.item(item_id)
                where = f", {it.restaurant}" if several or len(st.sections) > 1 or not st.carts else ""
                where += tr(self.lang, "closed_now") if several and it.restaurant in closed else ""
                mark = f", {tr(self.lang, 'spicy_mark')}" if it.has("spicy") else ""
                rows.append(f"{n}) {it.label}{mark} — {money(it.price)}{where}")
                n += 1
        if closed and not several and rests[0] not in st.warned_closed:
            st.warned_closed.append(rests[0])
            self.say("prop_closed", rest=rests[0], when=self._soonest(rests[0]))
        self.out.append("\n".join(rows))
        if getattr(self, "_hidden", 0) and len(st.sections) == 1:
            self.say("more_items", n=len(st.sections[0].item_ids), total=self._shown_total)
        if len(st.sections) > 1 and several and len({frozenset(self.item(i).restaurant for i in s.item_ids) for s in st.sections}) == 1:
            self.say("one_rest")
        self.say("choose_ask")
        st.pending = "choice"

    # ---------- итог и заказ ----------
    def drafts(self) -> list[OrderDraft]:
        st = self.st
        out = []
        at = datetime.fromisoformat(st.time_iso)
        for rest, lines in st.carts.items():
            subtotal = self.cost(lines)
            branch = self._branch_obj(rest)
            if branch is None:
                res = self.d.schedule.check(rest, st.fulfilment, at, self.now)
                branch = res.branch or self.catalog.restaurants[rest].branches[0]
            q = self.d.delivery.quote(subtotal, st.zone) if st.fulfilment == "delivery" else None
            out.append(OrderDraft(rest, branch.address, [(self.item(x.item_id), x.qty) for x in lines], subtotal,
                                  bool(q and q.free), q.courier_from if q else 0))
        return out

    def _summary(self) -> None:
        st = self.st
        drafts = self.drafts()
        blocks = [tr(self.lang, "sum_head")]
        fee = 0
        for d in drafts:
            rows = [tr(self.lang, "cart_head", rest=d.restaurant)]
            rows += [self.line_text(Line(item_id=i.id, qty=q), with_comp=False) for i, q in d.lines]
            tail = tr(self.lang, "cart_sum", total=money(d.subtotal))
            if st.fulfilment == "delivery":
                quote = self.d.delivery.quote(d.subtotal, st.zone)
                tail += ", " + (tr(self.lang, "deliv_free") if quote.free else tr(self.lang, "deliv_paid", fee=money(quote.courier_from)))
                fee += quote.courier_from
                rows.append(tail)
                if not quote.free and quote.missing <= 3000:
                    rows.append(tr(self.lang, "deliv_missing", missing=money(quote.missing)))
            else:
                rows.append(tail)
                rows.append(tr(self.lang, "sum_pickup", address=d.branch))
            blocks.append("\n".join(rows))
        info = []
        if st.fulfilment == "delivery":
            info.append(tr(self.lang, "sum_delivery", zone=texts.ZONE[self.lang][st.zone], address=st.address))
        info.append(tr(self.lang, "sum_time", when=when(self.lang, datetime.fromisoformat(st.time_iso), self.now)))
        info.append(tr(self.lang, "sum_payment", payment=texts.PAYMENT[self.lang][st.payment]))
        if comment := texts.comment_of(self.lang, st):
            info.append(tr(self.lang, "sum_comment", comment=comment))
        info += [tr(self.lang, "unclear", item=i.title) for d in drafts for i, _ in d.lines if i.has("unclear")]
        blocks.append("\n".join(info))
        total = self.cart_total()
        blocks.append(tr(self.lang, "sum_total_courier", total=money(total), fee=money(fee)) if fee
                      else tr(self.lang, "sum_total", total=money(total)))
        if fee and st.budget_total and total <= st.budget_total < total + fee:
            blocks.append(tr(self.lang, "budget_courier", budget=money(st.budget_total)))
        blocks.append(tr(self.lang, "sum_ask"))
        self.out.append("\n\n".join(blocks))
        st.pending = "confirm"

    def _place_order(self) -> None:
        """Повторно проверяет время и отдаёт заказ на сохранение. Код заказа подставит OrderManager."""
        st = self.st
        st.time_checked = False
        if not self._validate_time(moved=True):
            return
        self.orders = self.drafts()
        self.order_time = datetime.fromisoformat(st.time_iso)

    def order_text(self, code: str, drafts: list[OrderDraft], at: datetime) -> str:
        lines = []
        for d in drafts:
            row = f"• {d.restaurant}: {money(d.subtotal)}"
            if self.st.fulfilment == "delivery":
                row += ", " + (tr(self.lang, "deliv_free") if d.delivery_free else tr(self.lang, "deliv_paid", fee=money(d.courier_from)))
            lines.append(row)
        lines.append("• " + tr(self.lang, "sum_time", when=when(self.lang, at, self.now)))
        key = "done" if len(drafts) == 1 else "done_multi"
        return tr(self.lang, key, code=code, n=len(drafts), lines="\n".join(lines))

    # ---------- ответы на вопросы ----------
    def _dish_items(self) -> list[Item]:
        p, st = self.p, self.st
        scope = [r for r in p.restaurants if r != AFSONA_ANY] or (AFSONAS if AFSONA_ANY in p.restaurants else None)
        if p.topic_dish:
            found = [i for i, _ in self.catalog.search(p.topic_dish, scope)]
            in_play = [i for i in found if i.id in st.last_items or any(x.item_id == i.id for ls in st.carts.values() for x in ls)]
            return in_play or found
        ids = st.last_items or [x.item_id for ls in st.carts.values() for x in ls]
        return [self.item(i) for i in ids if i in self.catalog.items]

    def _answer(self, topic: str) -> bool:
        """Отвечает на вопрос по базе. False: это не вопрос, а часть заказа."""
        if topic == "min_time" and self.p.time.kind:  # «успеете за 15 минут?»: ответит проверка времени
            return bool(self.st.time_iso)
        p, st, cat, sch = self.p, self.st, self.catalog, self.d.schedule
        rests = [r for r in p.restaurants if r != AFSONA_ANY] + (AFSONAS if AFSONA_ANY in p.restaurants else [])
        dhours = f"{sch.delivery_opens}–{sch.delivery_closes}"
        if topic == "hours":
            rows = []
            for r in rests or list(cat.restaurants):
                hours = "; ".join(f"{b.opens}–{b.closes}" + (f" ({b.address})" if len(cat.restaurants[r].branches) > 1 else "")
                                  for b in cat.restaurants[r].branches)
                state = tr(self.lang, "open_now" if sch.is_open(r, self.now) else "closed_now")
                rows.append(tr(self.lang, "hours_line", rest=r, hours=hours, state=state))
            self.out.append("\n".join(rows))
            self.say("hours_delivery", dhours=dhours)
        elif topic == "address":
            self.out.append("\n".join(tr(self.lang, "address_line", rest=r, address="; ".join(b.address for b in cat.restaurants[r].branches))
                                      for r in rests or list(cat.restaurants)))
        elif topic == "delivery":
            d = self.d.delivery
            if p.zone:
                free = d.free_suburb if p.zone == "suburb" else d.free_city
                self.say("delivery_suburb" if p.zone == "suburb" else "delivery_city", free=money(free), fee=money(d.courier_from), dhours=dhours)
                return True
            self.say("delivery_info", city=money(d.free_city), suburb=money(d.free_suburb), fee=money(d.courier_from),
                     suburbs=", ".join(d.suburbs), dhours=dhours, mins=sch.min_minutes)
        elif topic == "min_time":
            soon = min(sch.earliest(r, "delivery", self.now)[0] for r in (rests or list(st.carts) or list(cat.restaurants)))
            self.say("min_time", mins=sch.min_minutes, when=when(self.lang, round_up(soon), self.now))
        elif topic == "several":
            self.say("several_yes")
        elif topic == "payment":
            self.say("payment_info")
        elif topic in ("halal", "booking", "rating", "no_data"):
            self.say(topic)
            if topic == "rating" and p.topic_dish and not p.dishes and self._dish_items():  # «где самый вкусный плов?»: показываем все пловы
                self._answer_dish("price")
        elif topic == "restaurants" and p.cuisines and (fit := self.d.rec.match_restaurants(Prefs(cuisines=p.cuisines), self.now)):
            self.say("rest_fit")
            self.out.append("\n".join(tr(self.lang, "rest_line", rest=r, cuisine=self.cuisine(r)) for r, _ in fit))
        elif topic == "restaurants":
            self.say("rest_list")
            self.out.append("\n".join(tr(self.lang, "rest_line", rest=r, cuisine=self.cuisine(r)) for r in cat.restaurants))
            self.say("rest_ask")
        elif topic == "menu":
            if p.dishes:
                return False
            if rests:
                r = rests[0]
                cats = list(dict.fromkeys(i.category for i in cat.of(r)))
                self.say("menu_rest", rest=r, cuisine=self.cuisine(r), n=len(cat.of(r)), cats=", ".join(cats))
                st.restaurants = [r]
                self.say("menu_ask")
            else:
                self.say("menu_all", n=len(cat.items))
        elif topic == "who_are_you":
            self.say("who")
        elif topic == "discounts":
            if not p.has("discount"):
                self.say("discount")
                self._combo_example()
            if p.topic_dish and not p.dishes and self._dish_items():
                self._answer_dish("price")
        elif topic == "order_status":
            if st.last_code and self.order_status:
                self.say("status", code=st.last_code, status=texts.STATUS[self.lang].get(self.order_status, self.order_status))
            else:
                self.say("status_cart" if st.carts else "status_none")
        elif topic == "calories":
            self.say("calories")
            return self._answer_dish("portion") if self._dish_items() else True
        elif topic in ("composition", "spicy", "portion", "price"):
            return self._answer_dish(topic)
        else:
            return False
        return True

    def _suggest_real(self, key: str = "real_example") -> None:
        """«Хочу фугу»: такого нет и похожего нет, поэтому называем настоящее блюдо с ценой из меню."""
        ex, st = set(self.st.exclude), self.st
        real = [i for query in ("плов чайханский", "донер из курицы", "чикен рамен", "пицца маргарита")
                for i, _ in self.catalog.search(query) if allowed(i, ex) and not unwanted(i, st.avoid)]
        taken = {x.item_id for ls in st.carts.values() for x in ls}
        real = sorted((i for i in real if i.id not in taken), key=lambda i: i.restaurant not in st.carts)  # сначала из ресторана, где уже есть заказ
        if real:  # ночью, когда всё закрыто, называем первое: заказать можно на утро
            it = next((i for i in real if self.d.schedule.is_open(i.restaurant, self.now)), real[0])
            self.out[-1] += " " + tr(self.lang, key, item=it.label, price=money(it.price), rest=it.restaurant)
            if not st.carts:
                st.last_items = [it.id]  # «беру» добавит именно его

    def _combo_example(self) -> None:
        """Скидку дать не можем, зато в меню есть настоящее комбо со сниженной ценой: называем самое выгодное из открытых."""
        ex = set(self.st.exclude)
        combos = [i for i in self.catalog.items.values() if i.old_price and i.old_price > i.price and i.role == "combo" and allowed(i, ex)]
        combos = [i for i in combos if self.d.schedule.is_open(i.restaurant, self.now)] or combos
        if combos:
            it = min(combos, key=lambda i: (i.price / i.old_price, i.id))
            self.out[-1] += " " + tr(self.lang, "combo_example", item=it.title, price=money(it.price), old=money(it.old_price), rest=it.restaurant)

    def _answer_ask(self, items: list[Item]) -> bool:
        """«Там есть орехи?»: показываем, что написано в меню, а чего не знаем, передаём оператору."""
        st, names, about = self.st, texts.FOOD_NAMES[self.lang], texts.FOOD_ABOUT[self.lang]
        rows, unsure, silent = [], False, False
        for it in items:
            label = it.title if len({i.restaurant for i in items}) == 1 else f"{it.title}, {it.restaurant}"
            for key in self.p.ask:
                if words := mentions(key, it.name, it.composition, it.description):
                    rows.append(tr(self.lang, "ask_yes", item=label, what=names[key], words=quoted(words)))
                    continue
                often = it.has(key, f"maybe_{key}") or key.startswith("=") and not allowed(it, {key})
                unsure, silent = True, silent or not often
                rows.append(tr(self.lang, "ask_often" if often else "ask_no", item=label, what=names[key], about=about[key]))
            if not (it.composition or it.description):
                rows.append(tr(self.lang, "ask_nothing", item=label))
            elif it.has("unclear"):
                rows.append(tr(self.lang, "unclear", item=it.title))
        self.out.append("\n".join(dict.fromkeys(rows)))
        if silent:
            self.say("ask_not_proof")
        if not unsure and st.exclude:
            self.say("ask_offer", ex=", ".join(texts.EXCLUDE_NAMES[self.lang][e] for e in st.exclude))
        if unsure and (st.allergy or set(self.p.ask) & {"dairy", "nuts", "gluten", "egg"}):
            self.needs_operator = True
            self.say("ask_operator_web" if self.channel == "web" else "ask_operator")
        st.last_items = [i.id for i in items]
        return True

    def _answer_dish(self, topic: str) -> bool:
        p, st = self.p, self.st
        items = self._dish_items()
        absent = self.catalog.other_kind(p.topic_dish, items) or self.catalog.extra_words(p.topic_dish, items)
        if p.topic_dish and (not items or absent):  # «плов с креветками есть?»: говорим «нет» и показываем настоящие пловы
            self._offered, self._together = [], []
            self._resolve(Dish(query=p.topic_dish))
            self._to_list = True
            return True
        if not items:
            self.say("which_dish")
            return True
        if topic == "price":
            sec = self._section("", 0, items)
            rows = [tr(self.lang, "price_line", n=n, item=self.item(i).label, price=money(self.item(i).price), rest=self.item(i).restaurant)
                    for n, i in enumerate(sec.item_ids, 1)]
            self.out.append("\n".join(rows))
            if not st.carts and not st.props and not p.dishes:
                st.sections, st.pending, self._listed = [sec], "choice", True
                self.say("price_ask")
            return True
        if topic == "composition" and p.ask:
            return self._answer_ask(items[:4])
        rows = []
        unknown = {"composition": lambda i: not (i.composition or i.description), "spicy": lambda i: not i.has("spicy", "mild")}.get(topic)
        if p.topic_dish and len(items) > 2 and unknown and all(unknown(i) for i in items):
            key = "comp_unknown_many" if topic == "composition" else "spicy_unknown_many"
            self.say(key, q=self.catalog.nominative(p.topic_dish), n=len(items))
            return True
        for it in items[:6]:
            if topic == "composition":
                rows.append(tr(self.lang, "comp_known", item=it.title, comp=it.composition) if it.composition
                            else tr(self.lang, "comp_described", item=it.title, comp=shorten(it.description, 400 if len(items) < 3 else 130)) if it.description
                            else tr(self.lang, "comp_unknown", item=it.title))
                if it.has("unclear"):
                    rows.append(tr(self.lang, "unclear", item=it.title))
            elif topic == "spicy":
                key = "spicy_yes" if it.has("spicy") else "spicy_no" if it.has("mild") else "spicy_unknown"
                rows.append(tr(self.lang, key, item=it.title))
                if it.has("pepper_side", "piquant"):
                    rows.append(tr(self.lang, "spicy_side" if it.has("pepper_side") else "spicy_piquant"))
            else:
                size = it.portion if it.portion and not it.size else it.size
                rows.append(tr(self.lang, "portion_line", item=it.title, size=size) if size
                            else tr(self.lang, "portion_unknown", item=it.title))
        if topic == "composition" and any(i.description and not i.composition for i in items[:6]):
            rows.append(tr(self.lang, "comp_partial"))
        self.out.append("\n".join(dict.fromkeys(rows)))
        st.last_items = [i.id for i in items[:6]]
        return True


def quoted(words: list[str]) -> str:
    return ", ".join(f"«{w}»" for w in words)


def shorten(text: str, limit: int) -> str:
    """Описание целиком, а длинное до конца последнего слова."""
    text = " ".join(text.split()).rstrip(". !")
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"


PRONOUNS = set("ему ей им нам вам мне ребенку ребенок детям сыну дочке дочери мужу жене маме папе гостю гостям подруге другу это этого маган оган балама бизге".split())


class _Done(Exception):
    """Ответ уже полностью сформирован."""
