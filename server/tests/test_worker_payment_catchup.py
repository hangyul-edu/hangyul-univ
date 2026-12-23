"""The worker started after weeks of not running: payment reconciliation catches up without moving money.

`python -m app.worker` reconciles payments only inside its `daily` job (`app/jobs/daily.py` → `billing.reconcile_all`).
That sweep may only *ask* Toss what happened (`GET /v1/payments/orders/{orderId}`) and record the answer. A stale
attempt must never be charged, confirmed, cancelled or have its billing key revoked by a catch-up run, and running the
job again — the same window, a forced re-run, a second replica — must find nothing left to do.
"""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.api.v1 import billing as billing_api
from app.core.db import SessionLocal
from app.models import Order, Payment, ServiceEngagement
from app.models.enums import OrderStatus
from app.services.payments import ProviderError
from tests.test_v33_billing import _order, _pay, _register, _uid, toss  # noqa: F401 - `toss` is a fixture
from tests.v22_helpers import register_student

WEEKS_AGO = timedelta(days=21)


def _age(order_id: str, *, by: timedelta = WEEKS_AGO) -> None:
    """Make an order and its attempts look as if they were left CHARGING weeks ago."""
    with SessionLocal() as s:
        o = s.get(Order, uuid.UUID(order_id))
        for p in s.scalars(select(Payment).where(Payment.order_id == o.id)):
            p.created_at = p.created_at - by
        o.updated_at = o.updated_at - by
        s.commit()


def _stale_checkout_attempt(order_id: str, *, poid: str) -> None:
    """An international-card window attempt that authenticated weeks ago and whose confirm outcome was never learned."""
    with SessionLocal() as s:
        o = s.get(Order, uuid.UUID(order_id))
        o.payment_state = "CHARGING"
        s.add(Payment(order_id=o.id, provider="toss", provider_ref=f"pk_{poid}", status="CHARGING", amount_minor=o.amount_minor,
                      currency=o.currency, provider_mid="hgforeignusd", provider_order_id=poid, attempt=1, rail="CHECKOUT",
                      method_kind="FOREIGN_CARD"))
        s.commit()
    _age(order_id)


def _state(order_id: str) -> tuple[str, str, list[str]]:
    with SessionLocal() as s:
        o = s.get(Order, uuid.UUID(order_id))
        pays = s.scalars(select(Payment).where(Payment.order_id == o.id).order_by(Payment.created_at)).all()
        return o.status.value, o.payment_state, [p.status for p in pays]


def _engagements(user_id) -> int:
    with SessionLocal() as s:
        return len(s.scalars(select(ServiceEngagement).where(ServiceEngagement.user_id == user_id)).all())


@pytest.fixture
def daily_payments_only(monkeypatch):
    """The real `daily` worker job with its non-payment steps stubbed (they rebuild every student's tasks, which other
    tests in this shared database read). The payment step — `billing.reconcile_all` — is the real one."""
    from app.jobs import daily

    for name in ("run_freshness_scan", "rollup", "sla_sweep", "record_outcomes"):
        monkeypatch.setattr(daily, name, lambda db: 0)
    monkeypatch.setattr(daily, "generate_for_student", lambda db, uid: 0)


def test_catch_up_run_only_reads_from_toss_and_never_double_processes(client, toss, daily_payments_only):  # noqa: F811
    from app.worker import JOBS, run_job

    # A · a billing-key charge whose response was lost, and which Toss DID take.
    a = register_student(client)
    oa = _order(client, a["h"])
    _register(client, a["h"], order_id=oa["order_id"])
    toss.charge_error, toss.record_on_error = ProviderError("NETWORK", "timeout"), True
    assert _pay(client, a["h"], oa).status_code == 202
    # B · a billing-key charge whose response was lost, and of which Toss has no record.
    toss.record_on_error = False
    b = register_student(client)
    ob = _order(client, b["h"])
    _register(client, b["h"], order_id=ob["order_id"])
    assert _pay(client, b["h"], ob).status_code == 202
    toss.charge_error = None
    # C · a window attempt Toss still reports as authenticated-but-unapproved (IN_PROGRESS), long past its validity.
    c = register_student(client)
    oc = _order(client, c["h"], kind="FOREIGN_CARD")
    poid_c = f"hg-stale-{uuid.uuid4().hex[:12]}"
    _stale_checkout_attempt(oc["order_id"], poid=poid_c)
    toss.payments[poid_c] = toss.charge_of(provider_order_id=poid_c, amount_minor=oc["amount_minor"], currency=oc["currency"],
                                           status="IN_PROGRESS", mid="hgforeignusd")
    # D · a window attempt Toss approved weeks ago (the browser never came back to say so).
    d = register_student(client)
    od = _order(client, d["h"], kind="FOREIGN_CARD")
    poid_d = f"hg-stale-{uuid.uuid4().hex[:12]}"
    _stale_checkout_attempt(od["order_id"], poid=poid_d)
    toss.payments[poid_d] = toss.charge_of(provider_order_id=poid_d, amount_minor=od["amount_minor"], currency=od["currency"],
                                           status="DONE", mid="hgforeignusd")
    for o in (oa, ob):
        _age(o["order_id"])
    assert all(_state(o["order_id"])[1] == "CHARGING" for o in (oa, ob, oc, od))
    writes_before = (len(toss.charges), len(toss.confirms), len(toss.cancels), len(toss.revocations), len(toss.issues))

    # The worker comes back: one pass of the daily job for a window it has never run.
    window = datetime(2099, 1, 1, 3, tzinfo=UTC) + timedelta(days=uuid.uuid4().int % 10000)
    assert run_job(JOBS["daily"], now=window) == "SUCCEEDED"

    # Toss was only asked; nothing was charged, confirmed, cancelled, revoked or registered.
    assert (len(toss.charges), len(toss.confirms), len(toss.cancels), len(toss.revocations), len(toss.issues)) == writes_before
    assert {poid_c, poid_d} <= set(toss.lookups)
    assert _state(oa["order_id"])[:2] == ("PAID", "PAID") and _engagements(_uid_of(a)) == 1
    assert _state(ob["order_id"]) == ("PENDING", "FAILED", ["FAILED"])
    st, ps, pays = _state(oc["order_id"])
    assert (st, ps, pays) == ("PENDING", "FAILED", ["FAILED"])
    assert _state(od["order_id"])[:2] == ("PAID", "PAID") and _engagements(_uid_of(d)) == 1

    # Running again — the same window, a forced re-run (`--job daily`), the next window — finds nothing to settle.
    lookups = len(toss.lookups)
    assert run_job(JOBS["daily"], now=window) == "SKIPPED_DONE"
    assert run_job(JOBS["daily"], now=window, force=True) == "SUCCEEDED"
    assert run_job(JOBS["daily"], now=window + timedelta(days=1)) == "SUCCEEDED"
    mine = {poid_c, poid_d}
    assert not [x for x in toss.lookups[lookups:] if x in mine]  # settled attempts are never asked about again
    assert (len(toss.charges), len(toss.confirms), len(toss.cancels), len(toss.revocations), len(toss.issues)) == writes_before
    assert _engagements(_uid_of(a)) == 1 and _engagements(_uid_of(d)) == 1
    assert _state(oa["order_id"])[2].count("PAID") == 1 and _state(od["order_id"])[2].count("PAID") == 1


def _uid_of(reg: dict):
    with SessionLocal() as s:
        return _uid(s, reg["email"])


def test_the_sweep_never_looks_up_an_order_that_is_not_charging(client, toss, db):  # noqa: F811
    """`reconcile_all` touches PENDING+CHARGING orders only, and a paid order is never looked up again."""
    s = register_student(client)
    o = _order(client, s["h"])
    _register(client, s["h"], order_id=o["order_id"])
    assert _pay(client, s["h"], o).status_code == 200
    _age(o["order_id"])
    before = len(toss.lookups)
    billing_api.reconcile_all(db)
    assert len(toss.lookups) == before and len(toss.charges) == 1
    assert db.get(Order, uuid.UUID(o["order_id"])).status == OrderStatus.PAID


def test_the_status_lookups_are_read_only_requests(monkeypatch):
    """`BillingClient.lookup_order` / `lookup_payment` — what the sweep, the webhook and the receipt poll use to learn
    the authoritative status — are plain GETs: no body, no Idempotency-Key, nothing Toss could act on."""
    import httpx

    from app.services import billing as billing_svc

    sent = []

    def fake_request(method, url, *, headers=None, json=None, timeout=None):
        sent.append((method, url, json, "Idempotency-Key" in (headers or {})))
        return httpx.Response(404, json={"code": "NOT_FOUND_PAYMENT"})

    monkeypatch.setattr(billing_svc.httpx, "request", fake_request)
    m = billing_svc.Merchant(key="domestic", mid="bill_talko18s0", client_key="test_" + "ck_x", secret_key="test_" + "sk_x",
                             security_key=None, currency="KRW")
    c = billing_svc.BillingClient(m, api_base="https://toss.invalid")
    assert c.lookup_order(provider_order_id="hg-o-1") is None
    assert c.lookup_payment(payment_key="pk-1") is None
    assert [(s[0], s[1].split("toss.invalid")[1], s[2], s[3]) for s in sent] == [
        ("GET", "/v1/payments/orders/hg-o-1", None, False), ("GET", "/v1/payments/pk-1", None, False)]
