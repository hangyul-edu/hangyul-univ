# ruff: noqa: F811 - pytest fixtures imported from test_v33_billing are re-bound as test parameters
"""International card as a saved billing method, registered from Hangyul's own card form (owner decision 2026-12-04).

The foreign-card 자동결제 merchant (``bill_talkoab1``, ``HG_TOSS_FOREIGN_BILLING_*``) has no hosted registration window,
so the student types the card into Hangyul's form; the server relays it once to ``POST /v1/billing/authorizations/card``,
seals the billing key and then charges it once on the order, exactly like a Korean card.

    rail        FOREIGN_CARD is a BILLING_KEY method registered by CARD_FORM when the foreign billing merchant is set,
                and a one-time-window method (test_v36) when it is not — a deployment fact, never a run-time fallback
    one-time    registering the card charges nothing; paying charges the USD order once
    secrecy     the card number is in no response, log line, audit row or table; a bad field is named, never echoed
    abuse       failed card registrations are capped per student
"""
import json
import logging
import uuid

import httpx
import pytest
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.models import Order, Payment
from app.models.business import PaymentMethodRegistration, StudentPaymentMethod
from app.services import billing as billing_svc
from app.services.payments import ProviderError
from tests.test_v33_billing import API, CREDENTIAL, SK, _engagements, _order, _pay, _uid, student, toss  # noqa: F401 - fixtures

#: The real client, captured before the ``toss`` fixture swaps the module attribute for its fake.
RealBillingClient = billing_svc.BillingClient

USD_BASIC = 17_900
#: A Luhn-valid Visa test number, assembled at runtime so no file in the tree holds a card-shaped digit run (§58 scan).
CARD = "4111" + "1111" * 3
CARD_SPACED = " ".join(["4111"] + ["1111"] * 3)


@pytest.fixture
def foreign(toss, monkeypatch):
    """The foreign-card 자동결제 merchant is configured (test keys; no client key — nothing of it reaches a browser)."""
    s = get_settings()
    for k, v in {"toss_foreign_billing_mid": "bill_talkoab1", "toss_foreign_billing_client_key": None,
                 "toss_foreign_billing_secret_key": SK + "foreignbillstub", "toss_foreign_billing_security_key": "sec-fb-stub",
                 "toss_foreign_billing_currency": "USD"}.items():
        monkeypatch.setattr(s, k, v)
    return toss


def _card(client, h, *, order_id=None, **over):
    body = {"card_number": CARD_SPACED, "expiry_month": "12", "expiry_year": "2031", "birth_date": "1999-04-01",
            "order_id": order_id, **over}
    return client.post(f"{API}/me/payment-methods/cards", json={k: v for k, v in body.items() if v is not None}, headers=h)


def test_an_international_card_is_registered_from_the_card_form_and_charged_once(client, foreign, student, db):
    h = student["h"]
    opts = client.get(f"{API}/me/payments/options", params={"currency": "USD"}, headers=h).json()
    fc = next(m for m in opts["methods"] if m["kind"] == "FOREIGN_CARD")
    assert (fc["available"], fc["rail"], fc["registration"], fc["currency"]) == (True, "BILLING_KEY", "CARD_FORM", "USD")

    order = _order(client, h, kind="FOREIGN_CARD")
    assert (order["currency"], order["amount_minor"], order["payment_state"]) == ("USD", USD_BASIC, "PAYMENT_METHOD_REQUIRED")
    # Neither the hosted window nor the one-time window is the way in.
    r = client.post(f"{API}/me/payment-methods/registrations", json={"kind": "FOREIGN_CARD", "order_id": order["order_id"]}, headers=h)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CARD_FORM_REQUIRED"
    r = client.post(f"{API}/me/orders/{order['order_id']}/checkout",
                    json={"amount_minor": USD_BASIC, "currency": "USD", "one_time_confirmed": True}, headers=h)
    assert r.status_code == 409

    r = _card(client, h, order_id=order["order_id"])
    assert r.status_code == 201, r.text
    method = r.json()["payment_method"]
    assert (method["kind"], method["last4"], method["masked_number"], method["currency"], method["usable"]) == (
        "FOREIGN_CARD", "1111", "•••• 1111", "USD", True)
    assert r.json()["order_id"] == order["order_id"]
    # Toss got the digits (spaces stripped), MM, YY and the YYMMDD birth date — once, on the foreign merchant.
    assert foreign.card_issues == [{"number": CARD, "month": "12", "year": "31", "identity": "990401",
                                    "customer_key": foreign.card_issues[0]["customer_key"], "mid": "bill_talkoab1"}]
    # Registering is not paying.
    db.expire_all()
    o = db.get(Order, uuid.UUID(order["order_id"]))
    assert o.payment_state == "BILLING_KEY_READY" and o.status.value == "PENDING" and foreign.charges == []
    uid = _uid(db, student["email"])
    assert _engagements(db, uid) == 0

    r = _pay(client, h, order, payment_method_id=method["id"])
    assert r.status_code == 200 and r.json()["status"] == "PAID", r.text
    assert len(foreign.charges) == 1
    c = foreign.charges[0]
    assert (c["mid"], c["currency"], c["amount_minor"]) == ("bill_talkoab1", "USD", USD_BASIC)
    assert c["billing_key"] == f"{CREDENTIAL}card-1"
    # A second press is the same payment.
    r = _pay(client, h, order, payment_method_id=method["id"])
    assert r.json().get("already_paid") is True and len(foreign.charges) == 1
    assert _engagements(db, uid) == 1


def test_the_card_never_reaches_a_log_a_response_or_the_database(client, foreign, student, db, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    h = student["h"]
    r = _card(client, h)
    assert r.status_code == 201
    assert CARD not in r.text and "990401" not in r.text
    db.expire_all()
    dumps = []
    for table in ("student_payment_methods", "payment_method_registrations", "audit_logs", "analytics_events", "ops_events"):
        rows = db.execute(text(f"SELECT * FROM {table}")).mappings().all()  # noqa: S608 - fixed table names
        dumps.append(json.dumps([dict(x) for x in rows], default=str))
    blob = "\n".join(dumps)
    assert CARD not in blob and CARD_SPACED not in blob and "990401" not in blob
    assert CARD not in caplog.text and CARD_SPACED not in caplog.text
    # The stored credential is ciphertext, not the stand-in key.
    m = db.scalar(select(StudentPaymentMethod).where(StudentPaymentMethod.kind == "FOREIGN_CARD"))
    assert m.billing_key_ciphertext and CREDENTIAL not in m.billing_key_ciphertext

    # The real client: the card is in the one request to Toss, the body is cleared afterwards, and a refusal carries
    # Toss's code — never the card — in its message.
    sent = {}

    def fake_request(method, url, *, headers, json, timeout):  # noqa: A002 - httpx's own name
        sent.update(url=url, body=dict(json), obj=json)
        return httpx.Response(400, json={"code": "INVALID_CARD_NUMBER", "message": "카드번호를 다시 확인해주세요."})

    monkeypatch.setattr(httpx, "request", fake_request)
    merchant = billing_svc.merchant("foreign")
    assert merchant.registration == "CARD_FORM"
    card = billing_svc.CardInput(number=CARD, expiry_month="12", expiry_year="31", identity="990401", password2=None)
    with pytest.raises(ProviderError) as exc:
        RealBillingClient(merchant).issue_with_card(card=card, customer_key="hgc_" + "x" * 43)
    assert sent["url"].endswith("/v1/billing/authorizations/card")
    assert sent["body"]["cardNumber"] == CARD and sent["body"]["customerIdentityNumber"] == "990401"
    assert sent["obj"] == {}  # cleared after the call
    assert CARD not in str(exc.value) and CARD not in repr(card)
    assert billing_svc.card_form_failure_category(exc.value.code) == "CARD_NUMBER_INVALID"
    # A Korean-card merchant may never send card data.
    with pytest.raises(ProviderError) as exc:
        RealBillingClient(billing_svc.merchant("domestic")).issue_with_card(card=card, customer_key="hgc_" + "x" * 43)
    assert exc.value.code == "NOT_SUPPORTED_METHOD"


@pytest.mark.parametrize("over, field", [
    ({"card_number": CARD[:-1] + "2"}, "card_number"),            # fails Luhn
    ({"card_number": "4111-1111-11"}, "card_number"),             # too short
    ({"card_number": "4111x" + "1111" * 3}, "card_number"),       # not digits
    ({"card_number": float(CARD) + 0.5}, "card_number"),          # not a string
    ({"expiry_month": "13"}, "expiry_month"),
    ({"expiry_year": "2020"}, "expiry_year"),                     # expired
    ({"birth_date": "1999-14-01"}, "birth_date"),
    (dict(card_password="9" * 3), "card_password"),               # three digits (values built at runtime: §58 scan)
    ({"cvc": "9" * 3}, None),                                     # an unknown field
])
def test_invalid_card_details_are_refused_before_toss_without_echoing_them(client, foreign, student, over, field):
    r = _card(client, student["h"], **over)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "CARD_DETAILS_INVALID" and detail.get("field") == field
    for v in over.values():
        assert str(v) not in r.text
    assert CARD not in r.text and "1111" not in r.text
    assert foreign.card_issues == []


def test_failed_card_registrations_are_capped(client, foreign, student, db):
    h = student["h"]
    foreign.issue_error = ProviderError("INVALID_CARD_NUMBER", "카드번호를 다시 확인해주세요.")
    for _ in range(billing_svc_cap()):
        r = _card(client, h)
        assert r.status_code == 402 and r.json()["detail"]["code"] == "CARD_NUMBER_INVALID", r.text
    r = _card(client, h)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_PAYMENT_ATTEMPTS"
    assert len(foreign.card_issues) == billing_svc_cap()
    db.expire_all()
    uid = _uid(db, student["email"])
    assert db.scalar(select(func.count()).select_from(PaymentMethodRegistration).where(
        PaymentMethodRegistration.user_id == uid, PaymentMethodRegistration.status == "FAILED")) == billing_svc_cap()
    assert db.scalar(select(func.count()).select_from(Payment).join(Order, Order.id == Payment.order_id).where(
        Order.user_id == uid)) == 0
    assert foreign.charges == []


def billing_svc_cap() -> int:
    from app.api.v1 import billing as billing_api

    return billing_api.CARD_FORM_MAX_FAILURES_PER_HOUR


def test_the_card_form_is_offered_only_with_a_foreign_billing_merchant(client, toss, student, monkeypatch):
    h = student["h"]
    # Only the one-time window merchant: an international card pays in the window, and the card form is closed.
    fc = next(m for m in client.get(f"{API}/me/payments/options", headers=h).json()["methods"] if m["kind"] == "FOREIGN_CARD")
    assert (fc["rail"], fc["registration"]) == ("CHECKOUT", None)
    r = _card(client, h)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CHECKOUT_ONLY"
    assert toss.card_issues == []
    # Half a foreign billing merchant: international cards are unavailable — never quietly sent to the window instead.
    monkeypatch.setattr(get_settings(), "toss_foreign_billing_mid", "bill_talkoab1")
    fc = next(m for m in client.get(f"{API}/me/payments/options", headers=h).json()["methods"] if m["kind"] == "FOREIGN_CARD")
    assert (fc["rail"], fc["registration"], fc["available"], fc["reason"]) == ("BILLING_KEY", "CARD_FORM", False, "NOT_CONFIGURED")
    r = _card(client, h)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "METHOD_UNAVAILABLE"
    # Live: a test secret is a mode mismatch, and a live merchant needs no client key to be live-keyed.
    s = get_settings()
    monkeypatch.setattr(s, "toss_foreign_billing_secret_key", "live_" + "sk_stub")
    m = billing_svc.merchant("foreign")
    assert m.configured and m.is_live_keyed and not m.needs_client_key
    assert "bill_talkoab1" == billing_svc.EXPECTED_LIVE_MIDS["foreign"]


def test_the_release_gate_holds_the_card_form_rail_to_bill_talkoab1(foreign):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import payment_release_gate as gate

    s = get_settings()
    # The committed record is the card-form billing merchant's: no evidence yet, so it may not be VERIFIED.
    assert gate.evidence_problems([], billing_svc, s) == []
    problems = gate.evidence_problems(["FOREIGN_CARD"], billing_svc, s)
    assert any("FOREIGN_CARD is VERIFIED without recorded live evidence" in p and "registration_verified_on" in p for p in problems)
    assert gate.rail_problems(run_tests=False) == []
    # Card data goes to Toss from the merchant client only.
    app_dir = Path(__file__).resolve().parents[1] / "app"
    homes = [f.relative_to(app_dir).as_posix() for f in app_dir.rglob("*.py") if gate.CARD_CALL in f.read_text()]
    assert homes == [gate.CARD_HOME]
