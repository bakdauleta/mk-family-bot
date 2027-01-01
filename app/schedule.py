"""Часы работы и время заказа.

Правила:
- «24:00» в базе значит полночь, «01:00» и «02:00» относятся уже к следующему дню.
- Доставка работает по своим часам (10:00–24:00), поэтому доступное время = пересечение
  часов ресторана и часов доставки. Самовывоз зависит только от часов ресторана.
- Заказ готовится минимум 60 минут, и готовить его начинают не раньше открытия кухни.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .menu import BranchInfo, Catalog

MAX_DAYS_AHEAD = 7


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


@dataclass(frozen=True)
class Window:
    """Один рабочий промежуток: когда кухня открывается и когда заказ можно получить."""

    kitchen_opens: datetime
    start: datetime
    end: datetime
    branch: BranchInfo


@dataclass
class SlotCheck:
    ok: bool
    reason: str = ""  # too_early | closed | delivery_closed | too_far | past
    nearest: datetime | None = None
    branch: BranchInfo | None = None


class Schedule:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.min_minutes = int(catalog.delivery.get("min_minutes", "60"))
        self.delivery_opens = catalog.delivery.get("opens", "10:00")
        self.delivery_closes = catalog.delivery.get("closes", "24:00")

    def _span(self, day: datetime, opens: str, closes: str) -> tuple[datetime, datetime]:
        midnight = day.replace(hour=0, minute=0, second=0, microsecond=0)
        o, c = _minutes(opens), _minutes(closes)
        if c <= o:
            c += 24 * 60
        return midnight + timedelta(minutes=o), midnight + timedelta(minutes=c)

    def is_open(self, restaurant: str, at: datetime) -> bool:
        return any(self.branch_open(b, at) for b in self.catalog.restaurants[restaurant].branches)

    def branch_open(self, branch: BranchInfo, at: datetime) -> bool:
        for shift in (-1, 0):
            o, c = self._span(at + timedelta(days=shift), branch.opens, branch.closes)
            if o <= at < c:
                return True
        return False

    def next_opening(self, restaurant: str, now: datetime) -> datetime:
        starts = []
        for b in self.catalog.restaurants[restaurant].branches:
            for shift in range(0, 3):
                o, _ = self._span(now + timedelta(days=shift), b.opens, b.closes)
                if o > now:
                    starts.append(o)
                    break
        return min(starts)

    def windows(self, restaurant: str, fulfilment: str, now: datetime, branch: BranchInfo | None = None) -> list[Window]:
        branches = [branch] if branch else self.catalog.restaurants[restaurant].branches
        out: list[Window] = []
        for shift in range(-1, MAX_DAYS_AHEAD + 1):
            day = now + timedelta(days=shift)
            for b in branches:
                o, c = self._span(day, b.opens, b.closes)
                start, end = o, c
                if fulfilment == "delivery":
                    # окна доставки за этот и следующий день: ночная смена задевает оба
                    for dshift in (0, 1):
                        do, dc = self._span(day + timedelta(days=dshift), self.delivery_opens, self.delivery_closes)
                        s, e = max(o, do), min(c, dc)
                        if s < e:
                            out.append(Window(o, s, e, b))
                else:
                    out.append(Window(o, start, end, b))
        out.sort(key=lambda w: (w.start, w.end))
        return out

    def _earliest_in(self, w: Window, now: datetime) -> datetime | None:
        ready = max(now, w.kitchen_opens) + timedelta(minutes=self.min_minutes)
        slot = max(ready, w.start)
        return slot if slot <= w.end else None

    def earliest(self, restaurant: str, fulfilment: str, now: datetime,
                 branch: BranchInfo | None = None, not_before: datetime | None = None) -> tuple[datetime, BranchInfo]:
        """Ближайшее возможное время получения заказа."""
        best: tuple[datetime, BranchInfo] | None = None
        for w in self.windows(restaurant, fulfilment, now, branch):
            slot = self._earliest_in(w, now)
            if slot is None:
                continue
            if not_before and slot < not_before:
                if not_before > w.end:
                    continue
                slot = max(slot, not_before)
            if best is None or slot < best[0]:
                best = (slot, w.branch)
        assert best is not None
        return best

    def latest_before(self, restaurant: str, fulfilment: str, at: datetime, now: datetime,
                      branch: BranchInfo | None = None) -> datetime | None:
        """Последнее удобное время до at: за полчаса до конца смены."""
        ends = [w.end - timedelta(minutes=30) for w in self.windows(restaurant, fulfilment, now, branch)
                if (slot := self._earliest_in(w, now)) is not None and slot <= w.end - timedelta(minutes=30) < at]
        return max(ends, default=None)

    def check(self, restaurant: str, fulfilment: str, at: datetime, now: datetime,
              branch: BranchInfo | None = None) -> SlotCheck:
        if at > now + timedelta(days=MAX_DAYS_AHEAD):
            return SlotCheck(False, "too_far", self.earliest(restaurant, fulfilment, now, branch)[0])
        inside = None
        for w in self.windows(restaurant, fulfilment, now, branch):
            if w.start <= at <= w.end:
                inside = inside or w
                slot = self._earliest_in(w, now)
                if slot is not None and at >= slot:
                    return SlotCheck(True, branch=w.branch)
        if at < now:
            return SlotCheck(False, "past", self.earliest(restaurant, fulfilment, now, branch)[0])
        if inside is not None:
            return SlotCheck(False, "too_early", self.earliest(restaurant, fulfilment, now, branch, at)[0])
        reason = "closed"
        if fulfilment == "delivery" and any(
            w.start <= at <= w.end for w in self.windows(restaurant, "pickup", now, branch)
        ):
            reason = "delivery_closed"
        return SlotCheck(False, reason, self.earliest(restaurant, fulfilment, now, branch, at)[0])


def round_up(dt: datetime, step: int = 5) -> datetime:
    dt2 = dt.replace(second=0, microsecond=0)
    if dt2 < dt:
        dt2 += timedelta(minutes=1)
    extra = dt2.minute % step
    return dt2 if extra == 0 else dt2 + timedelta(minutes=step - extra)
