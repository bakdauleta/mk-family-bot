"""Точность понимания в процентах.

python -m scripts.eval_parser            парсер правил
python -m scripts.eval_parser --claude   ещё и Claude (нужен ANTHROPIC_API_KEY, запросы платные, около цента за прогон)
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from app.config import get_settings
from app.db import Base, engine, session_scope
from app.importer import import_menu
from app.menu import Catalog
from app.parser.llm import ClaudeParser, HybridParser, merge
from app.parser.rules import RuleParser
from app.parser.schema import Context
from tests.parser_cases import CASES, check


def context(pending: str) -> Context:
    return Context(pending=pending, options_count={"choice": 6, "proposal": 2}.get(pending, 0), has_proposal=pending == "proposal",
                   known_dishes=["Плов чайханский", "Салат «Ачичук»", "Рис"] if pending == "proposal" else [])


def run(name: str, parse, workers: int) -> None:
    started = time.perf_counter()

    def one(case):
        text, pending, expected = case
        try:
            return case, check(parse(text, context(pending)), expected)
        except Exception as exc:
            return case, [f"ошибка {type(exc).__name__}: {str(exc)[:120]}"]

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(one, CASES))
    good = sum(1 for _, bad in results if not bad)
    print(f"\n{name}: {good} из {len(CASES)} ({good / len(CASES):.0%}), {time.perf_counter() - started:.1f} с")
    for (text, pending, _), bad in results:
        if bad:
            print(f"  ✗ [{pending or 'начало'}] {text}: {'; '.join(bad)}")


def main() -> None:
    settings = get_settings()
    Base.metadata.create_all(engine())
    with session_scope() as s:
        import_menu(s, settings.menu_xlsx)
    with session_scope() as s:
        rules = RuleParser(Catalog.load(s))
    run("Правила", rules.parse, 1)
    if "--claude" in sys.argv:
        if not settings.anthropic_api_key:
            sys.exit("Задайте ANTHROPIC_API_KEY в .env")
        claude = ClaudeParser(settings)
        run(f"{settings.anthropic_model} сам по себе", claude.parse, 4)
        run("Связка, как в боте", lambda t, c: merge(claude.parse(t, c), rules.parse(t, c), c), 4)
        hybrid = HybridParser(rules, claude)
        skipped = sum(1 for t, pend, _ in CASES if rules.parse(t, context(pend)).sure)
        print(f"\nБез обращения к AI разбирается {skipped} из {len(CASES)} фраз. Режим: {hybrid.status.mode}")


if __name__ == "__main__":
    main()
