"""Парсер на Claude и связка «Claude + правила»."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

from ..config import Settings
from .prompt import output_schema, system_prompt
from .rules import RuleParser
from .schema import Context, Parsed

log = logging.getLogger("mk.parser")


class ClaudeParser:
    def __init__(self, settings: Settings, client=None):
        self.model = settings.anthropic_model
        if client is None:
            from anthropic import Anthropic

            client = Anthropic(api_key=settings.anthropic_api_key, timeout=settings.llm_timeout_sec, max_retries=0)
        self.client = client
        self._system = [{"type": "text", "text": system_prompt(), "cache_control": {"type": "ephemeral"}}]
        self._schema = output_schema()

    def parse(self, text: str, ctx: Context) -> Parsed:
        context = {"pending": ctx.pending, "lang": ctx.lang, "last_bot": ctx.last_bot[-300:], "options_count": ctx.options_count,
                   "in_order": ctx.known_dishes[:15], "local_hour": ctx.hour}
        safe = text.replace("<", "‹").replace(">", "›")  # клиент не может закрыть тег и выйти за границы данных
        response = self.client.messages.create(
            model=self.model,
            max_tokens=900,
            thinking={"type": "disabled"},
            system=self._system,
            output_config={"format": {"type": "json_schema", "schema": self._schema}, "effort": "low"},
            messages=[{"role": "user", "content": f"Контекст: {json.dumps(context, ensure_ascii=False)}\n<client_message>\n{safe}\n</client_message>"}],
        )
        raw = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        parsed = Parsed.model_validate(json.loads(raw))
        parsed.source = "claude"
        return parsed.clean()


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

    Иначе спрашиваем Claude и объединяем: понимание берём у него, а числа, которые он пропустил,
    и признаки атаки добавляем из правил. Любая ошибка API означает ответ правил, а не молчание.
    """

    rules: RuleParser
    claude: ClaudeParser | None = None
    status: ParserStatus = field(default_factory=ParserStatus)
    _broken_until: float = 0.0
    _streak: int = 0

    def __post_init__(self) -> None:
        self.status.mode = "claude+rules" if self.claude else "rules"

    def parse(self, text: str, ctx: Context) -> Parsed:
        ruled = self.rules.parse(text, ctx)
        if self.claude is None or ruled.sure or time.monotonic() < self._broken_until:
            return ruled
        started = time.monotonic()
        try:
            smart = self.claude.parse(text, ctx)
            self._streak = 0
            self.status.last_error = ""
        except Exception as exc:  # сеть, лимиты, неверный ключ, некорректный JSON
            self.status.failures += 1
            self._streak += 1
            self.status.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            log.warning("Claude недоступен, работаю на правилах: %s", self.status.last_error)
            if self._streak >= 3:
                self._broken_until = time.monotonic() + 60  # не заставляем клиентов ждать таймаут на каждом сообщении
                self._streak = 0
            return ruled
        finally:
            self.status.calls += 1
            self.status.last_ms = int((time.monotonic() - started) * 1000)
        return merge(smart, ruled, ctx)


def merge(smart: Parsed, ruled: Parsed, ctx: Context) -> Parsed:
    for intent in ("injection", "discount", "operator"):
        if ruled.has(intent):
            smart.add(intent)
    if smart.has("injection"):
        return Parsed(lang=smart.lang or ruled.lang, intents=["injection"], source=smart.source).clean()
    if not smart.people and ruled.people and ctx.pending in ("", "people", "proposal", "pref"):
        smart.people = ruled.people
    if not smart.budget and ruled.budget and not smart.address:
        smart.budget, smart.budget_per_person = ruled.budget, ruled.budget_per_person
    if not smart.time.kind and ruled.time.kind:
        smart.time = ruled.time
    if not smart.payment:
        smart.payment = ruled.payment
    if not smart.options and ruled.options:
        smart.options = ruled.options
    if ctx.pending == "address" and not smart.address and ruled.address and not smart.topic:
        smart.address = ruled.address
    if ctx.options_count == 0:
        smart.options = []
    smart.exclude = list(dict.fromkeys(smart.exclude + ruled.exclude))
    if smart.topic and "question" not in smart.intents:
        smart.add("question")
    if smart.dishes and not smart.has("order_dish", "replace_dish", "question"):
        smart.add("order_dish")
    if not smart.lang:
        smart.lang = ruled.lang
    return smart.clean()
