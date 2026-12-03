"""Owner-reported SMS failure (2026-12-03): a provider refusal or a later undelivered status must reach the customer
as a normalised reason with a support reference — never Twilio's text — and never as a code that "was sent".

Providers are replaced by deterministic doubles; no real message is sent."""
import uuid

import pytest

from app.core.config import get_settings
from app.models import OpsEvent, VerificationChallenge
from app.services import sms, verification
from tests.v22_helpers import API, signup_session


def _phone() -> str:
    return f"0912{int(uuid.uuid4().hex[:6], 16) % 10**6:06d}"


def _send(client, sess, channel="SMS", target=None, country="VN"):
    target = target or (_phone() if channel == "SMS" else f"dl-{uuid.uuid4().hex[:8]}@example.com")
    return client.post(f"{API}/auth/verification/send", headers=sess,
                       json={"channel": channel, "target": target, "phone_country": country, "purpose": "SIGNUP", "locale": "ko"})


@pytest.mark.parametrize("code,reason,retryable", [
    ("21211", "RECIPIENT_INVALID", False),
    ("21614", "RECIPIENT_INVALID", False),
    ("21408", "REGION_UNSUPPORTED", False),
    ("21612", "REGION_UNSUPPORTED", False),
    ("21610", "RECIPIENT_REJECTED", False),
    ("20429", "UNREACHABLE", True),
    ("20003", "SERVICE_CONFIG", True),
    ("29999", "SERVICE_CONFIG", True),
])
def test_immediate_twilio_refusal_is_normalised(client, db, monkeypatch, code, reason, retryable):
    def refuse(**_):
        raise sms.SmsError(f"SMS_PROVIDER_{code}", "Permission to send an SMS has not been enabled for the region indicated by the 'To' number")
    monkeypatch.setattr(sms, "send_sms", refuse)
    r = _send(client, signup_session(client))
    assert r.status_code == 502
    d = r.json()["detail"]
    assert d["code"] == "DELIVERY_FAILED" and d["channel"] == "SMS" and d["reason"] == reason
    assert d["retryable"] is retryable
    assert d["support_reference"].startswith("HG-") and len(d["support_reference"]) == 9
    # the provider's own words and number never reach the customer
    assert "Permission" not in r.text and code not in r.text and "twilio" not in r.text.lower()
    # staff can find the event by the reference, with the provider code and a masked destination
    ev = db.query(OpsEvent).filter(OpsEvent.kind == "DELIVERY_FAILED").order_by(OpsEvent.created_at.desc()).first()
    assert ev.detail["support_reference"] == d["support_reference"]
    assert ev.detail["provider_error_code"] == f"SMS_PROVIDER_{code}" and ev.detail["destination_country"] == "VN"
    assert "•" in ev.detail["destination"]


def test_failed_send_starts_no_cooldown_and_no_usable_code(client, db, monkeypatch):
    sess = signup_session(client)
    phone = _phone()
    monkeypatch.setattr(sms, "send_sms", lambda **_: (_ for _ in ()).throw(sms.SmsError("SMS_UNREACHABLE")))
    r = _send(client, sess, target=phone)
    assert r.status_code == 502 and r.json()["detail"]["reason"] == "UNREACHABLE" and r.json()["detail"]["retry_after"] == 30
    monkeypatch.undo()
    again = _send(client, sess, target=phone)  # immediately: a failed send imposes no resend cooldown
    assert again.status_code == 200, again.text


def test_send_response_carries_server_timers(client):
    r = _send(client, signup_session(client), channel="EMAIL")
    assert r.status_code == 200
    b = r.json()
    s = get_settings()
    assert b["state"] == "sent" and b["verified"] is False
    assert b["expires_in"] == s.otp_ttl_seconds and b["resend_in"] == s.otp_resend_cooldown_seconds
    assert b["expires_at"].endswith("Z") and b["resend_available_at"].endswith("Z")


def test_async_undelivered_is_reported_by_lookup(client, db, monkeypatch):
    """No status callback reached the host: the status read asks Twilio and reports the failure."""
    sid = f"SM{uuid.uuid4().hex}"
    monkeypatch.setattr(sms, "send_sms", lambda **_: sms.SendResult("twilio", sid, "QUEUED"))
    monkeypatch.setattr(verification, "POLL_INTERVAL", 0)
    sess = signup_session(client)
    r = _send(client, sess)
    assert r.status_code == 200 and r.json()["state"] == "sent"
    cid = r.json()["challenge_id"]
    monkeypatch.setattr(sms, "fetch_status", lambda _sid: ("UNDELIVERED", "30003"))
    st = client.get(f"{API}/auth/verification/{cid}/status", headers=sess)
    assert st.status_code == 200, st.text
    b = st.json()
    assert b["state"] == "failed" and b["reason"] == "RECIPIENT_UNREACHABLE" and b["retryable"] is True
    assert b["resend_in"] == 0 and b["support_reference"].startswith("HG-") and "30003" not in st.text
    ch = db.get(VerificationChallenge, uuid.UUID(cid))
    db.refresh(ch)
    assert ch.delivery_status == "UNDELIVERED" and ch.delivery_error_code == "30003"


def test_status_callback_updates_and_never_moves_backwards(client, db, monkeypatch):
    sid = f"SM{uuid.uuid4().hex}"
    monkeypatch.setattr(sms, "send_sms", lambda **_: sms.SendResult("twilio", sid, "QUEUED"))
    monkeypatch.setattr(sms, "validate_callback", lambda *a, **k: True)
    sess = signup_session(client)
    cid = _send(client, sess).json()["challenge_id"]
    for st, code in (("undelivered", "30008"), ("sent", None)):
        data = {"MessageSid": sid, "MessageStatus": st}
        if code:
            data["ErrorCode"] = code
        assert client.post(f"{API}/auth/webhooks/twilio/status", data=data, headers={"X-Twilio-Signature": "x"}).status_code == 204
    b = client.get(f"{API}/auth/verification/{cid}/status", headers=sess).json()
    assert b["state"] == "failed" and b["reason"] == "CARRIER_FAILED"


def test_unsigned_callback_is_refused(client):
    r = client.post(f"{API}/auth/webhooks/twilio/status", data={"MessageSid": "SMx", "MessageStatus": "delivered"})
    assert r.status_code == 403


def test_status_is_private_to_the_issuing_session(client):
    sess = signup_session(client)
    cid = _send(client, sess, channel="EMAIL").json()["challenge_id"]
    assert client.get(f"{API}/auth/verification/{cid}/status").status_code == 404
    assert client.get(f"{API}/auth/verification/{uuid.uuid4()}/status", headers=sess).status_code == 404


def test_status_restores_a_verified_channel_with_a_fresh_proof(client):
    sess = signup_session(client)
    cid = _send(client, sess, channel="EMAIL").json()["challenge_id"]
    code = client.get(f"{API}/auth/verification/peek/{cid}").json()["code"]
    assert client.post(f"{API}/auth/verification/verify", json={"challenge_id": cid, "code": code}).status_code == 200
    b = client.get(f"{API}/auth/verification/{cid}/status", headers=sess).json()
    assert b["state"] == "verified" and b["proof"]


def test_existing_account_send_looks_like_any_other(client, monkeypatch):
    from tests.v22_helpers import register_student

    reg = register_student(client)
    monkeypatch.setattr(get_settings(), "otp_resend_cooldown_seconds", 0)
    sess = signup_session(client)
    r = _send(client, sess, channel="EMAIL", target=reg["email"])
    assert r.status_code == 200 and r.json()["state"] == "sent"
    assert client.get(f"{API}/auth/verification/{r.json()['challenge_id']}/status", headers=sess).json()["state"] == "sent"


def test_unhandled_error_gives_a_support_reference(client, monkeypatch):
    from app.api.v1 import auth as auth_api

    def boom():
        raise RuntimeError("kaboom secret")
    monkeypatch.setattr(auth_api.legal, "public_catalogue", boom)
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get(f"{API}/auth/signup/config")
    assert r.status_code == 500 and "kaboom" not in r.text
    assert r.json()["detail"]["code"] == "SERVER_ERROR" and r.json()["detail"]["support_reference"].startswith("HG-")


def test_reason_table_is_total():
    for code in ("MAIL_UNREACHABLE", "MAIL_HTTP_429", "MAIL_HTTP_400", "MAIL_HTTP_503", "MAIL_HTTP_401", "SMS_PROVIDER_30007", "30450", "", None):
        reason, _ = verification.delivery_reason(code)
        assert reason in {"RECIPIENT_INVALID", "REGION_UNSUPPORTED", "RECIPIENT_REJECTED", "RECIPIENT_UNREACHABLE", "CARRIER_FAILED", "UNREACHABLE", "SERVICE_CONFIG"}
