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
    chat("берём")
    total = sum(c["total"] for c in chat.last.cart)
    if total < 7000:
        text = chat("к 19:00")
        assert "До бесплатной доставки не хватает" in text and "больше бюджета" in text
        chat("да")
        assert sum(c["total"] for c in chat.last.cart) >= 7000


def test_video_scenario(chat):
    """Сценарий из docs/VIDEO_SCRIPT.md: ровно те сообщения, которые снимаем в WhatsApp."""
    chat.at("2026-12-28 17:30")
    chat("Хочу азиатское на двоих до 7000", "а без острого?")
    assert "К какому времени" in chat("беру, доставка в городе")
    assert "60 минут" in chat("через 10 минут") and "18:30" in chat.last.text
    text = chat("да")
    assert "До бесплатной доставки не хватает 340 ₸. Подойдёт Лепешка (160 г) за 350 ₸: получится 7 010 ₸" in text and "Добавить?" in text
    text = chat("да", "Абая 10, кв 5", "каспи")
    assert "Доставка (город): Абая 10, кв 5" in text and "7 010 ₸" in text and "без острого" in text
    assert "передан оператору" in chat("подтверждаю")


@pytest.mark.parametrize("phrase", ["Абая 10, кв 5", "привезите на Абая 10, кв 5", "Абилкайыр хана 52, кв 14"])
def test_street_is_not_lost(service, phrase):
    from app.parser.schema import Context

    address = service.parser.rules.parse(phrase, Context(pending="upsell")).address
    assert "10, кв 5" in address or "52, кв 14" in address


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
    """Файл, где новые колонки заполнены по-своему: проверяем, что бот берёт их из файла."""
    wb = openpyxl.load_workbook(XLSX)
    ws = wb["menu"]
    start = [c.value for c in ws[1]].index("spiciness") + 1
    for k, name in enumerate(NEW_COLUMNS):
        ws.cell(1, start + k, name)
    for row in range(2, ws.max_row + 1):
        name = str(ws.cell(row, 4).value)
        hot = "кимчи" in name.lower()
        ws.cell(row, 11, "да" if hot else None)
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


def test_real_marks_match_the_file(service, excel):
    items = service.catalog.items
    assert sum(i.has("spicy") for i in items.values()) == 46 and sum(i.has("mild") for i in items.values()) == 717
    for row in excel.values():
        assert items[row["id"]].has("spicy") == (row["spiciness"] == "острое"), row["name"]
        assert items[row["id"]].description == (row["description"].strip() if row["description"] else None)


def test_foreign_descriptions_are_marked(service):
    """В базе две ошибки, о которых предупредили организаторы: описание не от того блюда."""
    unclear = {i.title for i in service.catalog.items.values() if i.has("unclear")}
    assert {"Донер из курицы", "Фетучини кефте"} <= unclear and len(unclear) <= 6


def test_unclear_dish_is_sent_to_operator(chat):
    assert "расходятся" in chat("какой состав у донера из курицы?")
    chat("донер из курицы")
    chat.finish()
    assert any("«Донер из курицы» название и описание в меню расходятся" in line for line in chat.log)


def test_old_file_still_works(tmp_path):
    """Если файл без новых колонок, бот работает и не выдаёт блюда за неострые."""
    tags = compute_tags(restaurant="Wok Point", category="Супы", name="Том-ям", composition=None, spicy=None, protein=None, weight=850)
    assert tags["maybe_spicy"] == "recipe" and "mild" not in tags and "spicy" not in tags


def test_pepper_on_the_side_is_mentioned(service, chat):
    chat("тавук пирзала из Sarqyt, не острое")
    from app.dialog.texts import order_comment

    assert order_comment("ru", ["позвонить заранее"], ["spicy"]) == "позвонить заранее; без острого"
    assert order_comment("ru", ["аллергия: без орехов"], ["nuts"]) == "аллергия: без орехов"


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


# ==================== ограничения и аллергии ====================
def test_ingredient_question_is_not_an_order(chat):
    text = chat("в чизкейке малина есть орехи?")
    assert "ничего не сказано" in text and "Передал вопрос оператору" in text and not chat.last.cart


def test_ingredient_is_quoted_from_the_menu(chat):
    text = chat("есть ли орехи в пахлаве фисташковой?")
    assert "да, орехи есть" in text and "фисташ" in text and "Передал" not in text


def test_question_then_order(chat):
    assert "ничего не сказано" in chat("в плове чайханском есть говядина?")
    chat("беру")
    assert chat.cart == {"AFSONA": {"Плов чайханский": 1}}


def test_allergy_question_is_remembered(chat):
    text = chat("у меня аллергия на молоко, можно мне фетучини альфредо?")
    assert "молочное есть" in text and "пармезаном" in text and not chat.last.cart
    chat("подбери", "на двоих")
    lines, _ = chat.proposal()
    bad = {i.title for i in chat.svc.catalog.items.values() if i.has("dairy", "maybe_dairy")}
    assert not {n for _, n in lines} & bad and "гарантировать" in chat.last.text


def test_intolerance_is_remembered(chat):
    text = chat("ребёнку с непереносимостью молока ваши фетучини альфредо можно?")
    assert "молочное есть" in text and "без молочного" in text and not chat.last.cart


def test_dish_against_allergy_gets_a_warning(chat):
    text = chat("донер из курицы, у меня аллергия на глютен")
    assert "есть глютен" in text and "«лаваша»" in text and "гарантировать отсутствие аллергена я не могу" in text


def test_allergy_after_order(chat):
    chat("плов чайханский", "нет")
    text = chat("у меня аллергия на баранину")
    assert text.count("баранина") == 1 and "убери" in text


def test_operator_sees_limits(chat):
    from tests.test_scenarios import orders

    chat("хани бата чикен, без острого, самовывоз")
    order = orders(chat.finish())[0]
    assert "без острого" in order.comment


def test_ingredient_question_in_kazakh(chat):
    text = chat("чизкейк малина ішінде жаңғақ бар ма?")
    assert "жаңғақ туралы ештеңе айтылмаған" in text and "операторға" in text and not chat.last.cart


@pytest.mark.parametrize("phrase", ["есть рыба?", "в сарките есть конина?", "есть ли у вас что-нибудь из баранины?"])
def test_looking_for_food_is_not_an_ingredient_question(service, phrase):
    from app.parser.schema import Context

    assert not service.parser.rules.parse(phrase, Context()).ask


def test_ai_question_never_fills_the_cart():
    from app.parser.schema import Dish, Parsed

    p = Parsed(lang="ru", intents=["order_dish"], dishes=[Dish(query="плов чайханский", qty=1)], ask=["beef"]).clean()
    assert not p.dishes and p.topic_dish == "плов чайханский" and p.intents == ["question"] and p.topic == "composition"


def test_combo_inherits_limits_from_its_dishes(service):
    """В «Обеде» с пастой карбонара бекон не назван, но отдельная карбонара в этом ресторане с беконом."""
    combo = next(i for i in service.catalog.items.values() if i.restaurant == "Traveler's Coffee" and i.name.startswith("Комбо №1"))
    assert combo.tags["maybe_pork"] == "part"


def test_reason_has_no_empty_words(chat):
    text = chat("салем, хочу бирдене острое на 4 адам, 15 мың")
    assert "Себебі: ащы тағам бар" in text
