"""Кнопки быстрых ответов для веб-чата. Нажатие отправляет текст кнопки как обычное сообщение."""
from __future__ import annotations

from .state import State

QUICK = {
    "ru": {"proposal": ["Беру", "Дешевле", "Другой вариант", "Без острого"], "low_budget": ["Беру", "Другой вариант"],
           "pref": ["Без острого", "Можно острое", "Без разницы"], "people": ["1", "2", "4", "6"], "upsell": ["Да", "Нет"],
           "budget_over": ["Да, оставляем", "Нет"], "fulfilment": ["Доставка", "Самовывоз"], "zone": ["В городе", "За городом"],
           "branch": ["1", "2"], "afsona": ["1", "2"], "time": ["Как можно скорее"], "time_suggest": ["Да", "Другое время"],
           "payment": ["Kaspi", "Картой", "Наличными"], "confirm": ["Подтверждаю", "Изменить"]},
    "kk": {"proposal": ["Аламын", "Арзанырақ", "Басқа нұсқа", "Ащысыз"], "low_budget": ["Аламын", "Басқа нұсқа"],
           "pref": ["Ащысыз", "Ащы болады", "Бәрібір"], "people": ["1", "2", "4", "6"], "upsell": ["Иә", "Жоқ"],
           "budget_over": ["Иә", "Жоқ"], "fulfilment": ["Жеткізу", "Өзім аламын"], "zone": ["Қала ішінде", "Қала сыртында"],
           "branch": ["1", "2"], "afsona": ["1", "2"], "time": ["Мүмкіндігінше тез"], "time_suggest": ["Иә", "Басқа уақыт"],
           "payment": ["Kaspi", "Карта", "Қолма-қол"], "confirm": ["Растаймын", "Өзгерту"]},
}


def quick_replies(lang: str, st: State) -> list[str]:
    items = QUICK[lang].get(st.pending, [])
    if "spicy" in st.exclude and st.pending == "proposal":
        items = [i for i in items if i not in ("Без острого", "Ащысыз")]
    return items
