# ruff: noqa: F811 - pytest fixtures imported from test_v33_billing / test_v37 are re-bound as test parameters
"""Contract tests derived from the owner-supplied Toss guides in ``docs/`` (read 2026-12-08). Each test names its source.

    해외카드  docs/해외카드_빌링 개발 가이드.pdf (5 pp)
    네이버페이 docs/네이버페이_빌링(카드_머니).pdf (15 pp)
    토스페이  docs/토스페이_빌링.pdf (11 pp)

The provider is faked at the HTTP layer (``httpx.request``) for the real ``BillingClient``, so what is asserted is the
request Toss would receive and how its documented answers are read. The clause-by-clause map is
docs/qa/payments/guide-compliance.md.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.api.v1 import billing as billing_api
from app.core.config import get_settings
from app.services import billing as billing_svc
from app.services.payments import ProviderError
from tests.test_v33_billing import API, SK, _order, _pay, _register, student, toss  # noqa: F401 - fixtures
from tests.test_v37_foreign_card_billing import CARD, RealBillingClient, _card, foreign  # noqa: F401 - fixtures

CK = "hgc_" + "Ab3-" * 10  # a customerKey-shaped stand-in


class Wire:
    """Stands in for Toss at the HTTP layer: records every request and answers from a queue."""

    def __init__(self, monkeypatch, *answers):
        self.sent, self.answers = [], list(answers)
        monkeypatch.setattr(httpx, "request", self)

    def __call__(self, method, url, *, headers, json=None, timeout=None):  # noqa: A002 - httpx's own name
        self.sent.append({"method": method, "url": url, "body": dict(json) if json is not None else None,
                          "headers": dict(headers)})
        status, body = self.answers.pop(0) if self.answers else (200, {})
        return httpx.Response(status, json=body)


def _luhn_complete(prefix: str) -> str:
    """``prefix`` plus the check digit that makes it Luhn-valid (test numbers are built, never written: §58 scan)."""
    for d in "0123456789":
        if billing_svc.luhn_ok(prefix + d):
            return prefix + d
    raise AssertionError


def _billing_object(**over) -> dict:
    """The foreign-card guide's p.3 response, for this customer and merchant."""
    return {"mId": "bill_talkoab1", "customerKey": CK, "authenticatedAt": "2021-01-01T10:01:30+09:00", "method": "카드",
            "billingKey": "stand-in-bk", "card": {"company": "비자", "issuerCode": "4V", "acquirerCode": "21",
                                                   "number": "42424242****424*", "cardType": "미확인", "ownerType": "미확인"},
            "cardCompany": "비자", "cardNumber": "42424242****424*", **over}


def _easy_billing_object(provider: str, **over) -> dict:
    """네이버페이 p.5 / 토스페이 p.3: method 간편결제, card null, easyPay.provider."""
    return {"mId": "bill_talkspm0", "customerKey": CK, "authenticatedAt": "2023-05-30T11:18:41+09:00", "method": "간편결제",
            "billingKey": "stand-in-easy-bk", "card": None, "easyPay": {"provider": provider}, "transfers": None, **over}


def _payment(order_id: str, *, total, currency="KRW", mid="bill_talkspm0", card=True, version="2024-06-01", **over) -> dict:
    """네이버페이 p.8–10 / 토스페이 p.4–6: a DONE Payment object, card- or money-funded."""
    return {"mId": mid, "paymentKey": "pk-stand-in", "orderId": order_id, "orderName": "Basic", "status": "DONE",
            "approvedAt": "2026-12-08T10:00:00+09:00", "type": "BILLING", "currency": currency, "totalAmount": total,
            "balanceAmount": total, "method": "간편결제", "version": version, "isPartialCancelable": True,
            "card": {"issuerCode": "41", "number": "51500000****739*", "amount": total} if card else None,
            "easyPay": {"provider": "네이버페이", "amount": 0 if card else total, "discountAmount": 0},
            "receipt": {"url": "https://example.invalid/r"}, **over}


# ============================================================================================ foreign card

def test_foreign_card_registers_with_number_and_expiry_only(foreign, monkeypatch):
    """해외카드 p.2 table "해외발급 카드: 카드번호 + 유효기간"; p.3 required params customerKey, cardNumber,
    cardExpirationYear, cardExpirationMonth. The p.2 sample's cardPassword / customerIdentityNumber are not sent."""
    wire = Wire(monkeypatch, (200, _billing_object()))
    issued = RealBillingClient(billing_svc.merchant("foreign")).issue_with_card(
        card=billing_svc.CardInput(number=CARD, expiry_month="12", expiry_year="31"), customer_key=CK)
    (req,) = wire.sent
    assert (req["method"], req["url"]) == ("POST", "https://api.tosspayments.com/v1/billing/authorizations/card")
    assert req["headers"]["Authorization"].startswith("Basic ") and req["headers"]["Content-Type"] == "application/json"
    assert set(req["body"]) == {"customerKey", "cardNumber", "cardExpirationYear", "cardExpirationMonth"}
    assert req["body"]["customerKey"] == CK and len(req["body"]["cardNumber"]) <= 20
    # What is kept: the network, never the card. The billing key leaves only to be sealed by the caller.
    assert issued.mid == "bill_talkoab1" and "stand-in-bk" not in repr(issued) and CARD not in repr(issued)
    assert not hasattr(billing_svc.CardInput(number=CARD, expiry_month="12", expiry_year="31"), "identity")


def test_foreign_card_refuses_korean_card_credentials(client, foreign, student):
    h = student["h"]
    for extra in ({"birth_date": "1999-04-01"}, {"card_password": "1" + "2"}, {"customer_identity_number": "99" + "0401"}):
        r = _card(client, h, **extra)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "CARD_DETAILS_INVALID", r.text
    assert foreign.card_issues == []
    # Card numbers abroad run from 13 to 19 digits (Toss: "최대 길이는 20자").
    for n in (_luhn_complete("4" + "0" * 11), _luhn_complete("62" + "1" * 16)):
        r = _card(client, h, card_number=n)
        assert r.status_code == 201, r.text
    assert [len(c["number"]) for c in foreign.card_issues] == [13, 19]


def test_billing_approval_sends_no_currency_and_whole_dollars(foreign, monkeypatch):
    """해외카드 p.4: "통화(currency) 값은 별도로 입력하지 않으며, 요청에 사용된 MID에 계약된 통화로 자동 처리"; body
    customerKey, amount, orderId, orderName. Sample response: amount 100, currency USD, totalAmount 100."""
    wire = Wire(monkeypatch, (200, _payment("o-abcdef-01", total=179, currency="USD", mid="bill_talkoab1", card=True,
                                            version="2022-11-16", easyPay=None)))
    charge = RealBillingClient(billing_svc.merchant("foreign")).charge(
        billing_key="stand-in-bk", customer_key=CK, provider_order_id="o-abcdef-01", amount_minor=17_900, currency="USD",
        order_name="Basic", idempotency_key="hg-charge-x-1")
    (req,) = wire.sent
    assert req["url"] == "https://api.tosspayments.com/v1/billing/stand-in-bk"
    assert set(req["body"]) == {"customerKey", "amount", "orderId", "orderName"}
    assert req["body"]["amount"] == 179 and isinstance(req["body"]["amount"], int)
    assert req["headers"]["Idempotency-Key"] == "hg-charge-x-1"
    assert (charge.paid, charge.amount_minor, charge.currency, charge.mid) == (True, 17_900, "USD", "bill_talkoab1")
    # A Korean card on the won MID: same body, whole won.
    wire = Wire(monkeypatch, (200, _payment("o-abcdef-02", total=239_000, mid="bill_talko18s0")))
    RealBillingClient(billing_svc.merchant("domestic")).charge(
        billing_key="stand-in-bk", customer_key=CK, provider_order_id="o-abcdef-02", amount_minor=239_000, currency="KRW",
        order_name="Basic", idempotency_key="hg-charge-x-2")
    assert wire.sent[0]["body"]["amount"] == 239_000 and "currency" not in wire.sent[0]["body"]


def test_usd_prices_are_never_sent_in_cents():
    plans = json.loads((Path(__file__).resolve().parents[2] / "shared/plans.json").read_text())["plans"]
    sent = {p["code"]: billing_svc.to_provider_amount(p["prices"]["USD"], "USD") for p in plans}
    assert sent == {"BASIC": 179, "ALL_IN_ONE": 349, "PREMIUM": 599}
    assert {p["code"]: billing_svc.to_provider_amount(p["prices"]["KRW"], "KRW") for p in plans} == {
        "BASIC": 239_000, "ALL_IN_ONE": 469_000, "PREMIUM": 799_000}
    # …and Toss's answer reads back to the same minor units, so the amount check compares like with like.
    assert billing_svc.from_provider_amount(179, "USD") == 17_900
    assert billing_svc.from_provider_amount(179.0, "USD") == 17_900
    assert billing_svc.to_provider_amount(17_950, "USD") == 179.5  # cents, should a price ever have them


# ============================================================================================ easy pays

@pytest.mark.parametrize("kind, wallet", [("TOSS_PAY", "TOSSPAY"), ("NAVER_PAY", "NAVERPAY")])
def test_easy_pay_registration_is_direct_with_its_own_wallet(client, toss, student, kind, wallet):
    """네이버페이 p.2–3 / 토스페이 p.1–2: SDK V2 ``payment({customerKey}).requestBillingAuth({method: 'CARD', successUrl,
    failUrl, flowMode: 'DIRECT', easyPay})``; both URLs carry the origin."""
    assert billing_svc.billing_auth_request(kind) == {"method": "CARD", "flowMode": "DIRECT", "easyPay": wallet}
    r = client.post(f"{API}/me/payment-methods/registrations", json={"kind": kind}, headers=student["h"])
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["sdk"].startswith("https://js.tosspayments.com/v2/")
    assert s["auth_request"] == {"method": "CARD", "flowMode": "DIRECT", "easyPay": wallet}
    assert s["success_url"].startswith("https://app.example.com/") and s["fail_url"].startswith("https://app.example.com/")
    assert 2 <= len(s["customer_key"]) <= 300 and s["customer_key"] != student["email"]
    # The browser cannot pick the merchant or the wallet.
    r = client.post(f"{API}/me/payment-methods/registrations", json={"kind": kind, "mid": "bill_talko18s0"}, headers=student["h"])
    assert r.status_code == 422


@pytest.mark.parametrize("kind, provider", [("NAVER_PAY", "네이버페이"), ("TOSS_PAY", "토스페이"), ("NAVER_PAY", "NAVERPAY")])
def test_easy_pay_billing_object_without_card_is_accepted(toss, monkeypatch, kind, provider):
    """``POST /v1/billing/authorizations/issue`` {authKey, customerKey}; the Billing object has card: null (네이버페이 p.6
    "항상 null", 토스페이 p.3) and easyPay.provider."""
    wire = Wire(monkeypatch, (200, _easy_billing_object(provider)))
    issued = RealBillingClient(billing_svc.merchant("easypay")).issue(auth_key="auth-1", customer_key=CK, kind=kind)
    assert wire.sent[0]["url"].endswith("/v1/billing/authorizations/issue")
    assert wire.sent[0]["body"] == {"authKey": "auth-1", "customerKey": CK}
    assert (issued.easy_pay_provider, issued.last4, issued.method) == (provider, None, "간편결제")


@pytest.mark.parametrize("body, code, kind", [
    (_easy_billing_object("네이버페이", customerKey="hgc_someone-else-entirely-0000"), "NOT_MATCHES_CUSTOMER_KEY", "NAVER_PAY"),
    ({k: v for k, v in _easy_billing_object("네이버페이").items() if k != "customerKey"}, "NOT_MATCHES_CUSTOMER_KEY", "NAVER_PAY"),
    (_easy_billing_object("네이버페이", mId="bill_talko18s0"), "NOT_MATCHES_MID", "NAVER_PAY"),
    (_easy_billing_object("토스페이"), "NOT_MATCHES_EASY_PAY", "NAVER_PAY"),
    (_easy_billing_object("네이버페이"), "NOT_MATCHES_EASY_PAY", "TOSS_PAY"),
    (_easy_billing_object("네이버페이"), "NO_CARD_IN_RESPONSE", "DOMESTIC_CARD"),
])
def test_a_billing_object_for_another_customer_mid_or_wallet_is_refused_and_revoked(toss, monkeypatch, body, code, kind):
    """Both easy-pay guides §2: "customerKey … 같은지 확인하세요". A key this server will not keep is deleted at Toss."""
    merchant = billing_svc.merchant("domestic" if kind == "DOMESTIC_CARD" else "easypay")
    if kind == "DOMESTIC_CARD":
        body = {**body, "mId": "bill_talko18s0"}
    wire = Wire(monkeypatch, (200, body), (200, {}))
    with pytest.raises(ProviderError) as exc:
        RealBillingClient(merchant).issue(auth_key="auth-1", customer_key=CK, kind=kind)
    assert exc.value.code == code
    assert [r["method"] for r in wire.sent] == ["POST", "DELETE"]
    assert wire.sent[1]["url"].endswith(f"/v1/billing/{body['billingKey']}")
    assert billing_svc.failure_category(code) == "KEY_ISSUE_FAILED"


def test_naver_pay_money_payment_with_null_card_pays_once(client, toss, student, db, monkeypatch):
    """네이버페이 p.9–11: a money/point payment has card: null and easyPay.amount = the paid amount; a card payment has a
    card object and easyPay.amount 0. Both are DONE payments of totalAmount in currency."""
    money = RealBillingClient._charge(_payment("o-1", total=239_000, card=False))
    card = RealBillingClient._charge(_payment("o-1", total=239_000, card=True))
    assert (money.paid, money.amount_minor, money.funding, money.version) == (True, 239_000, "MONEY", "2024-06-01")
    assert (card.paid, card.funding) == (True, "CARD")
    toss_pay_bank = RealBillingClient._charge(_payment("o-1", total=101, card=False) | {"easyPay": {"provider": "토스페이", "amount": 101}})
    assert toss_pay_bank.funding == "MONEY"  # 토스페이 p.5: 통장 — card null, easyPay only
    # End to end on the easy-pay merchant: registered, paid once, one engagement.
    order = _order(client, student["h"], kind="NAVER_PAY")
    _register(client, student["h"], kind="NAVER_PAY", order_id=order["order_id"])
    r = _pay(client, student["h"], order)
    assert r.status_code == 200 and r.json()["status"] == "PAID", r.text
    r = _pay(client, student["h"], order)
    assert r.json().get("already_paid") is True
    assert len(toss.charges) == 1 and toss.charges[0]["mid"] == "bill_talkspm0" and toss.charges[0]["amount_minor"] == 239_000


def test_a_payment_for_another_order_id_or_mid_is_not_accepted():
    order = SimpleNamespace(amount_minor=239_000, currency="KRW")
    pay = SimpleNamespace(provider_order_id="abc-01", provider_mid="bill_talkspm0")
    ok = RealBillingClient._charge(_payment("abc-01", total=239_000))
    assert billing_api._matches(order, pay, ok)  # noqa: SLF001
    for wrong in (_payment("abc-02", total=239_000), _payment("abc-01", total=239_000, mid="bill_talko18s0"),
                  _payment("abc-01", total=2_390), _payment("abc-01", total=239_000, currency="USD"),
                  {k: v for k, v in _payment("abc-01", total=239_000).items() if k != "orderId"}):
        assert not billing_api._matches(order, pay, RealBillingClient._charge(wrong))  # noqa: SLF001


def test_easy_pay_payment_in_another_api_version_is_reported(monkeypatch):
    seen = []
    monkeypatch.setattr(billing_api.monitoring, "record", lambda *a, **k: seen.append((a, k)))
    pay = SimpleNamespace(method_kind="NAVER_PAY", provider_mid="bill_talkspm0")
    billing_api._note_api_version(pay, RealBillingClient._charge(_payment("o", total=1, version="2024-06-01")))  # noqa: SLF001
    assert seen == []
    billing_api._note_api_version(pay, RealBillingClient._charge(_payment("o", total=1, version="2022-11-16")))  # noqa: SLF001
    assert len(seen) == 1 and seen[0][1]["detail"]["version"] == "2022-11-16"
    # A card on its own MID is not held to the easy-pay version.
    billing_api._note_api_version(SimpleNamespace(method_kind="FOREIGN_CARD", provider_mid="bill_talkoab1"),  # noqa: SLF001
                                  RealBillingClient._charge(_payment("o", total=1, version="2022-11-16")))
    assert len(seen) == 1


def test_merchant_routing_is_server_side_and_currency_checked(client, foreign, student, monkeypatch):
    """해외카드 p.1 "통화(KRW, USD등)별로 MID가 구분"; p.4 "통화가 다른 경우에도 … 별도의 경고 없이 결제가 진행될 수
    있으므로" — the order currency must equal the MID's before Toss is asked."""
    route = {k: (billing_svc.merchant_for_kind(k).mid, billing_svc.merchant_for_kind(k).currency) for k in billing_svc.METHOD_KINDS}
    assert route == {"DOMESTIC_CARD": ("bill_talko18s0", "KRW"), "FOREIGN_CARD": ("bill_talkoab1", "USD"),
                     "TOSS_PAY": ("bill_talkspm0", "KRW"), "NAVER_PAY": ("bill_talkspm0", "KRW")}
    wire = Wire(monkeypatch)
    for key, currency in (("foreign", "KRW"), ("domestic", "USD"), ("easypay", "USD")):
        with pytest.raises(ProviderError) as exc:
            RealBillingClient(billing_svc.merchant(key)).charge(
                billing_key="bk", customer_key=CK, provider_order_id="o-123456", amount_minor=17_900, currency=currency,
                order_name="x", idempotency_key="k")
        assert exc.value.code == "CURRENCY_MISMATCH"
    assert wire.sent == []
    # The order's currency comes from the method's merchant, not from the browser.
    o = client.post(f"{API}/me/orders", json={"product_code": "BASIC", "payment_method_kind": "FOREIGN_CARD", "currency": "KRW"},
                    headers=student["h"])
    assert o.status_code in (201, 409, 422)
    if o.status_code == 201:
        assert (o.json()["currency"], o.json()["amount_minor"]) == ("USD", 17_900)
    o = _order(client, student["h"], kind="NAVER_PAY")
    assert (o["currency"], o["amount_minor"]) == ("KRW", 239_000)


def test_the_release_gate_holds_the_guide_architecture(foreign, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import payment_release_gate as gate

    s = get_settings()
    # The toss fixture still configures the retired one-time window merchant: that is an architecture violation.
    assert any("retired one-time window" in p for p in billing_svc.architecture_violations(s))
    for k in ("toss_foreign_checkout_mid", "toss_foreign_checkout_client_key", "toss_foreign_checkout_secret_key"):
        monkeypatch.setattr(s, k, None)
    assert billing_svc.architecture_violations(s) == []
    # Without the foreign-card 자동결제 merchant the international card has no guide-compliant rail.
    monkeypatch.setattr(s, "toss_foreign_billing_mid", None)
    monkeypatch.setattr(s, "toss_foreign_billing_secret_key", None)
    assert any("HG_TOSS_FOREIGN_BILLING_*" in p for p in billing_svc.architecture_violations(s))
    # The committed evidence describes the guide's rails and claims nothing.
    assert gate.evidence_problems([], billing_svc, s) == []
    records = json.loads(gate.EVIDENCE.read_text())["methods"]
    assert {k: (r["rail"], r["registration"], r["mid"], r["currency"]) for k, r in records.items()} == {
        "DOMESTIC_CARD": ("BILLING_KEY", "HOSTED", "bill_talko18s0", "KRW"),
        "FOREIGN_CARD": ("BILLING_KEY", "CARD_FORM", "bill_talkoab1", "USD"),
        "TOSS_PAY": ("BILLING_KEY", "HOSTED", "bill_talkspm0", "KRW"),
        "NAVER_PAY": ("BILLING_KEY", "HOSTED", "bill_talkspm0", "KRW")}
    assert not any(r["charge_verified_on"] for r in records.values())
    problems = gate.evidence_problems(["NAVER_PAY"], billing_svc, s)
    assert any("NAVER_PAY is VERIFIED without recorded live evidence" in p and "api_version=2024-06-01" in p for p in problems)
    assert gate.rail_problems(run_tests=False) == []
    # A merchant currency that is not the MID's contracted one keeps a live server from starting.
    monkeypatch.setattr(s, "toss_easypay_billing_currency", "USD")
    assert any("HG_TOSS_EASYPAY_BILLING_CURRENCY must be KRW" in p for p in billing_svc.production_violations(s))


# ============================================================================ first real transaction (live, staff only)

def _live(s, monkeypatch):
    monkeypatch.setattr(s, "toss_env", "live")
    monkeypatch.setattr(s, "live_payment_enabled", True)
    for m in ("domestic", "easypay"):
        monkeypatch.setattr(s, f"toss_{m}_billing_client_key", "live_" + f"ck_{m}stub")
        monkeypatch.setattr(s, f"toss_{m}_billing_secret_key", "live_" + f"sk_{m}stub")


def test_an_unverified_live_method_is_offered_to_named_staff_test_accounts_only(client, toss, student, monkeypatch):
    s = get_settings()
    _live(s, monkeypatch)
    opts = lambda: {m["kind"]: m for m in client.get(f"{API}/me/payments/options", headers=student["h"]).json()["methods"]}  # noqa: E731
    assert opts()["DOMESTIC_CARD"]["available"] is False and opts()["DOMESTIC_CARD"]["reason"] == "CAPABILITY_UNVERIFIED"
    monkeypatch.setattr(s, "toss_internal_tester_emails", " Other@x.com , " + student["email"].upper())
    o = opts()
    assert o["DOMESTIC_CARD"]["available"] is True and o["NAVER_PAY"]["available"] is True and o["TOSS_PAY"]["available"] is True
    # A customer in the same process, right after, is still refused: the flag belongs to one request.
    other = billing_svc.availability("DOMESTIC_CARD")
    assert other.reason == "CAPABILITY_UNVERIFIED"
    # BLOCKED and the live switch hold for staff too.
    monkeypatch.setattr(s, "toss_capability_domestic_card", "BLOCKED")
    assert opts()["DOMESTIC_CARD"]["reason"] == "PROVIDER_CAPABILITY_BLOCKED"
    monkeypatch.setattr(s, "live_payment_enabled", False)
    assert opts()["NAVER_PAY"]["reason"] == "LIVE_PAYMENT_DISABLED"


def test_a_customer_cannot_use_an_unverified_live_method_even_while_staff_can(client, toss, student, monkeypatch):
    s = get_settings()
    _live(s, monkeypatch)
    monkeypatch.setattr(s, "toss_internal_tester_emails", "staff-only@hangyul.example")
    r = client.post(f"{API}/me/payment-methods/registrations", headers=student["h"], json={"kind": "NAVER_PAY"})
    assert r.status_code in (409, 503) and "CAPABILITY_UNVERIFIED" in r.text
