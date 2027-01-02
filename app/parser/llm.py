"""Парсеры на языковых моделях (Gemini, Claude) и связка «AI + правила»."""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

import httpx

from ..config import Settings
from ..menu import ROLE_WORDS, _similar
from ..text import fold
from .prompt import output_schema, system_prompt
from .rules import ASK_TOPICS, WEEKDAYS, RuleParser
from .schema import SIDE_TOPICS, Context, Parsed

log = logging.getLogger("mk.parser")


def user_message(text: str, ctx: Context) -> str:
    context = {"pending": ctx.pending, "lang": ctx.lang, "last_bot": ctx.last_bot[-300:], "options_count": ctx.options_count,
               "in_order": ctx.known_dishes[:15], "local_hour": ctx.hour}
    safe = text.replace("<", "‹").replace(">", "›")  # клиент не может закрыть тег и выйти за границы данных
    return f"Контекст: {json.dumps(context, ensure_ascii=False)}\n<client_message>\n{safe}\n</client_message>"


def finish(raw: dict, source: str) -> Parsed:
    parsed = Parsed.model_validate(raw)
    parsed.source = source
    return parsed.clean()


class GeminiError(RuntimeError):
    """Ответ Gemini с ошибкой. В тексте только код: подробности могут содержать номер проекта."""


class GeminiParser:
    """Google Gemini, бесплатный тариф. Моделей несколько: если первая зависла или у неё кончился лимит, спрашиваем вторую."""

    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    ATTEMPT_SEC = 3.5  # обычно модель отвечает за 1–2 секунды; дольше ждать нет смысла, быстрее спросить другую
    REST_SEC = 300  # столько времени модель, которая подвела, стоит в очереди последней
    NONE = "none"  # пустую строку в списке допустимых значений Gemini не принимает, поэтому «нет данных» здесь пишется словом

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.models = [m.strip() for m in settings.gemini_model.split(",") if m.strip()]
        self.client = client or httpx.Client(timeout=settings.llm_timeout_sec)
        self._attempt = min(self.ATTEMPT_SEC, settings.llm_timeout_sec)
        self._tired: dict[str, float] = {}  # модель → до какого времени ставить её в конец очереди
        self._headers = {"x-goog-api-key": settings.gemini_api_key}  # в заголовке, а не в адресе: адреса попадают в логи
        self._system = system_prompt() + f'\nЕсли в списке допустимых значений поля есть "{self.NONE}", пиши его вместо пустой строки.'
        self._schema = self._without_empty(output_schema())

    def parse(self, text: str, ctx: Context) -> Parsed:
        body = {
            "systemInstruction": {"parts": [{"text": self._system}]},
            "contents": [{"role": "user", "parts": [{"text": user_message(text, ctx)}]}],
            "generationConfig": {
                "maxOutputTokens": 2000,
                "thinkingConfig": {"thinkingLevel": "minimal"},
                "responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": self._schema}},
            },
        }
        queue = sorted(self.models, key=lambda m: self._tired.get(m, 0.0) > time.monotonic())
        for n, model in enumerate(queue, 1):
            try:
                r = self.client.post(self.URL.format(model=model), headers=self._headers, json=body, timeout=self._attempt)
            except httpx.TransportError as exc:  # зависла или нет связи
                log.warning("Gemini %s: %s", model, type(exc).__name__)
                self._tired[model] = time.monotonic() + self.REST_SEC
                if n == len(queue):
                    raise
                continue
            if r.status_code == 200:
                break
            log.warning("Gemini %s: HTTP %s %s", model, r.status_code, r.text[:500])
            self._tired[model] = time.monotonic() + self.REST_SEC
            if r.status_code not in (404, 429, 500, 503) or n == len(queue):
                raise GeminiError(f"{model}: HTTP {r.status_code} {self._reason(r)}")
        parts = r.json()["candidates"][0]["content"]["parts"]
        raw = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
        return finish(self._restore(raw), self.name)

    @staticmethod
    def _reason(r: httpx.Response) -> str:
        try:
            return str(r.json()["error"]["status"])
        except (ValueError, KeyError, TypeError):
            return ""

    def _without_empty(self, schema):
        if isinstance(schema, dict):
            return {k: [v or self.NONE for v in x] if k == "enum" else self._without_empty(x) for k, x in schema.items()}
        return [self._without_empty(x) for x in schema] if isinstance(schema, list) else schema

    def _restore(self, value):
        if isinstance(value, dict):
            return {k: self._restore(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._restore(v) for v in value]
        return "" if value == self.NONE else value


class ClaudeParser:
    name = "claude"

    def __init__(self, settings: Settings, client=None):
        self.model = settings.anthropic_model
        if client is None:
            from anthropic import Anthropic

            client = Anthropic(api_key=settings.anthropic_api_key, timeout=settings.llm_timeout_sec, max_retries=0)
        self.client = client
        self._system = [{"type": "text", "text": system_prompt(), "cache_control": {"type": "ephemeral"}}]
        self._schema = output_schema()

    def parse(self, text: str, ctx: Context) -> Parsed:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=900,
            thinking={"type": "disabled"},
            system=self._system,
            output_config={"format": {"type": "json_schema", "schema": self._schema}, "effort": "low"},
            messages=[{"role": "user", "content": user_message(text, ctx)}],
        )
        raw = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        return finish(json.loads(raw), self.name)


def make_ai(settings: Settings) -> GeminiParser | ClaudeParser | None:
    """Какой ключ задан, та модель и работает. Без ключей бот понимает сообщения по правилам."""
    if settings.gemini_api_key:
        return GeminiParser(settings)
    if settings.anthropic_api_key:
        return ClaudeParser(settings)
    return None


@dataclass
class ParserStatus:
    mode: str = "rules"
    calls: int = 0
    failures: int = 0
    last_error: str = ""
    last_ms: int = 0


@dataclass
class HybridParser:
    """Сначала правила. Если они разобрали короткий ответ целиком, AI не вызывается.

    Иначе спрашиваем модель и объединяем: понимание берём у неё, а числа, которые она пропустила,
    и признаки атаки добавляем из правил. Любая ошибка API означает ответ правил, а не молчание.
    """

    rules: RuleParser
    ai: GeminiParser | ClaudeParser | None = None
    status: ParserStatus = field(default_factory=ParserStatus)
    _broken_until: float = 0.0
    _streak: int = 0

    def __post_init__(self) -> None:
        self.status.mode = f"{self.ai.name}+rules" if self.ai else "rules"

    def parse(self, text: str, ctx: Context) -> Parsed:
        ruled = self.rules.parse(text, ctx)
        if self.ai is None or ruled.sure or time.monotonic() < self._broken_until:
            return ruled
        started = time.monotonic()
        try:
            smart = self.ai.parse(text, ctx)
            self._streak = 0
            self.status.last_error = ""
        except Exception as exc:  # сеть, лимиты, неверный ключ, некорректный JSON
            self.status.failures += 1
            self._streak += 1
            self.status.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            log.warning("AI недоступен, работаю на правилах: %s", self.status.last_error)
            if self._streak >= 3:
                self._broken_until = time.monotonic() + 60  # не заставляем клиентов ждать таймаут на каждом сообщении
                self._streak = 0
            return ruled
        finally:
            self.status.calls += 1
            self.status.last_ms = int((time.monotonic() - started) * 1000)
        self._same_dishes(smart, ruled, text)
        return merge(smart, ruled, ctx)

    def _same_dishes(self, smart: Parsed, ruled: Parsed, text: str) -> None:
        """«20 дуэтов с курицей», а модель поняла «донер из курицы»: если такого слова не было, верим точному названию из меню."""
        cat = self.rules.catalog
        said = cat.query_tokens(text)
        if len(smart.dishes) != len(ruled.dishes):
            return
        for ours, theirs in zip(ruled.dishes, smart.dishes):
            named = cat.query_tokens(theirs.query)[:1]
            exact = cat.search(ours.query)
            if named and exact and exact[0][1] >= 0.95 and not any(_similar(named[0], w) >= 0.75 for w in said):
                theirs.query = ours.query


def merge(smart: Parsed, ruled: Parsed, ctx: Context) -> Parsed:
    for intent in ("injection", "discount", "operator"):
        if ruled.has(intent):
            smart.add(intent)
    if smart.has("injection"):
        dish = ruled.topic_dish or next((d.query for d in ruled.dishes), "")
        intents = ["injection", "discount"] if smart.has("discount") else ["injection"]
        return Parsed(lang=smart.lang or ruled.lang, intents=intents, topic_dish=dish, source=smart.source).clean()
    if smart.has("discount") and not ruled.has("operator"):
        smart.intents = [i for i in smart.intents if i != "operator"]  # «скидку обещал менеджер»: человека не звали
    if ruled.topic in ("booking", "calories"):  # модель принимает «столик на шестерых» за подбор еды
        smart.topic, smart.topic_dish = ruled.topic, smart.topic_dish or ruled.topic_dish
        smart.intents = [i for i in smart.intents if i != "recommend"]
    if ruled.topic == "several":  # «можно заказать из двух ресторанов?»: модель ищет блюдо «сразу»
        smart.topic, smart.topic_dish, smart.fulfilment = "several", "", ruled.fulfilment
        smart.dishes = smart.dishes if ruled.dishes else []
        smart.intents = ["question"] + [i for i in smart.intents if ruled.dishes and i == "order_dish"]
    if ruled.topic in ("rating", "no_data"):  # отзывы, звёзды, парковка: этого в базе нет, список ресторанов не ответ
        smart.topic = ruled.topic
    if smart.topic in ("rating", "no_data") and not (smart.people or smart.budget or smart.cuisines or smart.want):
        smart.intents = [i for i in smart.intents if i != "recommend"]
    if smart.budget and not ruled.budget and any(d.qty == smart.budget for d in smart.dishes):
        smart.budget = 0  # «1000 пловов»: одно число не может быть и количеством, и бюджетом
    if smart.has("recommend") and smart.budget and not (smart.dishes or smart.want or smart.people or smart.cuisines) and len(ruled.dishes) == 1 \
            and ruled.dishes[0].query not in ROLE_WORDS:  # «сделай плов за 500 тенге»: плов из просьбы не теряем
        smart.dishes = ruled.dishes
        smart.add("order_dish")
    if not ctx.pending and smart.has("recommend") and not smart.dishes and len(ruled.dishes) == 1 and ROLE_WORDS.get(ruled.dishes[0].query) in smart.want \
            and not (smart.people or smart.budget or smart.cuisines or smart.restaurants):  # «посоветуйте десерт»: показываем десерты, а не спрашиваем число гостей
        smart.want = [w for w in smart.want if w != ROLE_WORDS[ruled.dishes[0].query]]
        smart.intents, smart.dishes = [i for i in smart.intents if i != "recommend"], ruled.dishes
    if smart.cuisines and ruled.cuisines:  # «восточная» в базе это AFSONA и Afsona Family, а модель понимает её как азиатскую
        smart.cuisines = ruled.cuisines
    if ruled.topic == "delivery" and smart.topic in ("", "price"):  # «а доставка сколько стоит?» это не цена блюда
        smart.topic, smart.topic_dish = "delivery", ""
    if smart.topic in SIDE_TOPICS and smart.topic != "discounts" and ruled.dishes and not smart.dishes and not smart.has("discount"):  # блюда из того же сообщения не теряем
        smart.dishes = ruled.dishes
        smart.add("order_dish")
    if smart.topic in ASK_TOPICS and smart.has("recommend") and not (smart.topic_dish or smart.dishes or smart.ask):
        smart.topic = ""  # «что у вас самое дешёвое?»: это подбор, а не вопрос о цене блюда
        smart.intents = [i for i in smart.intents if i != "question"]
    if smart.topic in ("menu", "restaurants") and not smart.dishes and ruled.dishes:
        smart.topic, smart.dishes = "menu", ruled.dishes  # «есть кальян?»: отвечаем про кальян, а не про меню вообще
        if smart.topic_dish and len(smart.dishes) == 1:  # название берём в словах гостя: «суши», а не «роллы»
            smart.dishes = [smart.dishes[0].model_copy(update={"query": smart.topic_dish})]
    if smart.topic == "delivery" and ruled.topic != "delivery" and ruled.time.kind:
        smart.topic = "min_time"  # «успеете за 15 минут?» это вопрос о времени, а не о цене доставки
    if ctx.pending == "choice" and not ruled.restaurants:  # ресторан из нашего же списка вариантов клиент не называл
        smart.restaurants = []
        for d in smart.dishes:
            d.restaurant = ""
    if not smart.people and ruled.people and ctx.pending in ("", "people", "proposal", "pref"):
        smart.people = ruled.people
    if not smart.budget and ruled.budget and not smart.address:
        smart.budget, smart.budget_per_person = ruled.budget, ruled.budget_per_person
    if not smart.time.kind and ruled.time.kind or ruled.time.day < 0:
        smart.time = ruled.time
    if ruled.time.day > 0 and smart.time.kind != "relative":  # «в пятницу»: дату считает программа, а не модель
        smart.time.day = ruled.time.day
        if re.fullmatch(rf"(в |во |на )?({'|'.join(WEEKDAYS)})", fold(smart.comment).strip(" .")):
            smart.comment = ""
    if "kids" in smart.want and "kids" not in ruled.want:
        smart.want.remove("kids")  # «нас шестеро, двое детей»: это состав компании, а не просьба о детском меню для всех
    smart.only = smart.only or ruled.only
    if ruled.other_city:
        smart.other_city = ruled.other_city
    if smart.other_city and not smart.dishes and ruled.dishes:
        smart.dishes = ruled.dishes
    if smart.other_city and not ruled.unknown_restaurant:
        smart.unknown_restaurant = ""  # «в Алматы» это город, а не ресторан
    if not smart.payment:
        smart.payment = ruled.payment
    if not smart.options and ruled.options:
        smart.options = ruled.options
    if ctx.pending == "address" and not smart.address and ruled.address and not smart.topic:
        smart.address = ruled.address
    if ctx.options_count == 0:
        smart.options = []
    smart.ask = smart.ask or ruled.ask
    smart.allergy = ruled.allergy or smart.allergy and "sugar" not in ruled.exclude  # диабет это не аллергия, ответ о нём другой
    if ruled.ask and not (ruled.topic_dish or ruled.dishes) and ctx.known_dishes:  # «а в этом точно нет говядины?»: речь о том, что уже предложили
        smart.topic_dish, smart.dishes = "", []
    if smart.ask and not smart.topic_dish and not smart.dishes:
        smart.topic_dish = ruled.topic_dish
    if "sugar" in smart.exclude and "sugar" not in ruled.exclude:
        smart.exclude.remove("sugar")  # «капучино без сахара»: это просьба к бариста, а не диета
    smart.exclude = list(dict.fromkeys(smart.exclude + ruled.exclude))
    if ruled.part_n:  # «нас 8, трое не едят мясо»: модель относит ограничение ко всем
        smart.part_n, smart.part_exclude = ruled.part_n, ruled.part_exclude
        smart.exclude = [e for e in smart.exclude if e not in ruled.part_exclude or e in ruled.exclude]
        smart.want = [w for w in smart.want if w != "veg"]
        if smart.people == ruled.part_n:
            smart.people = ruled.people
    if ruled.allergy and ruled.exclude and "аллерг" in fold(smart.comment):
        smart.comment = ""  # ограничение уже записано, второй раз в комментарий не пишем
    if ruled.has("show_cart") and ctx.has_cart and not (ruled.dishes or ruled.topic_dish):  # «сколько всего выходит?»: это корзина, а не цена блюда
        smart.topic = smart.topic_dish = ""
        smart.dishes, smart.intents = [], ["show_cart"]
    if smart.topic in ASK_TOPICS and not ruled.dishes:
        smart.dishes = []  # «сколько стоит плов?»: вопрос о блюде сам по себе не заказ
    if smart.topic and "question" not in smart.intents:
        smart.add("question")
    if smart.dishes and not smart.has("order_dish", "replace_dish", "question"):
        smart.add("order_dish")
    if not smart.lang:
        smart.lang = ruled.lang
    return smart.clean()
