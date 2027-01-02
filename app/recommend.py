"""Подбор ресторанов и наборов. Никакого AI: только меню, цены и арифметика."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import combinations

from .menu import Catalog, Item
from .schedule import Schedule
from .tagging import mentions, related
from .text import norm, stem

MEAL_ROLES = ("main", "soup")
PROTEINS = ("chicken", "beef", "lamb", "horse", "fish", "seafood")
# Ключевые слова из поля cuisine: ресторан специализируется на этой кухне
CUISINE_TEXT = {
    "asian": ("паназиат",), "japanese": ("паназиат",), "kazakh": ("казах",), "uzbek": ("восточная",),
    "turkish": ("турецк",), "fastfood": ("фастфуд",), "european": ("европейск",), "coffee": ("кофейня",),
    "bakery": ("пекарня", "кофейня"),
}
# Не предлагаем сами: специфичные, детские или слишком дорогие позиции. По прямому запросу они доступны.
NOT_BY_DEFAULT = ("кумыс", "кымыз", "шубат", "коже", "ред", "милкшейк", "коктейль", "смузи", "фреш", "осетрины", "карын",
                  "бужы", "жилик", "эспрессо", "бамбл", "мини", "маленькая")


# Визитные карточки кухни: при прочих равных предлагаем их
ICONIC = {"kazakh": ("бешбармак", "куырдак"), "uzbek": ("плов", "лагман"), "turkish": ("донер", "кебаб", "дурум"),
          "asian": ("воккер", "рамен", "вок"), "japanese": ("филадельфия",)}


@dataclass
class Prefs:
    people: int | None = None
    budget: int | None = None
    cuisines: list[str] = field(default_factory=list)
    restaurants: list[str] = field(default_factory=list)
    exclude: set[str] = field(default_factory=set)
    avoid: list[str] = field(default_factory=list)
    want: set[str] = field(default_factory=set)
    part_n: int = 0  # «трое не едят мясо»: для стольких гостей подбираем отдельно
    part_exclude: set[str] = field(default_factory=set)


@dataclass
class Proposal:
    restaurant: str
    lines: list[tuple[str, int]]
    total: int
    people: int
    score: float
    combo: bool = False

    @property
    def signature(self) -> str:
        return self.restaurant + ":" + ",".join(f"{i}x{q}" for i, q in sorted(self.lines))


def allowed(item: Item, exclude: set[str]) -> bool:
    """Осторожный фильтр: убираем и явное, и вероятное. Неизвестное остаётся, о нём бот предупреждает."""
    for ex in exclude:
        if ex.startswith("="):
            whole = (item.name, item.composition, item.description, item.inside)
            if mentions(ex, *whole) or related(ex, *whole):
                return False
        elif ex == "meat":
            if item.role in ("main", "soup", "combo", "snack", "breakfast", "salad", "pastry", "kids") and not item.has("veg"):
                return False
            if item.has("maybe_meat", *PROTEINS):
                return False
        elif item.has(ex, f"maybe_{ex}"):
            return False
        elif ex in ("chicken", "beef", "lamb", "horse") and item.has("unknown_meat"):
            return False
    return True


# Хлеб предлагаем к супу и мясу, но не к рамену, роллам и блюдам, где он уже есть
BREAD_WITH = re.compile(r"кебаб|шашлык|чопшиш|плов|лагман|манты|куырдак|бешбармак|пельмен|жарко|казан|стейк|котлет")
HAS_BREAD = re.compile(r"лепеш|хлеб|багет|чиабат|тост|гренк|донер|дурум|бургер|сэндвич|пиде|пицц|хачапур|самса|чебурек|баурсак|симит|ролл")
RICE = re.compile(r"плов|\bрис|\bвок|wok|лапша|рамен")
COFFEE = {"капучино", "американо", "латте", "кофе"}
FREE_DELIVERY_ROLES = ("drink", "dessert", "salad", "side", "snack", "pastry", "bread")
FREE_DELIVERY_NEAR = 2500  # если не хватает больше, не предлагаем добирать до бесплатной доставки
FREE_DELIVERY_EXTRA = 1500  # насколько дороже нехватки может быть позиция, которую предлагаем ради бесплатной доставки


def unwanted(item: Item, avoid: list[str]) -> bool:
    """«Плов не хочу»: ни отдельным блюдом, ни внутри набора."""
    if not avoid:
        return False
    have = {stem(t) for t in norm(f"{item.name} {item.composition or ''}").split()}
    return any((want := {stem(t) for t in norm(dish).split()}) and want <= have for dish in avoid)


class Recommender:
    def __init__(self, catalog: Catalog, schedule: Schedule):
        self.catalog = catalog
        self.schedule = schedule

    # ---------- рестораны ----------
    def match_restaurants(self, prefs: Prefs, now: datetime) -> list[tuple[str, float]]:
        """Рестораны, подходящие под запрос, с весом от 0 до 1."""
        out: list[tuple[str, float]] = []
        for name, info in self.catalog.restaurants.items():
            if prefs.restaurants and name not in prefs.restaurants:
                continue
            weight = 1.0
            if prefs.cuisines:
                cuisine = info.cuisine.lower()
                text_match = any(k in cuisine for c in prefs.cuisines for k in CUISINE_TEXT.get(c, ()))
                tags = [f"c:{c}" for c in prefs.cuisines]
                n = sum(1 for i in self.catalog.of(name) if i.has(*tags) and i.role in ("main", "combo", "soup", "breakfast", "dessert", "drink", "pastry"))
                if not text_match and n < 4:
                    continue
                if n == 0:
                    continue
                weight = 1.0 if text_match else 0.72
            if not self.schedule.is_open(name, now):
                weight *= 0.8
            out.append((name, weight))
        out.sort(key=lambda p: -p[1])
        return out

    def cuisines_of(self, restaurant: str) -> set[str]:
        """Кухни, на которых ресторан специализируется по описанию в базе."""
        text = self.catalog.restaurants[restaurant].cuisine.lower()
        return {c for c, words in CUISINE_TEXT.items() if any(w in text for w in words)}

    # ---------- наборы ----------
    def propose(self, prefs: Prefs, now: datetime, avoid: set[str] | None = None, limit: int = 2,
                per_restaurant: int = 1) -> list[Proposal]:
        """До limit лучших наборов, каждый из своего ресторана."""
        avoid = avoid or set()
        found: list[Proposal] = []
        for name, weight in self.match_restaurants(prefs, now):
            sets = [p for p in self.build_sets(name, prefs) if p.signature not in avoid]
            for p in sets[:per_restaurant]:
                p.score *= weight
                found.append(p)
        # закрытый ресторан не ставим первым, если что-то подходящее открыто
        found.sort(key=lambda p: (not self.schedule.is_open(p.restaurant, now), -p.score))
        return found[:limit]

    def _pool(self, restaurant: str, prefs: Prefs) -> list[Item]:
        items = [i for i in self.catalog.of(restaurant) if allowed(i, prefs.exclude)]
        items = [i for i in items if not unwanted(i, prefs.avoid)]
        return [i for i in items if not any(t in NOT_BY_DEFAULT for t in i.name_tokens)]

    def _mains(self, pool: list[Item], prefs: Prefs) -> list[Item]:
        cuisine_tags = [f"c:{c}" for c in prefs.cuisines if c not in ("coffee", "bakery")]
        roles: tuple[str, ...] = ("main",)
        if "breakfast" in prefs.want:
            roles = ("breakfast",)
        elif "soup" in prefs.want:
            roles = ("soup",)
        elif prefs.cuisines and set(prefs.cuisines) <= {"bakery"} or "dessert" in prefs.want:
            roles = ("dessert",)
        elif prefs.cuisines and set(prefs.cuisines) <= {"coffee"}:
            roles = ("breakfast",)
        elif "kids" in prefs.want:
            roles = ("kids",)
        mains = [i for i in pool if i.role in roles]
        if roles == ("main",):
            mains = mains + [i for i in pool if i.role == "soup" and (i.weight or 0) >= 600]
        if cuisine_tags:
            mains = [i for i in mains if i.has(*cuisine_tags)]
        protein = [p for p in PROTEINS if p in prefs.want]
        if protein:
            mains = [i for i in mains if i.has(*protein)]
        if "spicy" in prefs.want:
            spicy = [i for i in mains if i.has("spicy")]
            mains = spicy or mains
        if prefs.budget and roles == ("main",):
            each = prefs.budget / max(1, prefs.people or 1)
            if not any(i.price / i.serves <= each for i in mains):  # основное блюдо не по карману: предлагаем сытный суп
                soups = [i for i in pool if i.role == "soup" and (not cuisine_tags or i.has(*cuisine_tags))]
                mains = mains + [i for i in soups if not protein or i.has(*protein)]
        if "veg" in prefs.want:
            mains = [i for i in mains if i.has("veg") and not i.has("maybe_meat", *PROTEINS)]
        return mains

    def build_sets(self, restaurant: str, prefs: Prefs) -> list[Proposal]:
        if prefs.part_n:
            return self._split_sets(restaurant, prefs)
        people = max(1, prefs.people or 1)
        budget = prefs.budget
        pool = self._pool(restaurant, prefs)
        mains = self._mains(pool, prefs)
        out: dict[str, Proposal] = {}

        def keep(lines: dict[str, int], combo: bool) -> None:
            p = self._score(restaurant, lines, people, budget, combo, prefs)
            if p and (p.signature not in out or out[p.signature].score < p.score):
                out[p.signature] = p

        for combo_lines in self._combo_plans(pool, prefs, people, budget):
            keep(self._add_extras(combo_lines, pool, people, budget, prefs), True)
        if mains:
            for factor in (0.62, 0.5, 0.75, 0.4, 0.9):
                for variety in (3, 2, 1, 4):
                    for shift in (0, 1, 2):
                        lines = self._main_plan(mains, people, budget, factor, variety, shift)
                        if lines:
                            keep(self._add_extras(lines, pool, people, budget, prefs), False)
        return sorted(out.values(), key=lambda p: -p.score)

    def _split_sets(self, restaurant: str, prefs: Prefs) -> list[Proposal]:
        """«Нас 8, трое не едят мясо»: пятерым обычный набор, троим без мяса, всё из одного ресторана и в общем бюджете."""
        people, n = prefs.people or 1, prefs.part_n

        def share(guests: int, **kw) -> list[Proposal]:
            return self.build_sets(restaurant, replace(prefs, people=guests, budget=prefs.budget * guests // people if prefs.budget else None,
                                                       part_n=0, part_exclude=set(), **kw))

        out: list[Proposal] = []
        for a in share(people - n)[:8]:
            for b in share(n, exclude=prefs.exclude | prefs.part_exclude, cuisines=[], want=prefs.want - prefs.part_exclude)[:3]:
                lines = dict(a.lines)
                for item_id, q in b.lines:
                    lines[item_id] = lines.get(item_id, 0) + q
                out.append(Proposal(restaurant, sorted(lines.items(), key=lambda p: self._order(p[0])), a.total + b.total, people,
                                    (a.score * (people - n) + b.score * n) / people, a.combo))
        return sorted(out, key=lambda p: -p.score)

    def _combo_plans(self, pool: list[Item], prefs: Prefs, people: int, budget: int | None) -> list[dict[str, int]]:
        """Готовые наборы, которые закрывают всех гостей: один вид или пара видов."""
        if prefs.want & {"breakfast", "soup", "dessert", "kids", "veg"}:
            return []
        combos = [i for i in pool if i.role == "combo"]
        tags = [f"c:{c}" for c in prefs.cuisines]
        if tags:
            combos = [i for i in combos if i.has(*tags)]
        protein = [p for p in PROTEINS if p in prefs.want]
        if protein:
            combos = [i for i in combos if i.has(*protein)]
        if "spicy" in prefs.want:
            combos = [i for i in combos if i.has("spicy")] or combos
        # «на двоих» выгоднее двух «на одного»: такие невыгодные пары не предлагаем
        def wasteful(plan: dict[str, int]) -> bool:
            return any(q >= 2 and any(b.serves == 2 * self.catalog.get(i).serves and b.name_tokens[0] == self.catalog.get(i).name_tokens[0]
                                      and b.price < 2 * self.catalog.get(i).price for b in combos) for i, q in plan.items())

        plans: list[dict[str, int]] = []
        for c in combos:
            if c.serves <= people:
                q = math.ceil(people / c.serves)
                if q * c.serves <= people + 1:
                    plans.append({c.id: q})
        for a, b in combinations(combos, 2):
            for qa in range(1, people // a.serves + 1):
                rest = people - qa * a.serves
                if rest > 0 and rest % b.serves == 0:
                    qb = rest // b.serves
                    if max(qa, qb) <= 2 * min(qa, qb) + 1:
                        plans.append({a.id: qa, b.id: qb})
        if budget:
            plans = [p for p in plans if self._cost(p) <= budget]
        return [p for p in plans if not wasteful(p)]

    def _main_plan(self, mains: list[Item], people: int, budget: int | None, factor: float, variety: int,
                   shift: int) -> dict[str, int] | None:
        prices = sorted(i.price / i.serves for i in mains)
        median = prices[len(prices) // 2]
        per_person = budget / people if budget else None
        typical = prices[int(len(prices) * (0.35 if people < 4 else 0.12))]
        target = min(per_person * factor, median * 1.8) if per_person else typical * (factor + 0.38)
        ranked = sorted((i for i in mains if i.serves <= max(people, 1)),
                        key=lambda i: (abs(i.price / i.serves - target), i.price, i.id))
        if per_person:
            ranked = [i for i in ranked if i.price / i.serves <= per_person]
        if not ranked:
            return None
        variety = min(variety, people, len(ranked))
        chosen: list[Item] = []
        for strict in (True, False):
            for i in ranked[shift:]:
                if len(chosen) >= variety:
                    break
                if i in chosen or any(i.name_tokens[:2] == c.name_tokens[:2] for c in chosen):
                    continue
                if strict and any(self._kind(i) == self._kind(c) for c in chosen):
                    continue
                chosen.append(i)
        if not chosen:
            return None
        lines: dict[str, int] = {}
        left = people
        while left > 0:
            progressed = False
            for i in chosen:
                if left <= 0:
                    break
                if i.serves > left and lines:
                    continue
                lines[i.id] = lines.get(i.id, 0) + 1
                left -= i.serves
                progressed = True
            if not progressed:
                small = min(chosen, key=lambda i: i.serves)
                lines[small.id] = lines.get(small.id, 0) + 1
                left -= small.serves
        if budget:
            # не влезли в бюджет: переносим порции с дорогих блюд на более дешёвые
            guard = 0
            while self._cost(lines) > budget and guard < 200:
                guard += 1
                exp = max(lines, key=lambda k: self.catalog.get(k).price / self.catalog.get(k).serves)
                cheap = min(chosen, key=lambda i: i.price / i.serves)
                if exp == cheap.id or self.catalog.get(exp).serves < cheap.serves:
                    return None
                need = self.catalog.get(exp).serves
                lines[exp] -= 1
                if not lines[exp]:
                    del lines[exp]
                lines[cheap.id] = lines.get(cheap.id, 0) + math.ceil(need / cheap.serves)
            if self._cost(lines) > budget:
                return None
        return lines

    @staticmethod
    def _kind(i: Item) -> tuple:
        return (i.category, next((p for p in PROTEINS if i.has(p)), ""), i.name_tokens[:1])

    def _cost(self, lines: dict[str, int]) -> int:
        return sum(self.catalog.get(i).price * q for i, q in lines.items())

    def _portions(self, lines: dict[str, int]) -> int:
        total = 0
        for i, q in lines.items():
            it = self.catalog.get(i)
            if it.role in ("main", "combo", "soup", "breakfast", "kids", "dessert"):
                total += it.serves * q
        return total

    # ---------- добавки ----------
    def drink_options(self, pool: list[Item], people: int) -> list[tuple[Item, int]]:
        """Напитки с нужным количеством: литровые на компанию, порционные каждому."""
        drinks = [i for i in pool if i.role == "drink" and i.volume and not i.has("c:coffee")]
        out = []
        for d in drinks:
            if d.volume >= 900:
                out.append((d, math.ceil(people / 4)))
            elif d.volume >= 200:
                out.append((d, people))
        out.sort(key=lambda p: (p[0].price * p[1], "вода" in p[0].name_tokens or "бонаква" in p[0].name_tokens, p[0].id))
        preferred = [p for p in out if not {"вода", "бонаква", "боржоми"} & set(p[0].name_tokens)]
        return preferred or out

    def _add_extras(self, lines: dict[str, int], pool: list[Item], people: int, budget: int | None,
                    prefs: Prefs) -> dict[str, int]:
        lines = dict(lines)
        has_combo = any(self.catalog.get(i).role == "combo" for i in lines)
        base = self._cost(lines)
        limit = budget if budget else int(base * (1.12 if has_combo else 1.45))
        if budget and budget > base * 2.2:
            limit = int(base * 2.2)  # большой бюджет не повод заказать лишнее

        if has_combo and (not budget or base >= budget * 0.8):
            return lines  # в готовом наборе уже есть гарнир и напиток

        def fits(item: Item, qty: int) -> bool:
            return qty > 0 and self._cost(lines) + item.price * qty <= limit

        def add_first(options: list[tuple[Item, int]]) -> bool:
            for it, q in options:
                if it.id not in lines and fits(it, q):
                    lines[it.id] = q
                    return True
            return False

        if not has_combo:
            morning = sorted((i for i in pool if i.role == "drink" and i.price <= 2000 and COFFEE & set(i.name_tokens)),
                             key=lambda i: (i.price, i.id)) if "breakfast" in prefs.want else []
            add_first([(i, people) for i in morning] + self.drink_options(pool, people))
        salads = sorted((i for i in pool if i.role == "salad"), key=lambda i: (i.price, i.id))
        breads = sorted((i for i in pool if i.role == "bread"), key=lambda i: (i.price, i.id))
        sides = sorted((i for i in pool if i.role == "side"), key=lambda i: (i.price, i.id))
        mid = salads[len(salads) // 3:] + salads[:len(salads) // 3][::-1]
        share = max(1, round(people / 3))
        if prefs.want & {"dessert"} or set(prefs.cuisines) & {"bakery"}:
            return lines
        if "breakfast" not in prefs.want and (people >= 2 or budget):
            sizes = [share] + [q for q in (share // 2, 1) if 0 < q < share]
            add_first([(i, q) for q in dict.fromkeys(sizes) for i in mid])
            if people >= 3 and not has_combo:
                soup = any(self.catalog.get(i).role == "soup" for i in lines)
                breads_ok = [i for i in breads if i.price <= 800 and (soup or not i.norm_name.endswith("к супу"))]
                add_first([(i, math.ceil(people / 4)) for i in breads_ok])
            if people >= 6:
                add_first([(i, share) for i in mid if i.id not in lines])
                add_first([(i, share) for i in sides])
            elif not any(self.catalog.get(i).role == "salad" for i in lines):
                add_first([(i, share) for i in sides])
        return lines

    def _score(self, restaurant: str, lines: dict[str, int], people: int, budget: int | None, combo: bool,
               prefs: Prefs) -> Proposal | None:
        total = self._cost(lines)
        if budget and total > budget:
            return None
        if self._portions(lines) < people:
            return None
        items = [(self.catalog.get(i), q) for i, q in lines.items()]
        roles = {i.role for i, _ in items}
        score = 1.0
        if combo:
            score += 0.18
        if "drink" in roles or combo:
            score += 0.12
        if "breakfast" in prefs.want and any(i.role == "drink" and COFFEE & set(i.name_tokens) for i, _ in items):
            score += 0.3  # завтрак с кофе лучше, чем с колой
        if "salad" in roles or combo:
            score += 0.08
        mains = [i for i, _ in items if i.role in ("main", "combo", "soup", "breakfast")]
        score += 0.05 * min(len(mains), 3) if people > 1 else 0
        if people > 2 and len(mains) == 1 and not combo:
            score -= 0.12
        if budget:
            used = total / budget
            score += 0.25 * (1 - abs(0.93 - used) / 0.93) if used >= 0.5 else 0.25 * used - 0.05
        else:
            pool = sorted(i.price / i.serves for i in self.catalog.of(restaurant) if i.role in ("main", "combo"))
            typical = pool[int(len(pool) * 0.35)] * (1.5 if people < 4 else 1.1) * people
            score -= 0.35 * max(0.0, total / typical - 1)  # бюджет не назван: не навязываем дорогое
        iconic = {w for c in prefs.cuisines for w in ICONIC.get(c, ())}
        if iconic and any(iconic & set(i.name_tokens) for i, _ in items):
            score += 0.12
        if people >= 4 and any(i.role == "main" and i.serves >= 2 for i, _ in items):
            score += 0.08  # на компанию хороши большие общие блюда
        food = [(i.weight or 0) * q for i, q in items if i.role != "drink" and i.weight]
        if food and not combo:
            grams = sum(food) / people
            if grams < 280:
                score -= 0.25
            elif grams > 1100:
                score -= 0.12
        if any(i.weight is None and i.role == "main" for i, _ in items):
            score -= 0.03
        return Proposal(restaurant, sorted(lines.items(), key=lambda p: self._order(p[0])), total, people, score, combo)

    def _order(self, item_id: str) -> tuple[int, str]:
        rank = {"combo": 0, "main": 1, "soup": 2, "breakfast": 1, "kids": 3, "salad": 4, "snack": 5, "side": 6,
                "bread": 7, "pastry": 7, "dessert": 8, "sauce": 9, "drink": 10}
        return rank.get(self.catalog.get(item_id).role, 5), item_id

    # ---------- минимум ----------
    def cheapest(self, prefs: Prefs, now: datetime) -> Proposal | None:
        """Самый недорогой честный вариант: по одному сытному блюду на гостя."""
        people = max(1, prefs.people or 1)
        best: Proposal | None = None
        for name, _ in self.match_restaurants(prefs, now):
            for i in self._pool(name, prefs):
                if i.role not in ("main", "soup", "breakfast", "combo") or not (i.weight or i.role == "combo"):
                    continue
                if prefs.cuisines and not i.has(*[f"c:{c}" for c in prefs.cuisines]):
                    continue
                if i.serves > people:
                    continue
                qty = math.ceil(people / i.serves)
                cost = qty * i.price
                if best is None or cost < best.total:
                    best = Proposal(name, [(i.id, qty)], cost, people, 0.0, i.role == "combo")
        return best

    # ---------- допродажа ----------
    def upsell(self, restaurant: str, cart: list[tuple[str, int]], declined: set[str], exclude: set[str],
               people: int | None, room: int | None, missing: int = 0) -> tuple[Item, int, bool] | None:
        """Одна подходящая позиция из того же ресторана: (блюдо, количество, входит ли в бюджет).

        missing: сколько не хватает до бесплатной доставки. Если немного, ищем то, что закроет разницу."""
        in_cart = {i for i, _ in cart}
        items = [self.catalog.get(i) for i, _ in cart]
        roles = {i.role for i in items}
        n = max(1, people or sum(q for i, q in cart if self.catalog.get(i).role in ("main", "combo", "soup")) or 1)
        pool = [i for i in self._pool(restaurant, Prefs(exclude=exclude)) if i.id not in in_cart and i.id not in declined]
        names = " ".join(i.norm_name for i in items)
        composition = " ".join((i.composition or "").lower() for i in items)
        has_drink = "drink" in roles or any(w in composition for w in ("кола", "компот", "айс ти", "чай", "морс"))

        words = norm(f"{names} {composition}")
        asian = any(i.has("c:asian") for i in items)
        soup = any(i.role == "soup" and not i.has("c:asian") for i in items)

        def suits(i: Item) -> bool:
            if i.norm_name.endswith("к супу"):
                return soup
            if i.role == "bread":
                return "bread" not in roles and not HAS_BREAD.search(words) and bool(soup or not asian and BREAD_WITH.search(words))
            if i.role == "side":
                return not ("фри" in i.name_tokens and "фри" in words or "рис" in i.name_tokens and RICE.search(words))
            return True

        def pick(role: str, *hints: str) -> list[Item]:
            opts = [i for i in pool if i.role == role and i.price <= 4000 and suits(i)]
            opts.sort(key=lambda i: (bool({"вода", "бонаква", "боржоми"} & set(i.name_tokens)), next((k for k, h in enumerate(hints) if h in i.norm_name), 99), i.price, i.id))
            return opts

        order: list[Item] = []
        if not has_drink:
            if any(w in names for w in ("донер", "дурум", "пиде", "кебаб")):
                hints = ("айран", "кола")
            elif any(w in names for w in ("плов", "лагман", "манты", "бешбармак", "куырдак", "шашлык")):
                hints = ("чай", "компот", "айран")
            elif any(w in names for w in ("бургер", "пицц", "наггетс")):
                hints = ("кола", "фьюз", "лимонад")
            elif roles <= {"dessert", "breakfast", "pastry"}:
                hints = ("капучино", "чай", "латте", "айс", "мохито", "компот", "сок")
            else:
                hints = ("компот", "чай", "морс", "кола", "лимонад")
            order += [i for i in pick("drink", *hints) if i.volume and not (n == 1 and i.volume >= 900 and "компот" not in i.norm_name)]
        if "salad" not in roles and "салат" not in composition and roles & {"main", "soup", "combo"}:
            order += pick("salad", "ачичук", "чобан", "цезарь")
        order += pick("dessert", "чизкейк", "торт", "пирожное", "пахлава")
        order += pick("bread", "лепешка") + (pick("snack") + pick("side", "фри") if asian else pick("side", "фри") + pick("snack")) + pick("pastry")
        if not order:
            order = sorted((i for i in pool if i.role == "main"), key=lambda i: i.price)

        def qty(i: Item) -> int:
            return math.ceil(n / 4) if i.role == "drink" and (i.volume or 0) >= 900 else 1

        if 0 < missing <= FREE_DELIVERY_NEAR:
            sides = [i for i in pool if i.role in FREE_DELIVERY_ROLES and (soup or not i.norm_name.endswith("к супу")) and not (n == 1 and (i.volume or 0) >= 900)]
            closing = [i for i in sides if missing <= i.price * qty(i) <= missing + FREE_DELIVERY_EXTRA]
            if closing:
                best = min(closing, key=lambda i: (i.role in roles, i.price * qty(i), i.id))
                return best, qty(best), room is None or best.price * qty(best) <= room
        if room is not None:
            for i in order:
                if i.price * qty(i) <= room:
                    return i, qty(i), True
            drinks = [i for i in pick("drink") if i.volume and not {"вода", "бонаква", "боржоми"} & set(i.name_tokens)]  # напиток уже есть, но второй лучше, чем выход за бюджет
            for i in drinks:
                if i.price <= room:
                    return i, 1, True
            cheapest = min(order + drinks, key=lambda i: i.price, default=None)
            return (cheapest, 1, False) if cheapest else None
        return (order[0], qty(order[0]), True) if order else None
