"""Замечания жюри к сданной версии: время сразу, блюда вместе с вопросом, «только плов», порядок вопросов."""
from __future__ import annotations

import pytest

from app.parser.llm import merge
from app.parser.schema import Context, Dish, Parsed


@pytest.mark.parametrize("phrase", [
    "Хочу азиатское на двоих до 7000, привезите через 15 минут", "плов чайханский, привезите через 15 минут", "донер через 15 минут",
    "плов чайханский, доставка в городе через 15 минут", "екі адамға азиялық тағам, 15 минуттан кейін жеткізіңіз",
])
def test_15_minutes_in_first_reply(chat, phrase):
    chat.at("2027-01-02 14:00")
    text = chat(phrase)
    assert "60 мин" in text and "15:00" in text


@pytest.mark.parametrize("phrase", ["нас двое, хотим плов, доставка к 00:30", "азиатское на двоих до 7000 без острого, доставка в 00:30",
                                    "плов чайханский, доставка в городе к 00:30"])
def test_night_delivery_in_first_reply(chat, phrase):
    chat.at("2027-01-02 14:00")
    text = chat(phrase)
    assert "10:00–24:00" in text and "00:30" in text


def test_night_pickup_is_allowed(chat):
    chat.at("2027-01-02 22:00")
    chat("плов чайханский, самовывоз в 00:30")
    assert chat.pending not in ("time", "time_suggest"), "AFSONA работает до 02:00"


def test_possible_time_has_no_warning(chat):
    chat.at("2027-01-02 14:00")
    text = chat("плов чайханский, доставка в городе к 19:00")
    assert "не успеем" not in text and "не привезём" not in text and chat.pending == "upsell"


def test_earliest_time_is_real_late_at_night(chat):
    chat.at("2027-01-02 23:15")
    text = chat("плов чайханский, доставка в городе через 15 минут")
    assert "завтра в 10:00" in text and "00:15" not in text


@pytest.mark.parametrize("phrase,cart", [
    ("плов чайханский и узбекскую лепешку, а доставка в Нур-Сити сколько стоит?", {"AFSONA": {"Плов чайханский": 1, "Узбекская лепешка": 1}}),
    ("хочу 2 донера из курицы из Taksim, вы доставляете в Заречный?", {"Taksim Fast Food": {"Донер из курицы": 2}}),
    ("плов чайханский, сколько будет доставка?", {"AFSONA": {"Плов чайханский": 1}}),
    ("плов чайханский, а каспи принимаете?", {"AFSONA": {"Плов чайханский": 1}}),
])
def test_dishes_survive_a_question(chat, phrase, cart):
    text = chat(phrase)
    assert chat.cart == cart
    assert "15 000" in text or "Kaspi" in text


def test_suburb_question_sets_zone(chat):
    chat("плов чайханский, доставляете в Келешек?")
    assert chat.pending != "zone"


@pytest.mark.parametrize("before", [("плов чайханский",), ("плов чайханский", "самовывоз", "к 19:00"), ("плов чайханский и самсу",)])
@pytest.mark.parametrize("phrase", ["нет, только плов", "только плов", "нет, только плов чайханский", "жоқ, тек плов"])
def test_only_plov_is_not_second_portion(chat, before, phrase):
    chat(*before)
    chat(phrase)
    assert chat.cart == {"AFSONA": {"Плов чайханский": 1}} and not chat.last.text.startswith("Не совсем")


def test_only_removes_the_rest(chat):
    chat("плов чайханский и узбекскую лепешку")
    chat("только плов")
    assert chat.cart == {"AFSONA": {"Плов чайханский": 1}}


def test_second_portion_is_still_possible(chat):
    chat("плов чайханский", "ещё один плов чайханский")
    assert chat.cart == {"AFSONA": {"Плов чайханский": 2}}


def test_upsell_comes_after_zone_and_time(chat):
    chat("плов чайханский")
    assert chat.pending == "fulfilment"
    chat("доставка")
    assert chat.pending == "zone"
    chat("в городе")
    assert chat.pending == "time"
    chat("19:00")
    assert chat.pending == "upsell"
    chat("нет")
    assert chat.pending == "address"


def test_address_instead_of_time(chat):
    chat("плов чайханский", "доставка в городе", "Абая 10")
    assert chat.pending == "time"
    chat("19:00", "нет")
    assert chat.pending == "payment", "Адрес уже назван, второй раз не спрашиваем"


def test_two_restaurants_to_the_end(chat):
    chat("плов чайханский из AFSONA и дуэт с курицей из Wok Point", "доставка в городе", "19:00", "нет", "Абая 10, кв 5", "каспи")
    text = chat("подтверждаю")
    assert "из 2 ресторанов" in text and "AFSONA: 3 390 ₸" in text and "Wok Point: 6 490 ₸" in text


def test_ai_answer_keeps_dishes_and_delivery():
    ruled = Parsed(lang="ru", intents=["order_dish", "question"], topic="delivery", dishes=[Dish(query="плов чайханский", qty=1)], only=True)
    smart = Parsed(lang="ru", intents=["question"], topic="price", topic_dish="доставка")
    p = merge(smart, ruled, Context())
    assert p.topic == "delivery" and p.dishes[0].query == "плов чайханский" and p.has("order_dish") and p.only


# ==================== ошибки, которые нашли при сравнении двух версий ====================
def test_espresso_is_not_replaced_silently(chat):
    text = chat("хочу эспрессо")
    assert "нет" in text and "плов" not in text.lower() and not chat.last.cart
    chat("эспрессо тоник")
    assert chat.cart == {"Traveler's Coffee": {"Эспрессо тоник": 1}}


def test_slang_is_not_a_dish(chat):
    chat("бро го 3 донера из курицы, заберу сам")
    assert chat.cart == {"Taksim Fast Food": {"Донер из курицы": 3}}


@pytest.mark.parametrize("phrase,people", [
    ("семья 4 человека, двое детей, до 20000", 4), ("нас 4, из них двое детей, до 20000", 4), ("нас четверо, включая 2 детей", 4),
    ("2 взрослых и 2 детей, до 20000", 4), ("семья: 2 взрослых и 3 детей", 5), ("нас 4 и 2 детей", 6), ("семья 4 человека плюс 2 детей", 6),
])
def test_children_are_counted_once(service, phrase, people):
    assert service.parser.rules.parse(phrase, Context()).people == people
