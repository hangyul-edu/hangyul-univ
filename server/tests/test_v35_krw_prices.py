"""Two fixed price lists, one charge (final launch pass).

    price      the currency follows the payment method's merchant; the amount is the catalogue's; a body that carries
               an amount is refused; nothing is converted and nothing falls back from one list to the other
    history    an order and its engagement keep the currency, amount and catalogue version they were sold under
    once       two tabs, a forgotten order and a changed mind never become two plan charges
    unknown    a 5xx or an unfinished payment is asked about, never called a refusal
    demo       the instant-approve provider never answers a public host
"""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.api.v1 import billing as billing_api
from app.core.config import get_settings
from app.models import ConsentRecord, Order, Payment, ServiceEngagement, ServicePrice, ServiceProduct
from app.models.enums import OrderStatus
from app.services import billing as billing_svc
from app.services import entitlements as ent_svc
from app.services import payments
from app.services.payments import ProviderError
from tests.test_v33_billing import API, _engagements, _pay, _register, _uid, student, toss  # noqa: F401 - fixtures

KRW = {"BASIC": 239_000, "ALL_IN_ONE": 469_000, "PREMIUM": 799_000}
USD = {"BASIC": 17_900, "ALL_IN_ONE": 34_900, "PREMIUM": 59_900}


def _buy(client, h, code="BASIC", **body):
    return client.post(f"{API}/me/orders", json={"product_code": code, **body}, headers=h)


# ------------------------------------------------------------------------------------------- the two lists

def test_the_catalogue_holds_both_lists_and_the_database_and_api_agree(client, db, student):  # noqa: F811
    man = ent_svc.manifest()
    assert man["catalog"]["version"] == "2026-11-29.v34" and man["default_currency"] == "USD"
    assert {p["code"]: p["prices"] for p in man["plans"]} == {c: {"USD": USD[c], "KRW": KRW[c]} for c in KRW}
    rows = db.execute(select(ServiceProduct.code, ServicePrice.currency, ServicePrice.amount_minor)
                      .join(ServicePrice, ServicePrice.product_id == ServiceProduct.id)).all()
    assert sorted(rows) == sorted([(c, "USD", USD[c]) for c in USD] + [(c, "KRW", KRW[c]) for c in KRW])
    for plans in (client.get(f"{API}/public/plans").json()["plans"],
                  client.get(f"{API}/me/services", headers=student["h"]).json()["products"]):
        for p in plans:
            assert p["price"]["currency"] == "USD" and p["price"]["amount_minor"] == USD[p["code"]]
            assert {c: v["amount_minor"] for c, v in p["prices"].items()} == {"USD": USD[p["code"]], "KRW": KRW[p["code"]]}


def test_the_previous_catalogue_is_frozen_and_still_readable():
    old = ent_svc.catalog("2026-10-30.v29")
    assert [(p["code"], p["currency"], p["amount_minor"]) for p in old["plans"]] == [(c, "USD", USD[c]) for c in USD]


@pytest.mark.parametrize("code", list(KRW))
def test_a_korean_card_buys_at_the_won_price_once(client, toss, student, db, code):  # noqa: F811
    r = _buy(client, student["h"], code, payment_method_kind="DOMESTIC_CARD")
    assert r.status_code == 201, r.text
    order = r.json()
    assert (order["currency"], order["amount_minor"]) == ("KRW", KRW[code])
    _register(client, student["h"], kind="DOMESTIC_CARD", order_id=order["order_id"])
    assert toss.charges == [] and _engagements(db, _uid(db, student["email"])) == 0  # registering charges nothing
    paid = _pay(client, student["h"], order)
    assert paid.status_code == 200, paid.text
    body = paid.json()
    assert body["status"] == "PAID" and body["paid_with"]["kind"] == "DOMESTIC_CARD" and body["one_time"] is True
    assert [(c["amount_minor"], c["currency"], c["mid"]) for c in toss.charges] == [(KRW[code], "KRW", "bill_talko18s0")]
    plan = client.get(f"{API}/me/plan", headers=student["h"]).json()
    assert (plan["code"], plan["currency"], plan["amount_minor"], plan["catalog_version"]) == (code, "KRW", KRW[code], "2026-11-29.v34")


def test_an_international_card_still_buys_at_the_dollar_price(client, toss, student):  # noqa: F811
    order = _buy(client, student["h"], payment_method_kind="FOREIGN_CARD").json()
    assert (order["currency"], order["amount_minor"]) == ("USD", USD["BASIC"])
    # An international card is never registered: it pays once in the provider window (test_v36_foreign_checkout.py).
    start = client.post(f"{API}/me/orders/{order['order_id']}/checkout", headers=student["h"], json={
        "amount_minor": order["amount_minor"], "currency": "USD", "one_time_confirmed": True, "locale": "en"}).json()
    assert start["request"]["amount"] == {"currency": "USD", "value": 179}
    r = client.post(f"{API}/me/checkout/{start['attempt_id']}/confirm", headers=student["h"], json={
        "payment_key": "pk_usd", "order_id": start["request"]["orderId"], "amount": "179"})
    assert r.json()["status"] == "PAID", r.text
    assert not toss.charges and len(toss.confirms) == 1


def test_a_saved_method_decides_the_list_whatever_the_page_said(client, toss, student):  # noqa: F811
    _, done = _register(client, student["h"], kind="DOMESTIC_CARD")
    mid = done.json()["payment_method"]["id"]
    assert done.json()["payment_method"]["currency"] == "KRW"
    assert _buy(client, student["h"], payment_method_id=mid).json()["amount_minor"] == KRW["BASIC"]
    r = _buy(client, student["h"], payment_method_id=mid, currency="USD")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CURRENCY_MISMATCH"


def test_someone_elses_method_does_not_exist(client, toss, student):  # noqa: F811
    from tests.v22_helpers import register_student

    _, done = _register(client, student["h"], kind="DOMESTIC_CARD")
    other = register_student(client)
    assert _buy(client, other["h"], payment_method_id=done.json()["payment_method"]["id"]).status_code == 404


@pytest.mark.parametrize("extra", [{"amount_minor": 1}, {"amount": 1}, {"price": 1}, {"price_id": "x"}, {"catalog_version": "x"}])
def test_the_browser_cannot_send_an_amount(client, toss, student, extra):  # noqa: F811
    assert _buy(client, student["h"], **extra).status_code == 422


@pytest.mark.parametrize("body", [{"amount_minor": 1}, {"currency": "USD"}, {"amount_minor": 17_900, "currency": "USD"},
                                  {"amount_minor": 23_900_000}])
def test_a_tampered_confirmation_charges_nothing(client, toss, student, body):  # noqa: F811
    order = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD", order_id=order["order_id"])
    r = _pay(client, student["h"], order, **body)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "AMOUNT_MISMATCH" and toss.charges == []


@pytest.mark.parametrize("currency", ["EUR", "JPY"])
def test_a_currency_the_plan_is_not_sold_in_is_refused(client, toss, student, currency):  # noqa: F811
    assert _buy(client, student["h"], currency=currency).status_code == 409


def test_a_database_price_that_is_not_the_catalogues_is_never_charged(client, toss, student, db):  # noqa: F811
    row = db.scalar(select(ServicePrice).join(ServiceProduct).where(ServiceProduct.code == "BASIC", ServicePrice.currency == "KRW"))
    row.amount_minor = 100
    db.commit()
    try:
        r = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "PAYMENT_UNAVAILABLE"
    finally:
        row.amount_minor = KRW["BASIC"]
        db.commit()


def test_a_purchase_keeps_the_currency_and_catalogue_it_was_sold_under(client, toss, student, db, monkeypatch):  # noqa: F811
    order = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD", order_id=order["order_id"])
    _pay(client, student["h"], order)
    changed = json.loads(json.dumps(ent_svc.manifest()))
    changed["catalog"]["version"] = "2027-01-01.next"
    for p in changed["plans"]:
        p["prices"] = {"USD": 1, "KRW": 1}
    monkeypatch.setattr(ent_svc, "manifest", lambda: changed)
    db.expire_all()
    row = db.get(Order, uuid.UUID(order["order_id"]))
    assert (row.currency, row.amount_minor, row.catalog_version) == ("KRW", KRW["BASIC"], "2026-11-29.v34")
    assert row.plan_snapshot["amount_minor"] == KRW["BASIC"] and row.plan_snapshot["currency"] == "KRW"
    plan = client.get(f"{API}/me/plan", headers=student["h"]).json()
    assert (plan["amount_minor"], plan["currency"]) == (KRW["BASIC"], "KRW")


# ------------------------------------------------------------------------------------------- one plan, one charge

def test_the_same_choice_again_is_the_same_order(client, toss, student, db):  # noqa: F811
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    b = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    assert a["order_id"] == b["order_id"]
    n = db.scalar(select(func.count()).select_from(Order).where(Order.user_id == _uid(db, student["email"])))
    assert n == 1


def test_a_changed_choice_closes_the_earlier_order(client, toss, student, db):  # noqa: F811
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _buy(client, student["h"], "PREMIUM", payment_method_kind="DOMESTIC_CARD")
    _register(client, student["h"], kind="DOMESTIC_CARD")
    r = _pay(client, student["h"], a)  # the forgotten tab
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ORDER_NOT_PAYABLE" and toss.charges == []


def test_two_open_orders_from_before_this_rule_are_still_one_charge(client, toss, student, db):  # noqa: F811
    """Orders that already exist side by side (created before the one-open-order rule) must not both be paid."""
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD")
    first = db.get(Order, uuid.UUID(a["order_id"]))
    twin = Order(user_id=first.user_id, product_id=first.product_id, price_id=first.price_id, currency=first.currency,
                 amount_minor=first.amount_minor, kind="PLAN", catalog_version=first.catalog_version, plan_snapshot=first.plan_snapshot,
                 payment_state="BILLING_KEY_READY")
    db.add(twin)
    db.commit()
    assert _pay(client, student["h"], a).json()["status"] == "PAID"
    r = _pay(client, student["h"], {**a, "order_id": str(twin.id)})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PLAN_ALREADY_ACTIVE"
    assert len(toss.charges) == 1 and _engagements(db, first.user_id) == 1
    db.expire_all()
    assert db.get(Order, twin.id).status == OrderStatus.CANCELLED


def test_two_tabs_pressing_pay_together_charge_once(client, toss, student, db):  # noqa: F811
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD")
    with ThreadPoolExecutor(4) as ex:
        codes = sorted(r.status_code for r in ex.map(lambda _: _pay(client, student["h"], a), range(4)))
    assert len(toss.charges) == 1 and codes[0] == 200 and set(codes) <= {200, 409}
    assert _engagements(db, _uid(db, student["email"])) == 1


def test_a_charge_in_flight_blocks_every_other_plan_purchase(client, toss, student, db):  # noqa: F811
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD")
    toss.charge_error = ProviderError("NETWORK", "timeout")
    assert _pay(client, student["h"], a).status_code == 202
    toss.charge_error = None
    for body in ({"payment_method_kind": "DOMESTIC_CARD"}, {"payment_method_kind": "FOREIGN_CARD"}):
        r = _buy(client, student["h"], "PREMIUM", **body)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "PAYMENT_IN_PROGRESS"
    assert len(toss.charges) == 1


def test_a_lost_charge_that_turns_out_paid_blocks_the_next_purchase(client, toss, student, db):  # noqa: F811
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD")
    toss.charge_error, toss.record_on_error = ProviderError("NETWORK", "timeout"), True
    assert _pay(client, student["h"], a).status_code == 202
    toss.charge_error = None
    r = _buy(client, student["h"], "BASIC", payment_method_kind="DOMESTIC_CARD")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PLAN_ALREADY_ACTIVE"
    assert len(toss.charges) == 1 and _engagements(db, _uid(db, student["email"])) == 1


# ------------------------------------------------------------------------------------------- unknown outcomes

@pytest.mark.parametrize("code,status", [("FAILED_INTERNAL_SYSTEM_PROCESSING", 500), ("FAILED_CARD_COMPANY_RESPONSE", 500),
                                         ("SOMETHING_NEW", 503), ("DUPLICATED_ORDER_ID", 400), ("ALREADY_PROCESSED_PAYMENT", 400)])
def test_a_provider_failure_is_asked_about_not_called_a_refusal(client, toss, student, db, code, status):  # noqa: F811
    """Toss: a 5xx may have been processed — look the payment up before doing anything else."""
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD")
    err = ProviderError(code, "provider words")
    err.http_status = status
    toss.charge_error, toss.record_on_error = err, True
    r = _pay(client, student["h"], a)
    assert r.status_code == 202 and r.json()["code"] == "PAYMENT_PENDING_CONFIRMATION"
    r = client.get(f"{API}/me/orders/{a['order_id']}", headers=student["h"])
    assert r.json()["status"] == "PAID" and len(toss.charges) == 1


def test_an_unfinished_payment_is_not_a_refusal(client, toss, student):  # noqa: F811
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD")
    toss.charge_status = "IN_PROGRESS"
    assert _pay(client, student["h"], a).status_code == 202


# ------------------------------------------------------------------------------------------- refunds in won

def test_a_won_refund_is_in_whole_won(client, toss, student, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "student_self_refund_enabled", True)
    a = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD").json()
    _register(client, student["h"], kind="DOMESTIC_CARD", order_id=a["order_id"])
    _pay(client, student["h"], a)
    r = client.post(f"{API}/me/orders/{a['order_id']}/refund", headers=student["h"], json={"amount_minor": 39_000, "reason": "partial test"})
    assert r.status_code == 200 and r.json()["refunded_amount_minor"] == 39_000
    assert toss.cancels[-1]["amount_minor"] == 39_000 and billing_svc.to_provider_amount(39_000, "KRW") == 39_000
    r = client.post(f"{API}/me/orders/{a['order_id']}/refund", headers=student["h"], json={"amount_minor": 200_001, "reason": "too much"})
    assert r.status_code == 409 and r.json()["detail"]["remaining_minor"] == 200_000


# ------------------------------------------------------------------------------------------- consent and the demo provider

def test_the_purchase_consent_records_the_version_shown(client, toss, student, db):  # noqa: F811
    from app.core.legal import PURCHASE_TERMS_VERSION

    r = _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD", purchase_terms_version=PURCHASE_TERMS_VERSION)
    assert r.status_code == 201
    row = db.scalar(select(ConsentRecord).where(ConsentRecord.user_id == _uid(db, student["email"]), ConsentRecord.purpose == "PURCHASE_TERMS"))
    assert row.document_version == PURCHASE_TERMS_VERSION and row.source == "CHECKOUT"
    assert _buy(client, student["h"], payment_method_kind="DOMESTIC_CARD", purchase_terms_version="1999-01-01").status_code == 409


@pytest.mark.parametrize("headers,allowed", [
    ({"host": "localhost:8001"}, True), ({"host": "127.0.0.1:8001"}, True), ({"host": "testserver"}, True), ({"host": "192.168.0.7:8001"}, True),
    ({"host": "[::1]:8001"}, True),
    ({"host": "enclosure-cork-purifier.ngrok-free.dev"}, False), ({"host": "app.univ.talkhangyul.com"}, False),
    ({"host": "127.0.0.1:8001", "x-forwarded-host": "app.univ.talkhangyul.com"}, False), ({}, False), ({"host": "8.8.8.8"}, False),
])
def test_the_demo_provider_never_answers_a_public_host(headers, allowed):
    assert payments.demo_allowed(headers) is allowed


def test_a_public_visitor_of_a_development_server_cannot_get_a_plan_for_free(client, student, db):  # noqa: F811
    assert get_settings().payment_provider == "demo"
    public = {**student["h"], "X-Forwarded-Host": "app.univ.talkhangyul.com"}
    r = _buy(client, public)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "PAYMENT_UNAVAILABLE"
    assert client.get(f"{API}/me/payments/options", headers=public).json()["provider"] == "none"
    assert _engagements(db, _uid(db, student["email"])) == 0
    assert db.scalar(select(func.count()).select_from(Order).where(Order.user_id == _uid(db, student["email"]))) == 0


@pytest.mark.parametrize("origin,ok", [
    ("https://app.univ.talkhangyul.com", True), ("http://app.univ.talkhangyul.com", False), ("http://localhost:3101", False),
    ("https://localhost", False), ("https://127.0.0.1", False), ("https://enclosure-cork-purifier.ngrok-free.dev", False),
    ("https://x.trycloudflare.com", False), (None, False), ("", False),
])
def test_a_live_payment_never_calls_back_to_a_tunnel_or_a_laptop(origin, ok):
    assert billing_svc.public_https_origin(origin) is ok


def test_the_migration_and_the_manifest_hold_the_same_won_prices():
    src = (Path(__file__).resolve().parents[1] / "alembic/versions/v35_krw_prices.py").read_text()
    for code, amount in KRW.items():
        assert f'"{code}": {amount:_}' in src
    assert billing_api and Payment and ServiceEngagement  # imported for the fixtures above


def test_the_migration_adds_the_won_list_to_a_live_database_and_touches_nothing_else():
    from sqlalchemy import text

    from tests import v34_isolated_db as iso

    url = iso.url_for("krw")
    iso.recreate(url)
    try:
        iso.alembic(url, "upgrade", "v34catalog0001")
        eng, _ = iso.engine_and_sessions(url)
        with eng.begin() as c:
            for code, usd in USD.items():
                pid = uuid.uuid4()
                c.execute(text("INSERT INTO service_products (id, code, name_key, name_en, features, entitlements, is_recommended, sort_order, is_active, "
                               "created_at, updated_at) VALUES (:i, :c, 'k', :c, '[]', '{}', false, 0, true, now(), now())"), {"i": pid, "c": code})
                c.execute(text("INSERT INTO service_prices (id, product_id, currency, amount_minor, is_demo, created_at, updated_at) "
                               "VALUES (:i, :p, 'USD', :a, false, now(), now())"), {"i": uuid.uuid4(), "p": pid, "a": usd})
        eng.dispose()
        q = text("SELECT p.code, s.currency, s.amount_minor, s.is_demo FROM service_prices s JOIN service_products p ON p.id = s.product_id")
        want_usd = {(c, "USD", a, False) for c, a in USD.items()}
        want = want_usd | {(c, "KRW", a, False) for c, a in KRW.items()}
        for step, expected in (("head", want), ("v34catalog0001", want_usd), ("head", want)):
            iso.alembic(url, "upgrade" if step == "head" else "downgrade", step)
            eng, _ = iso.engine_and_sessions(url)
            with eng.connect() as c:
                assert {tuple(r) for r in c.execute(q)} == expected
            eng.dispose()
    finally:
        iso.drop(url)
