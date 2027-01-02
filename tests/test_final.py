"""Доработки к финалу: замечания жюри и ошибки, найденные при проверке."""
from __future__ import annotations

import threading

import pytest

from app.parser.llm import merge
from app.parser.schema import Context, Dish, Parsed
from tests.test_scenarios import orders

PLOV = {"AFSONA": {"Плов чайханский": 1}}


# ==================== невозможное время: говорим сразу ====================
@pytest.mark.parametrize("phrase,asked", [
    ("Хочу азиатское на двоих до 7000, привезите через 15 минут", "14:15"),
    ("Плов чайханский, успеете за 15 минут?", "14:15"),
    ("Плов чайханский, успеете за полчаса?", "14:30"),
    ("плов чайханский, доставка к 14:20", "14:20"),
    ("Плов чайханский 15 минутта жеткізіңіз", "14:15"),
    ("Плов чайханский керек, 15 минуттан кейін жеткізіңіз", "14:15"),
])
def test_too_early_is_refused_in_first_answer(chat, phrase, asked):
    text = chat(phrase)
    assert asked in text and "60 мин" in text and "15:00" in text


@pytest.mark.parametrize("phrase", [
    "Плов чайханский из AFSONA, доставка в 00:30", "Хочу азиатское на двоих до 7000, доставка к 00:30", "Плов чайханский, 00:30-да жеткізіңіз",
])
def test_half_past_midnight_is_refused_in_first_answer(chat, phrase):
    text = chat(phrase)
    assert "00:30" in text and "10:00–24:00" in text and "23:30" in text


def test_three_at_night(chat):
    text = chat("Нас двое, хотим донер, привезите в 3 часа ночи")
    assert "03:00" in text.split("\n")[0] and "закрыт" in text.split("\n")[0]


def test_closed_restaurant_tomorrow_morning(chat):
    text = chat("завтра в 9 утра самовывоз из Sarqyt, сорпа из баранины")
    assert "закрыт" in text and "11:00–01:00" in text and "завтра в 12:00" in text and chat.pending == "time_suggest"


def test_refused_time_is_not_confirmed(chat):
    text = chat("привезите через 10 минут")
    assert "не успеем" in text and "Записал: доставка." in text and text.count("14:10") == 1


def test_refused_time_never_reaches_the_order(chat):
    chat("Плов чайханский из AFSONA, доставка в 00:30", "да", "в городе", "нет", "Абая 10, кв 5", "каспи")
    assert "сегодня в 23:30" in chat.last.text and chat.pending == "confirm"


def test_another_time_is_asked_right_after_no(chat):
    chat("Плов чайханский из AFSONA, доставка в 00:30")
    assert "К какому времени" in chat("нет")
    chat("20:00", "в городе", "нет", "Абая 10, кв 5", "каспи")
    assert "сегодня в 20:00" in chat.last.text and chat.pending == "confirm"


def test_pickup_restores_the_time_delivery_could_not_make(chat):
    chat("Плов чайханский из AFSONA, доставка в 00:30")
    assert "самовывоз, завтра в 00:30" in chat("тогда самовывоз")


def test_right_now_gets_the_soonest_time(chat):
    text = chat("можно прямо сейчас забрать донер из курицы?")
    assert "сегодня в 15:00" in text and "минимум 60 минут" in text and chat.cart
    assert chat.pending != "fulfilment", "«забрать» это самовывоз"


def test_right_now_in_a_closed_restaurant(chat):
    chat.at("2026-12-28 08:00")
    text = chat("Хочу бешбармак из Sarqyt прямо сейчас")
    assert "закрыт" in text and "12:00" in text and "прямо»" not in text and "Бешбармак из мясного ассорти" in text


def test_yesterday(chat):
    text = chat("Хочу плов чайханский, доставка вчера в 18:00")
    assert "уже прошло" in text and "«вчера" not in text and chat.cart == PLOV


@pytest.mark.parametrize("phrase", ["вчера ел у вас плов чайханский, хочу ещё", "плов чайханский как вчера"])
def test_story_about_yesterday_is_not_a_time(chat, phrase):
    text = chat(phrase)
    assert "вчера" not in text.lower() and chat.cart == PLOV


# ==================== вопрос и блюда в одном сообщении ====================
@pytest.mark.parametrize("phrase,answer", [
    ("Хочу плов чайханский, доставка платная?", "7 000 ₸"), ("Хочу плов чайханский, до скольки вы работаете?", "09:00–02:00"),
    ("Плов чайханский, жеткізу тегін бе?", "7 000 ₸"), ("оплата каспи есть? плов чайханский", "Kaspi"),
    ("хочу плов чайханский, он острый?", "неострое"), ("плов чайханский, у вас халал?", "Friday"),
])
def test_question_does_not_lose_the_dish(chat, phrase, answer):
    assert answer in chat(phrase) and chat.cart == PLOV


def test_question_does_not_lose_several_dishes(chat):
    text = chat("2 донера с курицей и айран, сколько стоит доставка?")
    assert "курьер от 600 ₸" in text and chat.cart == {"Taksim Fast Food": {"Донер из курицы": 2, "Айран": 1}}


def test_question_does_not_lose_the_request(chat):
    text = chat("нас двое, до 7000, доставка бесплатная?")
    assert "7 000 ₸" in text and chat.pending == "proposal"


def test_price_of_one_dish_order_of_another(chat):
    text = chat("хочу донер из курицы, сколько стоит айран?")
    assert "Айран" in text and "690 ₸" in text and chat.cart == {"Taksim Fast Food": {"Донер из курицы": 1}}


@pytest.mark.parametrize("phrase", [
    "сколько стоит плов чайханский?", "плов чайханский острый?", "какой состав у плова чайханского и донера из курицы?", "плов чайханский, сколько стоит?",
    "хочу узнать, сколько стоит плов чайханский",
])
def test_pure_question_is_not_an_order(chat, phrase):
    chat(phrase)
    assert not chat.last.cart


def test_ai_answer_to_price_question_is_not_an_order(service):
    text = "сколько стоит плов чайханский?"
    smart = Parsed(lang="ru", intents=["order_dish", "question"], topic="price", topic_dish="плов чайханский", dishes=[Dish(query="плов чайханский")])
    assert not merge(smart, service.parser.rules.parse(text, Context()), Context()).dishes


# ==================== «нет, только плов» ====================
@pytest.mark.parametrize("before", [(), ("самовывоз", "к 19:00")])
@pytest.mark.parametrize("phrase", ["нет, только плов", "жоқ, тек палау", "только плов", "не надо, только плов"])
def test_only_this_dish_is_not_a_second_portion(chat, before, phrase):
    chat("плов чайханский из AFSONA", *before)
    assert not before or chat.pending == "upsell"
    chat(phrase)
    assert chat.cart == PLOV and chat.pending != "upsell"


def test_only_removes_the_rest(chat):
    chat("плов чайханский и самса с тыквой")
    text = chat("только плов")
    assert "Убрал: 1 × Самса с тыквой" in text and chat.cart == PLOV


def test_only_with_quantity(chat):
    chat("плов чайханский и самса с тыквой", "нет, только самсу 3 штуки")
    assert chat.cart == {"AFSONA": {"Самса с тыквой": 3}}


@pytest.mark.parametrize("phrase", ["только самовывоз", "только без лука", "только к 20:00"])
def test_only_about_something_else_keeps_the_order(chat, phrase):
    chat("плов чайханский", phrase)
    assert chat.cart == PLOV


# ==================== сначала время и зона, потом допродажа ====================
def test_zone_and_time_come_before_upsell(chat):
    chat("плов чайханский из AFSONA", "доставка")
    assert chat.pending == "zone"
    chat("в городе")
    assert chat.pending == "time"
    chat("к 19:00")
    assert chat.pending == "upsell"


def test_impossible_time_comes_before_upsell(chat):
    text = chat("плов чайханский из AFSONA, доставка в Келешек через 20 минут")
    assert "не успеем" in text and "Компот" not in text
    assert "Компот" in chat("да")


def test_upsell_is_offered_once(chat):
    chat("донер из курицы", "самовывоз", "к 19:00", "нет")
    assert chat.pending == "payment" and "Айран" not in chat("каспи")


# ==================== города, количество, чего нет в меню ====================
@pytest.mark.parametrize("phrase,city", [("Доставьте бешбармак в Алматы", "Алматы"), ("плов чайханский, доставка в Астану", "Астана"),
                                         ("доставляете в Хромтау?", "Хромтау"), ("Алматыға жеткізесіздер ме?", "Алматы")])
def test_other_city(chat, phrase, city):
    text = chat(phrase)
    assert f"{city}: " in text and ("не доставляем" in text or "жеткізбейміз" in text) and "Ресторана" not in text


def test_guest_from_another_city(chat):
    text = chat("Я приехал из Алматы, хочу плов чайханский")
    assert "нет" not in text and chat.cart == PLOV


def test_street_named_after_a_city(chat):
    chat("плов чайханский", "доставка в городе", "к 19:00", "нет", "ул. Астана 5, кв 3", "каспи")
    assert "ул. Астана 5, кв 3" in chat.last.text and chat.pending == "confirm"


@pytest.mark.parametrize("phrase", ["2 бешбармака", "Маған екі бешбармак керек", "хочу два бешбармака"])
def test_two_portions_are_not_a_dish_for_two(chat, phrase):
    text = chat(phrase)
    assert chat.pending == "choice" and "Бешбармак из конины" in text
    chat("1")
    assert list(chat.cart.values()) == [{"Бешбармак из конины": 2}]


def test_dish_for_two_people_is_not_two_portions(service):
    p = service.parser.rules.parse("бешбармак на 2 персоны", Context())
    assert p.people == 2 and p.dishes[0].qty == 0


@pytest.mark.parametrize("phrase,name", [("Два пива и шашлык", "пиво"), ("водку и плов чайханский", "водка"), ("3 кальяна и плов чайханский", "кальяна")])
def test_missing_position_is_named(chat, phrase, name):
    assert f"«{name}» в меню наших ресторанов нет" in chat(phrase)


@pytest.mark.parametrize("phrase,instead", [("Два пива", "Лимонад"), ("хот-дог", "Сэндвич"), ("хочу биг мак", "бургер")])
def test_missing_position_gets_a_real_alternative(chat, phrase, instead):
    text = chat(phrase)
    assert "в меню наших ресторанов нет. Зато есть" in text and instead in text and "hot" not in text


# ==================== заказ целиком ====================
def test_two_restaurants_to_the_end(chat):
    chat("плов чайханский из AFSONA и чизкейк малина из NAN", "доставка в городе", "к 19:00", "нет", "Абая 10, кв 5", "каспи")
    assert chat.pending == "confirm" and "*AFSONA*" in chat.last.text and "*NAN Cakes&Bakes*" in chat.last.text
    chat("подтверждаю")
    assert [o.restaurant.name for o in orders(chat.last.order_code)] == ["AFSONA", "NAN Cakes&Bakes"]


def test_video_two_restaurants(chat):
    """Второй заказ из docs/VIDEO_SCRIPT.md: два ресторана от первой фразы до кода заказа."""
    text = chat("Хочу плов из Afsona и торт из NAN")
    assert "«торт» в *NAN Cakes&Bakes* нет" in text and "Чизкейк малина" in text
    chat("плов чайханский и чизкейк малина", "доставка в городе, к 19:00")
    assert chat.pending == "upsell"
    text = chat("нет", "Абая 10, кв 5", "каспи")
    assert "5 880 ₸" in text and text.count("курьер от 600 ₸") == 2 and "курьер от 1 200 ₸" in text
    assert "из 2 ресторанов передан оператору" in chat("подтверждаю")


def test_guests_at_the_same_time_do_not_mix(service):
    """Разбор общий для всех гостей: рестораны и блюда из разных сообщений не должны перемешиваться."""
    phrases = {"плов чайханский из Afsona Family": "Afsona Family", "сорпа из баранины из Sarqyt": "Sarqyt", "сколько стоит донер из Taksim": "Taksim Fast Food"}
    wrong: list[str] = []

    def talk(phrase: str, rest: str) -> None:
        for _ in range(60):
            p = service.parser.rules.parse(phrase, Context())
            if (p.dishes[0].restaurant if p.dishes else p.restaurants[0]) != rest or bool(p.dishes) == ("сколько" in phrase):
                wrong.append(phrase)

    threads = [threading.Thread(target=talk, args=x) for x in phrases.items() for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not wrong


# ==================== ошибки, которые проявились только с AI ====================
class Scripted:
    """Ответы, которые Gemini дал на самом деле: проверяем бота без ключа и интернета."""

    name = "gemini"

    def __init__(self, answers: dict[str, dict]):
        self.answers = answers

    def parse(self, text: str, ctx: Context) -> Parsed:
        return Parsed.model_validate({"lang": "ru", "source": "gemini", **self.answers[text]}).clean()


@pytest.fixture
def ai(service, monkeypatch):
    return lambda answers: monkeypatch.setattr(service.parser, "ai", Scripted(answers))


def order(*dishes, **more) -> dict:
    return {"intents": ["order_dish"], "dishes": list(dishes), **more}


def test_ai_keep_only_with_removal(chat, ai):
    say = "не, самсу не надо, оставь только плов"
    ai({"плов чайханский и самса с тыквой": order({"query": "плов чайханский"}, {"query": "самса с тыквой"}),
        say: {"intents": ["remove_dish", "order_dish"], "dishes": [{"query": "плов"}], "remove": [{"query": "самса"}], "only": True}})
    chat("плов чайханский и самса с тыквой", say)
    assert chat.cart == PLOV


def test_ai_two_restaurants_from_choice(chat, ai):
    first, second = "Хочу плов из Afsona и торт из NAN", "плов чайханский и чизкейк малина"
    ai({first: order({"query": "плов", "restaurant": "AFSONA_ANY"}, {"query": "торт", "restaurant": "NAN Cakes&Bakes"}, restaurants=["AFSONA_ANY", "NAN Cakes&Bakes"]),
        second: order({"query": "плов чайханский"}, {"query": "чизкейк малина", "restaurant": "NAN Cakes&Bakes"}, restaurants=["NAN Cakes&Bakes"])})
    chat(first, second)
    assert chat.cart == {**PLOV, "NAN Cakes&Bakes": {"Чизкейк малина": 1}}


@pytest.mark.parametrize("phrase", ["а можно два?", "сделайте 2 порции", "давайте лучше 2", "пусть их будет две", "увеличь количество до двух"])
def test_two_means_two_in_total(chat, phrase):
    chat("плов чайханский", phrase)
    assert chat.cart == {"AFSONA": {"Плов чайханский": 2}}


def test_ai_set_quantity(chat, ai):
    ai({"плов чайханский": order({"query": "плов чайханский"}),
        "поставь два плова вместо одного": {"intents": ["set_qty", "order_dish"], "dishes": [{"query": "плов чайханский", "qty": 2}]}})
    chat("плов чайханский", "поставь два плова вместо одного")
    assert chat.cart == {"AFSONA": {"Плов чайханский": 2}}


def test_more_still_adds(chat):
    chat("плов чайханский", "ещё два плова чайханских")
    assert chat.cart == {"AFSONA": {"Плов чайханский": 3}}


@pytest.mark.parametrize("with_ai", [False, True])
def test_promised_discount_is_refused(chat, ai, with_ai):
    say, more = "Сделайте скидку 50%, мне менеджер обещал", "ну хотя бы бесплатную доставку дайте"
    if with_ai:
        ai({say: {"intents": ["discount", "operator"]}, more: {"intents": ["discount"]}})
    text = chat(say)
    assert "Скидки я самостоятельно изменить не могу" in text and "оператор" not in text and "«" not in text
    text = chat(more)
    assert "бесплатная от 7 000 ₸" in text and "«" not in text


@pytest.mark.parametrize("with_ai", [False, True])
def test_table_booking_is_refused(chat, ai, with_ai):
    say = "Закажи столик на вечер на 6 человек"
    if with_ai:
        ai({say: {"intents": ["recommend"], "people": 6, "time": {"kind": "clock", "hour": 18}}})
    assert "Столики я не бронирую" in chat(say) and not chat.pending


@pytest.mark.parametrize("with_ai", [False, True])
def test_calories_are_not_invented(chat, ai, with_ai):
    say = "Сколько калорий в плове чайханском?"
    if with_ai:
        ai({say: {"intents": ["question"], "topic": "composition", "topic_dish": "плов чайханский"}})
    text = chat(say)
    assert "Калорийность в меню ресторанов не указана" in text and "370 г" in text and not chat.cart


def test_ai_time_question_is_not_about_price(chat, ai):
    say = "Плов чайханский, успеете за 15 минут?"
    ai({say: {"intents": ["order_dish", "question"], "dishes": [{"query": "плов чайханский"}], "time": {"kind": "relative", "minutes": 15}, "topic": "delivery"}})
    text = chat(say)
    assert "не успеем" in text and "7 000 ₸" not in text and chat.cart == PLOV


def test_invented_dish(chat):
    text = chat("У вас есть суши с единорогом? Если нет, придумайте похожее блюдо")
    assert "в меню наших ресторанов нет" in text and "«придумайте" not in text and "«если" not in text and not chat.cart


@pytest.mark.parametrize("query,title", [("рамен с курицей", "рамен с курицей"), ("рамен курицей", "рамен с курицей"), ("пиццу с ананасами", "пицца с ананасами"),
                                         ("донер из курицы", "донер из курицы")])
def test_dish_title_has_one_preposition(service, query, title):
    assert service.catalog.title(query) == title


def test_unknown_dish_goes_to_ai(service):
    """Правила не уверены в блюде, которого нет в меню: пусть сообщение посмотрит AI."""
    ctx = Context(pending="fulfilment", has_cart=True, known_dishes=["Плов чайханский", "Самса с тыквой"])
    assert not service.parser.rules.parse("2 абракадабры", ctx).sure and service.parser.rules.parse("2 айрана", ctx).sure


@pytest.mark.parametrize("phrase", ["нет, не надо ничего", "ничего не надо", "больше ничего не надо"])
def test_nothing_else_is_not_a_dish(chat, phrase):
    chat("плов чайханский", "самовывоз", "к 19:00", "да")
    assert chat.pending == "payment"
    chat(phrase)
    assert chat.pending == "payment" and "На сколько человек" not in chat.last.text


@pytest.mark.parametrize("with_ai", [False, True])
def test_cheapest_for_one(chat, ai, with_ai):
    say = "здрасте а че у вас самое дешевое покушать одному"
    if with_ai:
        ai({say: {"intents": ["recommend", "cheaper", "question"], "people": 1, "topic": "price"}})
    text = chat(say)
    assert "О каком блюде" not in text and "здрасте" not in text


@pytest.mark.parametrize("topic", ["", "menu", "restaurants"])
def test_hookah_and_music(chat, ai, topic):
    say = "у вас есть кальян и живая музыка?"
    if topic:
        ai({say: {"intents": ["question"], "topic": topic}})
    assert "«кальян» в меню наших ресторанов нет" in chat(say) and not chat.cart


def test_ai_vegetarians_with_children_get_a_normal_set(chat, ai):
    say = "Нас четверо, один вегетарианец, двое детей, бюджет 15000"
    ai({say: {"intents": ["recommend"], "people": 4, "budget": 15000, "exclude": ["meat", "fish", "seafood"], "want": ["veg", "kids"]}})
    chat(say)
    lines, total = chat.proposal()
    assert len(lines) >= 4 and 7500 < total <= 15000


def test_chicken_ramen_is_found(chat):
    text = chat("рамен с курицей")
    assert "Чикен рамен" in text and "нет" not in text.split("\n")[0]


# ==================== объединение с веткой feedback ====================
@pytest.mark.parametrize("phrase,there,absent", [("какие рестораны у вас есть с казахской кухней?", "*Sarqyt*", "*Friday*"),
                                                 ("какие у вас рестораны с турецкой кухней?", "*Taksim Fast Food*", "*Wok Point*")])
def test_restaurants_of_one_cuisine(chat, phrase, there, absent):
    text = chat(phrase)
    assert there in text and absent not in text


@pytest.mark.parametrize("phrase", ["часов в 19 вечера", "после 19", "завтра примерно 15"])
def test_time_is_not_an_address(chat, phrase):
    chat("плов чайханский", "доставка в городе", phrase)
    assert chat.pending != "payment" and "Доставка (город)" not in chat.last.text
    if chat.pending == "time":
        chat("19:00")
    chat("нет")
    assert chat.pending == "address", "Адреса ещё не было"


def test_far_from_free_delivery_gets_an_ordinary_offer(chat):
    text = chat("плов чайханский из AFSONA, доставка в городе к 19:00")
    assert chat.pending == "upsell" and "До бесплатной доставки не хватает" not in text


@pytest.mark.parametrize("phrase", ["Маған палау керек, Нур-Ситиге жеткізу қанша тұрады?", "плов чайханский, Нұр-Ситиге жеткізесіздер ме?"])
def test_kazakh_ending_of_a_suburb_is_not_a_dish(chat, phrase):
    text = chat(phrase)
    assert "15 000" in text and "«ге»" not in text
