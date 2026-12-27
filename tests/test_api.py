"""HTTP: веб-чат, вебхук Twilio, страница оператора, параллельные запросы."""
from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.channels.whatsapp import join_link, split_message
from app.config import Settings, get_settings
from app.main import app

URL = "https://bot.example/webhooks/whatsapp"
AUTH = {"Authorization": "Bearer test-operator-token"}


@pytest.fixture(scope="module")
def client(service):
    with TestClient(app) as c:
        yield c


def say(client, sid: str, text: str) -> dict:
    r = client.post("/api/chat", json={"session_id": sid, "text": text})
    assert r.status_code == 200
    return r.json()


def whatsapp(client, text: str, sender: str, sid: str | None = None, sign: bool = True):
    form = {"From": sender, "Body": text, "MessageSid": sid or "SM" + uuid.uuid4().hex}
    sig = RequestValidator("test-twilio-token").compute_signature(URL, form) if sign else "wrong"
    return client.post("/webhooks/whatsapp", data=form, headers={"X-Twilio-Signature": sig})


def test_health(client):
    r = client.get("/health").json()
    assert r["ok"] and r["menu_items"] == 763 and r["restaurants"] == 8


def test_pages(client):
    assert "MK Family" in client.get("/").text and "Заказы MK Family" in client.get("/operator").text


def test_order_reaches_operator_and_status_reaches_client(client):
    sid = uuid.uuid4().hex
    for m in ("донер из курицы", "нет", "самовывоз", "к 19:00", "картой"):
        last = say(client, sid, m)
    assert last["state"] == "confirm" and last["quick"][0] == "Подтверждаю"
    last = say(client, sid, "Подтверждаю")
    code = last["order_code"]
    assert code.startswith("MK-") and last["cart"] == []
    order = next(o for o in client.get("/api/orders", headers=AUTH).json() if o["code"] == code)
    assert order["items_total"] == 2890 and order["status"] == "new"
    assert client.patch(f"/api/orders/{order['id']}", json={"status": "accepted"}, headers=AUTH).status_code == 200
    news = client.get(f"/api/chat/{sid}/messages", params={"after": last["message_id"]}).json()["messages"]
    assert any("подтвердил" in m["text"] for m in news)
    assert "готовится" in say(client, sid, "где мой заказ?")["reply"]


def test_status_order_is_enforced(client):
    order = client.get("/api/orders", headers=AUTH).json()[0]
    assert client.patch(f"/api/orders/{order['id']}", json={"status": "new"}, headers=AUTH).status_code == 409
    assert client.patch("/api/orders/999999", json={"status": "accepted"}, headers=AUTH).status_code == 404


def test_operator_reply(client):
    sid = uuid.uuid4().hex
    last = say(client, sid, "позовите оператора")
    conv = client.get("/api/help", headers=AUTH).json()[0]["id"]
    r = client.post(f"/api/conversations/{conv}/reply", json={"text": "Здравствуйте, это оператор", "close": True}, headers=AUTH).json()
    assert r["delivered"]
    news = client.get(f"/api/chat/{sid}/messages", params={"after": last["message_id"]}).json()["messages"]
    assert news[-1] == {"id": news[-1]["id"], "role": "operator", "text": "Здравствуйте, это оператор"}


@pytest.mark.parametrize("path", ["/api/orders", "/api/help", "/api/conversations/1"])
def test_operator_needs_password(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_menu_api(client):
    found = client.get("/api/menu/search", params={"q": "плов"}).json()
    assert {i["name"] for i in found} >= {"Плов чайханский", "Плов"}
    assert client.get("/api/menu/search", params={"q": "пицца", "restaurant": "Sarqyt"}).json() == []
    assert client.get("/api/menu/search", params={"q": "плов", "restaurant": "KFC"}).status_code == 404
    assert len(client.get("/api/restaurants").json()) == 8


# ---------- WhatsApp ----------
def test_whatsapp_dialog(client):
    sender = "whatsapp:+77011234567"
    r = whatsapp(client, "Хочу азиатское на двоих до 7000", sender)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    text = ET.fromstring(r.text).find("Message").text
    assert "Wok Point" in text
    for m in ("беру", "нет", "самовывоз", "к 19:00", "каспи", "подтверждаю"):
        r = whatsapp(client, m, sender)
    assert "передан оператору" in r.text
    order = client.get("/api/orders", headers=AUTH).json()[0]
    assert order["channel"] == "whatsapp" and order["contact"] == sender


def test_whatsapp_rejects_forged_request(client):
    assert whatsapp(client, "донер", "whatsapp:+77010000000", sign=False).status_code == 403


def test_whatsapp_retry_is_not_processed_twice(client):
    sender, sid = "whatsapp:+77017654321", "SM" + uuid.uuid4().hex
    assert "Message" in whatsapp(client, "донер из курицы", sender, sid).text
    assert "<Message>" not in whatsapp(client, "донер из курицы", sender, sid).text
    assert "2 × " not in whatsapp(client, "корзина", sender).text


def test_whatsapp_voice_or_photo(client):
    assert "только текст" in whatsapp(client, "", "whatsapp:+77015550000").text


def test_long_answers_are_split_without_losing_lines():
    text = "\n\n".join(f"*Ресторан {n}*\n" + "\n".join(f"• {k} × Блюдо {n}-{k} — 1 000 ₸" for k in range(40)) for n in range(5))
    parts = split_message(text)
    assert len(parts) > 1 and all(len(p) <= 1500 for p in parts)
    assert "".join("".join(parts).split()) == "".join(text.split())


def test_join_link():
    s = Settings(twilio_whatsapp_from="whatsapp:+14155238886", twilio_sandbox_code="two-words", _env_file=None)
    assert join_link(s) == "https://wa.me/14155238886?text=join%20two-words"


# ---------- устойчивость ----------
def test_bad_input(client):
    assert client.post("/api/chat", json={"session_id": "short", "text": "привет"}).status_code == 422
    assert client.post("/api/chat", json={"session_id": "x" * 20, "text": "а" * 5000}).status_code == 422
    assert "слишком длинное" in say(client, uuid.uuid4().hex, "а" * 1500)["reply"]
    assert client.get("/api/chat/<script>/messages").status_code in (400, 404)


def test_parallel_messages_of_one_client(client):
    """Десять одновременных сообщений: ни одно не теряется и корзина не портится."""
    sid = uuid.uuid4().hex
    say(client, sid, "донер из курицы")
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda _: say(client, sid, "добавь донер из курицы"), range(10)))
    cart = say(client, sid, "корзина")["cart"]
    assert cart[0]["items"][0]["qty"] == 11 and cart[0]["total"] == 11 * 2890


def test_dialogs_do_not_mix(client):
    a, b = uuid.uuid4().hex, uuid.uuid4().hex
    say(client, a, "донер из курицы")
    say(client, b, "плов чайханский")
    assert say(client, a, "корзина")["cart"][0]["restaurant"] == "Taksim Fast Food"
    assert say(client, b, "корзина")["cart"][0]["restaurant"] == "AFSONA"


def test_rate_limit(service, monkeypatch):
    monkeypatch.setattr(service.settings, "rate_limit_per_minute", 3)
    sid = uuid.uuid4().hex
    answers = [service.handle("web", sid, "привет").text for _ in range(5)]
    assert "Слишком много сообщений" in answers[-1]


def test_new_sessions_do_not_bypass_limit(client, service, monkeypatch):
    monkeypatch.setattr(service.settings, "rate_limit_per_minute", 2)
    app.state.bot._hits.clear()
    codes = [client.post("/api/chat", json={"session_id": uuid.uuid4().hex, "text": "привет"}).status_code for _ in range(12)]
    assert codes[:10] == [200] * 10 and codes[-1] == 429


def test_no_secrets_in_responses(client):
    s = get_settings()
    for path in ("/health", "/api/config", "/openapi.json", "/"):
        body = client.get(path).text
        assert s.operator_token not in body and s.twilio_auth_token not in body
