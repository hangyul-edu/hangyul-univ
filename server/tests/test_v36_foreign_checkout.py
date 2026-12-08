# ruff: noqa: F811 - the shared fixtures are imported from test_v33_billing and re-bound as parameters
"""International card — Toss's hosted ONE-TIME window, confirmed once by the server (owner decision 2026-12).

Toss's 자동결제 takes domestic cards only, so an international card never becomes a billing key. It pays the USD list in
the hosted window opened with `card.useInternationalCardOnly`, and the server confirms the payment with
`POST /v1/payments/confirm` for the order's own amount. The provider is the deterministic fake from
`tests/test_v33_billing.py`, which honours Idempotency-Key the way Toss documents it: one approval per key.

    window       international cards only, the dollar price, the page's language; nothing is charged by opening it
    confirm      the order's amount, the attempt's own idempotency key; only DONE for exactly that amount activates
    return URL   its amount and orderId are checked and discarded; an edited URL confirms nothing
    once         reload, double click, two tabs, replayed URLs and webhooks converge on one payment, one entitlement
    unknown      a timeout or 5xx is "checking", blocks a second payment, and is settled by asking Toss
    failure      the student sees one of five categories; the provider's code and words stay in the audit log
    gate         the method is offered live only when VERIFIED, on its own (non-자동결제) merchant
"""
import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.api.v1 import billing as billing_api
from app.core import crypto
from app.core.config import get_settings
from app.models import Order, Payment
from app.models.enums import OrderStatus
from app.models.lifecycle import AuditLog
from app.services import billing as billing_svc
from app.services.payments import ProviderError
from tests.test_v33_billing import API, SK, TK, _engagements, _hook, _uid, student, toss  # noqa: F401 - fixtures

USD_BASIC = 17_900
FOREIGN_MID = "hgforeignusd"


def _usd_order(client, h, code="BASIC"):
    r = client.post(f"{API}/me/orders", json={"product_code": code, "payment_method_kind": "FOREIGN_CARD"}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def _start(client, h, order, **over):
    body = {"amount_minor": order["amount_minor"], "currency": order["currency"], "one_time_confirmed": True, "locale": "ko", **over}
    return client.post(f"{API}/me/orders/{order['order_id']}/checkout", json=body, headers=h)


def _opened(client, h, order, **over):
    r = _start(client, h, order, **over)
    assert r.status_code == 201, r.text
    return r.json()


def _return(start, *, payment_key="pk_window_1", amount=None, order_id=None):
    """What Toss appends to the success URL: paymentKey, orderId, amount."""
    return {"payment_key": payment_key, "order_id": order_id or start["request"]["orderId"],
            "amount": amount if amount is not None else str(start["request"]["amount"]["value"])}


def _confirm(client, h, start, **kw):
    return client.post(f"{API}/me/checkout/{start['attempt_id']}/confirm", json=_return(start, **kw), headers=h)


def _attempts(db, order_id):
    db.expire_all()
    return list(db.scalars(select(Payment).where(Payment.order_id == uuid.UUID(order_id)).order_by(Payment.attempt)))


def _age(db, pay_id, seconds):
    pay = db.get(Payment, pay_id)
    pay.created_at = pay.created_at - timedelta(seconds=seconds)
    db.commit()


# ============================================================================================ the window

def test_the_window_opens_for_international_cards_only_at_the_dollar_price(client, toss, student, db):
    order = _usd_order(client, student["h"])
    assert (order["currency"], order["amount_minor"], order["payment_state"]) == ("USD", USD_BASIC, "CHECKOUT_READY")
    start = _opened(client, student["h"], order)
    req = start["request"]
    assert start["rail"] == "CHECKOUT" and start["client_key"] == TK + "foreignstub" and start["sdk"].startswith("https://js.tosspayments.com/")
    assert req["method"] == "CARD" and req["card"]["useInternationalCardOnly"] is True and req["card"]["language"] == "KO"
    assert req["amount"] == {"currency": "USD", "value": 179} and req["orderId"] == f"{uuid.UUID(order['order_id']).hex}-01"
    assert req["successUrl"] == f"https://app.example.com/services/payment/return?order={order['order_id']}&attempt={start['attempt_id']}&result=success"
    assert req["failUrl"].endswith("&result=fail")
    text = json.dumps(start)
    assert SK not in text and "sec-foreign-stub" not in text and "billing" not in text.lower()
    # Opening the window charges nothing and switches nothing on.
    assert toss.confirms == [] and toss.charges == [] and _engagements(db, _uid(db, student["email"])) == 0
    row = db.get(Order, uuid.UUID(order["order_id"]))
    assert row.status == OrderStatus.PENDING and row.payment_state == "CHECKOUT_PENDING"
    pay = _attempts(db, order["order_id"])[0]
    assert (pay.rail, pay.method_kind, pay.status, pay.provider_mid) == ("CHECKOUT", "FOREIGN_CARD", "CHECKOUT", FOREIGN_MID)


@pytest.mark.parametrize("locale,language", [("en", "EN"), ("ja", "JA"), ("zh-Hans", "ZH"), ("vi", "EN"), (None, "EN")])
def test_the_window_speaks_the_page_language_where_toss_supports_it(client, toss, student, locale, language):
    order = _usd_order(client, student["h"])
    assert _opened(client, student["h"], order, locale=locale)["request"]["card"]["language"] == language


def test_a_korean_card_order_never_opens_the_window_and_consent_and_amount_are_checked(client, toss, student):
    krw = client.post(f"{API}/me/orders", json={"product_code": "BASIC", "payment_method_kind": "DOMESTIC_CARD"},
                      headers=student["h"]).json()
    r = _start(client, student["h"], krw)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CURRENCY_MISMATCH"
    order = _usd_order(client, student["h"])
    assert _start(client, student["h"], order, one_time_confirmed=False).json()["detail"]["code"] == "CONSENT_REQUIRED"
    assert _start(client, student["h"], order, amount_minor=100).json()["detail"]["code"] == "AMOUNT_MISMATCH"
    assert _start(client, student["h"], order, currency="KRW").json()["detail"]["code"] == "AMOUNT_MISMATCH"


# ============================================================================================ confirm

def test_a_confirmed_payment_activates_once_and_reads_as_one_time(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    uid = _uid(db, student["email"])
    r = _confirm(client, student["h"], start)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "PAID" and body["payment_state"] == "PAID" and body["one_time"] is True and body["already_paid"] is False
    assert body["rail"] == "CHECKOUT" and body["paid_with"] == {"kind": "FOREIGN_CARD", "brand": None, "masked_number": None}
    assert (body["amount_minor"], body["currency"]) == (USD_BASIC, "USD") and body["paid_at"]
    for word in ("renew", "subscription", "next_billing", "next_charge", "recurr"):
        assert word not in r.text.lower()
    poid = start["request"]["orderId"]
    assert toss.confirms == [{"payment_key": "pk_window_1", "provider_order_id": poid, "amount_minor": USD_BASIC, "currency": "USD",
                              "idempotency_key": f"hg-confirm-{poid}", "mid": FOREIGN_MID}]
    pay = _attempts(db, order["order_id"])[0]
    assert pay.status == "PAID" and pay.provider_ref and pay.payment_method_id is None
    assert _engagements(db, uid) == 1
    plan = client.get(f"{API}/me/plan", headers=student["h"]).json()
    assert (plan["code"], plan["currency"], plan["amount_minor"]) == ("BASIC", "USD", USD_BASIC)
    # The receipt poll reads the same purchase.
    assert client.get(f"{API}/me/orders/{order['order_id']}", headers=student["h"]).json()["paid_with"]["kind"] == "FOREIGN_CARD"


def test_a_return_url_with_another_amount_confirms_nothing(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    for amount in ("1", "178.99", "17900", "", "abc"):
        r = _confirm(client, student["h"], start, amount=amount)
        assert r.status_code in (409, 422), (amount, r.text)
        start = _opened(client, student["h"], order) if r.status_code == 409 else start
    billing_api._hits.clear()  # the per-student rate limit is not what this test is about
    r = _confirm(client, student["h"], start, order_id="someone-elses-order-01")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PAYMENT_FAILED"
    assert toss.confirms == [] and _engagements(db, _uid(db, student["email"])) == 0
    assert all(p.status in ("FAILED", "CHECKOUT") for p in _attempts(db, order["order_id"]))
    # The genuine return still pays — once.
    assert _confirm(client, student["h"], start, amount="179.00").json()["status"] == "PAID"
    assert len(toss.confirms) == 1


@pytest.mark.parametrize("over", [{"confirm_amount": 100}, {"confirm_currency": "KRW"}])
def test_a_provider_amount_or_currency_that_is_not_the_orders_activates_nothing(client, toss, student, db, over):
    for k, v in over.items():
        setattr(toss, k, v)
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    r = _confirm(client, student["h"], start)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PAYMENT_UNDER_REVIEW"
    assert _engagements(db, _uid(db, student["email"])) == 0 and _attempts(db, order["order_id"])[0].status == "REVIEW"
    # Money may have moved: nothing more is charged for this student until a person has looked.
    assert _start(client, student["h"], order).json()["detail"]["code"] == "PAYMENT_UNDER_REVIEW"


def test_reload_double_click_and_replay_confirm_once(client, toss, student, db):
    order = _usd_order(client, student["h"])
    uid = _uid(db, student["email"])
    tab_a = _opened(client, student["h"], order)
    tab_b = _opened(client, student["h"], order)      # a second tab opened its own window
    assert tab_a["request"]["orderId"] != tab_b["request"]["orderId"]
    assert _confirm(client, student["h"], tab_a).json()["already_paid"] is False
    # Reload of the success URL, a double click, a replayed request: the same answer, no second confirm.
    for _ in range(3):
        again = _confirm(client, student["h"], tab_a)
        assert again.status_code == 200 and again.json()["already_paid"] is True
    # The other tab's window comes back too. It is never confirmed: Toss lets that authentication lapse uncharged.
    other = _confirm(client, student["h"], tab_b, payment_key="pk_window_2")
    assert other.status_code == 200 and other.json()["already_paid"] is True
    assert len(toss.confirms) == 1 and len(toss.approvals) == 1 and _engagements(db, uid) == 1
    assert [(p.status, p.failure_code) for p in _attempts(db, order["order_id"])] == [("PAID", None), ("CANCELLED", "SUPERSEDED")]
    # A paid order opens no new window, and the plan cannot be bought again from a fresh order.
    assert _start(client, student["h"], order).json()["already_paid"] is True
    r = client.post(f"{API}/me/orders", json={"product_code": "BASIC", "payment_method_kind": "FOREIGN_CARD"}, headers=student["h"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PLAN_ALREADY_ACTIVE"


def test_a_window_attempt_belongs_to_one_student(client, toss, student):
    from tests.v22_helpers import register_student

    other = register_student(client)
    start = _opened(client, student["h"], _usd_order(client, student["h"]))
    assert _confirm(client, other["h"], start).status_code == 404
    assert client.post(f"{API}/me/checkout/{start['attempt_id']}/fail", json={"code": "USER_CANCEL"}, headers=other["h"]).status_code == 404
    assert client.post(f"{API}/me/checkout/{uuid.uuid4()}/confirm", json=_return(start), headers=student["h"]).status_code == 404
    assert toss.confirms == []


# ============================================================================================ unknown outcomes

def test_a_confirm_timeout_is_reconciled_never_called_a_failure(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    uid = _uid(db, student["email"])
    toss.confirm_error, toss.record_on_error = ProviderError("NETWORK", "timeout"), True   # the answer was lost; Toss approved
    r = _confirm(client, student["h"], start)
    assert r.status_code == 202 and r.json()["code"] == "PAYMENT_PENDING_CONFIRMATION" and r.json()["payment_state"] == "CHARGING"
    assert _engagements(db, uid) == 0
    # While it is being checked (Toss's record not visible yet): no cancelling, no second window, no second confirm.
    recorded = dict(toss.payments)
    toss.payments.clear()
    assert client.post(f"{API}/me/orders/{order['order_id']}/cancel", headers=student["h"]).status_code == 409
    assert _start(client, student["h"], order).json()["detail"]["code"] == "PAYMENT_IN_PROGRESS"
    toss.payments.update(recorded)
    toss.confirm_error = None
    # The receipt poll asks Toss, finds the approval, and activates — once.
    assert client.get(f"{API}/me/orders/{order['order_id']}", headers=student["h"]).json()["status"] == "PAID"
    assert _confirm(client, student["h"], start).json()["already_paid"] is True
    assert len(toss.approvals) == 1 and _engagements(db, uid) == 1


def test_a_confirm_that_never_reached_toss_is_resent_with_the_same_key(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    poid = start["request"]["orderId"]
    toss.confirm_error = ProviderError("FAILED_INTERNAL_SYSTEM_PROCESSING", "5xx")
    toss.confirm_error.http_status = 500
    assert _confirm(client, student["h"], start).status_code == 202
    # Toss holds the window's authentication and no approval.
    toss.payments[poid] = toss.charge_of(provider_order_id=poid, amount_minor=USD_BASIC, currency="USD", status="IN_PROGRESS")
    toss.confirm_error = None
    # The sweep is global; other tests may leave their own unresolved orders, so this one is judged by its own order.
    billing_api.reconcile_all(db)                                # the sweep waits until a confirm could no longer be in flight
    db.expire_all()
    assert db.get(Order, uuid.UUID(order["order_id"])).payment_state == "CHARGING" and len(toss.confirms) == 1
    pay = _attempts(db, order["order_id"])[0]
    _age(db, pay.id, billing_api.IN_FLIGHT_SECONDS + 5)
    db.query(Order).filter(Order.id == uuid.UUID(order["order_id"])).update({"updated_at": pay.created_at})
    db.commit()
    billing_api.reconcile_all(db)
    db.expire_all()
    assert db.get(Order, uuid.UUID(order["order_id"])).status.value == "PAID"
    assert [c["idempotency_key"] for c in toss.confirms] == [f"hg-confirm-{poid}"] * 2 and len(toss.approvals) == 1
    assert _engagements(db, _uid(db, student["email"])) == 1


def test_an_unknown_outcome_toss_has_no_record_of_becomes_payable_again_only_later(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    toss.confirm_error = ProviderError("NETWORK", "timeout")      # and Toss never saw it
    assert _confirm(client, student["h"], start).status_code == 202
    toss.confirm_error = None
    r = client.get(f"{API}/me/orders/{order['order_id']}", headers=student["h"]).json()
    assert r["payment_state"] == "CHARGING"                      # still "checking": never "you were not charged" yet
    assert _start(client, student["h"], order).json()["detail"]["code"] == "PAYMENT_IN_PROGRESS"
    _age(db, _attempts(db, order["order_id"])[0].id, billing_api.IN_FLIGHT_SECONDS + 5)
    again = _opened(client, student["h"], order)                 # Toss has nothing: that attempt did not happen
    assert again["request"]["orderId"].endswith("-02")
    assert _confirm(client, student["h"], again).json()["status"] == "PAID"
    assert [p.status for p in _attempts(db, order["order_id"])] == ["FAILED", "PAID"]


def test_a_webhook_replay_only_prompts_a_lookup(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    uid = _uid(db, student["email"])
    poid = start["request"]["orderId"]
    toss.confirm_error = ProviderError("NETWORK", "timeout")
    assert _confirm(client, student["h"], start).status_code == 202
    forged = {"eventType": "PAYMENT_STATUS_CHANGED", "createdAt": "2026-12-03T10:00:00", "data": {"orderId": poid, "status": "DONE"}}
    assert _hook(client, forged).status_code == 200 and _engagements(db, uid) == 0   # the body is not believed
    toss.payments[poid] = toss.charge_of(provider_order_id=poid, amount_minor=USD_BASIC, currency="USD")
    real = {**forged, "createdAt": "2026-12-03T10:00:05"}
    assert _hook(client, real).json() == {"ok": True, "duplicate": False} and _engagements(db, uid) == 1
    assert _hook(client, real).json() == {"ok": True, "duplicate": True}
    # Every later path — another delivery, the poll, the sweep, the return URL — finds it paid and adds nothing.
    assert _hook(client, {**forged, "createdAt": "2026-12-03T10:00:09"}).status_code == 200
    client.get(f"{API}/me/orders/{order['order_id']}", headers=student["h"])
    billing_api.reconcile_all(db)
    toss.confirm_error = None
    assert _confirm(client, student["h"], start).json()["already_paid"] is True
    assert _engagements(db, uid) == 1 and len(toss.confirms) == 1


# ============================================================================================ failures

@pytest.mark.parametrize("code,category", [
    ("PAY_PROCESS_CANCELED", "PAYMENT_CANCELLED"), ("USER_CANCEL", "PAYMENT_CANCELLED"),
    ("REJECT_CARD_COMPANY", "CARD_DECLINED"), ("INVALID_CARD_EXPIRATION", "CARD_DECLINED"),
    ("INVALID_AUTHORIZE_AUTH", "AUTH_FAILED"), ("PAY_PROCESS_ABORTED", "AUTH_FAILED"),
    ("FAILED_INTERNAL_SYSTEM_PROCESSING", "PROVIDER_UNAVAILABLE"), ("SOMETHING_NEW", "PAYMENT_FAILED"), (None, "PAYMENT_FAILED"),
])
def test_a_fail_return_shows_a_category_and_keeps_the_raw_code_internal(client, toss, student, db, code, category):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    r = client.post(f"{API}/me/checkout/{start['attempt_id']}/fail", json={"code": code, "message": "카드사 원문 메시지"},
                    headers=student["h"])
    assert r.status_code == 200 and r.json()["code"] == category
    assert "카드사" not in r.text and (code is None or code not in r.text)
    assert r.json()["order"]["payment_state"] == "CHECKOUT_READY" and toss.confirms == []
    log = db.scalar(select(AuditLog).where(AuditLog.action == "order.checkout_failed", AuditLog.entity_id == order["order_id"]))
    assert log.detail["provider_code"] == (code or "") and log.detail["provider_message"] == "카드사 원문 메시지"
    # "다시 결제": a fresh attempt.
    assert _opened(client, student["h"], order)["request"]["orderId"].endswith("-02")


def test_a_declined_confirm_says_why_in_customer_words_and_a_retry_is_a_new_attempt(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    toss.confirm_error = ProviderError("REJECT_CARD_COMPANY", "카드사에서 승인을 거절했습니다.")
    r = _confirm(client, student["h"], start)
    assert r.status_code == 402 and r.json()["detail"]["code"] == "CARD_DECLINED" and "카드사" not in r.text
    row = db.get(Order, uuid.UUID(order["order_id"]))
    assert row.status == OrderStatus.PENDING and row.payment_state == "FAILED"
    toss.confirm_error = None
    again = _opened(client, student["h"], order)
    assert _confirm(client, student["h"], again).json()["status"] == "PAID"
    keys = [c["idempotency_key"] for c in toss.confirms]
    assert len(set(keys)) == 2   # a fresh key: Toss must not replay the cached decline


def test_a_fail_url_replayed_after_success_changes_nothing(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    assert _confirm(client, student["h"], start).json()["status"] == "PAID"
    r = client.post(f"{API}/me/checkout/{start['attempt_id']}/fail", json={"code": "PAY_PROCESS_CANCELED"}, headers=student["h"])
    assert r.status_code == 200 and r.json()["attempt_status"] == "PAID" and r.json()["order"]["status"] == "PAID"
    assert _engagements(db, _uid(db, student["email"])) == 1


def test_a_cancelled_order_confirms_nothing_from_a_late_window(client, toss, student, db):
    order = _usd_order(client, student["h"])
    start = _opened(client, student["h"], order)
    assert client.post(f"{API}/me/orders/{order['order_id']}/cancel", headers=student["h"]).status_code == 200
    r = _confirm(client, student["h"], start)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ORDER_NOT_PAYABLE" and toss.confirms == []


# ============================================================================================ gate

def test_the_foreign_rail_is_not_offered_live_until_verified(toss, monkeypatch):
    s = get_settings()
    av = lambda **kw: billing_svc.availability("FOREIGN_CARD", **kw)  # noqa: E731
    assert av().available and av().mode == "test" and av().currency == "USD"
    monkeypatch.setattr(s, "toss_env", "live")
    assert av().reason == "MODE_MISMATCH"
    monkeypatch.setattr(s, "toss_foreign_checkout_client_key", "live_" + "ck_stub")
    monkeypatch.setattr(s, "toss_foreign_checkout_secret_key", "live_" + "sk_stub")
    assert av().reason == "LIVE_PAYMENT_DISABLED"
    monkeypatch.setattr(s, "live_payment_enabled", True)
    assert av().reason == "CAPABILITY_UNVERIFIED"
    monkeypatch.setattr(s, "toss_capability_foreign_card", "VERIFIED")
    assert av().available and av().mode == "live"
    assert av(currency="KRW").reason == "CURRENCY_MISMATCH"
    # The one-time rail stores no credential, so it does not depend on the billing-key envelope key.
    monkeypatch.delenv(crypto.ENV_KEY)
    monkeypatch.setattr(s, "payment_token_encryption_key", None)
    assert av().available and billing_svc.availability("DOMESTIC_CARD").reason in ("ENCRYPTION_NOT_CONFIGURED", "MODE_MISMATCH")


def test_the_release_gate_refuses_the_retired_window_rail_for_international_cards(toss, monkeypatch, tmp_path):
    """Since the owner-supplied foreign-card guide (docs/해외카드_빌링 개발 가이드.pdf, read 2026-12-08: "빌링결제창 사용
    불가", currency-specific 자동결제 MID, merchant card form), the one-time window is not a launchable rail: a window
    merchant in the configuration, or a CHECKOUT evidence record, fails the gate. The window code stays dormant."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import payment_release_gate as gate

    s = get_settings()
    assert any("retired one-time window" in p for p in billing_svc.architecture_violations(s))
    records = json.loads(gate.EVIDENCE.read_text())
    records["methods"]["FOREIGN_CARD"] = {"rail": "CHECKOUT", "mid": "hgforeignusd", "currency": "USD"}
    evidence = tmp_path / "live-capabilities.json"
    evidence.write_text(json.dumps(records))
    monkeypatch.setattr(gate, "EVIDENCE", evidence)
    problems = gate.evidence_problems([], billing_svc, s)
    assert any("FOREIGN_CARD: the capability record is not for the guide's rail (BILLING_KEY / CARD_FORM)" in p for p in problems)
    assert any("FOREIGN_CARD: the capability record is not for the contracted MID" in p for p in problems)


def test_unavailable_window_is_refused_before_anything_opens(client, toss, student, db, monkeypatch):
    order = _usd_order(client, student["h"])
    monkeypatch.setattr(get_settings(), "toss_capability_foreign_card", "BLOCKED")
    r = _start(client, student["h"], order)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "METHOD_UNAVAILABLE"
    assert db.scalar(select(func.count()).select_from(Payment).where(Payment.order_id == uuid.UUID(order["order_id"]))) == 0
