"""Импорт MK_Family_menu_database.xlsx в базу со сверкой.

Импорт повторяемый: если файл не менялся, ничего не происходит. Если менялся, меню обновляется,
а старые заказы сохраняют свои названия и цены.
"""
from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from . import clock, tagging
from .models import (Branch, CartItem, DeliveryRule, ImportLog, MenuItem, MenuTag, Restaurant)
from .tagging import BASE_PROTEIN, compute_tags

MENU_COLUMNS = ["id", "restaurant", "category", "name", "price_kzt", "old_price_kzt", "portion", "weight_g",
                "volume_ml", "composition", "spicy", "main_protein_auto", "source_url"]
# Есть только в базе от 27 декабря. Со старым файлом бот тоже работает, просто меньше знает об остроте и составе.
NEW_COLUMNS = ["spiciness", "spiciness_note", "description"]


class ImportError_(RuntimeError):
    """Файл меню не прошёл проверку."""


@dataclass
class ImportReport:
    items: int = 0
    restaurants: int = 0
    branches: int = 0
    skipped: bool = False
    protein_unconfirmed: list[str] = field(default_factory=list)
    protein_added: list[str] = field(default_factory=list)


def _rows(wb, sheet: str) -> list[dict]:
    ws = wb[sheet]
    it = ws.iter_rows(values_only=True)
    header = [str(h) for h in next(it)]
    return [dict(zip(header, r)) for r in it if any(v is not None for v in r)]


def _s(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def import_menu(session: Session, path: str, force: bool = False) -> ImportReport:
    # В отпечаток входят и правила тегов: поправили правила, теги пересчитаются при следующем запуске.
    digest = hashlib.sha256(Path(path).read_bytes() + Path(tagging.__file__).read_bytes()).hexdigest()
    last = session.scalar(select(ImportLog).order_by(ImportLog.id.desc()).limit(1))
    have = session.scalar(select(func.count()).select_from(MenuItem)) or 0
    if not force and last and last.file_hash == digest and have == last.items:
        return ImportReport(items=have, skipped=True,
                            restaurants=session.scalar(select(func.count()).select_from(Restaurant)) or 0,
                            branches=session.scalar(select(func.count()).select_from(Branch)) or 0)

    wb = openpyxl.load_workbook(path, read_only=False, data_only=True)
    menu, rests, delivery = _rows(wb, "menu"), _rows(wb, "restaurants"), _rows(wb, "delivery")
    _validate(menu, rests)

    report = ImportReport(items=len(menu))
    existing = {r.name: r for r in session.scalars(select(Restaurant))}
    session.execute(delete(MenuTag))
    session.execute(delete(Branch))
    session.execute(delete(DeliveryRule))
    for row in rests:
        name = _s(row["name"])
        if name not in existing:
            existing[name] = Restaurant(name=name, cuisine=_s(row["cuisine"]) or "")
            session.add(existing[name])
        existing[name].cuisine = _s(row["cuisine"]) or ""
        session.flush()
        session.add(Branch(restaurant_id=existing[name].id, address=_s(row["address"]), opens=_s(row["opens"]),
                           closes=_s(row["closes"]), hours_source=_s(row["hours_source"])))
        report.branches += 1
    for row in delivery:
        session.add(DeliveryRule(parameter=_s(row["parameter"]), value=_s(row["value"]) or ""))

    new_ids = {_s(r["id"]) for r in menu}
    gone = set(session.scalars(select(MenuItem.id))) - new_ids
    if gone:
        session.execute(delete(CartItem).where(CartItem.item_id.in_(gone)))
        session.execute(delete(MenuItem).where(MenuItem.id.in_(gone)))
    for row in menu:
        data = dict(
            restaurant_id=existing[_s(row["restaurant"])].id, category=_s(row["category"]), name=_s(row["name"]),
            price_kzt=int(row["price_kzt"]),
            old_price_kzt=int(row["old_price_kzt"]) if row["old_price_kzt"] is not None else None,
            portion=_s(row["portion"]), weight_g=row["weight_g"], volume_ml=row["volume_ml"],
            composition=_s(row["composition"]), spicy=_s(row["spicy"]),
            main_protein_auto=_s(row["main_protein_auto"]), source_url=_s(row["source_url"]),
            **{c: _s(row.get(c)) for c in NEW_COLUMNS},
        )
        item_id = _s(row["id"])
        if session.get(MenuItem, item_id):
            session.execute(update(MenuItem).where(MenuItem.id == item_id).values(**data))
        else:
            session.add(MenuItem(id=item_id, **data))
    session.flush()

    for row in menu:
        item_id, name = _s(row["id"]), _s(row["name"])
        tags = compute_tags(restaurant=_s(row["restaurant"]), category=_s(row["category"]), name=name,
                            composition=_s(row["composition"]), spicy=_s(row["spicy"]),
                            protein=_s(row["main_protein_auto"]), weight=row["weight_g"],
                            spiciness=_s(row.get("spiciness")), description=_s(row.get("description")))
        for tag, source in tags.items():
            session.add(MenuTag(item_id=item_id, tag=tag, source=source))
        ours = {t for t in tags if t in BASE_PROTEIN.values()}
        base = BASE_PROTEIN.get(_s(row["main_protein_auto"]) or "")
        if base and base not in ours:
            report.protein_unconfirmed.append(f"{item_id} {name}: {row['main_protein_auto']}")
        if ours and not base:
            report.protein_added.append(f"{item_id} {name}: {', '.join(sorted(ours))}")

    session.add(ImportLog(file_hash=digest, items=len(menu), created_at=clock.now()))
    report.restaurants = len({_s(r["name"]) for r in rests})
    session.flush()
    return report


def _validate(menu: list[dict], rests: list[dict]) -> None:
    problems: list[str] = []
    missing = [c for c in MENU_COLUMNS if menu and c not in menu[0]]
    if missing:
        raise ImportError_(f"В листе menu нет колонок: {missing}")
    dup = [k for k, v in Counter(r["id"] for r in menu).items() if v > 1]
    if dup:
        problems.append(f"повторяются id: {dup[:5]}")
    names = {_s(r["name"]) for r in rests}
    unknown = {_s(r["restaurant"]) for r in menu} - names
    if unknown:
        problems.append(f"в меню есть рестораны без часов работы: {unknown}")
    for r in menu:
        price = r["price_kzt"]
        if not isinstance(price, (int, float)) or price <= 0 or price != int(price):
            problems.append(f"{r['id']}: цена {price!r}")
        if not _s(r["name"]):
            problems.append(f"{r['id']}: пустое название")
    counts = Counter(_s(r["restaurant"]) for r in menu)
    for r in rests:
        if r.get("positions") is not None and counts[_s(r["name"])] != int(r["positions"]):
            problems.append(f"{r['name']}: в списке {r['positions']} позиций, в меню {counts[_s(r['name'])]}")
    if problems:
        raise ImportError_("Меню не прошло проверку: " + "; ".join(problems[:10]))


def main() -> None:
    from .config import get_settings
    from .db import create_tables, session_scope

    create_tables()
    with session_scope() as s:
        rep = import_menu(s, get_settings().menu_xlsx, force=True)
        print(f"Импортировано: {rep.items} позиций, {rep.restaurants} ресторанов, {rep.branches} адресов")
        print(f"Белок из базы не подтверждён названием: {len(rep.protein_unconfirmed)}")
        for line in rep.protein_unconfirmed:
            print("  -", line)
        print(f"Белок добавлен по названию: {len(rep.protein_added)}")
        for line in rep.protein_added:
            print("  -", line)


if __name__ == "__main__":
    main()
