"""Payments — two rails, both one-time (owner decisions: final product pass; international cards 2026-12).

    BILLING_KEY  (Korean card, Toss Pay, Naver Pay — KRW; international card — USD)
        choose plan → order (server-priced) → payment method (saved, or registered: Korean methods in Toss's hosted
        window, an international card through Hangyul's card form → ``POST /me/payment-methods/cards``)
        → the student confirms the one-time amount → ONE server-side billing charge → PAID → entitlement

    CHECKOUT     (international card, only on a deployment without HG_TOSS_FOREIGN_BILLING_* — USD)
        choose plan → order (server-priced, USD) → the student confirms the one-time amount → Toss's hosted
        one-time window, international cards only → return URL → ONE server-side confirm → PAID → entitlement

What every endpoint here holds to:

* **One-time.** There is no schedule, no renewal date and no subscription state anywhere in this file. A
  saved payment method is charged only when its owner presses pay on a specific order.
* **A billing key is not a payment, and a return URL is not one either.** Registering a method never moves an
  order past BILLING_KEY_READY; arriving at the window's success URL never moves one past CHARGING. Only a
  charge or confirm Toss reports as DONE, for exactly the stored amount and currency, makes an order PAID.
* **The browser is never the authority.** It never sends an amount that is *used*; the amount it echoes (or the
  one on Toss's return URL) is compared with the order and discarded. It never receives a billing key, a
  secret key or a security key.
* **Exactly once.** A row lock on the order, a per-student purchase lock, a durable CHARGING state written
  before the network call, one provider order id and one idempotency key per attempt, and a provider lookup
  before any new attempt — on both rails.
* **Card data passes, never stays.** Only ``POST /me/payment-methods/cards`` accepts a card number: it is
  validated, relayed once to Toss for a billing key, and dropped — never stored, logged, audited or echoed (not
  even in a validation error). A method whose merchant cannot do its rail is refused by name, never rerouted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from collections import defaultdict, deque
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.common import iso
from app.core import crypto
from app.core.audit import audit, track
from app.core.config import get_settings
from app.core.db import SessionLocal, get_db
from app.core.deps import Principal, require_agency_or_hangyul, require_student
from app.models import Order, Payment, ServiceAddOn, ServiceEngagement, ServiceProduct, User
from app.models.base import utcnow
from app.models.business import PaymentCustomer, PaymentMethodRegistration, PaymentWebhookEvent, StudentPaymentMethod
from app.models.enums import AddOnStatus, OrderStatus
from app.services import billing as billing_svc
from app.services import entitlements as entitlements_svc
from app.services import monitoring
from app.services.payments import NotConfigured, ProviderError, demo_allowed

log = logging.getLogger(__name__)

_OWN_ORDER_ID = re.compile(r"[0-9a-f]{32}-\d{2,}")  # f"{order.id.hex}-{attempt:02d}"

router = APIRouter(prefix="/me", tags=["payments"])
webhook_router = APIRouter(prefix="/payments", tags=["payments"])
ops_router = APIRouter(prefix="/agency", tags=["payments"])

#: A charge whose outcome is unknown is "in flight" for this long (the approval timeout plus slack); after
#: that, an attempt Toss has no record of did not happen.
IN_FLIGHT_SECONDS = billing_svc.APPROVAL_TIMEOUT + 25
MAX_ATTEMPTS_PER_ORDER = 10

_RATE_LIMIT = 10        # registrations + charges
_RATE_WINDOW = 300.0    # seconds
_hits: dict[str, deque] = defaultdict(deque)


def _rate_limited(request: Request, p: Principal = Depends(require_student)) -> None:
    """Per student **and** per IP. Card testing is the attack; the student id is the cheap bound on it."""
    now = time.monotonic()
    ip = request.client.host if request.client else "unknown"
    buckets = (f"u:{p.id}", f"ip:{ip}")
    for bucket in buckets:
        q = _hits[bucket]
        while q and now - q[0] > _RATE_WINDOW:
            q.popleft()
        if len(q) >= _RATE_LIMIT:
            raise HTTPException(429, detail={"code": "TOO_MANY_PAYMENT_ATTEMPTS",
                                             "message": "Too many payment attempts. Please wait a few minutes and try again."})
    for bucket in buckets:
        _hits[bucket].append(now)


def _refuse(status_code: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code, detail={"code": code, "message": message, **extra})


# ============================================================================================ helpers

def customer_key(db: Session, user_id) -> str:
    """The user's opaque Toss customer key, created once and never changed."""
    row = db.scalar(select(PaymentCustomer).where(PaymentCustomer.user_id == user_id))
    if row is not None:
        return row.customer_key
    try:
        with db.begin_nested():
            row = PaymentCustomer(user_id=user_id, customer_key=billing_svc.new_customer_key())
            db.add(row)
            db.flush()
    except IntegrityError:  # a concurrent request created it first
        row = db.scalar(select(PaymentCustomer).where(PaymentCustomer.user_id == user_id))
    return row.customer_key


def _chargeable(m: StudentPaymentMethod) -> bool:
    # A kind this deployment pays in the one-time window is never charged on a saved key (rows from the retired key-in
    # route hold no credential at all).
    return (m.status == "ACTIVE" and bool(m.reusable) and bool(m.billing_key_ciphertext)
            and billing_svc.rail_of(m.kind) == billing_svc.RAIL_BILLING_KEY)


def method_payload(m: StudentPaymentMethod, *, currency: str | None = None) -> dict:
    """What a browser may know about a saved payment method. The credential is not in this dict by construction."""
    av = billing_svc.availability(m.kind, currency=currency)
    return {
        "id": str(m.id),
        "kind": m.kind,
        #: What this method pays in — the currency its merchant settles. The price list follows from it.
        "currency": billing_svc.merchant_for_kind(m.kind).currency or None,
        "brand": m.card_brand,
        "last4": m.last4,
        "masked_number": m.masked_number,
        "issuer_code": m.issuer_code,
        "card_type": m.card_type,
        "is_default": m.is_default,
        "status": m.status,
        "created_at": iso(m.created_at),
        #: May this method pay (an order in ``currency``) right now, and if not, why.
        "usable": _chargeable(m) and av.available,
        "unavailable_reason": None if (_chargeable(m) and av.available) else (av.reason or "NOT_REUSABLE"),
    }


def _saved_methods(db: Session, user_id) -> list[StudentPaymentMethod]:
    rows = db.scalars(
        select(StudentPaymentMethod)
        .where(StudentPaymentMethod.user_id == user_id, StudentPaymentMethod.status == "ACTIVE")
        .order_by(StudentPaymentMethod.is_default.desc(), StudentPaymentMethod.created_at.desc())
    ).all()
    # Rows written by the retired key-in route hold no credential and can never be charged; they are history.
    return [m for m in rows if _chargeable(m)]


def _usable_methods(db: Session, user_id, currency: str) -> list[StudentPaymentMethod]:
    return [m for m in _saved_methods(db, user_id) if billing_svc.availability(m.kind, currency=currency).available]


def settle_initial_state(db: Session, order: Order) -> None:
    """Where an order stands: ready to charge a saved method, payable in the one-time window, or needing a method."""
    if _usable_methods(db, order.user_id, order.currency):
        order.payment_state = "BILLING_KEY_READY"
    elif any(billing_svc.availability(k, currency=order.currency).available for k in billing_svc.checkout_kinds()):
        order.payment_state = "CHECKOUT_READY"
    else:
        order.payment_state = "PAYMENT_METHOD_REQUIRED"


def lock_purchases(db: Session, user_id) -> None:
    """Serialise everything that can start a charge for one student, until this transaction ends.

    A row lock on an order stops one order being charged twice. It does nothing about two tabs holding two *different*
    orders for a plan, which is the same customer paying twice.
    """
    digest = hashlib.sha256(b"hg-purchase:" + str(user_id).encode()).digest()
    db.execute(select(func.pg_advisory_xact_lock(int.from_bytes(digest[:8], "big", signed=True))))


def _under_review(db: Session, order: Order) -> bool:
    """Toss holds a payment for this order that does not match it. Nothing more is charged until a person has looked."""
    return db.scalar(select(Payment.id).where(Payment.order_id == order.id, Payment.status == "REVIEW").limit(1)) is not None


def open_plan_orders(db: Session, user_id, *, exclude=None) -> list[Order]:
    q = (select(Order).where(Order.user_id == user_id, Order.status == OrderStatus.PENDING, Order.kind != "ADD_ON")
         .order_by(Order.created_at).with_for_update())
    return [o for o in db.scalars(q) if o.id != exclude]


def settle_other_plan_orders(db: Session, user_id, *, exclude=None) -> list[Order]:
    """The student's other unpaid plan orders, after making sure none of them is — or may already be — paid.

    Raises when one is in flight, under review, or turns out to have been paid. Call with ``lock_purchases`` held.
    """
    out = []
    for other in open_plan_orders(db, user_id, exclude=exclude):
        if other.payment_state == "CHARGING":
            outcome = _resolve_open_attempts(db, other)
            if outcome == "PAID":
                db.commit()
                raise _refuse(409, "PLAN_ALREADY_ACTIVE", "This plan is already active on your account.")
            if outcome == "IN_PROGRESS":
                db.commit()
                raise _refuse(409, "PAYMENT_IN_PROGRESS", "A payment is already being processed.")
        if _under_review(db, other):
            db.commit()
            raise _refuse(409, "PAYMENT_UNDER_REVIEW", "The Hangyul Univ team is checking an earlier payment.")
        out.append(other)
    return out


def cancel_unpaid(db: Session, order: Order, *, actor, reason: str) -> None:
    """Close an order nothing was charged for, so it can never be paid later by a forgotten tab."""
    order.status, order.payment_state = OrderStatus.CANCELLED, "CANCELLED"
    audit(db, action="order.superseded", entity_type="order", entity_id=order.id, actor=actor, subject_user_id=order.user_id,
          detail={"reason": reason})


def _order_out(db: Session, order: Order) -> dict:
    from app.api.v1.student import _order_payload

    return _order_payload(db, order, db.get(ServiceProduct, order.product_id))


def _locked_order(db: Session, order_id, user_id=None) -> Order:
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None or (user_id is not None and order.user_id != user_id):
        raise HTTPException(404, "Order not found.")
    return order


# ============================================================================================ options

@router.get("/payments/options")
def payment_options(request: Request, order_id: uuid.UUID | None = None, currency: str | None = None,
                    p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """Which payment methods can be used, and the student's saved ones. Contains no key of any kind.

    ``order_id`` (or, before an order exists, ``currency``) narrows the answer to what can pay that amount.
    """
    billing_svc.internal_tester_scope(p.user.email)
    s = get_settings()
    currency = currency.upper()[:3] if currency else None
    order_out = None
    if order_id is not None:
        order = db.get(Order, order_id)
        if order is None or order.user_id != p.id:
            raise HTTPException(404, "Order not found.")
        currency = order.currency
        order_out = _order_out(db, order)
    methods = []
    for kind in billing_svc.METHOD_KINDS:
        av = billing_svc.availability(kind, currency=currency)
        methods.append({"kind": kind, "available": av.available, "reason": av.reason, "currency": av.currency,
                        "rail": billing_svc.rail_of(kind),
                        #: HOSTED: Toss's registration window. CARD_FORM: Hangyul's own card form. None: one-time window.
                        "registration": billing_svc.registration_of(kind)})
    return {
        # A public visitor of a server on the demo provider is told payment is not available — because it is not.
        "provider": s.payment_provider if s.payment_provider != "demo" or demo_allowed(request.headers) else "none",
        "mode": "live" if s.toss_env == "live" else "test",
        "live_payment_enabled": bool(s.toss_env == "live" and s.live_payment_enabled),
        # The commercial model, stated by the server so no client can drift from it.
        "one_time": True,
        "recurring": False,
        #: BILLING_KEY: a saved method charged once. CHECKOUT: Toss's hosted one-time window (international cards).
        "rails": [billing_svc.RAIL_BILLING_KEY, billing_svc.RAIL_CHECKOUT],
        "methods": methods,
        "saved": [method_payload(m, currency=currency) for m in _saved_methods(db, p.id)],
        "order": order_out,
    }


@router.get("/payment-methods")
def my_payment_methods(p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """The saved payment methods. The credential is not in this response and has no endpoint that returns it."""
    billing_svc.internal_tester_scope(p.user.email)
    return {"items": [method_payload(m) for m in _saved_methods(db, p.id)]}


# ============================================================================================ registration

class RegistrationIn(BaseModel):
    model_config = {"extra": "forbid"}
    kind: Literal["DOMESTIC_CARD", "FOREIGN_CARD", "TOSS_PAY", "NAVER_PAY"]
    #: The order the student is paying, when they add a method from checkout.
    order_id: uuid.UUID | None = None
    #: `app` when the student native app opened the secure web flow and wants to be sent back.
    return_to: Literal["web", "app"] = "web"


@router.post("/payment-methods/registrations", status_code=201, dependencies=[Depends(_rate_limited)])
def start_registration(body: RegistrationIn, p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """Open a payment-method registration in Toss's hosted window.

    Returns what the browser needs to open that window — the SDK URL, this merchant's **client** key, the
    customer key and the two return URLs — and nothing else. No card field exists on Hangyul's side.
    """
    billing_svc.internal_tester_scope(p.user.email)
    s = get_settings()
    if billing_svc.rail_of(body.kind) == billing_svc.RAIL_CHECKOUT:
        # On a deployment without a foreign billing merchant, an international card pays once in Toss's window.
        raise _refuse(409, "CHECKOUT_ONLY", "International cards are paid in the secure one-time payment window.")
    if billing_svc.registration_of(body.kind) == billing_svc.REG_CARD_FORM:
        # There is no hosted window for this merchant: the card is registered through POST /me/payment-methods/cards.
        raise _refuse(409, "CARD_FORM_REQUIRED", "This card is registered with the card form.")
    order = None
    if body.order_id is not None:
        order = _locked_order(db, body.order_id, p.id)
        if order.status != OrderStatus.PENDING:
            raise _refuse(409, "ORDER_NOT_PAYABLE", "This order can no longer be paid.")
    av = billing_svc.availability(body.kind, currency=order.currency if order else None)
    if not av.available:
        audit(db, action="payment_method.registration_refused", entity_type="user", entity_id=p.id, actor=p,
              subject_user_id=p.id, detail={"kind": body.kind, "reason": av.reason})
        db.commit()
        code = "CURRENCY_MISMATCH" if av.reason == "CURRENCY_MISMATCH" else "METHOD_UNAVAILABLE"
        raise _refuse(409 if code == "CURRENCY_MISMATCH" else 503, code,
                      "This payment method is not available.", reason=av.reason)
    m = billing_svc.merchant_for_kind(body.kind)
    ck = customer_key(db, p.id)
    reg = PaymentMethodRegistration(user_id=p.id, kind=body.kind, provider_mid=m.mid, order_id=order.id if order else None,
                                    status="PENDING", expires_at=utcnow() + timedelta(seconds=billing_svc.REGISTRATION_TTL_SECONDS))
    db.add(reg)
    db.flush()
    if order is not None and order.payment_state != "CHARGING":
        order.payment_state = "BILLING_AUTH_PENDING"
    audit(db, action="payment_method.registration_started", entity_type="payment_method_registration", entity_id=reg.id,
          actor=p, subject_user_id=p.id, detail={"kind": body.kind, "mid": m.mid, "order_id": str(order.id) if order else None})
    db.commit()
    base = f"{s.toss_return_origin.rstrip('/')}/services/payment-methods/return?registration={reg.id}"
    if body.return_to == "app":
        base += "&return_to=app"
    return {
        "registration_id": str(reg.id),
        "kind": body.kind,
        "order_id": str(order.id) if order else None,
        "sdk": billing_svc.SDK_URL,
        "client_key": m.client_key,
        "customer_key": ck,
        "method": billing_svc.billing_auth_request(body.kind)["method"],
        #: The complete method-specific part of the SDK call (card, or an easy pay's own window).
        "auth_request": billing_svc.billing_auth_request(body.kind),
        "success_url": base + "&result=success",
        "fail_url": base + "&result=fail",
        "customer_name": (p.user.full_name or "")[:100] or None,
        "customer_email": (p.user.email or "")[:100] or None,
        "mode": av.mode,
    }


class RegistrationCompleteIn(BaseModel):
    model_config = {"extra": "forbid"}
    #: Exactly what Toss puts on the success URL. One-time; exchanged server-side and never stored.
    auth_key: str = Field(min_length=3, max_length=300)
    customer_key: str = Field(min_length=22, max_length=64)

    def __repr__(self) -> str:  # noqa: D105 - never let a validation error print the authorisation
        return "<RegistrationCompleteIn redacted>"

    __str__ = __repr__


def _registration(db: Session, registration_id: uuid.UUID, user_id) -> PaymentMethodRegistration:
    reg = db.scalar(select(PaymentMethodRegistration).where(PaymentMethodRegistration.id == registration_id).with_for_update())
    if reg is None or reg.user_id != user_id:
        raise HTTPException(404, "Registration not found.")
    return reg


def _close_registration(db: Session, reg: PaymentMethodRegistration, status_: str, code: str | None) -> None:
    reg.status, reg.failure_code, reg.completed_at = status_, (code or None) and code[:64], utcnow()
    if reg.order_id:
        order = db.scalar(select(Order).where(Order.id == reg.order_id).with_for_update())
        if order is not None and order.status == OrderStatus.PENDING and order.payment_state == "BILLING_AUTH_PENDING":
            settle_initial_state(db, order)


@router.post("/payment-methods/registrations/{registration_id}/complete", dependencies=[Depends(_rate_limited)])
def complete_registration(registration_id: uuid.UUID, body: RegistrationCompleteIn,
                          p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """The student came back from Toss's window: issue the billing key, seal it, save the method.

    **This charges nothing and activates nothing.** The order (if any) moves to BILLING_KEY_READY and waits
    for the student to confirm the one-time amount.
    """
    billing_svc.internal_tester_scope(p.user.email)
    reg = _registration(db, registration_id, p.id)
    if reg.status == "COMPLETED" and reg.payment_method_id:
        # A reload of the return URL: the answer is the method that was saved, not a second issuance.
        m = db.get(StudentPaymentMethod, reg.payment_method_id)
        db.commit()
        return {"payment_method": method_payload(m) if m else None, "order_id": str(reg.order_id) if reg.order_id else None,
                "already_completed": True}
    if reg.status != "PENDING":
        raise _refuse(409, "REGISTRATION_CLOSED", "This registration is no longer open. Please start again.")
    if reg.expires_at < utcnow():
        _close_registration(db, reg, "EXPIRED", "REGISTRATION_EXPIRED")
        db.commit()
        raise _refuse(409, "AUTH_FAILED", "The registration took too long. Please start again.")
    ck = customer_key(db, p.id)
    if body.customer_key != ck:
        # The return URL carries a customer key that is not this student's: someone else's registration.
        _close_registration(db, reg, "FAILED", "NOT_MATCHES_CUSTOMER_KEY")
        audit(db, action="payment_method.registration_failed", entity_type="payment_method_registration", entity_id=reg.id,
              actor=p, subject_user_id=p.id, detail={"code": "NOT_MATCHES_CUSTOMER_KEY"})
        db.commit()
        raise _refuse(409, "KEY_ISSUE_FAILED", "The payment method could not be registered.")
    av = billing_svc.availability(reg.kind)
    if not av.available:
        _close_registration(db, reg, "FAILED", av.reason)
        db.commit()
        raise _refuse(503, "METHOD_UNAVAILABLE", "This payment method is not available.", reason=av.reason)
    merchant = billing_svc.merchant_for_kind(reg.kind)
    try:
        issued = billing_svc.BillingClient(merchant).issue(auth_key=body.auth_key, customer_key=ck, kind=reg.kind)
    except NotConfigured:
        _close_registration(db, reg, "FAILED", "NOT_CONFIGURED")
        db.commit()
        raise _refuse(503, "METHOD_UNAVAILABLE", "This payment method is not available.") from None
    except ProviderError as exc:
        _close_registration(db, reg, "FAILED", exc.code)
        audit(db, action="payment_method.registration_failed", entity_type="payment_method_registration", entity_id=reg.id,
              actor=p, subject_user_id=p.id, detail={"kind": reg.kind, "mid": merchant.mid, "code": exc.code,
                                                    "http_status": getattr(exc, "http_status", None)})
        if exc.code in billing_svc.CAPABILITY_CODES:
            monitoring.record("PAYMENT_ERROR", "payments.billing", f"billing-key issuance refused on {merchant.key}: {exc.code}",
                              detail={"merchant": merchant.key, "mid": merchant.mid, "provider_code": exc.code,
                                      "http_status": getattr(exc, "http_status", None)})
        db.commit()
        category = billing_svc.failure_category(exc.code)
        raise _refuse(402, category if category != "PAYMENT_FAILED" else "KEY_ISSUE_FAILED",
                      "The payment method could not be registered.") from None
    return _store_issued(db, p, reg, merchant, issued, ck)


def _store_issued(db: Session, p: Principal, reg: PaymentMethodRegistration, merchant: billing_svc.Merchant,
                  issued: billing_svc.IssuedKey, ck: str) -> dict:
    """Seal a freshly issued billing key, save (or replace) the method and close the registration. Charges nothing."""
    try:
        sealed = crypto.seal(issued.billing_key, aad=str(p.id))
        fp = billing_svc.fingerprint(issued.billing_key)
    except crypto.EncryptionNotConfigured:
        # Never keep a credential that cannot be sealed: give it back to Toss and say so.
        try:
            billing_svc.BillingClient(merchant).revoke(billing_key=issued.billing_key)
        except (ProviderError, NotConfigured):
            pass
        _close_registration(db, reg, "FAILED", "ENCRYPTION_NOT_CONFIGURED")
        db.commit()
        raise _refuse(503, "METHOD_UNAVAILABLE", "This payment method is not available.") from None

    method = db.scalar(select(StudentPaymentMethod).where(
        StudentPaymentMethod.user_id == p.id, StudentPaymentMethod.status == "ACTIVE",
        StudentPaymentMethod.billing_key_fingerprint == fp))
    if method is None:
        # The same card registered again replaces the old credential (this is also how an expired card is
        # replaced): the older key is deleted at Toss and can never be charged from here.
        label = issued.easy_pay_provider or issued.brand
        if issued.last4:
            for old in db.scalars(select(StudentPaymentMethod).where(
                    StudentPaymentMethod.user_id == p.id, StudentPaymentMethod.status == "ACTIVE",
                    StudentPaymentMethod.kind == reg.kind, StudentPaymentMethod.last4 == issued.last4,
                    StudentPaymentMethod.issuer_code == issued.issuer_code)):
                _revoke(db, old, actor=p, reason="replaced")
        elif reg.kind in billing_svc.EASY_PAY_KINDS:
            # A wallet reports nothing that tells two registrations apart, so a student has one per wallet: two
            # identical "Naver Pay" rows would be a choice nobody can make.
            for old in db.scalars(select(StudentPaymentMethod).where(
                    StudentPaymentMethod.user_id == p.id, StudentPaymentMethod.status == "ACTIVE",
                    StudentPaymentMethod.kind == reg.kind, StudentPaymentMethod.last4.is_(None))):
                _revoke(db, old, actor=p, reason="replaced")
        has_default = db.scalar(select(func.count()).select_from(StudentPaymentMethod).where(
            StudentPaymentMethod.user_id == p.id, StudentPaymentMethod.status == "ACTIVE",
            StudentPaymentMethod.reusable.is_(True), StudentPaymentMethod.is_default.is_(True))) or 0
        method = StudentPaymentMethod(
            user_id=p.id, provider="TOSS", provider_mid=merchant.mid, customer_key=ck, kind=reg.kind,
            billing_key_ciphertext=sealed.ciphertext, billing_key_version=sealed.key_version,
            billing_key_fingerprint=fp, reusable=True,
            card_brand=label, issuer_code=issued.issuer_code, acquirer_code=issued.acquirer_code,
            # **Our** mask, not the provider's: the last four identify the card to its owner; Toss's echo
            # carries the BIN and more, which nothing here has a use for.
            masked_number=f"•••• {issued.last4}" if issued.last4 else None, last4=issued.last4,
            card_type=issued.card_type, owner_type=issued.owner_type,
            is_default=not has_default, status="ACTIVE",
        )
        db.add(method)
        db.flush()
    reg.status, reg.completed_at, reg.payment_method_id = "COMPLETED", utcnow(), method.id
    order_id = None
    if reg.order_id:
        order = db.scalar(select(Order).where(Order.id == reg.order_id).with_for_update())
        if order is not None and order.status == OrderStatus.PENDING and order.payment_state != "CHARGING":
            # A key was issued. That is all that happened: nothing is charged and nothing is switched on.
            order.payment_state, order.payment_method_id = "BILLING_KEY_READY", method.id
            order_id = str(order.id)
    audit(db, action="payment_method.registered", entity_type="payment_method", entity_id=method.id, actor=p,
          subject_user_id=p.id, detail={"kind": reg.kind, "mid": merchant.mid, "registration_id": str(reg.id)})
    track(db, "payment_method_added", user_id=p.id, properties={"kind": reg.kind})
    db.commit()
    return {"payment_method": method_payload(method), "order_id": order_id, "already_completed": False}


# ---------------------------------------------------------------------------- card form (international card)

#: Failed card-form registrations a student may make in an hour before the form is closed for them. Card testing (a
#: stolen list tried number by number) is the attack this endpoint invites; the per-request limiter is the other bound.
CARD_FORM_MAX_FAILURES_PER_HOUR = 5

#: 해외카드 빌링 개발 가이드 p.2: a foreign-issued card registers with "카드번호 + 유효기간". A date of birth or card
#: password is a Korean-card credential: the form does not ask for it and the server refuses a body that carries it.
_CARD_FIELDS = frozenset({"kind", "order_id", "card_number", "expiry_month", "expiry_year"})


def _card_invalid(field: str) -> HTTPException:
    # Never the value: only which field is wrong.
    return _refuse(422, "CARD_DETAILS_INVALID", "Check the card details.", field=field)


def _parse_card(payload: object) -> tuple[uuid.UUID | None, billing_svc.CardInput]:
    """The card form's body, checked by hand.

    Not a pydantic model on purpose: FastAPI's validation error echoes the offending ``input`` back to the browser
    (and into any log that records responses) — for this body that would be the card number.
    """
    if not isinstance(payload, dict) or set(payload) - _CARD_FIELDS:
        raise _refuse(422, "CARD_DETAILS_INVALID", "Check the card details.")
    if payload.get("kind", "FOREIGN_CARD") != "FOREIGN_CARD":
        raise _refuse(422, "CARD_DETAILS_INVALID", "Only an international card is registered with this form.", field="kind")

    def digits(name: str) -> str:
        v = payload.get(name)
        if v is None:
            return ""
        if not isinstance(v, (str, int)) or isinstance(v, bool):
            raise _card_invalid(name)
        v = str(v)
        if len(v) > 40 or not all(c.isdigit() or c in " -/." for c in v):
            raise _card_invalid(name)
        return "".join(c for c in v if c.isdigit())

    order_id = None
    if payload.get("order_id") is not None:
        try:
            order_id = uuid.UUID(str(payload["order_id"]))
        except ValueError:
            raise _refuse(422, "CARD_DETAILS_INVALID", "Check the card details.", field="order_id") from None
    number = digits("card_number")
    # 해외카드 빌링 개발 가이드 p.3: cardNumber "최대 길이는 20자"; "라이브 환경에서는 전체 카드 번호가 유효해야 등록됩니다".
    # International networks issue 13–19 digit numbers (ISO/IEC 7812); every one of them passes Luhn.
    if not 13 <= len(number) <= 19 or not billing_svc.luhn_ok(number):
        raise _card_invalid("card_number")
    month, year = digits("expiry_month"), digits("expiry_year")
    if not month or not 1 <= int(month) <= 12:
        raise _card_invalid("expiry_month")
    if len(year) == 4:
        year = year[2:]
    if len(year) != 2:
        raise _card_invalid("expiry_year")
    today = utcnow()
    if (2000 + int(year), int(month)) < (today.year, today.month):
        raise _card_invalid("expiry_year")
    return order_id, billing_svc.CardInput(number=number, expiry_month=month.zfill(2), expiry_year=year)


@router.post("/payment-methods/cards", status_code=201, dependencies=[Depends(_rate_limited)])
def register_card(payload: Any = Body(...), p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """Register an international card typed into Hangyul's own form (the foreign-card 자동결제 merchant has no hosted
    registration window): relay it once to ``POST /v1/billing/authorizations/card``, seal the billing key, save the method.

    **This charges nothing and activates nothing.** The order (if any) moves to BILLING_KEY_READY and waits for the
    student to confirm the one-time amount. The card is never stored, logged, audited or returned.
    """
    billing_svc.internal_tester_scope(p.user.email)
    order_id, card = _parse_card(payload)
    payload.clear()  # _parse_card accepted only a dict
    kind = billing_svc.FOREIGN_CARD
    if billing_svc.registration_of(kind) != billing_svc.REG_CARD_FORM:
        raise _refuse(409, "CHECKOUT_ONLY", "International cards are paid in the secure one-time payment window.")
    since = utcnow() - timedelta(hours=1)
    failures = db.scalar(select(func.count()).select_from(PaymentMethodRegistration).where(
        PaymentMethodRegistration.user_id == p.id, PaymentMethodRegistration.kind == kind,
        PaymentMethodRegistration.status == "FAILED", PaymentMethodRegistration.created_at >= since)) or 0
    if failures >= CARD_FORM_MAX_FAILURES_PER_HOUR:
        raise _refuse(429, "TOO_MANY_PAYMENT_ATTEMPTS", "Too many attempts. Please wait an hour and try again.")
    order = None
    if order_id is not None:
        order = _locked_order(db, order_id, p.id)
        if order.status != OrderStatus.PENDING:
            raise _refuse(409, "ORDER_NOT_PAYABLE", "This order can no longer be paid.")
    av = billing_svc.availability(kind, currency=order.currency if order else None)
    if not av.available:
        audit(db, action="payment_method.registration_refused", entity_type="user", entity_id=p.id, actor=p,
              subject_user_id=p.id, detail={"kind": kind, "reason": av.reason})
        db.commit()
        code = "CURRENCY_MISMATCH" if av.reason == "CURRENCY_MISMATCH" else "METHOD_UNAVAILABLE"
        raise _refuse(409 if code == "CURRENCY_MISMATCH" else 503, code, "This payment method is not available.", reason=av.reason)
    merchant = billing_svc.merchant_for_kind(kind)
    ck = customer_key(db, p.id)
    reg = PaymentMethodRegistration(user_id=p.id, kind=kind, provider_mid=merchant.mid, order_id=order.id if order else None,
                                    status="PENDING", expires_at=utcnow() + timedelta(seconds=billing_svc.REGISTRATION_TTL_SECONDS))
    db.add(reg)
    db.flush()
    audit(db, action="payment_method.registration_started", entity_type="payment_method_registration", entity_id=reg.id,
          actor=p, subject_user_id=p.id, detail={"kind": kind, "mid": merchant.mid, "order_id": str(order.id) if order else None,
                                                 "via": billing_svc.REG_CARD_FORM})
    try:
        issued = billing_svc.BillingClient(merchant).issue_with_card(
            card=card, customer_key=ck, customer_email=p.user.email, customer_name=p.user.full_name)
    except NotConfigured:
        _close_registration(db, reg, "FAILED", "NOT_CONFIGURED")
        db.commit()
        raise _refuse(503, "METHOD_UNAVAILABLE", "This payment method is not available.") from None
    except ProviderError as exc:
        _close_registration(db, reg, "FAILED", exc.code)
        audit(db, action="payment_method.registration_failed", entity_type="payment_method_registration", entity_id=reg.id,
              actor=p, subject_user_id=p.id, detail={"kind": kind, "mid": merchant.mid, "code": exc.code,
                                                    "http_status": getattr(exc, "http_status", None)})
        if exc.code in billing_svc.CAPABILITY_CODES:
            monitoring.record("PAYMENT_ERROR", "payments.billing", f"card billing-key issuance refused on {merchant.key}: {exc.code}",
                              detail={"merchant": merchant.key, "mid": merchant.mid, "provider_code": exc.code,
                                      "http_status": getattr(exc, "http_status", None)})
        db.commit()
        status_code = 503 if billing_svc.indeterminate(exc) else 402
        raise _refuse(status_code, billing_svc.card_form_failure_category(exc.code),
                      "The card could not be registered. You have not been charged.") from None
    finally:
        card = None  # noqa: F841 - the card does not outlive the call
    out = _store_issued(db, p, reg, merchant, issued, ck)
    return JSONResponse(status_code=201, content=out)


class RegistrationFailIn(BaseModel):
    model_config = {"extra": "forbid"}
    code: str | None = Field(default=None, max_length=64)


@router.post("/payment-methods/registrations/{registration_id}/fail")
def fail_registration(registration_id: uuid.UUID, body: RegistrationFailIn,
                      p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """The student closed Toss's window, or it reported a failure. Nothing was registered or charged."""
    billing_svc.internal_tester_scope(p.user.email)
    reg = _registration(db, registration_id, p.id)
    category = billing_svc.failure_category(body.code)
    if reg.status == "PENDING":
        _close_registration(db, reg, "CANCELLED" if category == "AUTH_CANCELLED" else "FAILED", body.code)
        audit(db, action="payment_method.registration_failed", entity_type="payment_method_registration", entity_id=reg.id,
              actor=p, subject_user_id=p.id, detail={"kind": reg.kind, "code": (body.code or "")[:64]})
    db.commit()
    return {"status": reg.status, "code": category if category != "PAYMENT_FAILED" else "AUTH_FAILED",
            "order_id": str(reg.order_id) if reg.order_id else None}


# ============================================================================================ manage methods

def _revoke(db: Session, m: StudentPaymentMethod, *, actor, reason: str) -> str:
    """Delete the credential at Toss, then locally. Returns what happened at the provider."""
    remote = "not_applicable"
    if m.billing_key_ciphertext:
        billing_key = ""
        try:
            billing_key = crypto.open_sealed(m.billing_key_ciphertext, key_version=m.billing_key_version or 1, aad=str(m.user_id))
            remote = "revoked" if billing_svc.client_for_mid(m.provider_mid).revoke(billing_key=billing_key) else "already_gone"
        except (crypto.DecryptionFailed, crypto.EncryptionNotConfigured, ProviderError, NotConfigured):
            # A provider that is unreachable does not keep the method alive here: the row is revoked and can
            # never be charged from this server either way. Operations sees the audit row and retries.
            remote = "unreachable"
        finally:
            billing_key = ""  # noqa: F841
    m.status, m.revoked_at, m.is_default = "REVOKED", utcnow(), False
    m.billing_key_ciphertext, m.billing_key_version, m.billing_key_fingerprint, m.reusable = None, None, None, False
    audit(db, action="payment_method.revoked", entity_type="payment_method", entity_id=m.id, actor=actor,
          subject_user_id=m.user_id, detail={"remote": remote, "reason": reason, "kind": m.kind})
    return remote


def _own_method(db: Session, method_id: uuid.UUID, user_id) -> StudentPaymentMethod:
    m = db.scalar(select(StudentPaymentMethod).where(StudentPaymentMethod.id == method_id).with_for_update())
    if m is None or m.user_id != user_id or m.status != "ACTIVE":
        raise HTTPException(404, "Payment method not found.")
    return m


@router.delete("/payment-methods/{method_id}")
def delete_payment_method(method_id: uuid.UUID, p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """Remove a saved payment method. After this it cannot be charged — here or at Toss."""
    billing_svc.internal_tester_scope(p.user.email)
    m = _own_method(db, method_id, p.id)
    was_default = m.is_default
    remote = _revoke(db, m, actor=p, reason="removed_by_student")
    if was_default:
        nxt = next(iter(_saved_methods(db, p.id)), None)
        if nxt is not None:
            nxt.is_default = True
    db.commit()
    return {"deleted": True, "remote": remote}


@router.post("/payment-methods/{method_id}/default")
def set_default_payment_method(method_id: uuid.UUID, p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    billing_svc.internal_tester_scope(p.user.email)
    m = _own_method(db, method_id, p.id)
    if not _chargeable(m):
        raise HTTPException(404, "Payment method not found.")
    db.execute(update(StudentPaymentMethod).where(StudentPaymentMethod.user_id == p.id).values(is_default=False))
    m.is_default = True
    audit(db, action="payment_method.default_set", entity_type="payment_method", entity_id=m.id, actor=p, subject_user_id=p.id)
    db.commit()
    return {"items": [method_payload(x) for x in _saved_methods(db, p.id)]}


# ============================================================================================ the one charge

def _finish_paid(db: Session, order: Order, pay: Payment, charge: billing_svc.Charge) -> None:
    """A charge Toss reports as DONE for the stored amount: mark it, switch the purchase on — exactly once."""
    from app.api.v1.student import activate_paid_order, get_profile

    pay.status, pay.provider_ref, pay.raw, pay.failure_code = "PAID", charge.payment_key, charge.raw, None
    if charge.funding:
        pay.raw = {**(pay.raw or {}), "hg_funding": charge.funding}  # CARD / MONEY, for Operations and refunds
    _note_api_version(pay, charge)
    already = order.status == OrderStatus.PAID
    prod = db.get(ServiceProduct, order.product_id)
    user = db.get(User, order.user_id)
    activate_paid_order(db, order, prod, get_profile(db, user.id), user, provider="toss")  # no-op if already PAID
    order.payment_state = "PAID"
    if not already:
        audit(db, action="order.paid", entity_type="order", entity_id=order.id, actor=None, subject_user_id=user.id,
              detail={"provider": "toss", "rail": pay.rail or billing_svc.RAIL_BILLING_KEY, "mid": pay.provider_mid, "attempt": pay.attempt,
                      "provider_order_id": pay.provider_order_id, "amount_minor": order.amount_minor, "currency": order.currency})


def _matches(order: Order, pay: Payment, charge: billing_svc.Charge) -> bool:
    """Is Toss's payment exactly this attempt: its orderId, the order's amount and currency, on the attempt's merchant?

    Every field the guides' Payment object carries for this (orderId, totalAmount, currency, mId) is compared; a missing
    orderId is not a match. A payment that fails this activates nothing and goes to a person (``_mismatch``).
    """
    return (charge.amount_minor == order.amount_minor and charge.currency == order.currency
            and charge.provider_order_id == pay.provider_order_id
            and (not charge.mid or not pay.provider_mid or charge.mid == pay.provider_mid))


def _note_api_version(pay: Payment, charge: billing_svc.Charge) -> None:
    """Easy-pay billing exists only on API version 2024-06-01 (both easy-pay guides, p.1). The version is the merchant's
    setting at Toss, so an answer in another version means the merchant is misconfigured: raise it to Operations. The
    payment itself is what it is — money that moved is never un-recorded here."""
    if pay.method_kind in billing_svc.EASY_PAY_KINDS and charge.version and charge.version != billing_svc.EASY_PAY_API_VERSION:
        monitoring.record("PAYMENT_ERROR", "payments.billing", f"easy-pay payment answered in API version {charge.version}",
                          detail={"mid": pay.provider_mid, "kind": pay.method_kind, "version": charge.version,
                                  "expected": billing_svc.EASY_PAY_API_VERSION})


def _mismatch(db: Session, order: Order, pay: Payment, charge: billing_svc.Charge) -> None:
    """Toss holds a payment for this attempt that is not the order's amount/currency. A person must look."""
    pay.status, pay.provider_ref, pay.raw, pay.failure_code = "REVIEW", charge.payment_key, charge.raw, "AMOUNT_MISMATCH"
    order.payment_state = "FAILED"
    audit(db, action="order.amount_mismatch", entity_type="order", entity_id=order.id, actor=None, subject_user_id=order.user_id,
          detail={"expected_minor": order.amount_minor, "expected_currency": order.currency,
                  "provider_minor": charge.amount_minor, "provider_currency": charge.currency,
                  "provider_order_id": pay.provider_order_id})
    monitoring.record("PAYMENT_ERROR", "payments.billing", "provider payment does not match the order amount",
                      detail={"order_id": str(order.id), "provider_order_id": pay.provider_order_id})


def _resolve_open_attempts(db: Session, order: Order) -> str | None:
    """Settle every attempt whose outcome is unknown by asking Toss. The order must be row-locked.

    Returns ``"PAID"`` when an attempt turned out to have succeeded (the order is now paid),
    ``"IN_PROGRESS"`` when one may still be in flight or Toss could not be asked, otherwise ``None``.
    """
    open_ = db.scalars(select(Payment).where(Payment.order_id == order.id, Payment.status == "CHARGING")
                       .order_by(Payment.created_at)).all()
    for pay in open_:
        try:
            charge = billing_svc.client_for_mid(pay.provider_mid).lookup_order(provider_order_id=pay.provider_order_id)
        except (ProviderError, NotConfigured) as exc:
            log.warning("payment attempt %s could not be reconciled: %s", pay.id, type(exc).__name__)
            return "IN_PROGRESS"
        if charge is None:
            if (utcnow() - pay.created_at).total_seconds() < IN_FLIGHT_SECONDS:
                return "IN_PROGRESS"
            pay.status, pay.failure_code = "FAILED", "NO_PROVIDER_RECORD"
            continue
        if charge.paid or charge.status in ("CANCELED", "PARTIAL_CANCELED"):
            if not _matches(order, pay, charge):
                _mismatch(db, order, pay, charge)
                continue
            _finish_paid(db, order, pay, charge)
            if charge.status != "DONE":
                _sync_refund(db, order, pay, charge, reason="Cancelled at the provider")
            return "PAID"
        if charge.status in ("ABORTED", "EXPIRED"):
            pay.status, pay.failure_code, pay.raw = "FAILED", charge.failure_code or charge.status, charge.raw
        elif pay.rail == billing_svc.RAIL_CHECKOUT and charge.status in ("IN_PROGRESS", "READY"):
            # The window authenticated the card and Toss has no approval for it: the confirm this server sent may never
            # have arrived. Asking again with the *same* idempotency key cannot approve twice; it either approves the
            # one payment or says why not.
            if (utcnow() - pay.created_at).total_seconds() >= billing_svc.CHECKOUT_VALIDITY_SECONDS:
                pay.status, pay.failure_code = "FAILED", "EXPIRED"  # past Toss's validity: it can no longer be approved
                continue
            outcome = _reconfirm(db, order, pay)
            if outcome is not None:
                return outcome
        elif (utcnow() - pay.created_at).total_seconds() < IN_FLIGHT_SECONDS:
            return "IN_PROGRESS"
        else:
            pay.status, pay.failure_code = "FAILED", charge.status
    if open_ and order.status == OrderStatus.PENDING and order.payment_state == "CHARGING":
        order.payment_state = "FAILED"
    return None


def _confirm_key(pay: Payment) -> str:
    """One Idempotency-Key per window attempt: every confirm of that attempt — first, retried, reconciling — is one."""
    return f"hg-confirm-{pay.provider_order_id}"


def _settle_attempt(db: Session, order: Order, pay: Payment, charge: billing_svc.Charge) -> str:
    """Apply what Toss reports for one attempt. ``PAID`` · ``REVIEW`` · ``FAILED`` · ``IN_PROGRESS``."""
    if charge.paid or charge.status in ("CANCELED", "PARTIAL_CANCELED"):
        if not _matches(order, pay, charge):
            _mismatch(db, order, pay, charge)
            return "REVIEW"
        _finish_paid(db, order, pay, charge)
        if charge.status != "DONE":
            _sync_refund(db, order, pay, charge, reason="Cancelled at the provider")
        return "PAID"
    if charge.status in ("ABORTED", "EXPIRED"):
        pay.status, pay.failure_code, pay.raw = "FAILED", (charge.failure_code or charge.status)[:64], charge.raw
        return "FAILED"
    return "IN_PROGRESS"


def _reconfirm(db: Session, order: Order, pay: Payment) -> str | None:
    """Re-send a window attempt's confirm (same key, same amount). ``PAID`` / ``IN_PROGRESS``, or ``None`` if it failed."""
    if not pay.provider_ref:
        return "IN_PROGRESS"
    try:
        charge = billing_svc.client_for_mid(pay.provider_mid).confirm(
            payment_key=pay.provider_ref, provider_order_id=pay.provider_order_id, amount_minor=pay.amount_minor,
            currency=pay.currency, idempotency_key=_confirm_key(pay))
    except NotConfigured:
        return "IN_PROGRESS"
    except ProviderError as exc:
        if billing_svc.indeterminate(exc):
            return "IN_PROGRESS"
        pay.status, pay.failure_code = "FAILED", exc.code[:64]
        audit(db, action="order.charge_failed", entity_type="order", entity_id=order.id, actor=None, subject_user_id=order.user_id,
              detail={"attempt": pay.attempt, "rail": pay.rail, "code": exc.code, "stage": "reconcile"})
        return None
    outcome = _settle_attempt(db, order, pay, charge)
    return None if outcome in ("FAILED", "REVIEW") else outcome


class PayIn(BaseModel):
    model_config = {"extra": "forbid"}
    #: Omitted = the student's default saved method.
    payment_method_id: uuid.UUID | None = None
    #: The amount and currency the student was shown and agreed to. Compared with the order, then discarded:
    #: the figure charged is always the server's own.
    amount_minor: int = Field(ge=0)
    currency: str = Field(min_length=3, max_length=3)
    #: The student saw "one-time payment" with the service, amount, method and refund terms, and pressed pay.
    one_time_confirmed: bool = False


@router.post("/orders/{order_id}/pay", dependencies=[Depends(_rate_limited)])
def pay_order(order_id: uuid.UUID, body: PayIn, p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """Charge the order amount **once** to a saved payment method.

    Order of business: ownership → still payable → consent → the echoed amount equals the stored one → no
    earlier attempt is unresolved → the method is the caller's and can pay this currency → write CHARGING
    durably → ask Toss → believe only a DONE for exactly the stored amount.
    """
    billing_svc.internal_tester_scope(p.user.email)
    if get_settings().payment_provider != "toss":
        raise _refuse(409, "PAYMENT_UNAVAILABLE", "Payment is not available on this server.")
    lock_purchases(db, p.id)
    order = _locked_order(db, order_id, p.id)
    if order.status == OrderStatus.PAID:
        db.commit()
        return {**_order_out(db, order), "already_paid": True}
    if order.status != OrderStatus.PENDING:
        raise _refuse(409, "ORDER_NOT_PAYABLE", "This order can no longer be paid.")
    if _under_review(db, order):
        raise _refuse(409, "PAYMENT_UNDER_REVIEW", "The Hangyul Univ team is checking an earlier payment.")
    if not body.one_time_confirmed:
        raise _refuse(422, "CONSENT_REQUIRED", "Confirm the one-time payment to continue.")
    if body.amount_minor != order.amount_minor or body.currency.upper() != order.currency:
        audit(db, action="order.amount_mismatch", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"expected_minor": order.amount_minor, "expected_currency": order.currency,
                      "shown_minor": body.amount_minor, "shown_currency": body.currency.upper()})
        db.commit()
        raise _refuse(409, "AMOUNT_MISMATCH", "The amount shown is out of date. Reload and try again.")

    settled = _resolve_open_attempts(db, order)
    if settled == "PAID":
        db.commit()
        return {**_order_out(db, order), "already_paid": True}
    if settled == "IN_PROGRESS":
        db.commit()
        raise _refuse(409, "PAYMENT_IN_PROGRESS", "A payment for this order is already being processed.")

    if order.kind != "ADD_ON":
        # One plan, one purchase: a second order opened in another tab (or left over from an earlier visit) is never
        # charged on top of a plan that is active, or of a charge that is still in flight.
        settle_other_plan_orders(db, p.id, exclude=order.id)
        if entitlements_svc.active_engagement(db, p.id) is not None:
            cancel_unpaid(db, order, actor=p, reason="plan_already_active")
            db.commit()
            raise _refuse(409, "PLAN_ALREADY_ACTIVE", "This plan is already active on your account.")

    if body.payment_method_id is not None:
        method = db.scalar(select(StudentPaymentMethod).where(StudentPaymentMethod.id == body.payment_method_id))
        if method is None or method.user_id != p.id or not _chargeable(method):
            db.commit()
            raise HTTPException(404, "Payment method not found.")
    else:
        method = next(iter(_usable_methods(db, p.id, order.currency)), None)
        if method is None:
            order.payment_state = "PAYMENT_METHOD_REQUIRED"
            db.commit()
            raise _refuse(409, "PAYMENT_METHOD_REQUIRED", "Add a payment method to continue.")
    av = billing_svc.availability(method.kind, currency=order.currency)
    if not av.available:
        db.commit()
        code = "CURRENCY_MISMATCH" if av.reason == "CURRENCY_MISMATCH" else "METHOD_UNAVAILABLE"
        raise _refuse(409, code, "This payment method cannot pay for this order.", reason=av.reason)

    attempt = (db.scalar(select(func.count()).select_from(Payment).where(Payment.order_id == order.id, Payment.provider == "toss")) or 0) + 1
    if attempt > MAX_ATTEMPTS_PER_ORDER:
        db.commit()
        raise _refuse(429, "TOO_MANY_PAYMENT_ATTEMPTS", "Too many attempts for this order. Please contact the Hangyul Univ team.")
    prod = db.get(ServiceProduct, order.product_id)
    pay = Payment(order_id=order.id, provider="toss", status="CHARGING", amount_minor=order.amount_minor, currency=order.currency,
                  provider_mid=method.provider_mid, provider_order_id=f"{order.id.hex}-{attempt:02d}", attempt=attempt,
                  payment_method_id=method.id, rail=billing_svc.RAIL_BILLING_KEY, method_kind=method.kind)
    db.add(pay)
    db.flush()
    order.payment_state, order.payment_method_id = "CHARGING", method.id
    audit(db, action="order.charge_started", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
          detail={"attempt": attempt, "kind": method.kind, "mid": method.provider_mid, "one_time_confirmed": True})
    pay_id, provider_order_id = pay.id, pay.provider_order_id
    order_name = (prod.name_en if prod else "Hangyul Univ service")
    amount_minor, currency = order.amount_minor, order.currency
    # Durable **before** the network call: if this process dies mid-charge, the next request (or the
    # reconciler) finds CHARGING and asks Toss instead of charging again.
    db.commit()

    billing_key = ""
    failure: ProviderError | None = None
    charge: billing_svc.Charge | None = None
    try:
        billing_key = crypto.open_sealed(method.billing_key_ciphertext, key_version=method.billing_key_version or 1,
                                         aad=str(method.user_id))
        charge = billing_svc.client_for_mid(method.provider_mid).charge(
            billing_key=billing_key, customer_key=method.customer_key, provider_order_id=provider_order_id,
            amount_minor=amount_minor, currency=currency, order_name=order_name,
            idempotency_key=f"hg-charge-{order_id}-{attempt}",
            customer_email=p.user.email, customer_name=p.user.full_name)
    except (crypto.DecryptionFailed, crypto.EncryptionNotConfigured):
        failure = ProviderError("METHOD_UNUSABLE", "This payment method can no longer be used.")
    except NotConfigured:
        failure = ProviderError("NOT_AVAILABLE_PAYMENT", "This payment method is not available.")
    except ProviderError as exc:
        failure = exc
    finally:
        billing_key = ""  # noqa: F841 - the plaintext credential does not outlive the call

    order = _locked_order(db, order_id, p.id)
    pay = db.get(Payment, pay_id)
    if order.status == OrderStatus.PAID:  # a concurrent request or the reconciler already finished it
        db.commit()
        return {**_order_out(db, order), "already_paid": True}

    if failure is not None:
        if billing_svc.indeterminate(failure):
            # It is not known whether money moved. Nothing is marked failed and nothing is retried here.
            audit(db, action="order.charge_unconfirmed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
                  detail={"attempt": attempt, "code": failure.code})
            db.commit()
            return JSONResponse(status_code=202, content={**_order_out(db, order), "code": "PAYMENT_PENDING_CONFIRMATION"})
        pay.status, pay.failure_code = "FAILED", failure.code[:64]
        order.payment_state = "FAILED"  # the order stays PENDING: the student may try another method
        audit(db, action="order.charge_failed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": attempt, "code": failure.code, "mid": method.provider_mid,
                      "http_status": getattr(failure, "http_status", None)})
        if failure.code in billing_svc.CAPABILITY_CODES:
            monitoring.record("PAYMENT_ERROR", "payments.billing", f"billing charge refused on {method.provider_mid}: {failure.code}",
                              detail={"mid": method.provider_mid, "provider_code": failure.code,
                                      "http_status": getattr(failure, "http_status", None)})
        db.commit()
        raise _refuse(402, billing_svc.failure_category(failure.code), "The payment was not approved. You have not been charged.")

    if not charge.paid and charge.status not in ("ABORTED", "EXPIRED", "CANCELED", "PARTIAL_CANCELED"):
        # Not a refusal: the provider has the payment and has not finished with it.
        audit(db, action="order.charge_unconfirmed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": attempt, "provider_status": charge.status})
        db.commit()
        return JSONResponse(status_code=202, content={**_order_out(db, order), "code": "PAYMENT_PENDING_CONFIRMATION"})
    if not charge.paid:
        pay.status, pay.failure_code, pay.raw = "FAILED", (charge.failure_code or charge.status)[:64], charge.raw
        order.payment_state = "FAILED"
        audit(db, action="order.charge_failed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": attempt, "code": charge.failure_code or charge.status})
        db.commit()
        raise _refuse(402, billing_svc.failure_category(charge.failure_code), "The payment was not approved. You have not been charged.")
    if not _matches(order, pay, charge):
        _mismatch(db, order, pay, charge)
        db.commit()
        raise _refuse(409, "PAYMENT_UNDER_REVIEW", "The payment could not be verified. The Hangyul Univ team has been notified.")
    _finish_paid(db, order, pay, charge)
    db.commit()
    return {**_order_out(db, order), "already_paid": False, "payment_method": method_payload(method)}


# ============================================================================================ the one-time window

class CheckoutStartIn(BaseModel):
    """The student pressed "Pay with an international card". Never an amount that is *used*: the echo is checked."""
    model_config = {"extra": "forbid"}
    kind: Literal["FOREIGN_CARD"] = "FOREIGN_CARD"
    amount_minor: int = Field(ge=0)
    currency: str = Field(min_length=3, max_length=3)
    #: The student saw "one-time payment" with the service, amount, method and refund terms, and pressed pay.
    one_time_confirmed: bool = False
    #: The page language, for the window's own (`KO` / `EN` / `JA` / `ZH`; anything else reads English).
    locale: str | None = Field(default=None, max_length=16)
    return_to: Literal["web", "app"] = "web"


def _paid_out(db: Session, order: Order) -> dict:
    return {**_order_out(db, order), "already_paid": True}


@router.post("/orders/{order_id}/checkout", status_code=201, dependencies=[Depends(_rate_limited)])
def start_checkout(order_id: uuid.UUID, body: CheckoutStartIn, p: Principal = Depends(require_student),
                   db: Session = Depends(get_db)):
    """Open one attempt at paying this order in Toss's hosted one-time window (international cards only).

    **Nothing is charged here**, and nothing is charged by the window either: Toss only authenticates the card. The
    payment exists once this server confirms it (``POST /me/checkout/{attempt}/confirm``). Returns the public
    values the browser needs to open the window — SDK URL, this merchant's **client** key, the attempt's provider
    order id, the server's amount — and nothing else.
    """
    if get_settings().payment_provider != "toss":
        raise _refuse(409, "PAYMENT_UNAVAILABLE", "Payment is not available on this server.")
    lock_purchases(db, p.id)
    order = _locked_order(db, order_id, p.id)
    if order.status == OrderStatus.PAID:
        db.commit()
        return JSONResponse(status_code=200, content=_paid_out(db, order))
    if order.status != OrderStatus.PENDING:
        raise _refuse(409, "ORDER_NOT_PAYABLE", "This order can no longer be paid.")
    if _under_review(db, order):
        raise _refuse(409, "PAYMENT_UNDER_REVIEW", "The Hangyul Univ team is checking an earlier payment.")
    if not body.one_time_confirmed:
        raise _refuse(422, "CONSENT_REQUIRED", "Confirm the one-time payment to continue.")
    if body.amount_minor != order.amount_minor or body.currency.upper() != order.currency:
        audit(db, action="order.amount_mismatch", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"expected_minor": order.amount_minor, "expected_currency": order.currency,
                      "shown_minor": body.amount_minor, "shown_currency": body.currency.upper(), "rail": billing_svc.RAIL_CHECKOUT})
        db.commit()
        raise _refuse(409, "AMOUNT_MISMATCH", "The amount shown is out of date. Reload and try again.")
    if billing_svc.rail_of(body.kind) != billing_svc.RAIL_CHECKOUT:
        # This deployment registers international cards as a saved method (card form) and charges them on the key.
        raise _refuse(409, "METHOD_UNAVAILABLE", "This payment method is paid with a saved card.", reason="BILLING_KEY_RAIL")
    av = billing_svc.availability(body.kind, currency=order.currency)
    if not av.available:
        db.commit()
        code = "CURRENCY_MISMATCH" if av.reason == "CURRENCY_MISMATCH" else "METHOD_UNAVAILABLE"
        raise _refuse(409 if code == "CURRENCY_MISMATCH" else 503, code, "This payment method is not available.", reason=av.reason)

    settled = _resolve_open_attempts(db, order)
    if settled == "PAID":
        db.commit()
        return JSONResponse(status_code=200, content=_paid_out(db, order))
    if settled == "IN_PROGRESS":
        db.commit()
        raise _refuse(409, "PAYMENT_IN_PROGRESS", "A payment for this order is already being processed.")
    if order.kind != "ADD_ON":
        settle_other_plan_orders(db, p.id, exclude=order.id)
        if entitlements_svc.active_engagement(db, p.id) is not None:
            cancel_unpaid(db, order, actor=p, reason="plan_already_active")
            db.commit()
            raise _refuse(409, "PLAN_ALREADY_ACTIVE", "This plan is already active on your account.")

    attempt = (db.scalar(select(func.count()).select_from(Payment).where(Payment.order_id == order.id, Payment.provider == "toss")) or 0) + 1
    if attempt > MAX_ATTEMPTS_PER_ORDER:
        db.commit()
        raise _refuse(429, "TOO_MANY_PAYMENT_ATTEMPTS", "Too many attempts for this order. Please contact the Hangyul Univ team.")
    m = billing_svc.merchant_for_kind(body.kind)
    ck = customer_key(db, p.id)
    pay = Payment(order_id=order.id, provider="toss", status="CHECKOUT", amount_minor=order.amount_minor, currency=order.currency,
                  provider_mid=m.mid, provider_order_id=f"{order.id.hex}-{attempt:02d}", attempt=attempt,
                  rail=billing_svc.RAIL_CHECKOUT, method_kind=body.kind)
    db.add(pay)
    db.flush()
    order.payment_state, order.payment_method_id = "CHECKOUT_PENDING", None
    audit(db, action="order.checkout_started", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
          detail={"attempt": attempt, "kind": body.kind, "mid": m.mid, "rail": billing_svc.RAIL_CHECKOUT, "one_time_confirmed": True})
    prod = db.get(ServiceProduct, order.product_id)
    s = get_settings()
    base = f"{s.toss_return_origin.rstrip('/')}/services/payment/return?order={order.id}&attempt={pay.id}"
    if body.return_to == "app":
        base += "&return_to=app"
    out = {
        "attempt_id": str(pay.id),
        "order_id": str(order.id),
        "rail": billing_svc.RAIL_CHECKOUT,
        "kind": body.kind,
        "sdk": billing_svc.SDK_URL,
        "client_key": m.client_key,
        "customer_key": ck,
        #: Everything `requestPayment` needs, ready to pass through. The amount is the order's, in Toss's unit.
        "request": {
            **billing_svc.checkout_request(body.kind, locale=body.locale or p.user.locale),
            "amount": {"currency": order.currency, "value": billing_svc.to_provider_amount(order.amount_minor, order.currency)},
            "orderId": pay.provider_order_id,
            "orderName": ((prod.name_en if prod else None) or "Hangyul Univ service")[:100],
            "successUrl": base + "&result=success",
            "failUrl": base + "&result=fail",
            **({"customerEmail": p.user.email[:100]} if p.user.email else {}),
            **({"customerName": p.user.full_name[:100]} if p.user.full_name else {}),
        },
        "amount_minor": order.amount_minor,
        "currency": order.currency,
        "mode": av.mode,
    }
    db.commit()
    return out


class CheckoutConfirmIn(BaseModel):
    """Exactly what Toss put on the success URL. A prompt to confirm server-side — not evidence of anything."""
    model_config = {"extra": "forbid"}
    payment_key: str = Field(min_length=1, max_length=200)
    order_id: str = Field(min_length=6, max_length=64)
    amount: str = Field(min_length=1, max_length=24)


def _attempt(db: Session, attempt_id: uuid.UUID, user_id) -> tuple[Payment, Order]:
    pay = db.scalar(select(Payment).where(Payment.id == attempt_id).with_for_update())
    if pay is None or pay.rail != billing_svc.RAIL_CHECKOUT:
        raise HTTPException(404, "Payment not found.")
    return pay, _locked_order(db, pay.order_id, user_id)


def _close_attempt(pay: Payment, status_: str, code: str) -> None:
    pay.status, pay.failure_code = status_, code[:64]


@router.post("/checkout/{attempt_id}/confirm", dependencies=[Depends(_rate_limited)])
def confirm_checkout(attempt_id: uuid.UUID, body: CheckoutConfirmIn, p: Principal = Depends(require_student),
                     db: Session = Depends(get_db)):
    """The student came back from the window with a success: confirm that payment with Toss **once**.

    Order of business: ownership → the attempt is this order's and still open → nothing else on this order (or another
    plan order) is paid or in flight → the return URL's amount equals the order's → write CHARGING durably → ask Toss to
    confirm the order's amount with this attempt's idempotency key → believe only a DONE for exactly the stored amount
    and currency. A reload, a second tab or a replayed URL lands on the same attempt and converges on one payment.
    """
    if get_settings().payment_provider != "toss":
        raise _refuse(409, "PAYMENT_UNAVAILABLE", "Payment is not available on this server.")
    lock_purchases(db, p.id)
    pay, order = _attempt(db, attempt_id, p.id)
    if body.order_id != pay.provider_order_id:
        audit(db, action="order.checkout_mismatch", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": pay.attempt, "reason": "order_id"})
        db.commit()
        raise _refuse(409, "PAYMENT_FAILED", "This payment does not belong to this order.")
    if pay.status == "PAID" or order.status == OrderStatus.PAID:
        if pay.status == "CHECKOUT":
            # Another attempt already paid this order. This one is never confirmed, so Toss lets it lapse uncharged.
            _close_attempt(pay, "CANCELLED", "SUPERSEDED")
        db.commit()
        return _paid_out(db, order)
    if pay.status == "REVIEW" or _under_review(db, order):
        raise _refuse(409, "PAYMENT_UNDER_REVIEW", "The Hangyul Univ team is checking an earlier payment.")
    if pay.status == "CHARGING":
        # A confirm for this attempt was already sent (double click, second tab, reload, a process that died mid-call).
        outcome = _resolve_open_attempts(db, order)
        db.commit()
        if outcome == "PAID" or order.status == OrderStatus.PAID:
            return _paid_out(db, order)
        if pay.status == "CHARGING" or outcome == "IN_PROGRESS":
            return JSONResponse(status_code=202, content={**_order_out(db, order), "code": "PAYMENT_PENDING_CONFIRMATION"})
        raise _refuse(402, billing_svc.checkout_failure_category(pay.failure_code), "The payment was not approved.")
    if pay.status != "CHECKOUT" or order.status != OrderStatus.PENDING:
        raise _refuse(409, "ORDER_NOT_PAYABLE", "This payment can no longer be completed. Please start again.")

    settled = _resolve_open_attempts(db, order)
    if settled == "PAID":
        _close_attempt(pay, "CANCELLED", "SUPERSEDED")
        db.commit()
        return _paid_out(db, order)
    if settled == "IN_PROGRESS":
        db.commit()
        raise _refuse(409, "PAYMENT_IN_PROGRESS", "A payment for this order is already being processed.")
    if order.kind != "ADD_ON":
        settle_other_plan_orders(db, p.id, exclude=order.id)
        if entitlements_svc.active_engagement(db, p.id) is not None:
            _close_attempt(pay, "CANCELLED", "PLAN_ALREADY_ACTIVE")
            cancel_unpaid(db, order, actor=p, reason="plan_already_active")
            db.commit()
            raise _refuse(409, "PLAN_ALREADY_ACTIVE", "This plan is already active on your account.")
    if (not billing_svc.amount_matches(body.amount, order.amount_minor, order.currency)
            or pay.amount_minor != order.amount_minor or pay.currency != order.currency):
        # The URL was edited, or the order changed under the window. Nothing is confirmed: the authentication lapses.
        _close_attempt(pay, "FAILED", "AMOUNT_MISMATCH")
        settle_initial_state(db, order)
        audit(db, action="order.amount_mismatch", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"expected_minor": order.amount_minor, "expected_currency": order.currency,
                      "returned_amount": body.amount[:24], "attempt": pay.attempt, "rail": billing_svc.RAIL_CHECKOUT})
        db.commit()
        raise _refuse(409, "AMOUNT_MISMATCH", "The amount could not be verified. You have not been charged.")
    kind = pay.method_kind or billing_svc.FOREIGN_CARD
    av = billing_svc.availability(kind, currency=order.currency)
    if not av.available or billing_svc.merchant_for_kind(kind).mid != pay.provider_mid:
        _close_attempt(pay, "FAILED", av.reason or "MERCHANT_CHANGED")
        settle_initial_state(db, order)
        db.commit()
        raise _refuse(503, "PROVIDER_UNAVAILABLE", "This payment method is not available.", reason=av.reason)

    pay.status, pay.provider_ref = "CHARGING", body.payment_key
    order.payment_state = "CHARGING"
    audit(db, action="order.confirm_started", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
          detail={"attempt": pay.attempt, "kind": kind, "mid": pay.provider_mid, "rail": billing_svc.RAIL_CHECKOUT})
    pay_id, order_db_id = pay.id, order.id
    args = {"payment_key": body.payment_key, "provider_order_id": pay.provider_order_id, "amount_minor": order.amount_minor,
            "currency": order.currency, "idempotency_key": _confirm_key(pay)}
    mid = pay.provider_mid
    # Durable **before** the network call: a process that dies mid-confirm leaves CHARGING, which the next request, the
    # receipt poll, the webhook or the sweep settles by asking Toss — never by confirming blind or reporting a failure.
    db.commit()

    failure: ProviderError | None = None
    charge: billing_svc.Charge | None = None
    try:
        charge = billing_svc.client_for_mid(mid).confirm(**args)
    except NotConfigured:
        failure = ProviderError("NOT_AVAILABLE_PAYMENT", "This payment method is not available.")
    except ProviderError as exc:
        failure = exc

    order = _locked_order(db, order_db_id, p.id)
    pay = db.scalar(select(Payment).where(Payment.id == pay_id).with_for_update())
    if order.status == OrderStatus.PAID:  # a concurrent request or the reconciler already finished it
        db.commit()
        return _paid_out(db, order)
    if pay.status != "CHARGING":  # the reconciler settled this attempt while the call was out
        db.commit()
        raise _refuse(402, billing_svc.checkout_failure_category(pay.failure_code), "The payment was not approved.")

    if failure is not None:
        if billing_svc.indeterminate(failure):
            # Unknown whether money moved (timeout, 5xx, still processing). Nothing is marked failed; a second charge is
            # blocked until Toss has been asked.
            audit(db, action="order.charge_unconfirmed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
                  detail={"attempt": pay.attempt, "rail": billing_svc.RAIL_CHECKOUT, "code": failure.code,
                          "http_status": getattr(failure, "http_status", None)})
            db.commit()
            return JSONResponse(status_code=202, content={**_order_out(db, order), "code": "PAYMENT_PENDING_CONFIRMATION"})
        _close_attempt(pay, "FAILED", failure.code)
        order.payment_state = "FAILED"  # the order stays PENDING: the student may pay again
        audit(db, action="order.charge_failed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": pay.attempt, "rail": billing_svc.RAIL_CHECKOUT, "code": failure.code, "mid": mid,
                      "provider_message": (failure.message or "")[:300], "http_status": getattr(failure, "http_status", None)})
        if failure.code in billing_svc.CAPABILITY_CODES:
            monitoring.record("PAYMENT_ERROR", "payments.checkout", f"one-time confirm refused on {mid}: {failure.code}",
                              detail={"mid": mid, "provider_code": failure.code, "http_status": getattr(failure, "http_status", None)})
        db.commit()
        raise _refuse(402, billing_svc.checkout_failure_category(failure.code), "The payment was not approved.")

    outcome = _settle_attempt(db, order, pay, charge)
    if outcome == "IN_PROGRESS":
        audit(db, action="order.charge_unconfirmed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": pay.attempt, "rail": billing_svc.RAIL_CHECKOUT, "provider_status": charge.status})
        db.commit()
        return JSONResponse(status_code=202, content={**_order_out(db, order), "code": "PAYMENT_PENDING_CONFIRMATION"})
    if outcome == "FAILED":
        order.payment_state = "FAILED"
        audit(db, action="order.charge_failed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": pay.attempt, "rail": billing_svc.RAIL_CHECKOUT, "code": pay.failure_code})
        db.commit()
        raise _refuse(402, billing_svc.checkout_failure_category(pay.failure_code), "The payment was not approved.")
    if outcome == "REVIEW":
        db.commit()
        raise _refuse(409, "PAYMENT_UNDER_REVIEW", "The payment could not be verified. The Hangyul Univ team has been notified.")
    db.commit()
    return {**_order_out(db, order), "already_paid": False}


class CheckoutFailIn(BaseModel):
    """What Toss put on the fail URL. Kept for the team's log; the student is shown a category, never this."""
    model_config = {"extra": "forbid"}
    code: str | None = Field(default=None, max_length=64)
    message: str | None = Field(default=None, max_length=500)


@router.post("/checkout/{attempt_id}/fail")
def fail_checkout(attempt_id: uuid.UUID, body: CheckoutFailIn, p: Principal = Depends(require_student),
                  db: Session = Depends(get_db)):
    """The window was closed or reported a failure. Nothing was confirmed, so nothing was charged on this attempt.

    Only an attempt that was never confirmed is closed. One that is CHARGING or PAID is left exactly as it is — a fail
    URL replayed after a success cannot undo it — and the answer then says so.
    """
    pay, order = _attempt(db, attempt_id, p.id)
    category = billing_svc.checkout_failure_category(body.code)
    if pay.status == "CHECKOUT":
        _close_attempt(pay, "CANCELLED" if category == "PAYMENT_CANCELLED" else "FAILED", body.code or "UNKNOWN")
        open_left = db.scalar(select(func.count()).select_from(Payment).where(
            Payment.order_id == order.id, Payment.status.in_(("CHECKOUT", "CHARGING")), Payment.id != pay.id)) or 0
        if order.status == OrderStatus.PENDING and order.payment_state == "CHECKOUT_PENDING" and not open_left:
            settle_initial_state(db, order)
        audit(db, action="order.checkout_failed", entity_type="order", entity_id=order.id, actor=p, subject_user_id=p.id,
              detail={"attempt": pay.attempt, "rail": billing_svc.RAIL_CHECKOUT, "provider_code": (body.code or "")[:64],
                      "provider_message": (body.message or "")[:300], "category": category})
    db.commit()
    return {"code": category, "attempt_status": pay.status, "order": _order_out(db, order)}


@router.get("/orders/{order_id}")
def my_order(order_id: uuid.UUID, p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """One order, after asking Toss about any attempt whose outcome is unknown. The receipt screen polls this."""
    billing_svc.internal_tester_scope(p.user.email)
    order = _locked_order(db, order_id, p.id)
    if order.status == OrderStatus.PENDING and order.payment_state == "CHARGING":
        _resolve_open_attempts(db, order)
    db.commit()
    return _order_out(db, order)


def reconcile_user_orders(db: Session, user_id) -> bool:
    """Payment recovery: settle a student's orders that are still CHARGING. Never raises."""
    if get_settings().payment_provider != "toss":
        return False
    ids = db.scalars(select(Order.id).where(Order.user_id == user_id, Order.status == OrderStatus.PENDING,
                                            Order.payment_state == "CHARGING")).all()
    return _reconcile(db, ids)


def reconcile_all(db: Session, *, limit: int = 200) -> int:
    """The worker's sweep: every order left CHARGING for longer than a charge can take. Returns how many it settled."""
    cutoff = utcnow() - timedelta(seconds=IN_FLIGHT_SECONDS)
    ids = db.scalars(select(Order.id).where(Order.status == OrderStatus.PENDING, Order.payment_state == "CHARGING",
                                            Order.updated_at <= cutoff).limit(limit)).all()
    before = len(ids)
    _reconcile(db, ids)
    left = db.scalar(select(func.count()).select_from(Order).where(Order.id.in_(ids), Order.payment_state == "CHARGING")) if ids else 0
    return before - (left or 0)


def _reconcile(db: Session, order_ids) -> bool:
    changed = False
    for oid in order_ids:
        try:
            order = db.scalar(select(Order).where(Order.id == oid).with_for_update())
            if order is None or order.status != OrderStatus.PENDING or order.payment_state != "CHARGING":
                db.commit()
                continue
            outcome = _resolve_open_attempts(db, order)
            db.commit()
            changed = changed or outcome == "PAID"
        except Exception as exc:  # noqa: BLE001 - recovery is a convenience; it must never take a page down
            db.rollback()
            log.warning("order reconciliation skipped for %s: %s", oid, type(exc).__name__)
    return changed


# ============================================================================================ refunds

class RefundIn(BaseModel):
    """What a refund needs, and what it deliberately does not compute.

    ``amount_minor`` is **required**. There is no default and no pro-rata rule: Hangyul has no approved
    refund schedule, and a server that invents one would be making a legal decision in a request handler.
    A person decides the amount; this records and executes it against the payment the billing charge made.
    """
    model_config = {"extra": "forbid"}
    amount_minor: int = Field(ge=1)
    reason: str = Field(min_length=3, max_length=200)


def _apply_refund(db: Session, order: Order, pay: Payment, *, total_refunded: int, reason: str, actor, provider_ref: str | None) -> bool:
    """Record that ``total_refunded`` of this order has gone back. Returns whether the order is now fully refunded."""
    now = utcnow()
    pay.refunded_amount_minor, pay.refunded_at = total_refunded, now
    pay.refund_ref = provider_ref or pay.refund_ref
    order.refund_amount_minor, order.refund_reason, order.refunded_at = total_refunded, reason[:200], now
    full = total_refunded >= order.amount_minor
    if full:
        # A fully refunded order is no longer a purchase, so what it bought stops being active. A partial
        # refund does not: the student keeps the service they are still paying for.
        order.status, order.payment_state = OrderStatus.REFUNDED, "REFUNDED"
        for eng in db.scalars(select(ServiceEngagement).where(ServiceEngagement.order_id == order.id)):
            eng.status = "REFUNDED"
        if order.kind == "ADD_ON":
            for row in db.scalars(select(ServiceAddOn).where(ServiceAddOn.order_id == order.id)):
                row.status = AddOnStatus.CANCELLED
    else:
        order.payment_state = "PARTIALLY_REFUNDED"
    audit(db, action="order.refunded", entity_type="order", entity_id=order.id, actor=actor, subject_user_id=order.user_id,
          detail={"total_refunded_minor": total_refunded, "full": full, "provider_ref": provider_ref, "reason": reason[:200]})
    return full


def _sync_refund(db: Session, order: Order, pay: Payment, charge: billing_svc.Charge, *, reason: str) -> bool:
    """The provider says some or all of this payment was cancelled (a webhook, or a refund made in Toss's console)."""
    if charge.balance_minor is None:
        return False
    total = max(0, order.amount_minor - charge.balance_minor)
    if total <= (order.refund_amount_minor or 0):
        return False
    pay.raw = charge.raw or pay.raw
    _apply_refund(db, order, pay, total_refunded=total, reason=reason, actor=None, provider_ref=charge.payment_key)
    return True


def _refund(db: Session, order: Order, body: RefundIn, actor) -> dict:
    if order.status != OrderStatus.PAID:
        raise HTTPException(409, "Only a paid order can be refunded.")
    pay = db.scalar(select(Payment).where(Payment.order_id == order.id, Payment.status == "PAID").order_by(Payment.created_at.desc()))
    if pay is None or not pay.provider_ref:
        raise HTTPException(409, "This order has no provider payment to refund.")
    already = pay.refunded_amount_minor or 0
    remaining = order.amount_minor - already
    if body.amount_minor > remaining:
        raise HTTPException(409, detail={"code": "AMOUNT_EXCEEDS_REMAINING", "remaining_minor": remaining})
    provider_ref = pay.provider_ref
    if pay.provider == "toss":
        # The key identifies *this* refund: order + how much has already gone back + how much now. A retry
        # is a no-op at Toss; a genuine second partial refund is not swallowed as a duplicate of the first.
        key = f"hg-refund-{order.id}-{already}-{body.amount_minor}"
        full_now = already == 0 and body.amount_minor == order.amount_minor
        try:
            result = billing_svc.client_for_mid(pay.provider_mid).cancel(
                payment_key=pay.provider_ref, reason=body.reason, amount_minor=None if full_now else body.amount_minor,
                currency=order.currency, idempotency_key=key)
        except NotConfigured as exc:
            raise HTTPException(503, str(exc)) from None
        except ProviderError as exc:
            audit(db, action="order.refund_failed", entity_type="order", entity_id=order.id, actor=actor,
                  subject_user_id=order.user_id, detail={"code": exc.code, "amount_minor": body.amount_minor})
            db.commit()
            raise HTTPException(402, detail={"code": exc.code, "message": exc.message}) from None
        pay.raw = result.raw or pay.raw
        provider_ref = result.payment_key or provider_ref
    elif get_settings().is_production:
        raise HTTPException(409, "This order was not paid through the payment provider.")
    full = _apply_refund(db, order, pay, total_refunded=already + body.amount_minor, reason=body.reason, actor=actor,
                         provider_ref=provider_ref)
    track(db, "service_refunded", user_id=order.user_id, properties={"full": full, "amount_minor": body.amount_minor})
    db.commit()
    out = _order_out(db, order)
    out["refunded_amount_minor"] = order.refund_amount_minor
    out["fully_refunded"] = full
    return out


@router.post("/orders/{order_id}/refund")
def refund_own_order(order_id: uuid.UUID, body: RefundIn, p: Principal = Depends(require_student), db: Session = Depends(get_db)):
    """A student refunding their own order. **Closed by default** (``HG_STUDENT_SELF_REFUND_ENABLED``).

    There is no approved refund schedule, so how much a student is owed is decided by a person at Hangyul
    and executed from Operations (`POST /agency/orders/{id}/refund`). A route that lets a student name their
    own refund amount is a refund policy of "anything, any time", which nobody approved.
    """
    if not get_settings().student_self_refund_enabled:
        raise _refuse(403, "REFUND_BY_TEAM", "Refunds are arranged with the Hangyul Univ team.")
    return _refund(db, _locked_order(db, order_id, p.id), body, p)


@ops_router.post("/orders/{order_id}/refund")
def refund_order_by_staff(order_id: uuid.UUID, body: RefundIn, p: Principal = Depends(require_agency_or_hangyul),
                          db: Session = Depends(get_db)):
    """Operations executes a refund a person has decided — in whole or in part — through Toss's cancel API."""
    from app.api.v1.agency import _student_scope

    order = _locked_order(db, order_id)
    in_scope = db.scalar(select(func.count()).select_from(User).where(User.id == order.user_id, User.id.in_(_student_scope(p))))
    if not in_scope:
        raise HTTPException(404, "Order not found.")
    return _refund(db, order, body, p)


# ============================================================================================ webhook

@webhook_router.post("/webhooks/toss")
async def toss_webhook(request: Request):
    """Toss's payment and billing webhooks.

    Nothing in the body is believed. A delivery is deduplicated, its signature is checked when Toss sends
    one, and then it is used only as a reason to **ask Toss** — with the merchant's secret key — what the
    state of that payment is. A forged delivery can therefore cause, at most, a lookup.
    """
    raw = await request.body()
    if len(raw) > 64 * 1024:
        raise HTTPException(413, "Payload too large.")
    headers = {k.lower(): v for k, v in request.headers.items()}
    return await run_in_threadpool(_handle_webhook, raw, headers)


def _handle_webhook(raw: bytes, headers: dict) -> dict:
    sig = billing_svc.verify_webhook_signature(
        body=raw, signature_header=headers.get("tosspayments-webhook-signature"),
        transmission_time=headers.get("tosspayments-webhook-transmission-time"))
    if sig is False:
        raise HTTPException(401, "Invalid signature.")
    try:
        event = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid payload.") from None
    if not isinstance(event, dict):
        raise HTTPException(400, "Invalid payload.")
    event_type = str(event.get("eventType") or ("DEPOSIT_CALLBACK" if "transactionKey" in event else "UNKNOWN"))[:48]
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    dedupe = hashlib.sha256(raw).hexdigest()
    with SessionLocal() as db:
        if db.scalar(select(PaymentWebhookEvent.id).where(PaymentWebhookEvent.dedupe_key == dedupe)) is not None:
            return {"ok": True, "duplicate": True}
        provider_order_id = (str(data.get("orderId"))[:64] if data.get("orderId") else None)
        try:
            if event_type in ("PAYMENT_STATUS_CHANGED", "CANCEL_STATUS_CHANGED"):
                outcome = _webhook_payment(db, provider_order_id)
            elif event_type == "BILLING_DELETED":
                outcome = _webhook_billing_deleted(db, data.get("billingKey"))
            else:
                outcome = "IGNORED"
        except Exception as exc:  # noqa: BLE001 - answer 5xx so Toss retries; record nothing half-done
            db.rollback()
            log.warning("payment webhook %s failed: %s", event_type, type(exc).__name__)
            raise HTTPException(503, "Try again.") from None
        if outcome == "IGNORED" and sig is None:
            # Anyone can post here. A delivery Toss did not sign and that names nothing this server acts on is
            # acknowledged and forgotten, so strangers cannot fill the table.
            return {"ok": True, "duplicate": False}
        try:
            db.add(PaymentWebhookEvent(dedupe_key=dedupe, event_type=event_type, provider_order_id=provider_order_id,
                                       outcome=outcome, signature_valid=sig))
            db.commit()
        except IntegrityError:  # the same delivery, concurrently
            db.rollback()
            return {"ok": True, "duplicate": True}
    return {"ok": True, "duplicate": False}


def _webhook_payment(db: Session, provider_order_id: str | None) -> str:
    if not provider_order_id:
        return "IGNORED"
    pay = db.scalar(select(Payment).where(Payment.provider == "toss", Payment.provider_order_id == provider_order_id))
    if pay is None and not _OWN_ORDER_ID.fullmatch(provider_order_id):
        return "IGNORED"  # not an order id this server could have issued: noise, not an alarm
    if pay is None:
        # Toss says a payment exists that this server never started. That is exactly the thing to be told about.
        monitoring.record("PAYMENT_ERROR", "payments.webhook", "webhook for a payment this server did not create",
                          detail={"provider_order_id": provider_order_id})
        return "UNKNOWN_PAYMENT"
    order = db.scalar(select(Order).where(Order.id == pay.order_id).with_for_update())
    try:
        charge = billing_svc.client_for_mid(pay.provider_mid).lookup_order(provider_order_id=provider_order_id)
    except (ProviderError, NotConfigured):
        raise RuntimeError("provider lookup failed") from None
    if charge is None:
        return "NO_CHANGE"
    if charge.paid and order.status == OrderStatus.PENDING:
        if not _matches(order, pay, charge):
            _mismatch(db, order, pay, charge)
            return "AMOUNT_MISMATCH"
        _finish_paid(db, order, pay, charge)
        return "APPLIED"
    if charge.paid and order.status == OrderStatus.CANCELLED:
        monitoring.record("PAYMENT_ERROR", "payments.webhook", "provider reports a payment on a cancelled order",
                          detail={"order_id": str(order.id), "provider_order_id": provider_order_id})
        return "PAID_BUT_CANCELLED"
    if charge.status in ("CANCELED", "PARTIAL_CANCELED") and order.status == OrderStatus.PAID and pay.status == "PAID":
        return "APPLIED" if _sync_refund(db, order, pay, charge, reason="Cancelled at the provider") else "NO_CHANGE"
    return "NO_CHANGE"


def _webhook_billing_deleted(db: Session, billing_key) -> str:
    if not isinstance(billing_key, str) or not billing_key:
        return "IGNORED"
    try:
        fp = billing_svc.fingerprint(billing_key)
    except crypto.EncryptionNotConfigured:
        return "IGNORED"
    m = db.scalar(select(StudentPaymentMethod).where(StudentPaymentMethod.billing_key_fingerprint == fp,
                                                     StudentPaymentMethod.status == "ACTIVE").with_for_update())
    if m is None:
        return "NO_CHANGE"
    # The key is already gone at Toss; only the local row is left to close.
    m.status, m.revoked_at, m.is_default = "REVOKED", utcnow(), False
    m.billing_key_ciphertext, m.billing_key_version, m.billing_key_fingerprint, m.reusable = None, None, None, False
    audit(db, action="payment_method.revoked", entity_type="payment_method", entity_id=m.id, actor=None,
          subject_user_id=m.user_id, detail={"remote": "deleted_at_provider", "reason": "provider_webhook", "kind": m.kind})
    return "APPLIED"
