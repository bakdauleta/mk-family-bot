"""Схема базы данных.

Меню хранится ровно так, как в Excel. Наши собственные теги лежат отдельно, в menu_tags,
с пометкой, откуда взялся каждый тег: так исходные данные нельзя перепутать с догадками.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Restaurant(Base):
    __tablename__ = "restaurants"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    cuisine: Mapped[str] = mapped_column(String(200))
    branches: Mapped[list["Branch"]] = relationship(back_populates="restaurant", order_by="Branch.id")


class Branch(Base):
    __tablename__ = "branches"
    id: Mapped[int] = mapped_column(primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"))
    address: Mapped[str] = mapped_column(String(200))
    opens: Mapped[str] = mapped_column(String(5))
    closes: Mapped[str] = mapped_column(String(5))
    hours_source: Mapped[str | None] = mapped_column(String(80))
    restaurant: Mapped[Restaurant] = relationship(back_populates="branches")


class DeliveryRule(Base):
    __tablename__ = "delivery_rules"
    parameter: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(String(300))


class MenuItem(Base):
    __tablename__ = "menu_items"
    id: Mapped[str] = mapped_column(String(10), primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"), index=True)
    category: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))
    price_kzt: Mapped[int] = mapped_column(Integer)
    old_price_kzt: Mapped[int | None] = mapped_column(Integer)
    portion: Mapped[str | None] = mapped_column(String(80))
    weight_g: Mapped[float | None] = mapped_column(Float)
    volume_ml: Mapped[float | None] = mapped_column(Float)
    composition: Mapped[str | None] = mapped_column(Text)
    spicy: Mapped[str | None] = mapped_column(String(10))
    main_protein_auto: Mapped[str | None] = mapped_column(String(40))
    source_url: Mapped[str | None] = mapped_column(String(200))
    spiciness: Mapped[str | None] = mapped_column(String(20))  # «острое» / «неострое», колонка появилась в базе от 27 декабря
    spiciness_note: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    restaurant: Mapped[Restaurant] = relationship()


class MenuTag(Base):
    __tablename__ = "menu_tags"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("menu_items.id"), index=True)
    tag: Mapped[str] = mapped_column(String(40))
    source: Mapped[str] = mapped_column(String(20))  # base | name | composition | category | weight | recipe
    __table_args__ = (UniqueConstraint("item_id", "tag"),)


class ImportLog(Base):
    __tablename__ = "import_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    file_hash: Mapped[str] = mapped_column(String(64))
    items: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20))  # web | whatsapp
    external_id: Mapped[str] = mapped_column(String(120))
    lang: Mapped[str] = mapped_column(String(2), default="ru")
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    needs_operator: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("channel", "external_id"),)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # client | bot | operator
    text: Mapped[str] = mapped_column(Text)
    parsed: Mapped[dict | None] = mapped_column(JSON)
    parser: Mapped[str | None] = mapped_column(String(20))
    external_sid: Mapped[str | None] = mapped_column(String(80), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Cart(Base):
    __tablename__ = "carts"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", order_by="CartItem.id"
    )
    restaurant: Mapped[Restaurant] = relationship()
    __table_args__ = (UniqueConstraint("conversation_id", "restaurant_id"),)


class CartItem(Base):
    __tablename__ = "cart_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    cart_id: Mapped[int] = mapped_column(ForeignKey("carts.id"), index=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("menu_items.id"))
    qty: Mapped[int] = mapped_column(Integer)
    cart: Mapped[Cart] = relationship(back_populates="items")


class Order(Base):
    """Один заказ = один ресторан. Заказ из двух ресторанов даёт две записи с общим group_code."""

    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    group_code: Mapped[str] = mapped_column(String(20), index=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    restaurant_id: Mapped[int] = mapped_column(ForeignKey("restaurants.id"))
    branch_address: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | accepted | done | cancelled
    fulfilment: Mapped[str] = mapped_column(String(10))  # delivery | pickup
    zone: Mapped[str | None] = mapped_column(String(10))  # city | suburb
    address: Mapped[str | None] = mapped_column(String(300))
    desired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payment: Mapped[str] = mapped_column(String(20))
    people: Mapped[int | None] = mapped_column(Integer)
    comment: Mapped[str | None] = mapped_column(Text)
    items_total: Mapped[int] = mapped_column(Integer)
    delivery_free: Mapped[bool] = mapped_column(default=False)
    courier_from: Mapped[int] = mapped_column(Integer, default=0)
    contact: Mapped[str] = mapped_column(String(120))
    channel: Mapped[str] = mapped_column(String(20))
    lang: Mapped[str] = mapped_column(String(2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    items: Mapped[list["OrderItem"]] = relationship(cascade="all, delete-orphan", order_by="OrderItem.id")
    restaurant: Mapped[Restaurant] = relationship()


class OrderItem(Base):
    """Название и цена копируются в момент подтверждения: правка меню не меняет старые заказы."""

    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(200))
    price_kzt: Mapped[int] = mapped_column(Integer)
    qty: Mapped[int] = mapped_column(Integer)


Index("ix_orders_status", Order.status)
