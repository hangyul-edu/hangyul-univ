"""Toss Payments — the two rails this product takes real money on.

Hangyul's products are one-time purchases. Nothing in this module, or anywhere else in the server,
schedules, renews or repeats a charge. Which rail a purchase uses is fixed by the kind of payment method:

    BILLING_KEY  (Korean card, Toss Pay, Naver Pay — KRW list; international card — USD list)
        payment-method registration → billing key → ONE server-side charge → PAID → entitlement

    CHECKOUT     (international card, only on a deployment without a foreign billing merchant — USD list)
        Toss-hosted one-time payment window, international cards only → return URL
        → ONE server-side confirm (``POST /v1/payments/confirm``) → PAID → entitlement

How an international card is registered (owner decision, 2026-12-04): the foreign-card 자동결제 merchant
(``bill_talkoab1``, ``HG_TOSS_FOREIGN_BILLING_*``) has no hosted registration window. Hangyul renders its own card
form; the browser posts the card to this server once, over TLS, and the server relays it to
``POST /v1/billing/authorizations/card``. The card is never stored or logged — only the sealed billing key, the
network and the last four digits survive the request. When that merchant is not configured, an international card
falls to the one-time window instead; which one is a deployment fact, never a run-time fallback.

## What this module is

* ``merchants()`` — the owner-provided merchant configurations: two 자동결제 (domestic card, easy pay) and
  one 결제창 one-time configuration for international cards.
* ``availability()`` — whether a kind may be offered right now, and the exact reason when it may not.
* ``BillingClient`` — the Toss calls the product needs, each authenticated with the merchant's secret
  key: issue a billing key from the hosted registration's ``authKey``, charge it, delete it, confirm a
  one-time window payment, look a payment up, cancel (refund) a payment.
* small helpers that keep credentials where they belong: opaque customer keys, the sealed billing
  key, its fingerprint.

## The rules it exists to keep

1. **Secrets never leave the server**, and are never logged: ``Authorization`` is built per request
   and no exception message carries a request body, an ``authKey`` or a billing key.
2. **Card data is never kept.** Korean methods register in Toss's hosted window. An international card passes
   through ``BillingClient.issue_with_card`` once (``CardInput`` hides itself from ``repr``; the request body is
   cleared after the call) and only Toss's masked echo — brand, issuer, last four digits — is kept.
3. **The amount is the server's.** ``charge`` and ``confirm`` take the order's stored minor units.
4. **A billing key is not a payment, and neither is a return from the window.** Issuing a key, or a
   browser arriving at the success URL, changes nothing about any order; only Toss reporting DONE for
   exactly the stored amount and currency does.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from contextvars import ContextVar
from dataclasses import dataclass

import httpx

from app.core import crypto
from app.core.config import Settings, get_settings
from app.services.payments import NotConfigured, ProviderError, sanitize

# --------------------------------------------------------------------------------------------- vocabulary

DOMESTIC_CARD = "DOMESTIC_CARD"
FOREIGN_CARD = "FOREIGN_CARD"
TOSS_PAY = "TOSS_PAY"
NAVER_PAY = "NAVER_PAY"
METHOD_KINDS = (DOMESTIC_CARD, FOREIGN_CARD, TOSS_PAY, NAVER_PAY)

#: The two rails. A kind belongs to exactly one, and is never moved to the other at run time.
RAIL_BILLING_KEY = "BILLING_KEY"
RAIL_CHECKOUT = "CHECKOUT"

#: How a billing-key method is registered: in Toss's hosted window (``requestBillingAuth`` → ``authKey``), or from card
#: data typed into Hangyul's own form and relayed by the server (``POST /v1/billing/authorizations/card``).
REG_HOSTED = "HOSTED"
REG_CARD_FORM = "CARD_FORM"

#: kind → (merchant, capability setting). FOREIGN_CARD's merchant is decided by ``foreign_merchant_key``.
_KIND_MERCHANT = {
    DOMESTIC_CARD: ("domestic", "toss_capability_domestic_card"),
    FOREIGN_CARD: ("foreign", "toss_capability_foreign_card"),
    TOSS_PAY: ("easypay", "toss_capability_toss_pay"),
    NAVER_PAY: ("easypay", "toss_capability_naver_pay"),
}

#: merchant → (settings prefix, environment prefix, rail, registration)
_MERCHANT_SETTINGS = {
    "domestic": ("toss_domestic_billing", "HG_TOSS_DOMESTIC_BILLING", RAIL_BILLING_KEY, REG_HOSTED),
    "easypay": ("toss_easypay_billing", "HG_TOSS_EASYPAY_BILLING", RAIL_BILLING_KEY, REG_HOSTED),
    "foreign": ("toss_foreign_billing", "HG_TOSS_FOREIGN_BILLING", RAIL_BILLING_KEY, REG_CARD_FORM),
    "foreign_checkout": ("toss_foreign_checkout", "HG_TOSS_FOREIGN_CHECKOUT", RAIL_CHECKOUT, None),
}
MERCHANT_KEYS = tuple(_MERCHANT_SETTINGS)

#: The 자동결제 MIDs the owner contracted, by merchant. A live deployment configured with anything else is a
#: deployment pointed at somebody else's merchant, and the release gate refuses it. The international one-time
#: (결제창) MID has not been given to the codebase: it is whatever HG_TOSS_FOREIGN_CHECKOUT_MID says, and the
#: release gate holds it to the MID recorded with its live evidence in docs/payments/live-capabilities.json.
EXPECTED_LIVE_MIDS = {"domestic": "bill_talko18s0", "easypay": "bill_talkspm0", "foreign": "bill_talkoab1"}
#: …and the currency each one is contracted in. "해외카드 빌링은 통화(KRW, USD등)별로 MID가 구분됩니다" (해외카드 빌링 개발
#: 가이드 p.1): bill_talkoab1 is the USD foreign-card MID; the domestic and easy-pay MIDs settle won.
EXPECTED_CURRENCIES = {"domestic": "KRW", "easypay": "KRW", "foreign": "USD"}


def foreign_merchant_key(s: Settings | None = None) -> str:
    """Which merchant takes international cards on this deployment.

    The foreign-card 자동결제 merchant as soon as any of its MID or secret key is set (a half-configured one is then
    *unavailable* — never silently replaced by the window); the one-time window merchant otherwise.
    """
    s = s or get_settings()
    return "foreign" if (s.toss_foreign_billing_mid or s.toss_foreign_billing_secret_key) else "foreign_checkout"


def _merchant_key_for_kind(kind: str, s: Settings | None = None) -> str:
    if kind not in _KIND_MERCHANT:
        raise ValueError(f"unknown payment method kind: {kind}")
    return foreign_merchant_key(s) if kind == FOREIGN_CARD else _KIND_MERCHANT[kind][0]


def rail_of(kind: str, s: Settings | None = None) -> str:
    return _MERCHANT_SETTINGS[_merchant_key_for_kind(kind, s)][2]


def registration_of(kind: str, s: Settings | None = None) -> str | None:
    """``HOSTED`` / ``CARD_FORM`` for a billing-key kind; ``None`` for a kind paid in the one-time window."""
    return _MERCHANT_SETTINGS[_merchant_key_for_kind(kind, s)][3]


def billing_kinds(s: Settings | None = None) -> tuple[str, ...]:
    return tuple(k for k in METHOD_KINDS if rail_of(k, s) == RAIL_BILLING_KEY)


def checkout_kinds(s: Settings | None = None) -> tuple[str, ...]:
    return tuple(k for k in METHOD_KINDS if rail_of(k, s) == RAIL_CHECKOUT)

#: The order's payment state machine. ``Order.status`` stays the coarse commercial fact.
PAYMENT_STATES = (
    "PENDING",                  # created, nothing decided yet (demo provider / legacy rows)
    "PAYMENT_METHOD_REQUIRED",  # the student has no usable saved method for this order
    "BILLING_AUTH_PENDING",     # the hosted registration window is open
    "BILLING_KEY_READY",        # a usable method exists; nothing has been charged
    "CHECKOUT_READY",           # (one-time rail) the order can be paid in the hosted window; nothing opened yet
    "CHECKOUT_PENDING",         # (one-time rail) the hosted payment window was opened; nothing approved yet
    "CHARGING",                 # a charge / confirm was sent and its outcome is not yet known ("reconciling")
    "PAID",                     # one successful charge — the only state that activates anything
    "FAILED",                   # the last charge attempt was refused; the order can be retried
    "CANCELLED",
    "REFUNDED",
    "PARTIALLY_REFUNDED",
)

#: Toss documents up to 60 s for a billing approval. Timing out early is how a charge gets made twice.
APPROVAL_TIMEOUT = 65.0

#: How long a hosted registration may take before its return is refused.
REGISTRATION_TTL_SECONDS = 30 * 60

#: A one-time window payment that Toss still reports as authenticated-but-unapproved (IN_PROGRESS / READY) is
#: treated as possibly in flight for this long. Toss: "결제 인증이 유효한 10분 안에 상점에서 결제 승인 API를
#: 호출하지 않으면 해당 결제는 만료됩니다", while EXPIRED is described as "결제 유효 시간 30분이 지나"
#: (docs.tosspayments.com/reference, read 2026-12-03). The longer figure, plus slack, is the safe one.
CHECKOUT_VALIDITY_SECONDS = 35 * 60

SDK_URL = "https://js.tosspayments.com/v2/standard"

#: What `requestBillingAuth` is called with, per kind. From Toss's own published SDK types
#: (`@tosspayments/tosspayments-sdk` 2.5.0 and later, `CardBillingAuthRequest`): a card opens the standard
#: registration window; Toss Pay and Naver Pay open their own (`flowMode: 'DIRECT'` + `easyPay`). Both easy-pay
#: registrations need Toss's separate screening on the merchant, which only a live registration can prove — hence the
#: `VERIFIED` capability every live method needs. There is no entry here, and no server API, for anything else.
_BILLING_AUTH: dict[str, dict[str, str]] = {
    DOMESTIC_CARD: {"method": "CARD"},
    TOSS_PAY: {"method": "CARD", "flowMode": "DIRECT", "easyPay": "TOSSPAY"},
    NAVER_PAY: {"method": "CARD", "flowMode": "DIRECT", "easyPay": "NAVERPAY"},
}
EASY_PAY_KINDS = frozenset({TOSS_PAY, NAVER_PAY})


def billing_auth_request(kind: str) -> dict[str, str]:
    """The method-specific part of the hosted registration call. Public values; the browser passes them through."""
    return dict(_BILLING_AUTH[kind])


#: `card.language` values the 결제창(구버전) `requestPayment` accepts: "`KO`(한국어), `EN`(영어), `JA`(일본어), `ZH`(중국어) 중
#: 하나로 설정할 수 있어요" (docs.tosspayments.com/sdk/v2/js/payment, read 2026-12-03). Any other locale reads English.
_WINDOW_LANGUAGE = {"ko": "KO", "en": "EN", "ja": "JA", "zh": "ZH"}


def checkout_language(locale: str | None) -> str:
    return _WINDOW_LANGUAGE.get((locale or "en").split("-")[0].lower(), "EN")


def checkout_request(kind: str, *, locale: str | None) -> dict:
    """The method-specific part of the one-time window call (`payment().requestPayment`). Public values.

    `card.useInternationalCardOnly: true` — "`true`로 설정하면 해외카드 결제가 가능한 다국어 결제창이 열립니다"
    (docs.tosspayments.com/sdk/v2/js/payment, read 2026-12-03). The domestic card list and every easy pay are
    therefore never offered in this window: a Korean card is paid on the billing-key rail at the won price.
    """
    if rail_of(kind) != RAIL_CHECKOUT:
        raise ValueError(f"{kind} is not paid in the one-time window")
    return {"method": "CARD", "card": {"useInternationalCardOnly": True, "flowMode": "DEFAULT", "useEscrow": False,
                                       "useCardPoint": False, "language": checkout_language(locale)}}


_CAPABILITY_VALUES = ("UNVERIFIED", "VERIFIED", "BLOCKED")


@dataclass(frozen=True)
class Merchant:
    """One owner-provided merchant configuration. ``repr`` never shows a key."""

    key: str                 # domestic | easypay | foreign | foreign_checkout
    mid: str | None
    client_key: str | None
    secret_key: str | None
    security_key: str | None
    currency: str
    rail: str = RAIL_BILLING_KEY
    #: HOSTED (Toss's registration window) | CARD_FORM (Hangyul's card form → server) | None (one-time window)
    registration: str | None = REG_HOSTED

    @property
    def env_name(self) -> str:
        return _MERCHANT_SETTINGS[self.key][1]

    @property
    def needs_client_key(self) -> bool:
        """A card-form merchant is called server-to-server only: no browser ever needs its client key."""
        return self.registration != REG_CARD_FORM

    @property
    def configured(self) -> bool:
        return bool(self.mid and self.secret_key and (self.client_key or not self.needs_client_key))

    @property
    def is_test_keyed(self) -> bool:
        return (self.secret_key or "").startswith("test_") or (self.client_key or "").startswith("test_")

    @property
    def is_live_keyed(self) -> bool:
        client_ok = (self.client_key or "").startswith("live_") or (not self.needs_client_key and not self.client_key)
        return (self.secret_key or "").startswith("live_") and client_ok

    def __repr__(self) -> str:  # noqa: D105
        return (f"Merchant(key={self.key!r}, rail={self.rail!r}, mid={self.mid!r}, currency={self.currency!r}, "
                f"configured={self.configured})")

    __str__ = __repr__


def merchant(key: str, s: Settings | None = None) -> Merchant:
    s = s or get_settings()
    prefix, _env, rail, registration = _MERCHANT_SETTINGS[key]
    return Merchant(
        key=key,
        mid=getattr(s, f"{prefix}_mid"),
        client_key=getattr(s, f"{prefix}_client_key"),
        secret_key=getattr(s, f"{prefix}_secret_key"),
        security_key=getattr(s, f"{prefix}_security_key"),
        currency=(getattr(s, f"{prefix}_currency") or "").upper(),
        rail=rail,
        registration=registration,
    )


def merchants(s: Settings | None = None) -> list[Merchant]:
    return [merchant(k, s) for k in MERCHANT_KEYS]


def merchant_for_kind(kind: str, s: Settings | None = None) -> Merchant:
    return merchant(_merchant_key_for_kind(kind, s), s)


def merchant_by_mid(mid: str | None, s: Settings | None = None) -> Merchant | None:
    return next((m for m in merchants(s) if m.mid and m.mid == mid), None)


def capability(kind: str, s: Settings | None = None) -> str:
    s = s or get_settings()
    value = (getattr(s, _KIND_MERCHANT[kind][1]) or "UNVERIFIED").upper()
    return value if value in _CAPABILITY_VALUES else "UNVERIFIED"


# --------------------------------------------------------------------------------------------- availability

@dataclass(frozen=True)
class Availability:
    kind: str
    available: bool
    #: Why not, as a stable code. ``None`` when available.
    reason: str | None
    currency: str | None
    mode: str  # test | live


#: Whether the request being served is a Hangyul staff test account named in HG_TOSS_INTERNAL_TESTER_EMAILS. Set
#: explicitly by each student payment endpoint (``internal_tester_scope``); FastAPI runs a sync endpoint in its own copied
#: context, so the flag cannot leak into another request. Default: a customer.
_INTERNAL_TESTER: ContextVar[bool] = ContextVar("hg_internal_payment_tester", default=False)


def internal_tester_emails(s: Settings | None = None) -> frozenset[str]:
    s = s or get_settings()
    return frozenset(e.strip().lower() for e in (s.toss_internal_tester_emails or "").split(",") if e.strip())


def internal_tester_scope(email: str | None, s: Settings | None = None) -> bool:
    """Mark this request as an internal tester's (or not). Returns the flag."""
    flag = bool(email) and email.strip().lower() in internal_tester_emails(s)
    _INTERNAL_TESTER.set(flag)
    return flag


def availability(kind: str, *, currency: str | None = None, s: Settings | None = None) -> Availability:
    """May this kind of payment method be offered — for registration, and for an order in ``currency``?

    The order of the checks is the order in which a person would have to fix them.
    """
    s = s or get_settings()
    m = merchant_for_kind(kind, s)
    mode = "live" if s.toss_env == "live" else "test"

    def no(reason: str) -> Availability:
        return Availability(kind, False, reason, m.currency or None, mode)

    if s.payment_provider != "toss":
        return no("PROVIDER_NOT_TOSS")
    if not m.configured:
        return no("NOT_CONFIGURED")
    if m.rail == RAIL_BILLING_KEY and not crypto.configured():
        # A billing key that cannot be sealed is one this product does not accept. (The one-time rail stores no
        # credential at all, so it does not need the envelope key.)
        return no("ENCRYPTION_NOT_CONFIGURED")
    if mode == "live":
        # Live means live keys, and nothing else: a `test_` key under HG_TOSS_ENV=live would take real
        # orders that are never charged.
        if not m.is_live_keyed:
            return no("MODE_MISMATCH")
        if not s.live_payment_enabled:
            return no("LIVE_PAYMENT_DISABLED")
    elif not m.is_test_keyed:
        # …and test means test keys. A live key under HG_TOSS_ENV=test would charge real money from a
        # build everybody believes is a sandbox.
        return no("MODE_MISMATCH")
    cap = capability(kind, s)
    if cap == "BLOCKED":
        return no("PROVIDER_CAPABILITY_BLOCKED")
    if m.rail == RAIL_BILLING_KEY and m.registration == REG_HOSTED and kind not in _BILLING_AUTH:
        return no("PROVIDER_SPEC_REQUIRED")
    if mode == "live" and cap != "VERIFIED" and not _INTERNAL_TESTER.get():
        # Customers see a live method only once a real transaction has proven it. Hangyul's own test accounts
        # (HG_TOSS_INTERNAL_TESTER_EMAILS) may use an UNVERIFIED one — that is how the proving transaction is made.
        return no("CAPABILITY_UNVERIFIED")
    if currency and m.currency != currency.upper():
        return no("CURRENCY_MISMATCH")
    return Availability(kind, True, None, m.currency, mode)


def available_kinds(*, currency: str | None = None, s: Settings | None = None) -> list[str]:
    return [k for k in METHOD_KINDS if availability(k, currency=currency, s=s).available]


def architecture_violations(s: Settings) -> list[str]:
    """Where this configuration departs from the contracted payment architecture (the owner-supplied Toss guides in
    docs/). Checked by the launch gate; a server that breaks it still starts, it just must not be launched."""
    out: list[str] = []
    if foreign_merchant_key(s) != "foreign":
        out.append("HG_TOSS_FOREIGN_BILLING_* is not configured: international cards must be registered on the foreign-card "
                   f"자동결제 MID {EXPECTED_LIVE_MIDS['foreign']} (USD) with Hangyul's card form (해외카드 빌링 개발 가이드 p.1–2).")
    if any(m.key == "foreign_checkout" and (m.mid or m.secret_key) for m in merchants(s)):
        out.append("HG_TOSS_FOREIGN_CHECKOUT_* configures the retired one-time window rail: the foreign-card guide has no "
                   "window (\"빌링결제창 사용 불가\"); remove it.")
    for kind, want in ((TOSS_PAY, "TOSSPAY"), (NAVER_PAY, "NAVERPAY")):
        req = _BILLING_AUTH.get(kind, {})
        if req != {"method": "CARD", "flowMode": "DIRECT", "easyPay": want}:
            out.append(f"{kind}: requestBillingAuth must be method CARD, flowMode DIRECT, easyPay {want}.")
    if _BILLING_AUTH.get(DOMESTIC_CARD) != {"method": "CARD"}:
        out.append("DOMESTIC_CARD: requestBillingAuth must be the plain card registration (method CARD).")
    return out


def production_violations(s: Settings) -> list[str]:
    """Why a production process configured for Toss may not start. Empty when it may."""
    out: list[str] = []
    if s.toss_env != "live":
        out.append("HG_TOSS_ENV must be live in production.")
    configured = [m for m in merchants(s) if m.mid or m.client_key or m.secret_key]
    if not any(m.configured for m in configured):
        out.append("No Toss merchant is configured (HG_TOSS_*_BILLING_* / HG_TOSS_FOREIGN_CHECKOUT_*: MID, CLIENT_KEY, SECRET_KEY).")
    for m in configured:
        name = m.env_name
        if not m.configured:
            out.append(f"{name}_MID, _CLIENT_KEY and _SECRET_KEY must be set together." if m.needs_client_key
                       else f"{name}_MID and _SECRET_KEY must be set together.")
            continue
        if m.is_test_keyed or not m.is_live_keyed:
            out.append(f"{name} uses a key that is not a live key.")
        if m.key in EXPECTED_LIVE_MIDS and m.mid != EXPECTED_LIVE_MIDS[m.key]:
            out.append(f"{name}_MID is not the contracted live MID for this merchant.")
        if m.key in EXPECTED_CURRENCIES and m.currency != EXPECTED_CURRENCIES[m.key]:
            out.append(f"{name}_CURRENCY must be {EXPECTED_CURRENCIES[m.key]} (the MID's contracted currency).")
        if m.rail == RAIL_CHECKOUT and m.mid in EXPECTED_LIVE_MIDS.values():
            out.append(f"{name}_MID is a 자동결제 (billing) MID; the one-time window needs its own merchant configuration.")
        if not m.security_key:
            out.append(f"{name}_SECURITY_KEY is required in production (webhook verification).")
    for name, origin in (("HG_TOSS_RETURN_ORIGIN", s.toss_return_origin), ("HG_PUBLIC_API_ORIGIN", s.public_api_origin)):
        if not public_https_origin(origin):
            out.append(f"{name} must be a public https:// origin (not localhost, not a tunnel).")
    if any(m.configured and m.rail == RAIL_BILLING_KEY for m in configured) and not _envelope_key_valid(s):
        out.append("HG_PAYMENT_TOKEN_ENCRYPTION_KEY (32 bytes, base64url) is required to store billing keys.")
    return out


#: Tunnel services that expose a developer's machine. Never a payment callback.
_TUNNEL_SUFFIXES = (".ngrok.io", ".ngrok.app", ".ngrok.dev", ".ngrok-free.app", ".ngrok-free.dev", ".trycloudflare.com",
                    ".loca.lt", ".localtunnel.me", ".serveo.net")


def public_https_origin(origin: str | None) -> bool:
    """An https origin on a real public name — what a live payment may call back to."""
    from urllib.parse import urlsplit

    from app.services.payments import _private_host

    u = urlsplit((origin or "").strip())
    host = (u.hostname or "").lower()
    return u.scheme == "https" and "." in host and not _private_host(host) and not host.endswith(_TUNNEL_SUFFIXES)


def _envelope_key_valid(s: Settings) -> bool:
    """The billing-key envelope key, judged from *these* settings (not the process-wide cached ones)."""
    import os

    raw = os.environ.get(crypto.ENV_KEY) or s.payment_token_encryption_key or ""
    try:
        return len(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))) == 32 if raw else False
    except ValueError:
        return False


# --------------------------------------------------------------------------------------------- credentials

_CUSTOMER_KEY_RE = re.compile(r"^[A-Za-z0-9\-_=.@]{22,50}$")


def new_customer_key() -> str:
    """An opaque Toss ``customerKey``: 43 characters of CSPRNG output behind a fixed prefix.

    Toss requires 22–50 characters of ``[A-Za-z0-9-_=.@]`` with at least one special character; the
    prefix's underscore guarantees the last part. It is derived from nothing — not the e-mail, not the
    phone number, not the user id.
    """
    key = "hgc_" + secrets.token_urlsafe(32)
    assert _CUSTOMER_KEY_RE.match(key)
    return key


def fingerprint(billing_key: str) -> str:
    """A keyed digest of a billing key, for matching without decrypting. Useless without the envelope key."""
    raw = crypto._raw(crypto.ENV_KEY)  # noqa: SLF001 - the same key material that seals the credential
    if not raw:
        raise crypto.EncryptionNotConfigured("HG_PAYMENT_TOKEN_ENCRYPTION_KEY is not set.")
    return hmac.new(raw.encode("utf-8"), b"billing-key-fingerprint:" + billing_key.encode("utf-8"), hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------------------------- provider results

@dataclass(frozen=True)
class IssuedKey:
    """What a successful billing-key issuance leaves behind. ``billing_key`` is sealed by the caller at once."""

    billing_key: str
    mid: str | None
    method: str | None
    last4: str | None
    brand: str | None
    issuer_code: str | None
    acquirer_code: str | None
    card_type: str | None
    owner_type: str | None
    easy_pay_provider: str | None

    def __repr__(self) -> str:  # noqa: D105 - never let a traceback print a credential
        return f"IssuedKey(mid={self.mid!r}, method={self.method!r}, last4={self.last4!r}, billing_key=<redacted>)"

    __str__ = __repr__


@dataclass(frozen=True)
class CardInput:
    """An international card typed into Hangyul's form, alive for exactly one request.

    ``repr`` / ``str`` are overridden because a default dataclass repr is how a card number ends up in a traceback,
    a log line and then a log aggregator. Nothing in the server stores, logs or returns this object.
    """

    number: str            # digits only
    expiry_month: str      # MM
    expiry_year: str       # YY

    # Nothing else. 해외카드 빌링 개발 가이드 p.2: "해외발급 카드 — 카드번호 + 유효기간" (the date of birth is the
    # domestic-card row), and its parameter list (p.3) names customerKey, cardNumber, cardExpirationYear/Month as the only
    # required fields. The sample request on p.2 also carries cardPassword / customerIdentityNumber; the guide's own table
    # and parameter list are the requirement, so those Korean-card credentials are never collected or sent.

    def __repr__(self) -> str:  # noqa: D105
        return f"CardInput(number=<redacted {len(self.number)} digits>, exp=**/**)"

    __str__ = __repr__


def luhn_ok(number: str) -> bool:
    total, alt = 0, False
    for ch in reversed(number):
        d = ord(ch) - 48
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


@dataclass(frozen=True)
class Charge:
    """The provider's view of one payment — all of it safe to store and to show."""

    payment_key: str | None
    provider_order_id: str | None
    status: str               # Toss status: DONE · CANCELED · PARTIAL_CANCELED · ABORTED · EXPIRED · …
    amount_minor: int
    balance_minor: int | None
    currency: str
    method: str | None
    approved_at: str | None
    receipt_url: str | None
    failure_code: str | None
    raw: dict
    mid: str | None = None       # the merchant Toss says took it
    version: str | None = None   # the Payment object's API version
    funding: str | None = None   # CARD / MONEY (easy pays), None when not told

    @property
    def paid(self) -> bool:
        return self.status == "DONE"


#: Currencies Toss handles in whole units rather than in minor units.
_MAJOR_UNIT = {"KRW", "JPY", "VND"}


def to_provider_amount(amount_minor: int, currency: str) -> float | int:
    """The order's figure in the unit Toss reads for the merchant's currency.

    KRW is whole won. USD is dollars: the foreign-card guide's billing sample (p.4–5) charges ``"amount": 100`` on a USD
    merchant and gets back ``"currency": "USD", "totalAmount": 100`` — the amount is in the currency's major unit. A
    whole-dollar price goes out as an integer (``179``, never ``179.0`` and never ``17900``); cents, if a price ever has
    them, as two decimals.
    """
    if currency.upper() in _MAJOR_UNIT:
        return amount_minor
    if amount_minor % 100 == 0:
        return amount_minor // 100
    return round(amount_minor / 100, 2)


def from_provider_amount(total, currency: str) -> int:
    if total is None:
        return 0
    if currency.upper() in _MAJOR_UNIT:
        return int(total)
    return int(round(float(total) * 100))


def _last4(masked: str | None) -> str | None:
    """The last four *digits* of Toss's masked echo (`########****###*` — the final character may be `*`)."""
    digits = re.sub(r"\D", "", masked or "")
    return digits[-4:] if len(digits) >= 4 else None


def _brand(masked: str | None) -> str | None:
    """The network, from the first digit of the provider's masked echo. Nothing more is inferable."""
    return {"4": "Visa", "5": "Mastercard", "3": "Amex/JCB", "6": "Discover/UnionPay", "9": "Local"}.get((masked or " ")[0])


#: What Toss names each easy pay in ``easyPay.provider``: the Korean name in the guides' samples (네이버페이 빌링 p.5,
#: 토스페이 빌링 p.3), the code in the SDK's vocabulary. Either is accepted; anything else is another wallet.
EASY_PAY_PROVIDER_NAMES = {TOSS_PAY: frozenset({"토스페이", "TOSSPAY"}), NAVER_PAY: frozenset({"네이버페이", "NAVERPAY"})}

#: Both easy-pay guides: "자동결제(빌링)는 API 버전 2024-06-01 에서 지원됩니다", and the Payment object's ``version`` "항상
#: 2024-06-01". The version is the merchant's setting in Toss's developer centre (not a request header), so it is checked on
#: every answer that carries one.
EASY_PAY_API_VERSION = "2024-06-01"


def issued_problem(body: dict, *, customer_key: str, mid: str | None, kind: str | None) -> str | None:
    """Why a Billing object must not be kept, or ``None``. Fail closed: a missing customerKey is not a match."""
    if body.get("customerKey") != customer_key:
        return "NOT_MATCHES_CUSTOMER_KEY"
    if mid and body.get("mId") and body["mId"] != mid:
        return "NOT_MATCHES_MID"
    if kind in EASY_PAY_PROVIDER_NAMES:
        easy = body.get("easyPay") if isinstance(body.get("easyPay"), dict) else {}
        if str(easy.get("provider") or "").strip().upper() not in {n.upper() for n in EASY_PAY_PROVIDER_NAMES[kind]}:
            return "NOT_MATCHES_EASY_PAY"
    elif kind is not None and not (body.get("card") or body.get("cardNumber")):
        # A card registration (domestic hosted window or the international card form) always echoes the masked card.
        return "NO_CARD_IN_RESPONSE"
    return None


def funding_of(body: dict) -> str | None:
    """What actually paid an easy-pay charge: ``CARD`` when a card object is present, ``MONEY`` when ``card`` is null and
    ``easyPay.amount`` carries the paid amount (네이버페이 빌링 p.11 "카드 vs 머니 응답 차이 요약"; 토스페이 빌링 p.5 통장)."""
    if body.get("card"):
        return "CARD"
    easy = body.get("easyPay") if isinstance(body.get("easyPay"), dict) else None
    if easy and (easy.get("amount") or 0) > 0:
        return "MONEY"
    return None


# --------------------------------------------------------------------------------------------- the client

class BillingClient:
    """The Toss calls for one merchant. The secret is held privately and appears in no message."""

    def __init__(self, m: Merchant, *, api_base: str | None = None):
        if not m.configured:
            raise NotConfigured(f"Toss billing merchant '{m.key}' is not configured.")
        self.merchant = m
        self._secret = m.secret_key or ""
        self.api_base = (api_base or get_settings().toss_api_base).rstrip("/")

    # -- transport ------------------------------------------------------------------------------
    def _headers(self, idempotency_key: str | None = None) -> dict:
        # Toss uses the secret as a Basic username with an empty password; the colon is required.
        h = {
            "Authorization": "Basic " + base64.b64encode(f"{self._secret}:".encode()).decode("ascii"),
            "Content-Type": "application/json",
        }
        if idempotency_key:
            # Honoured on every POST for 15 days, judged by (key, API key, URL, method); max 300 chars.
            h["Idempotency-Key"] = idempotency_key[:300]
        return h

    def _request(self, method: str, path: str, *, json: dict | None = None, idempotency_key: str | None = None,
                 timeout: float = 30.0) -> httpx.Response:
        try:
            return httpx.request(method, f"{self.api_base}{path}", headers=self._headers(idempotency_key),
                                 json=json, timeout=timeout)
        except httpx.HTTPError as exc:
            # `exc` can carry the request (and with it the Authorization header and the path, which may
            # contain a billing key). Only the class name is propagated.
            raise ProviderError("NETWORK", f"Could not reach the payment provider ({type(exc).__name__}).") from None

    @staticmethod
    def _json(r: httpx.Response) -> dict:
        try:
            body = r.json()
        except ValueError:
            raise ProviderError("BAD_RESPONSE", f"The payment provider returned {r.status_code}.") from None
        return body if isinstance(body, dict) else {}

    def _ok(self, r: httpx.Response, fallback: str) -> dict:
        body = self._json(r)
        if r.status_code >= 400:
            err = ProviderError(str(body.get("code") or "UNKNOWN"), str(body.get("message") or fallback))
            err.http_status = r.status_code
            raise err
        return body

    # -- 1 · billing key from the hosted registration ------------------------------------------
    def issue(self, *, auth_key: str, customer_key: str, kind: str | None = None) -> IssuedKey:
        """``POST /v1/billing/authorizations/issue`` — exchange the one-time ``authKey`` for a billing key.

        Body ``{authKey, customerKey}`` (네이버페이 빌링 p.4, 토스페이 빌링 p.2). For an easy pay the Billing object has
        ``method: "간편결제"``, ``card: null`` and ``easyPay.provider`` (네이버페이 빌링 p.5–6, 토스페이 빌링 p.3): no card
        object is required, and whether a Naver Pay key is card- or money-backed cannot be told from it ("빌링키 발급
        응답만으로는 카드/머니를 구분할 수 없습니다. MID 설정으로 판단하세요").
        """
        body = self._ok(self._request("POST", "/v1/billing/authorizations/issue",
                                      json={"authKey": auth_key, "customerKey": customer_key},
                                      timeout=APPROVAL_TIMEOUT), "The payment method could not be registered.")
        return self._issued(body, customer_key, kind)

    def _issued(self, body: dict, customer_key: str, kind: str | None = None) -> IssuedKey:
        """Check a Billing object before anything is kept. Every refusal here happens *after* Toss issued a key, so the
        key is deleted at Toss again (best effort) — a credential this server will not keep must not stay chargeable."""
        key = body.get("billingKey")
        if not key:
            raise ProviderError("NO_BILLING_KEY", "The provider did not return a payment-method credential.")
        problem = issued_problem(body, customer_key=customer_key, mid=self.merchant.mid, kind=kind)
        if problem:
            try:
                self.revoke(billing_key=key)
            except ProviderError:
                pass
            raise ProviderError(problem, "The registration could not be verified.")
        card = body.get("card") or {}
        masked = card.get("number") or body.get("cardNumber")
        easy = body.get("easyPay") if isinstance(body.get("easyPay"), dict) else {}
        return IssuedKey(
            billing_key=key, mid=body.get("mId"), method=body.get("method"),
            last4=_last4(masked), brand=_brand(masked),
            issuer_code=card.get("issuerCode"), acquirer_code=card.get("acquirerCode"),
            card_type=card.get("cardType"), owner_type=card.get("ownerType"),
            easy_pay_provider=easy.get("provider"),
        )

    # -- 1b · billing key from card data (international card form) ----------------------------
    def issue_with_card(self, *, card: CardInput, customer_key: str, customer_email: str | None = None,
                        customer_name: str | None = None) -> IssuedKey:
        """``POST /v1/billing/authorizations/card`` — exchange card data for a billing key, once.

        Only a ``CARD_FORM`` merchant may make this call. The body holds the card for the duration of the request
        and is cleared afterwards; neither it nor the card appears in any exception raised from here.
        """
        if self.merchant.registration != REG_CARD_FORM:
            raise ProviderError("NOT_SUPPORTED_METHOD", "This merchant does not register cards from card data.")
        body: dict = {
            "customerKey": customer_key,
            "cardNumber": card.number,
            "cardExpirationYear": card.expiry_year,
            "cardExpirationMonth": card.expiry_month,
        }
        if customer_email:
            body["customerEmail"] = customer_email[:100]
        if customer_name:
            body["customerName"] = customer_name[:100]
        try:
            r = self._request("POST", "/v1/billing/authorizations/card", json=body, timeout=APPROVAL_TIMEOUT)
        finally:
            body.clear()  # the request dict held the card; it does not outlive the call
        return self._issued(self._ok(r, "The card could not be registered."), customer_key, FOREIGN_CARD)

    # -- 2 · one charge ------------------------------------------------------------------------
    def charge(self, *, billing_key: str, customer_key: str, provider_order_id: str, amount_minor: int,
               currency: str, order_name: str, idempotency_key: str,
               customer_email: str | None = None, customer_name: str | None = None) -> Charge:
        """``POST /v1/billing/{billingKey}`` — charge the order amount once.

        The merchant settles exactly one currency, so a currency that is not the merchant's is refused
        here rather than sent. ``currency`` is never put on the wire: "빌링키로 결제 요청을 할 경우, 통화(currency) 값은
        별도로 입력하지 않으며, 요청에 사용된 MID에 계약된 통화로 자동 처리됩니다 … 통화가 다른 경우에도 시스템상 별도의
        경고 없이 결제가 진행될 수 있으므로" (해외카드 빌링 개발 가이드 p.4). The guard above is that warning, in code.
        """
        if currency.upper() != self.merchant.currency:
            raise ProviderError("CURRENCY_MISMATCH", "This payment method cannot be charged in the order's currency.")
        body: dict = {
            "customerKey": customer_key,
            "amount": to_provider_amount(amount_minor, currency),
            "orderId": provider_order_id,
            "orderName": order_name[:100],
        }
        if customer_email:
            body["customerEmail"] = customer_email[:100]
        if customer_name:
            body["customerName"] = customer_name[:100]
        r = self._request("POST", f"/v1/billing/{billing_key}", json=body,
                          idempotency_key=idempotency_key, timeout=APPROVAL_TIMEOUT)
        return self._charge(self._ok(r, "The payment was not approved."))

    # -- 2b · confirm a one-time window payment ----------------------------------------------
    def confirm(self, *, payment_key: str, provider_order_id: str, amount_minor: int, currency: str,
                idempotency_key: str) -> Charge:
        """``POST /v1/payments/confirm`` — approve the payment the hosted window authenticated, once.

        Body ``{paymentKey, orderId, amount}`` (docs.tosspayments.com/reference, 결제 승인). ``amount`` is the
        **order's** stored figure in the merchant's unit — never the one on the return URL, which the caller has
        already compared and discarded. The merchant settles one currency, so an order in any other currency is
        refused here rather than sent. The response's own currency and total are checked again by the caller.
        """
        if self.merchant.rail != RAIL_CHECKOUT:
            raise ProviderError("NOT_SUPPORTED_METHOD", "This merchant does not take one-time window payments.")
        if currency.upper() != self.merchant.currency:
            raise ProviderError("CURRENCY_MISMATCH", "This payment method cannot be charged in the order's currency.")
        r = self._request("POST", "/v1/payments/confirm",
                          json={"paymentKey": payment_key, "orderId": provider_order_id,
                                "amount": to_provider_amount(amount_minor, currency)},
                          idempotency_key=idempotency_key, timeout=APPROVAL_TIMEOUT)
        return self._charge(self._ok(r, "The payment was not approved."))

    # -- 3 · delete the credential -------------------------------------------------------------
    def revoke(self, *, billing_key: str) -> bool:
        """``DELETE /v1/billing/{billingKey}``. ``True`` if it is gone now, ``False`` if it already was."""
        r = self._request("DELETE", f"/v1/billing/{billing_key}")
        if r.status_code in (200, 204):
            return True
        if r.status_code == 404:
            return False
        body = self._json(r)
        raise ProviderError(str(body.get("code") or "UNKNOWN"), str(body.get("message") or "The payment method could not be removed."))

    # -- 4 · reconciliation --------------------------------------------------------------------
    def lookup_order(self, *, provider_order_id: str) -> Charge | None:
        """What Toss recorded for this attempt, or ``None`` if it never created a payment for it."""
        r = self._request("GET", f"/v1/payments/orders/{provider_order_id}", timeout=20.0)
        if r.status_code == 404:
            return None
        return self._charge(self._ok(r, "The payment could not be looked up."))

    def lookup_payment(self, *, payment_key: str) -> Charge | None:
        r = self._request("GET", f"/v1/payments/{payment_key}", timeout=20.0)
        if r.status_code == 404:
            return None
        return self._charge(self._ok(r, "The payment could not be looked up."))

    def probe_auth(self) -> tuple[int, str | None]:
        """Does this secret authenticate? A lookup of an order that cannot exist: 404 means yes."""
        r = self._request("GET", f"/v1/payments/orders/hg-probe-{secrets.token_hex(8)}", timeout=20.0)
        body = self._json(r) if r.content else {}
        return r.status_code, (str(body.get("code")) if body.get("code") else None)

    # -- 5 · refund ----------------------------------------------------------------------------
    def cancel(self, *, payment_key: str, reason: str, amount_minor: int | None, currency: str,
               idempotency_key: str) -> Charge:
        """``POST /v1/payments/{paymentKey}/cancel`` — a full (``amount_minor=None``) or partial refund.

        This method does not decide how much. The amount is the caller's, and the caller gets it from a
        person: Hangyul has no approved refund schedule and a payment adapter is no place to invent one.
        """
        if currency.upper() != self.merchant.currency:
            raise ProviderError("CURRENCY_MISMATCH", "This payment cannot be refunded in that currency.")
        body: dict = {"cancelReason": reason[:200]}
        if amount_minor is not None:
            # The MID's contracted currency applies, as for the charge: only the figure is sent.
            body["cancelAmount"] = to_provider_amount(amount_minor, currency)
        r = self._request("POST", f"/v1/payments/{payment_key}/cancel", json=body, idempotency_key=idempotency_key)
        return self._charge(self._ok(r, "The refund was not accepted."))

    # -- shaping -------------------------------------------------------------------------------
    @staticmethod
    def _charge(body: dict) -> Charge:
        currency = str(body.get("currency") or "KRW").upper()
        fail = body.get("failure") if isinstance(body.get("failure"), dict) else {}
        balance = body.get("balanceAmount")
        return Charge(
            payment_key=body.get("paymentKey"),
            provider_order_id=body.get("orderId"),
            status=str(body.get("status") or "UNKNOWN"),
            amount_minor=from_provider_amount(body.get("totalAmount"), currency),
            balance_minor=from_provider_amount(balance, currency) if balance is not None else None,
            currency=currency,
            method=body.get("method"),
            approved_at=body.get("approvedAt"),
            receipt_url=(body.get("receipt") or {}).get("url") if isinstance(body.get("receipt"), dict) else None,
            failure_code=str(fail.get("code")) if fail.get("code") else None,
            raw={**sanitize(body), "mId": body.get("mId")},
            mid=body.get("mId"), version=body.get("version"), funding=funding_of(body),
        )


def amount_matches(provider_amount: str | int | float | None, amount_minor: int, currency: str) -> bool:
    """Does the amount Toss put on the return URL equal the order's? Compared exactly, in minor units."""
    if provider_amount is None or str(provider_amount).strip() == "":
        return False
    try:
        return from_provider_amount(str(provider_amount).strip(), currency) == amount_minor
    except (TypeError, ValueError):
        return False


def client_for_kind(kind: str) -> BillingClient:
    return BillingClient(merchant_for_kind(kind))


def client_for_mid(mid: str | None) -> BillingClient:
    m = merchant_by_mid(mid)
    if m is None:
        raise NotConfigured("The merchant that took this payment is not configured on this server.")
    return BillingClient(m)


# --------------------------------------------------------------------------------------------- failures

#: Provider code → the customer-facing category. The raw code is audited server-side; the browser gets the
#: category and renders a sentence a student can act on.
FAILURE_CATEGORIES = {
    # registration
    "PAY_PROCESS_CANCELED": "AUTH_CANCELLED", "USER_CANCEL": "AUTH_CANCELLED", "USER_CANCELED": "AUTH_CANCELLED",
    "PAY_PROCESS_ABORTED": "AUTH_FAILED", "INVALID_AUTHORIZE_AUTH": "AUTH_FAILED", "EXPIRED_AUTH_KEY": "AUTH_FAILED",
    "INVALID_AUTH_KEY": "AUTH_FAILED", "NOT_FOUND_AUTH_KEY": "AUTH_FAILED", "REGISTRATION_EXPIRED": "AUTH_FAILED",
    "NO_BILLING_KEY": "KEY_ISSUE_FAILED", "NOT_MATCHES_CUSTOMER_KEY": "KEY_ISSUE_FAILED",
    "NOT_MATCHES_MID": "KEY_ISSUE_FAILED", "NOT_MATCHES_EASY_PAY": "KEY_ISSUE_FAILED", "NO_CARD_IN_RESPONSE": "KEY_ISSUE_FAILED",
    "INVALID_BILL_KEY_REQUEST": "KEY_ISSUE_FAILED", "NOT_REGISTERED_BUSINESS": "METHOD_UNAVAILABLE",
    # capability / contract
    "NOT_SUPPORTED_METHOD": "METHOD_UNAVAILABLE", "NOT_SUPPORTED_CARD_TYPE": "METHOD_UNAVAILABLE",
    "NOT_AVAILABLE_PAYMENT": "METHOD_UNAVAILABLE", "FORBIDDEN_REQUEST": "METHOD_UNAVAILABLE",
    "UNAUTHORIZED_KEY": "METHOD_UNAVAILABLE", "INVALID_API_KEY": "METHOD_UNAVAILABLE",
    "NOT_ALLOWED_POINT_USE": "METHOD_UNAVAILABLE", "INVALID_CARD_COMPANY": "METHOD_UNAVAILABLE",
    "BELOW_MINIMUM_AMOUNT": "METHOD_UNAVAILABLE", "CURRENCY_MISMATCH": "CURRENCY_MISMATCH",
    "INVALID_CURRENCY": "CURRENCY_MISMATCH", "NOT_SUPPORTED_CURRENCY": "CURRENCY_MISMATCH",
    # the card said no
    "REJECT_CARD_COMPANY": "CARD_DECLINED", "INVALID_REJECT_CARD": "CARD_DECLINED", "REJECT_CARD_PAYMENT": "CARD_DECLINED",
    "RESTRICTED_CARD": "CARD_DECLINED", "INVALID_CARD_NUMBER": "CARD_DECLINED",
    "REJECT_ACCOUNT_PAYMENT": "INSUFFICIENT_FUNDS", "NOT_ENOUGH_BALANCE": "INSUFFICIENT_FUNDS",
    "EXCEED_MAX_AMOUNT": "LIMIT_EXCEEDED", "EXCEED_MAX_PAYMENT_AMOUNT": "LIMIT_EXCEEDED",
    "EXCEED_MAX_DAILY_PAYMENT_COUNT": "LIMIT_EXCEEDED", "EXCEED_MAX_ONE_DAY_AMOUNT": "LIMIT_EXCEEDED",
    "EXCEED_MAX_MONTHLY_PAYMENT_AMOUNT": "LIMIT_EXCEEDED", "EXCEED_MAX_CARD_INSTALLMENT_PLAN": "LIMIT_EXCEEDED",
    "INVALID_CARD_EXPIRATION": "EXPIRED_CARD",
    "INVALID_STOPPED_CARD": "SUSPENDED_CARD", "INVALID_CARD_LOST_OR_STOLEN": "SUSPENDED_CARD",
    "NOT_REGISTERED_CARD_COMPANY": "SUSPENDED_CARD",
    # not the student's fault, try again
    "NETWORK": "PROVIDER_TEMPORARY", "BAD_RESPONSE": "PROVIDER_TEMPORARY", "PROVIDER_ERROR": "PROVIDER_TEMPORARY",
    "FAILED_INTERNAL_SYSTEM_PROCESSING": "PROVIDER_TEMPORARY", "FAILED_CARD_COMPANY_RESPONSE": "PROVIDER_TEMPORARY",
    "FAILED_DB_PROCESSING": "PROVIDER_TEMPORARY", "CARD_PROCESSING_ERROR": "PROVIDER_TEMPORARY",
    "UNKNOWN_PAYMENT_ERROR": "PROVIDER_TEMPORARY", "UNKNOWN": "PROVIDER_TEMPORARY",
    # asked twice
    "IDEMPOTENT_REQUEST_PROCESSING": "DUPLICATE_REQUEST", "DUPLICATED_ORDER_ID": "DUPLICATE_REQUEST",
    "ALREADY_PROCESSED_PAYMENT": "DUPLICATE_REQUEST",
}


def failure_category(code: str | None) -> str:
    return FAILURE_CATEGORIES.get(code or "", "PAYMENT_FAILED")


#: Card-form registration refusals that point at one field the student can correct.
_CARD_FORM_CATEGORIES = {
    "INVALID_CARD_NUMBER": "CARD_NUMBER_INVALID",
    "INVALID_CARD_EXPIRATION": "CARD_EXPIRY_INVALID",
    "INVALID_CARD_IDENTITY": "CARD_IDENTITY_INVALID", "INVALID_BIRTH_DAY_FORMAT": "CARD_IDENTITY_INVALID",
    "INVALID_CARD_PASSWORD": "CARD_PASSWORD_INVALID",
}


def card_form_failure_category(code: str | None) -> str:
    """What the card form tells the student. A field to fix where Toss names one; the shared categories otherwise."""
    if code in _CARD_FORM_CATEGORIES:
        return _CARD_FORM_CATEGORIES[code]
    category = failure_category(code)
    return "KEY_ISSUE_FAILED" if category == "PAYMENT_FAILED" else category


#: The one-time window's failures, collapsed into the five things a customer can be told: they cancelled, the
#: card said no, the card's authentication failed, the provider was unavailable, or something else. The raw
#: provider code and message stay in the audit log; the browser only ever receives one of these.
CHECKOUT_CATEGORIES = ("PAYMENT_CANCELLED", "CARD_DECLINED", "AUTH_FAILED", "PROVIDER_UNAVAILABLE", "PAYMENT_FAILED")
_CHECKOUT_FROM_BILLING = {
    "AUTH_CANCELLED": "PAYMENT_CANCELLED",
    "CARD_DECLINED": "CARD_DECLINED", "INSUFFICIENT_FUNDS": "CARD_DECLINED", "LIMIT_EXCEEDED": "CARD_DECLINED",
    "EXPIRED_CARD": "CARD_DECLINED", "SUSPENDED_CARD": "CARD_DECLINED",
    "AUTH_FAILED": "AUTH_FAILED",
    "PROVIDER_TEMPORARY": "PROVIDER_UNAVAILABLE", "METHOD_UNAVAILABLE": "PROVIDER_UNAVAILABLE",
    "CURRENCY_MISMATCH": "PROVIDER_UNAVAILABLE",
}
#: Window / confirm codes the billing table does not already know.
_CHECKOUT_EXTRA = {
    "PAY_PROCESS_ABORTED": "AUTH_FAILED", "FAILED_3DS_AUTHENTICATION": "AUTH_FAILED", "INVALID_PASSWORD": "AUTH_FAILED",
    "NOT_FOUND_PAYMENT_SESSION": "AUTH_FAILED", "UNAUTHORIZED_PAYMENT": "AUTH_FAILED",
    "NOT_SUPPORTED_INSTALLMENT_PLAN_CARD_OR_MERCHANT": "CARD_DECLINED", "INVALID_CARD_INSTALLMENT_PLAN": "CARD_DECLINED",
    "EXCEED_MAX_AUTH_COUNT": "CARD_DECLINED",
}


def checkout_failure_category(code: str | None) -> str:
    if code in _CHECKOUT_EXTRA:
        return _CHECKOUT_EXTRA[code]
    return _CHECKOUT_FROM_BILLING.get(failure_category(code), "PAYMENT_FAILED")


#: Codes that say the *merchant* cannot do this, not that this card was refused. They are an operations
#: alert and a reason to stop offering the method — never a reason to try a different rail.
CAPABILITY_CODES = {"NOT_SUPPORTED_METHOD", "FORBIDDEN_REQUEST", "UNAUTHORIZED_KEY", "INVALID_API_KEY",
                    "NOT_REGISTERED_BUSINESS", "NOT_AVAILABLE_PAYMENT", "NOT_SUPPORTED_CARD_TYPE",
                    "INVALID_CURRENCY", "NOT_SUPPORTED_CURRENCY"}

#: Outcomes of a charge call that leave it unknown whether money moved. The order stays CHARGING and is
#: resolved by asking Toss, never by guessing.
INDETERMINATE_CODES = {"NETWORK", "BAD_RESPONSE", "IDEMPOTENT_REQUEST_PROCESSING", "PROVIDER_ERROR", "UNKNOWN",
                       "UNKNOWN_PAYMENT_ERROR", "FAILED_INTERNAL_SYSTEM_PROCESSING", "FAILED_DB_PROCESSING",
                       # Toss already holds a payment for this attempt's order id: what it is must be asked, not assumed.
                       "DUPLICATED_ORDER_ID", "ALREADY_PROCESSED_PAYMENT"}


def indeterminate(exc: ProviderError) -> bool:
    """Does this refusal leave it unknown whether money moved? Any 5xx does: the provider failed, the card did not."""
    return exc.code in INDETERMINATE_CODES or (getattr(exc, "http_status", None) or 0) >= 500


# --------------------------------------------------------------------------------------------- webhooks

def verify_webhook_signature(*, body: bytes, signature_header: str | None, transmission_time: str | None,
                             s: Settings | None = None) -> bool | None:
    """Check ``tosspayments-webhook-signature`` against every configured merchant.

    ``None`` when the delivery carries no signature (Toss does not sign every event type) — which is why
    the handler never acts on a body: it treats every delivery as a prompt to ask Toss with the secret
    key. ``True``/``False`` when a signature is present.
    """
    if not signature_header or not transmission_time:
        return None
    given: list[bytes] = []
    for part in signature_header.split(","):
        part = part.strip()
        if part.startswith("v1:"):
            try:
                given.append(base64.b64decode(part[3:] + "=" * (-len(part[3:]) % 4)))
            except ValueError:
                continue
    if not given:
        return False
    message = body + b":" + transmission_time.encode("utf-8")
    for m in merchants(s):
        for key in (m.security_key, m.secret_key):
            if not key:
                continue
            digest = hmac.new(key.encode("utf-8"), message, hashlib.sha256).digest()
            if any(hmac.compare_digest(digest, g) for g in given):
                return True
    return False
