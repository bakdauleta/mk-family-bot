"""Обновлённый кейс от 27 декабря: новые колонки базы и примеры ответов из текста задания."""
from __future__ import annotations

import openpyxl
import pytest
from sqlalchemy import create_engine, inspect, text

from app import db
from app.importer import NEW_COLUMNS, import_menu
from app.menu import Catalog
from app.tagging import compute_tags
from tests.conftest import XLSX


# ==================== примеры из кейса ====================
def test_pizza_with_pineapple_from_sarqyt(chat):
    text = chat("хочу пиццу с ананасами из Sarqyt")
    assert "«пицца с ананасами» в *Sarqyt* нет" in text and "казахская" in text
    assert "В других ресторанах группы такого тоже нет" in text
    assert "Пицца «Маргарита» (520 г) — 2 690 ₸, Wok Point" in text
    assert not chat.last.cart


def test_pizza_with_pineapple_in_kazakh(chat):
    text = chat("Sarqyt-тан ананас қосылған пицца керек")
    assert "Маргарита" in text and "Сок" not in text


@pytest.mark.parametrize("phrase", ["привезите через 10 минут донер", "донер через 10 минут", "10 минуттан кейін донер жеткізіңізші"])
def test_ten_minutes_is_answered_at_once(chat, phrase):
    chat.at("2026-12-28 13:47")
    text = chat(phrase)
    assert "60 мин" in text and "14:50" in text and "Донер из курицы" in text


def test_time_is_not_mentioned_twice(chat):
    chat.at("2026-12-28 13:47")
    chat("плов чайханский из AFSONA", "нет", "самовывоз")
    text = chat("через 10 минут")
    assert text.count("60 мин") <= 1 and "14:" in text


def test_free_delivery_hint(chat):
    chat.at("2026-12-28 13:47")
    chat("нас двое, хотим поесть на 6000, доставка в город", "без острого")
    text = chat("берём")
    total = sum(c["total"] for c in chat.last.cart)
    if total < 7000:
        assert "До бесплатной доставки не хватает" in text and "больше бюджета" in text
        chat("да")
        assert sum(c["total"] for c in chat.last.cart) >= 7000


def test_upsell_is_never_a_sauce(service):
    rec, cat = service.recommender, service.catalog
    for rest in cat.restaurants:
        for main in [i for i in cat.of(rest) if i.role in ("main", "soup", "combo")][:40]:
            got = rec.upsell(rest, [(main.id, 1)], set(), set(), 1, None)
            assert got and got[0].role != "sauce" and got[0].restaurant == rest


def test_restaurant_choice_is_explained(chat):
    chat.at("2026-12-28 14:00")
    chat("азиатская кухня на двоих до 7000")
    text = chat("без острого") if chat.pending == "pref" else chat.last.text
    assert "Почему он: кухня, как вы просили, набор укладывается в бюджет, сейчас открыт" in text


# ==================== новая база ====================
@pytest.fixture
def new_file(tmp_path):
    """Старый файл с тремя новыми колонками, заполненными для нескольких блюд."""
    wb = openpyxl.load_workbook(XLSX)
    ws = wb["menu"]
    start = ws.max_column + 1
    for k, name in enumerate(NEW_COLUMNS):
        ws.cell(1, start + k, name)
    for row in range(2, ws.max_row + 1):
        name = str(ws.cell(row, 4).value)
        hot = "кимчи" in name.lower()
        ws.cell(row, start, "острое" if hot else "неострое")
        ws.cell(row, start + 1, "кимчи в названии" if hot else None)
        ws.cell(row, start + 2, "Рис, говядина, морковь, лук" if name.startswith("Плов чайханский") else None)
    path = tmp_path / "new.xlsx"
    wb.save(path)
    return path


def test_new_columns_are_imported(service, new_file):
    session = db._factory()
    try:
        import_menu(session, str(new_file))
        items = Catalog.load(session).items.values()
        assert len(items) == 763
        assert all(i.has("spicy") != i.has("mild") for i in items)
        assert not any(i.has("maybe_spicy") for i in items), "Отметка в базе важнее догадки по рецепту"
        plov = next(i for i in items if i.name.startswith("Плов чайханский"))
        assert plov.tags["beef"] == "description" and not plov.has("unknown_meat")
    finally:
        session.rollback()
        session.close()


def test_description_conflict_goes_to_operator():
    args = dict(restaurant="AFSONA", category="Горячие блюда", composition=None, spicy=None, protein=None, weight=300)
    assert "unclear" in compute_tags(name="Шашлык из курицы", description="Сочная баранина на углях", **args)
    assert "unclear" not in compute_tags(name="Шашлык из курицы", description="Куриное филе, лук", **args)
    nuts = compute_tags(name="Салат", description="Руккола, грецкий орех, сыр", **args)
    assert nuts["nuts"] == nuts["dairy"] == "description"


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    """На сервере уже есть таблицы с заказами: новые колонки добавляются без пересоздания базы."""
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    db.Base.metadata.create_all(eng)
    with eng.begin() as c:
        for col in NEW_COLUMNS:
            c.execute(text(f"ALTER TABLE menu_items DROP COLUMN {col}"))
    monkeypatch.setattr(db, "_engine", eng)
    db.create_tables()
    db.create_tables()
    assert set(NEW_COLUMNS) <= {c["name"] for c in inspect(eng).get_columns("menu_items")}
