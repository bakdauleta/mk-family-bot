"""Ядро без диалога: импорт, цены, часы работы, доставка, подбор."""
from __future__ import annotations

import random
import shutil
from datetime import datetime, timedelta

import openpyxl
import pytest
from sqlalchemy import func, select

from app import clock
from app.db import session_scope
from app.importer import ImportError_, import_menu
from app.models import Branch, MenuItem, MenuTag, Restaurant
from app.recommend import Prefs
from tests.conftest import XLSX


def dt(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=clock.tz())


# ---------- импорт ----------
def test_all_763_rows_match_excel(service, excel):
    assert len(excel) == 763 == len(service.catalog.items)
    with session_scope() as s:
        for m in s.scalars(select(MenuItem)):
            row = excel[m.id]
            assert m.price_kzt == int(row["price_kzt"]), m.id
            assert m.name == row["name"].strip() and m.restaurant.name == row["restaurant"], m.id
            assert m.composition == row["composition"] and m.portion == (str(row["portion"]) if row["portion"] is not None else None), m.id
            assert m.old_price_kzt == (int(row["old_price_kzt"]) if row["old_price_kzt"] is not None else None), m.id
        assert s.scalar(select(func.count()).select_from(Restaurant)) == 8
        assert s.scalar(select(func.count()).select_from(Branch)) == 9


def test_import_is_repeatable(service):
    with session_scope() as s:
        assert import_menu(s, str(XLSX)).skipped
        before = s.scalar(select(func.count()).select_from(MenuTag))
        report = import_menu(s, str(XLSX), force=True)
        s.flush()
        assert report.items == 763 and s.scalar(select(func.count()).select_from(MenuTag)) == before


def test_broken_price_is_rejected(service, tmp_path):
    path = tmp_path / "broken.xlsx"
    shutil.copy(XLSX, path)
    wb = openpyxl.load_workbook(path)
    wb["menu"]["E5"] = -100
    wb.save(path)
    with pytest.raises(ImportError_):
        with session_scope() as s:
            import_menu(s, str(path))
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(MenuItem)) == 763, "Плохой файл не должен портить базу"


def test_unknown_stays_unknown(service):
    """Предположения по рецепту не превращаются в факты."""
    item = next(i for i in service.catalog.items.values() if i.name == "Люля кебаб из курицы" and i.restaurant == "Afsona Family")
    assert item.description is None and "description" not in item.tags.values()
    assert all(source == "recipe" for tag, source in item.tags.items() if tag.startswith("maybe_"))


# ---------- поиск ----------
@pytest.mark.parametrize("query,expected", [
    ("плов чайханский", "Плов чайханский"), ("чайханский плов", "Плов чайханский"), ("лагман гуйру", "Лагман гуйру"),
    ("чизкейк малина", "ЧИЗКЕЙК МАЛИНА"), ("бешпармак из осетрины", "Бешбармак из осетрины"), ("cheeseburger", "Cheeseburger"),
    ("манты с тыквой", "Манты с тыквой"), ("5 сыров", "ПИЦЦЕТА 5 СЫРОВ"), ("дөнер из курицы", "Донер из курицы"),
])
def test_search_finds(service, query, expected):
    assert expected in [i.name for i, _ in service.catalog.search(query)]


@pytest.mark.parametrize("query", ["рибай", "устрицы", "фуа гра", "хот дог", "пепси", "борщ с пампушками из утки", "0", "12345", "qwerty", ""])
def test_search_does_not_invent(service, query):
    assert service.catalog.search(query) == []


def test_every_item_is_findable_by_its_name(service):
    lost = [i.name for i in service.catalog.items.values()
            if i.id not in {x.id for x, _ in service.catalog.search(i.name, [i.restaurant], limit=60)}]
    assert not lost, lost[:10]


# ---------- время ----------
def test_open_hours_across_midnight(service):
    sch = service.schedule
    assert sch.is_open("AFSONA", dt("2026-12-29 01:59")) and not sch.is_open("AFSONA", dt("2026-12-29 02:00"))
    assert sch.is_open("Friday", dt("2026-12-28 23:59")) and not sch.is_open("Friday", dt("2026-12-29 00:00"))
    assert not sch.is_open("Sarqyt", dt("2026-12-28 10:59")) and sch.is_open("Sarqyt", dt("2026-12-28 11:00"))


@pytest.mark.parametrize("rest,how,now,expected", [
    ("Taksim Fast Food", "delivery", "2026-12-28 14:00", "2026-12-28 15:00"),
    ("Taksim Fast Food", "delivery", "2026-12-28 08:00", "2026-12-28 11:00"),  # кухня с 10:00 + 60 минут
    ("NAN Cakes&Bakes", "delivery", "2026-12-28 06:00", "2026-12-28 10:00"),  # кухня с 07:00, но доставка с 10:00
    ("NAN Cakes&Bakes", "pickup", "2026-12-28 06:00", "2026-12-28 08:00"),
    ("AFSONA", "delivery", "2026-12-28 23:00", "2026-12-29 00:00"),
    ("AFSONA", "delivery", "2026-12-28 23:01", "2026-12-29 10:00"),
    ("AFSONA", "pickup", "2026-12-29 00:59", "2026-12-29 01:59"),
    ("AFSONA", "pickup", "2026-12-29 01:01", "2026-12-29 10:00"),
    ("Traveler's Coffee", "pickup", "2026-12-29 00:30", "2026-12-29 01:30"),  # открыт только второй адрес
])
def test_earliest(service, rest, how, now, expected):
    assert service.schedule.earliest(rest, how, dt(now))[0] == dt(expected)


def test_no_slot_is_ever_illegal(service):
    """Случайные моменты: принятое время всегда не раньше чем через 60 минут и внутри часов работы."""
    rnd = random.Random(7)
    sch = service.schedule
    for _ in range(1500):
        now = dt("2026-12-28 00:00") + timedelta(minutes=rnd.randrange(0, 3 * 1440))
        rest, how = rnd.choice(list(service.catalog.restaurants)), rnd.choice(["delivery", "pickup"])
        early, _b = sch.earliest(rest, how, now)
        assert early >= now + timedelta(minutes=60) and sch.check(rest, how, early, now).ok
        at = now + timedelta(minutes=rnd.randrange(-120, 2 * 1440))
        res = sch.check(rest, how, at, now)
        if res.ok:
            assert at >= early
            assert sch.is_open(rest, at - timedelta(minutes=1))
            if how == "delivery":
                assert at.hour >= 10 or (at.hour, at.minute) == (0, 0)
        else:
            assert sch.check(rest, how, res.nearest, now).ok, (rest, how, now, at, res)


# ---------- доставка ----------
@pytest.mark.parametrize("total,zone,free,missing", [
    (6999, "city", False, 1), (7000, "city", True, 0), (14999, "suburb", False, 1), (15000, "suburb", True, 0), (7000, "suburb", False, 8000),
])
def test_delivery_thresholds(service, total, zone, free, missing):
    q = service.delivery.quote(total, zone)
    assert (q.free, q.missing, q.courier_from) == (free, missing, 0 if free else 600)


# ---------- подбор ----------
def test_sets_never_break_rules(service):
    """Сотни случайных запросов: набор всегда из базы, в бюджете, хватает на всех и без исключённых блюд."""
    rnd = random.Random(42)
    rec, cat = service.recommender, service.catalog
    now = dt("2026-12-28 14:00")
    produced = 0
    for _ in range(250):
        people = rnd.choice([1, 1, 2, 2, 3, 4, 5, 6, 8, 12, 20, 45])
        budget = rnd.choice([None, people * rnd.randrange(300, 9000)])
        prefs = Prefs(people=people, budget=budget, exclude=set(rnd.sample(["spicy", "dairy", "nuts", "fish", "beef"], rnd.choice([0, 0, 1, 2]))),
                      cuisines=rnd.choice([[], [], ["asian"], ["kazakh"], ["uzbek"], ["turkish"], ["fastfood"], ["european"]]))
        for p in rec.propose(prefs, now):
            produced += 1
            items = [(cat.get(i), q) for i, q in p.lines]
            assert all(i.restaurant == p.restaurant for i, _ in items)
            assert p.total == sum(i.price * q for i, q in items)
            assert budget is None or p.total <= budget
            assert sum(i.serves * q for i, q in items if i.role in ("main", "combo", "soup", "breakfast")) >= people
            for ex in prefs.exclude:
                assert not any(i.has(ex, f"maybe_{ex}") for i, _ in items)
    assert produced > 250


def test_upsell_respects_budget_and_refusals(service):
    rec, cat = service.recommender, service.catalog
    for it in cat.items.values():
        if it.role not in ("main", "combo"):
            continue
        got = rec.upsell(it.restaurant, [(it.id, 1)], set(), set(), 1, 1500)
        assert got, it.name
        item, qty, fits = got
        assert item.restaurant == it.restaurant and item.id != it.id
        assert fits == (item.price * qty <= 1500)
        again = rec.upsell(it.restaurant, [(it.id, 1)], {item.id}, set(), 1, 1500)
        assert again is None or again[0].id != item.id


def test_db_time_is_shown_in_local_hours():
    """Сервер базы живёт по UTC, а оператор должен видеть время Актобе."""
    from datetime import datetime, timezone

    from app import clock

    assert clock.local(datetime(2026, 12, 28, 7, 0, tzinfo=timezone.utc)).strftime("%H:%M") == "12:00"
    assert clock.local(datetime(2026, 12, 28, 12, 0)).strftime("%H:%M") == "12:00"
