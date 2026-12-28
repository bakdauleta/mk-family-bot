"""HTTP: веб-чат, вебхуки Meta и Twilio, страница оператора, параллельные запросы."""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.channels import d360, meta
from app.channels.split import split_message
from app.channels.whatsapp import join_link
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
    assert "Политика конфиденциальности" in client.get("/privacy").text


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


# ---------- WhatsApp: Twilio ----------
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


# ---------- WhatsApp: Meta Cloud API ----------
SECRET, NUMBER = "test-app-secret", "106540352242922"


class Graph:
    """Вместо серверов Meta: запоминает, что бот отправил, и умеет отвечать ошибкой."""

    def __init__(self):
        self.sent, self.allowed = [], None

    def post(self, url, json, headers, timeout):
        assert url == f"https://graph.facebook.com/v23.0/{NUMBER}/messages" and headers["Authorization"] == "Bearer test-meta-token"
        assert json["messaging_product"] == "whatsapp"
        if self.allowed is not None and json.get("to") not in self.allowed:
            return httpx.Response(400, json={"error": {"code": 131030}})
        self.sent.append(json)
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})

    @property
    def last(self) -> str:
        m = self.sent[-1]
        return m["text"]["body"] if m["type"] == "text" else m["interactive"]["body"]["text"]


@pytest.fixture
def graph(monkeypatch):
    g, s = Graph(), get_settings()
    for key, value in (("meta_access_token", "test-meta-token"), ("meta_phone_number_id", NUMBER), ("meta_app_secret", SECRET),
                       ("meta_verify_token", "my-check-word")):
        monkeypatch.setattr(s, key, value)
    monkeypatch.setattr(meta.httpx, "post", g.post)
    return g


def meta_post(client, message: dict, number: str = NUMBER, secret: str = SECRET):
    value = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "15550783881", "phone_number_id": number}, "messages": [message]}
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"value": value, "field": "messages"}]}]}).encode()
    sign = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/meta", content=body, headers={"X-Hub-Signature-256": sign, "Content-Type": "application/json"})


def wa_text(text: str, sender: str = "77012223344", mid: str | None = None) -> dict:
    return {"from": sender, "id": mid or "wamid." + uuid.uuid4().hex, "timestamp": "1749416383", "type": "text", "text": {"body": text}}


def test_meta_webhook_verification(client, graph):
    q = {"hub.mode": "subscribe", "hub.verify_token": "my-check-word", "hub.challenge": "1158201444"}
    r = client.get("/webhooks/meta", params=q)
    assert r.status_code == 200 and r.text == "1158201444"
    assert client.get("/webhooks/meta", params={**q, "hub.verify_token": "чужое"}).status_code == 403


def test_meta_full_order_with_buttons(client, graph):
    assert meta_post(client, wa_text("Хочу азиатское на двоих до 7000")).status_code == 200
    out = graph.sent[-1]
    assert out["to"] == "77012223344" and "Wok Point" in "".join(json.dumps(m, ensure_ascii=False) for m in graph.sent)
    titles = [b["reply"]["title"] for b in out["interactive"]["action"]["buttons"]]
    assert titles == ["Беру", "Дешевле", "Другой вариант"]
    press = {"from": "77012223344", "id": "wamid." + uuid.uuid4().hex, "type": "interactive",
             "interactive": {"type": "button_reply", "button_reply": {"id": "q0", "title": "Беру"}}}
    meta_post(client, press)
    for m in ("нет", "самовывоз", "к 19:00", "каспи", "подтверждаю"):
        meta_post(client, wa_text(m))
    assert "передан оператору" in graph.last
    order = client.get("/api/orders", headers=AUTH).json()[0]
    assert order["channel"] == "whatsapp" and order["contact"] == "whatsapp:+77012223344"
    client.patch(f"/api/orders/{order['id']}", json={"status": "accepted"}, headers=AUTH)
    assert order["code"] in graph.last


def test_meta_rejects_forged_request(client, graph, monkeypatch):
    assert meta_post(client, wa_text("донер"), secret="чужой").status_code == 403
    monkeypatch.setattr(get_settings(), "meta_app_secret", "")
    assert meta_post(client, wa_text("донер"), secret="").status_code == 403
    assert not graph.sent


def test_meta_retry_and_foreign_number_are_ignored(client, graph):
    mid = "wamid." + uuid.uuid4().hex
    meta_post(client, wa_text("привет", mid=mid))
    n = len(graph.sent)
    meta_post(client, wa_text("привет", mid=mid))
    meta_post(client, wa_text("привет"), number="999")
    assert n and len(graph.sent) == n


def test_meta_voice_reaction_and_status(client, graph):
    meta_post(client, {"from": "77012223355", "id": "wamid." + uuid.uuid4().hex, "type": "audio", "audio": {"id": "1"}})
    assert "только текст" in graph.last
    n = len(graph.sent)
    meta_post(client, {"from": "77012223355", "id": "wamid." + uuid.uuid4().hex, "type": "reaction", "reaction": {"emoji": "👍"}})
    assert len(graph.sent) == n


def test_meta_number_variants_and_hidden_phone(client, graph):
    graph.allowed = {"787012223366"}
    meta_post(client, wa_text("привет", sender="77012223366"))
    assert graph.sent and graph.sent[-1]["to"] == "787012223366"
    graph.allowed = None
    meta_post(client, {**wa_text("привет", sender=""), "from_user_id": "KZ.13491208655302741918"})
    assert graph.sent[-1]["recipient"] == "KZ.13491208655302741918" and "to" not in graph.sent[-1]


def test_meta_error_is_visible_but_order_survives(client, graph):
    graph.allowed = set()
    assert meta_post(client, wa_text("привет", sender="77012223377")).status_code == 200
    assert client.get("/health").json()["whatsapp"]["last_error"] == "131030"
    graph.allowed = None
    meta_post(client, wa_text("плов", sender="77012223377"))
    assert client.get("/health").json()["whatsapp"]["last_error"] == ""


def test_meta_failed_delivery_is_visible(client, graph):
    value = {"metadata": {"phone_number_id": NUMBER}, "statuses": [{"id": "wamid.x", "status": "failed", "errors": [{"code": 131026, "title": "Message undeliverable"}]}]}
    body = json.dumps({"entry": [{"changes": [{"field": "messages", "value": value}]}]}).encode()
    sign = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert client.post("/webhooks/meta", content=body, headers={"X-Hub-Signature-256": sign}).status_code == 200
    assert client.get("/health").json()["whatsapp"]["delivery_error"] == "131026: Message undeliverable"
    assert not graph.sent


def test_meta_subscribes_to_messages(graph, monkeypatch):
    calls = []
    monkeypatch.setattr(get_settings(), "meta_waba_id", "2117")
    monkeypatch.setattr(meta.httpx, "post", lambda url, headers, timeout: calls.append(url) or httpx.Response(200, json={"success": True}))
    assert meta.subscribe(get_settings()) and calls == ["https://graph.facebook.com/v23.0/2117/subscribed_apps"]
    monkeypatch.setattr(meta.httpx, "post", lambda url, headers, timeout: httpx.Response(400, json={"error": {"code": 190}}))
    assert not meta.subscribe(get_settings()) and meta.status["subscribed"] == "error 190"


def test_meta_limits():
    long = "\n\n".join(f"• {n} × Блюдо — 1 000 ₸" for n in range(300))
    bodies = meta._bodies(long, ["Беру", "Дешевле", "Другой вариант", "Без острого"])
    assert all(len(b["text"]["body"]) <= 4096 for b in bodies[:-1])
    assert len(bodies[-1]["interactive"]["body"]["text"]) <= 1024 and len(bodies[-1]["interactive"]["action"]["buttons"]) == 3


# ---------- WhatsApp: песочница 360dialog ----------
class Sandbox:
    def __init__(self):
        self.hooks, self.sent, self.code = [], [], 200

    def post(self, url, json, headers, timeout):
        assert headers["D360-API-KEY"] == "test-360-key"
        if url.endswith("/v1/configs/webhook"):
            self.hooks.append(json["url"])
            return httpx.Response(200, json=json)
        assert url == "https://waba-sandbox.360dialog.io/v1/messages"
        if self.code == 200:
            self.sent.append(json)
        return httpx.Response(self.code, json={})


@pytest.fixture
def sandbox(monkeypatch):
    box, s = Sandbox(), get_settings()
    monkeypatch.setattr(s, "d360_api_key", "test-360-key")
    monkeypatch.setattr(s, "railway_public_domain", "bot.example")
    monkeypatch.setattr(d360.httpx, "post", box.post)
    return box


def d360_post(client, message: dict, secret: str | None = None):
    value = {"messaging_product": "whatsapp", "contacts": [{"profile": {"name": "b"}, "wa_id": message.get("from")}], "messages": [message]}
    path = secret or d360.secret(get_settings())
    return client.post(f"/webhooks/360dialog/{path}", json={"entry": [{"changes": [{"value": value, "field": "messages"}]}]})


def test_360dialog_full_order_one_message_per_reply(client, sandbox):
    assert d360.register(get_settings())
    path = f"/webhooks/360dialog/{d360.secret(get_settings())}"
    assert sandbox.hooks == ["https://bot.example" + path] and "test-360-key" not in path
    talk = ("Хочу азиатское на двоих до 7000", "беру", "нет", "самовывоз", "к 19:00", "каспи", "подтверждаю")
    for n, text in enumerate(talk, 1):
        assert d360_post(client, wa_text(text, sender="77015556677")).status_code == 200
        assert len(sandbox.sent) == n  # лимит песочницы: один ответ, одно сообщение
    assert sandbox.sent[-1]["to"] == "77015556677" and "передан оператору" in sandbox.sent[-1]["text"]["body"]
    order = client.get("/api/orders", headers=AUTH).json()[0]
    client.patch(f"/api/orders/{order['id']}", json={"status": "accepted"}, headers=AUTH)
    assert order["code"] in sandbox.sent[-1]["text"]["body"]


def test_360dialog_rejects_stranger_and_shows_limit(client, sandbox):
    assert d360_post(client, wa_text("донер"), secret="0" * 32).status_code == 403
    assert not sandbox.sent
    sandbox.code = 429
    assert d360_post(client, wa_text("донер", sender="77015556688")).status_code == 200
    health = client.get("/health").json()["whatsapp"]
    assert health["provider"] == "360dialog" and health["last_error"].startswith("429")


def test_360dialog_closed_without_key(client):
    assert client.post("/webhooks/360dialog/" + "0" * 32, json={}).status_code == 403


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
