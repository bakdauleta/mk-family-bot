"""Стоимость доставки. Пороги берутся из листа delivery."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .menu import Catalog
from .text import fold, norm


@dataclass(frozen=True)
class DeliveryQuote:
    free: bool
    courier_from: int  # 0, если доставка бесплатная
    threshold: int
    missing: int  # сколько не хватает до бесплатной доставки


class Delivery:
    def __init__(self, catalog: Catalog):
        d = catalog.delivery
        self.courier_from = int(d.get("courier_from_kzt", "600"))
        self.free_city = int(d.get("free_from_city_kzt", "7000"))
        self.free_suburb = int(d.get("free_from_suburb_kzt", "15000"))
        self.suburbs = [s.strip() for s in d.get("suburb", "").split(",") if s.strip()]
        self._suburb_norms = [norm(s) for s in self.suburbs] + ["нурсити", "нур сити", "келешек", "заречн", "пригород"]

    def quote(self, subtotal: int, zone: str) -> DeliveryQuote:
        threshold = self.free_suburb if zone == "suburb" else self.free_city
        if subtotal >= threshold:
            return DeliveryQuote(True, 0, threshold, 0)
        return DeliveryQuote(False, self.courier_from, threshold, threshold - subtotal)

    @staticmethod
    def only_place(address: str) -> bool:
        """«Заречный», «пос. Келешек»: посёлок назван, а улицы и дома нет, курьеру этого мало."""
        rest = re.sub(r"(нур\s*-?\s*сити|келешек|заречн)\w*(\s*-\s*\d+)?|за\s*город\w*|пригород\w*|актобе|\b(пос|поселок|поселке|село|селе|мкр|микрорайон\w*|город\w*|в|на|г)\b",
                      " ", fold(address))
        return not re.search(r"\w", rest)

    def zone_from_address(self, address: str) -> str | None:
        """Если в адресе названо место из списка пригородов, зона известна точно."""
        text = f" {norm(address)} "
        return "suburb" if any(f" {s}" in text for s in self._suburb_norms) else None
