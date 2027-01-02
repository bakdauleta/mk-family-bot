"""Каталог в памяти и поиск по нему. Единственный источник блюд и цен для всего бота."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Branch, DeliveryRule, MenuItem, MenuTag, Restaurant
from .text import kz_stem, norm, replace_number_words, stem

AFSONA_PAIR = ("AFSONA", "Afsona Family")

# Слова, которые не несют смысла при поиске блюда
STOP = set(
    norm(
        "и в во на с со из к ко по за от до для у о об а но или либо мне нам нас я мы ты вы он она это этот эту эти то та "
        "хочу хотим хотел хотела хотели бы хотелось буду будем можно можете давай давайте дайте дай закажи закажу заказать заказ "
        "закажем возьму возьмем возьми взять беру берем добавь добавьте добавить добавим еще ещё плюс также тоже и пожалуйста пж плиз "
        "пжл пожалуста штук штуки штука шт порция порции порций порцию есть ли у вас там что нибудь что-нибудь чтото что-то "
        "какой какая какие какое ваш ваши вашем меню сколько стоит цена почем почём покажи показать посоветуйте посоветуй нужно нужен нужна надо "
        "ресторан ресторана ресторане ресторанов кафе блюдо блюда поесть покушать кушать еда еду еды перекусить обед ужин обедать ужинать "
        "вкусное вкусного вкусный вкусную самый самое самая хороший хорошее сегодня сейчас привет здравствуйте салем салам алейкум "
        "добрый день вечер утро собери собрать подбери подобрать набор сет чего ни будь пусть будет тогда ладно хорошо ок окей "
        "маган бизге болады болама бола ма ме ба бе па пе бар барма керек берш берши берини берниз бериниз бере аласыз ба калаймын калаймыз алайын алайык "
        "алам аламын аламыз косшы косыныз кос тагы жане мен бен пен тапсырыс тапсырысты беру бергим келеди жегим жегимиз келип тур ишким "
        "не нарсе бирнарсе тамак тамактын тамактар ас ауыз дана порциясы осы сол анау кандай канша турады багасы озиме адамга адам киси "
        "человек человека людей персон персоны чел только просто хотя примерно около где то мой моя мое наш всем всех всё все "
        "сказали сказал сказала говорят говорили слышал слышала бесплатно бесплатный даром конкурентов "
        "понедельникам вторникам средам четвергам пятницам субботам воскресеньям "
        "бокал бокала стакан стакана кружка кружку бутылка бутылку бутылки меня тебя него нее них ним мужа жены жене сына дочки дочери ребенка ребенку детям брата друга подруги мамы папы своих себя себе "
        "здарова здорово че чо пожрать похавать хавать пообедать поужинать позавтракать хочется горячее горячего сытное сытного легкое легкого "
        "диета диете подругой подруга другом друзьями друзья женой семьей семья закажите литр прийти придти приду приеду вам вами них "
        "кредит рассрочку столик стол забронировать бронь популярное популярный обязательно домой дом дома посидеть посидим вечеринка вечеринку дома домашнем посидеть посидим вечеринка вечеринку бари барлыгы бирдене пожалуй короче слушай слушайте "
        "вообще именно быстро быстрее срочно вопрос подскажите подскажи скажите скажи интересует интересно романтический романтика голодный голодные "
        "екен бирак гой шыгар енди осылай солай жаксы мумкин болса болсын уйде конак конактар келеди керемет ладно стоп ой "
        "сделай сделайте сделать сделаете ну если нет придумай придумайте похожее похожую похожий обещал обещали "
        "прямо вчера кеше тек гана лишь как приехал приехала приехали ел ела ели "
        "люблю любим обожаю предпочитаю предпочитаем нравится лучше "
        "бро братан брат го чувак ребят ребята пацаны слышь "
        "тг тенге теньге kzt рублей т ценой цене самовывоз доставка доставку доставкой бюджет бюджете максимум"
    ).split()
) - {"сет", "обед"}

SYNONYMS = {
    "суши": "роллы", "пицу": "пицца", "пица": "пицца", "пицы": "пицца", "пиццы": "пицца", "плоф": "плов", "плову": "плов",
    "палау": "плов", "донар": "донер", "дөнер": "донер", "роллов": "роллы", "роллдар": "роллы", "шаурма": "донер", "шаурму": "донер", "шаурмы": "донер",
    "шаверма": "донер", "шаверму": "донер", "картошка": "картофель", "картошку": "картофель", "картошки": "картофель",
    "картоп": "картофель", "фришка": "фри", "фрайс": "фри", "кофеек": "кофе", "бешпармак": "бешбармак",
    "бесбармак": "бешбармак", "бешбармака": "бешбармак", "бисмарк": "бешбармак", "сорпа": "сорпа", "сусын": "напитки",
    "напиток": "напитки", "напитков": "напитки", "попить": "напитки", "шай": "чай", "шаи": "чай", "чаи": "чай", "чайку": "чай", "чая": "чай",
    "шырын": "сок", "сут": "молоко", "тауык": "курица", "сиыр": "говядина", "жылкы": "конина", "кой": "баранина", "балыкты": "рыба",
    "тоттилер": "десерты", "татти": "десерты", "тоттилик": "десерты", "сладкое": "десерты", "сладкого": "десерты",
    "сладенькое": "десерты", "десертик": "десерты", "вкусняшка": "десерты", "газировка": "кола", "газировку": "кола",
    "колу": "кола", "колы": "кола", "кока": "кола", "пепси": "пепси", "сникерс": "сникерс", "кортошка": "картофель",
    "шашлыки": "шашлык", "кауап": "шашлык", "кэуап": "шашлык", "кебап": "кебаб", "тортик": "торт", "тортики": "торт", "тортов": "торт",
    "коже": "кеспе", "сорпага": "сорпа", "куриный": "куриный", "спагетти": "спагетти", "суп": "супы", "супчик": "супы",
    "салатик": "салат", "чебуреки": "чебурек", "чуду": "чуду", "бургерлер": "бургер",
}
# Общие слова: ищем не по названию, а по роли блюда
ROLE_WORDS = {
    "напитки": "drink", "десерты": "dessert", "десерт": "dessert", "супы": "soup", "салаты": "salad", "салат": "salad",
    "гарнир": "side", "гарниры": "side", "завтрак": "breakfast", "завтраки": "breakfast", "выпечка": "pastry",
    "выпечку": "pastry", "закуски": "snack", "закуска": "snack", "закуску": "snack", "хлеб": "bread", "комбо": "combo",
}
COFFEE = {"капучино", "латте", "американо", "раф", "кофе", "эспрессо"}
PROTEIN_WORDS = {"курица": "chicken", "курицу": "chicken", "курицей": "chicken", "говядина": "beef", "говядину": "beef",
                 "баранина": "lamb", "баранину": "lamb", "конина": "horse", "конину": "horse", "рыба": "fish", "рыбу": "fish",
                 "рыбное": "fish", "морепродукты": "seafood", "балык": "fish", "рыбой": "fish", "рыбки": "fish", "рыбку": "fish",
                 "курочку": "chicken", "курочка": "chicken", "курочкой": "chicken", "курятина": "chicken", "курятину": "chicken",
                 "говядиной": "beef", "телятина": "beef", "телятину": "beef", "телятиной": "beef", "бараниной": "lamb",
                 "кониной": "horse", "морепродуктами": "seafood", "морепродуктов": "seafood"}


ALCOHOL = ("пиво", "вино", "шампанское", "водка", "коньяк", "виски", "текила", "сидр", "глинтвейн", "мартини", "алкоголь")
# Чего в меню нет и что предложить вместо: слово слева называем клиенту, справа ищем в базе
SUBSTITUTES = {
    **dict.fromkeys(ALCOHOL, "лимонад"),
    "устрицы": "креветки", "лобстер": "креветки", "краб": "креветки", "мидии": "креветки", "биг мак": "бургер", "бигмак": "бургер", "воппер": "бургер",
    "хот дог": "сэндвич", "хотдог": "сэндвич", "рибай": "стейк", "мороженое": "десерты", "эспрессо": "кофе",
}


# Слова из названий разделов, по которым блюдо искать нельзя: «а горячий он приедет?»
GENERIC_CATEGORY = {"меню", "и", "на", "из", "к", "с", "горячие", "холодные", "основные", "блюда", "спешл", "авторский", "компанию", "прохладительные"}


@dataclass
class Item:
    id: str
    restaurant: str
    category: str
    name: str
    price: int
    old_price: int | None
    portion: str | None
    weight: float | None
    volume: float | None
    composition: str | None
    spicy_base: bool
    spicy_note: str | None = None
    description: str | None = None
    tags: dict[str, str] = field(default_factory=dict)
    name_tokens: tuple[str, ...] = ()
    cat_tokens: tuple[str, ...] = ()
    norm_name: str = ""
    inside: str = ""  # описания блюд, из которых собрано комбо: у самих комбо описаний нет
    name_key: tuple[str, ...] = ()

    @property
    def role(self) -> str:
        return next((t[5:] for t in self.tags if t.startswith("role:")), "main")

    @property
    def serves(self) -> int:
        return next((int(t[7:]) for t in self.tags if t.startswith("serves:")), 1)

    @property
    def serves_source(self) -> str:
        return next((s for t, s in self.tags.items() if t.startswith("serves:")), "category")

    def has(self, *tags: str) -> bool:
        return any(t in self.tags for t in tags)

    @property
    def title(self) -> str:
        """Название как в базе; КАПС приводим к обычному виду, слова не меняем."""
        letters = [c for c in self.name if c.isalpha()]
        if len(letters) > 3 and all(c.isupper() for c in letters):
            low = self.name.lower()
            return low[0].upper() + low[1:]
        return self.name

    @property
    def size(self) -> str:
        if self.weight:
            return f"{self.weight:g} г"
        if self.volume:
            return f"{self.volume / 1000:g} л" if self.volume >= 900 and self.volume % 100 == 0 else f"{self.volume:g} мл"
        return ""

    @property
    def label(self) -> str:
        return f"{self.title} ({self.size})" if self.size else self.title


@dataclass
class BranchInfo:
    address: str
    opens: str
    closes: str


@dataclass
class RestaurantInfo:
    name: str
    cuisine: str
    branches: list[BranchInfo]


@lru_cache(maxsize=50000)
def _similar(a: str, b: str) -> float:
    """Похожесть двух слов: точное, основа, казахское окончание, опечатка."""
    if a == b:
        return 1.0
    if a.isdigit() or b.isdigit() or a in _NOT_TYPO.get(b, ()) or b in _NOT_TYPO.get(a, ()):
        return 0.0
    sa, sb = stem(a), stem(b)
    if sa == sb or kz_stem(a) == b or stem(kz_stem(a)) == sb:
        return 0.97
    short, long = sorted((len(a), len(b)))
    if len(sa) >= 6 and len(b) > len(a) and sb.endswith(sa):
        return 0.93  # «бургер» находит чизбургер и чикенбургер
    if short >= 5 and (a.startswith(sb) and len(sb) >= 5 or b.startswith(sa) and len(sa) >= 5):
        return 0.9
    if short >= 4 and abs(len(a) - len(b)) <= 2 and a[0] == b[0]:
        r = max(fuzz.ratio(a, b), fuzz.ratio(kz_stem(a), b)) / 100
        limit = 0.88 if short == 4 else 0.8
        if r >= limit:
            return r * 0.92
    if short >= 6 and fuzz.ratio(a, b) >= 86:
        return 0.8
    return 0.0


# Похожие слова с разным смыслом
_NOT_TYPO = {"каспий": ("каспи", "каспимен", "каспиден", "каспиге"), "донер": ("донор",), "манты": ("манго",), "плов": ("клев",), "самса": ("сауса",),
             "курица": ("горчица",), "баранина": ("говядина",), "сомян": ("соман",), "торт": ("тост", "торг"),
             "чизбургер": ("чикенбургер",), "чикенбургер": ("чизбургер",), "мохито": ("мокко",)}


class Catalog:
    def __init__(self, items: list[Item], restaurants: list[RestaurantInfo], delivery: dict[str, str]):
        self.items = {i.id: i for i in items}
        self.restaurants = {r.name: r for r in restaurants}
        self.delivery = delivery
        self.vocab: dict[str, int] = {}
        for it in items:
            it.norm_name = norm(replace_number_words(it.name))
            it.name_tokens = tuple(t for t in it.norm_name.split() if t not in {"и", "с", "со", "из", "по", "на", "в", "к", "г", "л", "мл"})
            it.name_key = tuple(sorted(stem(SYNONYMS.get(t, t)) for t in it.name_tokens))
            it.cat_tokens = tuple(t for t in norm(it.category).split() if t not in GENERIC_CATEGORY)
            for t in set(it.name_tokens):
                self.vocab[t] = self.vocab.get(t, 0) + 1
        self._cat_vocab = {t for it in items for t in it.cat_tokens}
        for it in items:
            for part in (it.composition or "").split(","):
                have = {stem(t) for t in norm(part.split("×")[0]).split() if len(t) > 2 and not t.isdigit()}
                same = [i for i in items if have and not i.composition and i.restaurant == it.restaurant and have <= {stem(t) for t in i.name_tokens}]
                if same:
                    it.inside += " " + (min(same, key=lambda i: len(i.name_tokens)).description or "")
        self._cache: dict[str, dict[str, float]] = {}

    # ---------- загрузка ----------
    @classmethod
    def load(cls, session: Session) -> "Catalog":
        rests = {r.id: r for r in session.scalars(select(Restaurant).order_by(Restaurant.id))}
        branches: dict[int, list[BranchInfo]] = {}
        for b in session.scalars(select(Branch).order_by(Branch.id)):
            branches.setdefault(b.restaurant_id, []).append(BranchInfo(b.address, b.opens, b.closes))
        tags: dict[str, dict[str, str]] = {}
        for t in session.scalars(select(MenuTag)):
            tags.setdefault(t.item_id, {})[t.tag] = t.source
        items = [
            Item(m.id, rests[m.restaurant_id].name, m.category, m.name, m.price_kzt, m.old_price_kzt, m.portion,
                 m.weight_g, m.volume_ml, m.composition, (m.spicy or "").lower() == "да", m.spiciness_note, m.description,
                 tags.get(m.id, {}))
            for m in session.scalars(select(MenuItem).order_by(MenuItem.id))
        ]
        infos = [RestaurantInfo(r.name, r.cuisine, branches.get(r.id, [])) for r in rests.values() if r.id in branches]
        return cls(items, infos, {d.parameter: d.value for d in session.scalars(select(DeliveryRule))})

    # ---------- доступ ----------
    def get(self, item_id: str) -> Item:
        return self.items[item_id]

    def of(self, restaurant: str) -> list[Item]:
        return [i for i in self.items.values() if i.restaurant == restaurant]

    # ---------- поиск ----------
    def query_tokens(self, query: str) -> list[str]:
        toks = [SYNONYMS.get(t, t) for t in norm(replace_number_words(query)).split()]
        return [t for t in toks if t not in STOP]

    def _token_hits(self, token: str) -> dict[str, float]:
        """Для слова запроса: какие слова словаря на него похожи и насколько."""
        if token not in self._cache:
            hits = {v: s for v in self.vocab if (s := _similar(token, v)) > 0}
            best = max(hits.values(), default=0)
            if best >= 0.97:  # есть точное слово, значит опечатки не ищем
                hits = {v: s for v, s in hits.items() if s >= 0.9}
            self._cache[token] = hits
        return self._cache[token]

    def knows(self, token: str) -> bool:
        token = SYNONYMS.get(token, token)
        if token in ROLE_WORDS or token in COFFEE or token in PROTEIN_WORDS:
            return True
        return bool(self._token_hits(token)) or any(_similar(token, c) >= 0.9 for c in self._cat_vocab)

    def search(self, query: str, restaurants: list[str] | None = None, limit: int = 40) -> list[tuple[Item, float]]:
        """Возвращает блюда лучшего уровня совпадения. Пустой список означает «такого в меню нет»."""
        toks = self.query_tokens(query)
        if not toks or all(t.isdigit() for t in toks):
            return []
        pool = [i for i in self.items.values() if not restaurants or i.restaurant in restaurants]
        qnorm = " ".join(toks)
        qkey = tuple(sorted(stem(t) for t in toks))
        if len(toks) == 1 and toks[0] in ROLE_WORDS:
            role = ROLE_WORDS[toks[0]]
            found = [(i, 0.9) for i in pool if i.role == role]
            return found[:limit]
        if toks == ["эспрессо"]:  # чистого эспрессо в меню нет, а «Эспрессо тоник» это холодный напиток: предлагаем, но не подменяем
            return []
        if len(toks) == 1 and toks[0] == "кофе":
            found = [(i, 0.95) for i in pool if any(t in COFFEE for t in i.name_tokens)]
            return found[:limit]
        if len(toks) == 1 and toks[0] == "картофель":  # «картошка» — это гарнир, а не драники
            found = [(i, 0.95) for i in pool if i.role == "side" and i.name_tokens[0].startswith("картофел")]
            if found:
                return sorted(found, key=lambda p: ("фри" not in p[0].name_tokens, p[0].price))[:limit]
        if len(toks) == 1 and toks[0] == "роллы":
            found = [(i, 0.95) for i in pool if i.has("c:japanese") and i.role in ("main", "combo")]
            return sorted(found, key=lambda p: p[0].price)[:limit]
        if len(toks) == 1 and toks[0] in PROTEIN_WORDS:
            tag = PROTEIN_WORDS[toks[0]]
            found = [(i, 0.85) for i in pool if i.has(tag) and i.role in ("main", "soup", "combo")]
            return found[:limit]

        scored: list[tuple[Item, float]] = []
        hits = [self._token_hits(t) for t in toks]
        for it in pool:
            if it.norm_name == qnorm or it.name_key == qkey:
                scored.append((it, 2.0 if len(toks) > 1 else 1.0))
                continue
            total = 0.0
            for tok, h in zip(toks, hits):
                s = max((h.get(nt, 0.0) for nt in it.name_tokens), default=0.0)
                if s < 0.75:
                    s = max(s, 0.72 * max((x for c in it.cat_tokens if (x := _similar(tok, c)) >= 0.9), default=0.0))
                if not s and tok in PROTEIN_WORDS and it.has(PROTEIN_WORDS[tok]):
                    s = 0.72  # «рамен с курицей» это «Чикен рамен»: слова «курица» в названии нет, но в блюде она есть
                total += s
            score = total / len(toks)
            if score > 0:
                scored.append((it, score))
        if not scored:
            return []
        best = max(s for _, s in scored)
        need = 0.62 if len(toks) <= 2 else 0.6
        if best < need:
            return []
        if best >= 2.0:
            return [(i, s) for i, s in scored if s >= 2.0][:limit]
        out = [(i, s) for i, s in scored if s >= max(need, best - 0.08)]
        exact_roles = {i.role for i, _ in out if i.name_key == qkey}
        if exact_roles:  # «шубат» — это напиток, а не «мясо, маринованное в шубате»
            out = [(i, s) for i, s in out if i.role in exact_roles or i.name_tokens[0] in toks]
        out.sort(key=lambda p: (-p[1], len(p[0].name_tokens), p[0].price))
        return out[:limit]

    def substitute(self, query: str) -> tuple[str, list[Item]] | None:
        """«Два пива»: название для ответа и настоящие позиции, которые можно предложить вместо."""
        have = [stem(t) for t in norm(query).split()]
        for name, instead in SUBSTITUTES.items():
            if all(stem(t) in have for t in norm(name).split()):
                return name, [i for i, _ in self.search(instead)]
        return None

    def nominative(self, query: str) -> str:
        """«пиццу» → «пицца»: одно слово приводим к форме из меню, чтобы ответ звучал грамотно."""
        toks = query.split()
        if len(toks) != 1 or toks[0] == "суши":
            return query
        if m := re.match(r"(шаурм|шаверм)[а-я]{1,3}$", toks[0]):  # ищем донер, но отвечаем словом гостя
            return m[1] + "а"
        hits = {w: s for w, s in self._token_hits(SYNONYMS.get(toks[0], toks[0])).items() if s >= 0.95}
        best = max(hits, key=lambda w: (hits[w] == 1.0, self.vocab[w])) if hits else query
        return query if best.startswith(query) else best  # «сыр» остаётся сыром, хотя в меню есть только «с сыром»

    def extra_words(self, query: str, items: list[Item]) -> bool:
        """«Том ям с лобстером», а лобстера нет ни в одном из найденных блюд: значит, именно такого блюда в меню нет."""
        raw = norm(query).split()
        absent = {stem(w) for name in SUBSTITUTES for w in norm(name).split()}
        for prev, tok in zip(["", *raw], raw):
            added = prev in ("с", "со") and len(tok) > 3 or tok.endswith(("ами", "ями")) or stem(tok) in absent
            if added and not any(self._mentions(i, tok) for i in items):
                return True
        return False

    def other_kind(self, query: str, items: list[Item]) -> bool:
        """«Шаурма с бараниной» нашла только «Чопшиш из баранины»: общее одно мясо, молча класть в заказ нельзя."""
        if len({norm(i.name) for i in items}) != 1:
            return False
        toks = self.query_tokens(query)
        in_name = [t for t in toks if any(_similar(t, n) >= 0.75 for n in items[0].name_tokens)]
        return len(toks) > 1 and toks[0] not in in_name and toks[0] not in ROLE_WORDS and all(t in PROTEIN_WORDS for t in in_name)

    @staticmethod
    def _mentions(item: Item, token: str) -> bool:
        tok = SYNONYMS.get(token, token)
        if item.has(PROTEIN_WORDS.get(tok, "-")):
            return True
        return any(_similar(tok, w) >= 0.9 for w in norm(f"{item.name} {item.composition or ''} {item.description or ''}").split())

    def title(self, query: str) -> str:
        """Название для ответа: «пиццу ананасами» (предлог убран при разборе) → «пицца с ананасами»."""
        toks = query.split()
        if len(toks) < 2:
            return self.nominative(query)
        with_what = ("ами", "ями", "ой", "ей", "ом", "ем")
        small = {"с", "со", "из", "в", "на", "по", "без", "и"}
        rest = [t if t in small or prev in small or {"с", "со"} & set(toks) else f"с {t}" if len(t) > 4 and t.endswith(with_what) else self.nominative(t)
                for prev, t in zip(toks, toks[1:])]
        for k in range(1, len(rest)):  # «самса с курицей и сыром», а не «с курицей с сыром»
            if rest[k].startswith("с ") and rest[k - 1].startswith(("с ", "и ")):
                rest[k] = "и " + rest[k][2:]
        return " ".join([self.nominative(toks[0]), *rest])

    def same_kind(self, query: str, skip: list[str]) -> list[Item]:
        """Блюда того же вида в других ресторанах: на «пиццу с ананасами» отдаём настоящие пиццы."""
        best: list[Item] = []
        for t in self.query_tokens(query):
            found = [i for i, _ in self.search(t) if i.restaurant not in skip and any(_similar(t, n) >= 0.9 for n in i.name_tokens)]
            if any(_similar(t, i.name_tokens[0]) >= 0.9 for i in found):  # вид блюда стоит в названии первым: «Пицца …», а не «Сок ананас»
                return found
            best = best or found
        return best

    def similar_items(self, query: str, restaurant: str, limit: int = 4) -> list[Item]:
        """Чем заменить блюдо, которого в этом ресторане нет: та же роль, что у найденного в других ресторанах."""
        elsewhere = [i for i, _ in self.search(query)]
        toks = set(self.query_tokens(query))
        if "пицца" in toks or any(t.startswith("пицц") for t in toks):
            pide = [i for i in self.of(restaurant) if "пиде" in i.name_tokens]
            if pide:
                return pide[:limit]
        if not elsewhere:
            return []
        roles = {i.role for i in elsewhere[:5]}
        role = elsewhere[0].role if len(roles) > 1 else next(iter(roles))
        same = [i for i in self.of(restaurant) if i.role == role]
        prots = {t for i in elsewhere[:5] for t in ("chicken", "beef", "lamb", "horse", "fish", "seafood") if i.has(t)}
        cats = {i.category.lower() for i in elsewhere}
        target = sum(i.price for i in elsewhere) / len(elsewhere)
        same.sort(key=lambda i: (i.category.lower() not in cats, not any(i.has(p) for p in prots), abs(i.price - target)))
        if role == "dessert":
            cake = [i for i in same if any(t in {"чизкейк", "рулет", "пирожное"} for t in i.name_tokens)]
            same = cake + [i for i in same if i not in cake]
        return same[:limit]
