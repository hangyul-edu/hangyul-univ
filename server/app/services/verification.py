"""One-time-code verification: issue, deliver, check, prove, spend (V22, REPORT §244, brief §5, §9, §15).

Lifecycle of one challenge
    issue()   rate limits (target, IP), enforces the resend cooldown, **invalidates** every earlier open challenge
              for the same target+purpose, stores an HMAC of a `secrets`-generated 6-digit code, dispatches it
              through mail/sms (or the console provider in development) and returns the public handle.
    check()   constant-time compare; wrong → attempt_count++ and, at the ceiling, the challenge is invalidated;
              right → consumed_at and a short-lived signed **proof** bound to (challenge, target, purpose).
    spend()   the endpoint that finally acts (register, change contact, reset password) hands the proof back; it
              is validated and the challenge is marked used — a proof is single-use.

Nothing here logs a code. In non-production the plaintext is parked in Redis for the lifetime of the challenge so
the dev-only peek endpoint and the test suite can read it; production parks nothing.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import timedelta

import jwt
import redis
from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import JWT_LEEWAY_SECONDS
from app.core.support import reference_for
from app.models import AuthSecurityEvent, VerificationChallenge
from app.models.base import utcnow
from app.services import mail, messages, ratelimit, sms
from app.services.identity import mask_email, mask_phone, phone_region, target_hash

log = logging.getLogger("hangyul.verification")

PURPOSES = {"SIGNUP_EMAIL": "EMAIL", "SIGNUP_PHONE": "SMS", "CONTACT_EMAIL": "EMAIL", "CONTACT_PHONE": "SMS",
            "PASSWORD_RESET": "EMAIL", "INVITE": "EMAIL"}
_DEV_KEY = "hg:otp:dev:"


def _key() -> bytes:
    return hashlib.sha256(("otp:" + get_settings().jwt_secret).encode()).digest()


def code_hash(challenge_id: uuid.UUID, code: str) -> str:
    return hmac.new(_key(), f"{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


def generate_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def err(http: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(http, {"code": code, "message": message, **extra})


def security_event(db: Session, kind: str, *, email: str | None = None, target: str | None = None, ip: str | None = None,
                   client: str | None = None, detail: dict | None = None) -> None:
    db.add(AuthSecurityEvent(kind=kind, email_hash=target_hash(email) if email else None, target_hash=target_hash(target) if target else None,
                             ip_hash=ratelimit.hash_id(ip) if ip else None, client=client, detail=detail, created_at=utcnow()))


# ------------------------------------------------------------------------------------------------ issue
def issue(db: Session, *, purpose: str, target: str, locale: str, ip: str | None, user_id: uuid.UUID | None = None,
          signup_session_hash: str | None = None, already_registered: bool = False, context: dict | None = None) -> dict:
    s = get_settings()
    channel = PURPOSES[purpose]
    now = utcnow()
    th = target_hash(target)
    iph = ratelimit.hash_id(ip or "unknown")

    ok, retry = ratelimit.hit(ratelimit.OTP_SEND_TARGET, th)
    if not ok:
        security_event(db, "otp_send_limited_target", target=target, ip=ip, detail={"purpose": purpose})
        raise ratelimit.too_many(retry, "OTP_SEND_LIMITED")
    for lim in (ratelimit.OTP_SEND_IP, ratelimit.OTP_SEND_IP_DAY):
        ok, retry = ratelimit.hit(lim, iph)
        if not ok:
            security_event(db, "otp_send_limited_ip", target=target, ip=ip, detail={"purpose": purpose})
            raise ratelimit.too_many(retry, "OTP_SEND_LIMITED")

    latest = db.scalar(select(VerificationChallenge).where(VerificationChallenge.target_hash == th, VerificationChallenge.purpose == purpose)
                       .order_by(VerificationChallenge.created_at.desc()).limit(1))
    # A send the provider refused — at once or later (undelivered) — delivered nothing, so it imposes no cooldown.
    if latest and latest.delivery_status not in _UNDELIVERED and (now - latest.created_at).total_seconds() < s.otp_resend_cooldown_seconds:
        wait = s.otp_resend_cooldown_seconds - int((now - latest.created_at).total_seconds())
        raise ratelimit.too_many(max(1, wait), "OTP_RESEND_TOO_SOON")

    # A new code makes every earlier open code for this target+purpose dead (brief §5).
    db.execute(update(VerificationChallenge).where(VerificationChallenge.target_hash == th, VerificationChallenge.purpose == purpose,
                                                   VerificationChallenge.consumed_at.is_(None), VerificationChallenge.invalidated_at.is_(None))
               .values(invalidated_at=now))

    ch = VerificationChallenge(id=uuid.uuid4(), user_id=user_id, purpose=purpose, channel=channel, target=target, target_hash=th,
                               code_hash="", locale=locale, created_at=now, expires_at=now + timedelta(seconds=s.otp_ttl_seconds),
                               attempt_count=0, max_attempts=s.otp_max_attempts, send_count=(latest.send_count + 1) if latest else 1,
                               request_ip_hash=iph, signup_session_hash=signup_session_hash, delivery_status="QUEUED")
    code = generate_code()
    ch.code_hash = code_hash(ch.id, code)
    if already_registered:
        # Enumeration defence: identical response shape and timing; the message says "you already have an account"
        # and carries no code, so nothing this challenge accepts can exist.
        ch.invalidated_at = now
    db.add(ch)
    db.flush()

    try:
        if channel == "EMAIL":
            res = _send_email(ch, code, locale, already_registered, context)
        else:
            res = _send_sms(ch, code, locale)
        ch.provider, ch.provider_message_id, ch.delivery_status = res.provider, res.message_id, res.status
        ch.delivery_updated_at = now
    except (mail.MailError, sms.SmsError) as exc:
        ch.provider = "sendgrid" if channel == "EMAIL" else "twilio"
        ch.delivery_status, ch.delivery_error_code, ch.delivery_updated_at = "FAILED", exc.code[:32], now
        db.flush()
        reason, retry = delivery_reason(exc.code)
        ref = reference_for(ch.id)
        _observe(ch, "rejected", reason=reason, reference=ref)
        from app.services import monitoring  # V29: a code that never arrives is an operational failure (no target, no code)

        monitoring.record("DELIVERY_FAILED", f"verification.{channel.lower()}", f"{ch.provider} could not deliver a {purpose} code",
                          detail=_diagnostics(ch, reason=reason, reference=ref, stage="send"), severity="warning")
        # V27/this pass: say what failed and what the person can do, never a generic server error, never the provider's text.
        raise err(status.HTTP_502_BAD_GATEWAY, "DELIVERY_FAILED",
                  "We could not send the verification code. Please try again." if channel == "EMAIL" else
                  "We could not send the verification text. Please try again.", channel=channel, reason=reason,
                  retryable=retry is not None, support_reference=ref, **({"retry_after": retry} if retry else {}))
    _observe(ch, "accepted")
    if not s.is_production and not already_registered:
        try:
            redis.Redis.from_url(s.redis_url, decode_responses=True).set(f"{_DEV_KEY}{ch.id}", code, ex=s.otp_ttl_seconds)
        except redis.RedisError:
            pass
    return public_state(ch, now)


#: What the person can act on, per provider error. Reasons (the client's copy keys `delivery.<REASON>.<channel>`):
#:   RECIPIENT_INVALID      the number/address itself is wrong (fix it)         — retrying unchanged cannot help
#:   REGION_UNSUPPORTED     we cannot send to that destination/country (use another number) — retrying cannot help
#:   RECIPIENT_REJECTED     the recipient opted out / blocks us (unblock or use another)
#:   RECIPIENT_UNREACHABLE  handset off / out of coverage (check the phone, then retry)
#:   CARRIER_FAILED         the carrier did not deliver (check the number, retry)
#:   UNREACHABLE            our provider is busy/unreachable (retry shortly)
#:   SERVICE_CONFIG         our own sending setup was refused (retry later; staff are alerted)
#: Twilio codes as titled in the Twilio error dictionary (https://www.twilio.com/docs/api/errors, read 2026-12-03).
_SMS_REASON = {
    # synchronous refusals of POST /Messages that are about the destination
    "21211": "RECIPIENT_INVALID",      # Invalid 'To' Phone Number
    "21217": "RECIPIENT_INVALID",      # Phone number does not appear to be valid
    "21265": "RECIPIENT_INVALID",      # 'To' number cannot be a Short Code
    "21401": "RECIPIENT_INVALID",      # Invalid Phone Number
    "21407": "RECIPIENT_INVALID",      # This Phone Number type does not support SMS
    "21614": "RECIPIENT_INVALID",      # 'To' number is not a valid mobile number
    "21635": "RECIPIENT_INVALID",      # 'To' number cannot be a landline
    "21214": "RECIPIENT_UNREACHABLE",  # 'To' phone number cannot be reached
    "21408": "REGION_UNSUPPORTED",     # Message blocked: permissions disabled for the destination region (Geo Permissions)
    "21612": "REGION_UNSUPPORTED",     # Message cannot be sent with the current combination of 'To' and/or 'From'
    "21610": "RECIPIENT_REJECTED",     # Attempt to send to unsubscribed recipient (STOP)
    # our account / sender — the person cannot fix these
    "20003": "SERVICE_CONFIG", "21606": "SERVICE_CONFIG", "21659": "SERVICE_CONFIG", "21660": "SERVICE_CONFIG",
    "30002": "SERVICE_CONFIG", "30032": "SERVICE_CONFIG", "30034": "SERVICE_CONFIG", "30044": "SERVICE_CONFIG",
    # temporary capacity
    "20429": "UNREACHABLE",            # Too many requests
    "30001": "UNREACHABLE",            # Queue overflow
    # carrier outcomes (status callback / message lookup ErrorCode)
    "30003": "RECIPIENT_UNREACHABLE",  # Unreachable destination handset
    "30004": "RECIPIENT_REJECTED",     # Message blocked
    "30005": "RECIPIENT_INVALID",      # Unknown destination handset
    "30006": "RECIPIENT_INVALID",      # Landline or unreachable carrier
    "30007": "CARRIER_FAILED",         # Message filtered
    "30008": "CARRIER_FAILED",         # Unknown error
    "30410": "CARRIER_FAILED",         # Provider Timeout Error
    "30450": "REGION_UNSUPPORTED",     # Message delivery blocked
    "30453": "CARRIER_FAILED",         # Message couldn't be delivered
}
#: Reasons where sending again to the same value can work, and after how long.
_RETRY = {"UNREACHABLE": 30, "SERVICE_CONFIG": 60, "CARRIER_FAILED": 0, "RECIPIENT_UNREACHABLE": 0}
_UNDELIVERED = ("FAILED", "UNDELIVERED")


def delivery_reason(code: str | None) -> tuple[str, int | None]:
    """(reason, retry_after seconds or None when retrying the same value cannot help). `code` is the internal token
    (`SMS_PROVIDER_21408`, `MAIL_HTTP_429`, …) or a bare Twilio ErrorCode from a status callback."""
    code = (code or "").strip()
    if code.isdigit():
        code = f"SMS_PROVIDER_{code}"
    if code in ("MAIL_UNREACHABLE", "SMS_UNREACHABLE") or code.endswith("_429"):
        reason = "UNREACHABLE"
    elif code.startswith("SMS_PROVIDER_"):
        num = code.removeprefix("SMS_PROVIDER_")
        reason = _SMS_REASON.get(num) or ("CARRIER_FAILED" if num.startswith("30") else "SERVICE_CONFIG")
    elif code == "MAIL_HTTP_400":
        reason = "RECIPIENT_INVALID"
    elif code.startswith(("MAIL_HTTP_5", "SMS_HTTP_5")):
        reason = "UNREACHABLE"
    elif not code:
        reason = "CARRIER_FAILED"
    else:
        reason = "SERVICE_CONFIG"
    return reason, _RETRY.get(reason)


def _diagnostics(ch: VerificationChallenge, *, reason: str | None = None, reference: str | None = None, stage: str = "send") -> dict:
    """What support needs to answer "what happened to this code?" — never the code, the full number or a secret."""
    return {"challenge_id": str(ch.id), "purpose": ch.purpose, "channel": ch.channel, "provider": ch.provider,
            "provider_message_id": ch.provider_message_id, "provider_status": ch.delivery_status, "provider_error_code": ch.delivery_error_code,
            "destination_country": phone_region(ch.target) if ch.channel == "SMS" else None,
            "destination": mask_phone(ch.target) if ch.channel == "SMS" else mask_email(ch.target),
            "reason": reason, "support_reference": reference, "stage": stage}


def _observe(ch: VerificationChallenge, event: str, **extra) -> None:
    d = _diagnostics(ch, reason=extra.get("reason"), reference=extra.get("reference"))
    log.info("verification.%s %s", event, " ".join(f"{k}={v}" for k, v in d.items() if v is not None))


def _iso(dt) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def public_state(ch: VerificationChallenge, now=None, *, include_proof: bool = False) -> dict:
    """The server's truth about one challenge, in the shape every client renders — so a reload, Back or a remount
    restores the same timers instead of restarting a cosmetic 5:00."""
    s = get_settings()
    now = now or utcnow()
    failed = ch.delivery_status in _UNDELIVERED
    if ch.consumed_at is not None:
        state = "verified"
    elif failed:
        state = "failed"
    elif ch.expires_at <= now:
        # Only time expires a code in this view. A code superseded by a newer one or locked by wrong attempts has
        # already been answered on the verify call; and a sign-up send to an existing address (enumeration defence,
        # invalidated at birth) must look exactly like any other send.
        state = "expired"
    elif ch.delivery_status == "DELIVERED":
        state = "delivered"
    else:
        state = "sent"
    resend_at = now if failed else ch.created_at + timedelta(seconds=s.otp_resend_cooldown_seconds)
    out = {
        "challenge_id": str(ch.id), "channel": ch.channel,
        "target_masked": mask_email(ch.target) if ch.channel == "EMAIL" else mask_phone(ch.target),
        "state": state, "verified": state == "verified",
        "delivery": "console" if ch.provider == "console" else "sent",
        "expires_at": _iso(ch.expires_at), "resend_available_at": _iso(max(resend_at, now)),
        "expires_in": max(0, int((ch.expires_at - now).total_seconds())),
        "resend_in": max(0, int((resend_at - now).total_seconds())),
        "server_time": _iso(now),
    }
    if failed:
        reason, retry = delivery_reason(ch.delivery_error_code)
        out.update(reason=reason, retryable=retry is not None, support_reference=reference_for(ch.id))
    if include_proof and state == "verified" and ch.used_at is None and ch.consumed_at is not None \
            and (now - ch.consumed_at).total_seconds() < s.otp_proof_ttl_seconds:
        out["proof"] = mint_proof(ch)
    return out


#: How often a status read may ask Twilio directly when no callback has arrived (seconds).
POLL_INTERVAL = 4
#: Stop asking after this long: a text still "sent" after 3 minutes is reported as such, not looked up forever.
POLL_WINDOW = 180


def refresh_delivery(db: Session, ch: VerificationChallenge, now=None) -> None:
    """Fallback for hosts that receive no status callback: look the message up at Twilio (throttled)."""
    now = now or utcnow()
    if ch.channel != "SMS" or ch.provider != "twilio" or not ch.provider_message_id or ch.consumed_at is not None:
        return
    if ch.delivery_status not in ("QUEUED", "SENT"):
        return
    last = ch.delivery_updated_at or ch.created_at
    if (now - last).total_seconds() < POLL_INTERVAL or (now - ch.created_at).total_seconds() > POLL_WINDOW:
        return
    ch.delivery_updated_at = now
    got = sms.fetch_status(ch.provider_message_id)
    if got is not None:
        _apply_delivery(db, ch, got[0], got[1], source="lookup")
    db.flush()


def _send_email(ch: VerificationChallenge, code: str, locale: str, already_registered: bool, context: dict | None = None) -> mail.SendResult:
    subject, text, html = messages.email_content(ch.purpose, code, locale, already_registered, context)
    return mail.send_email(to=ch.target, subject=subject, text=text, html=html, category=ch.purpose.lower())


def _send_sms(ch: VerificationChallenge, code: str, locale: str) -> sms.SendResult:
    s = get_settings()
    cb = f"{s.public_api_origin.rstrip('/')}/api/v1/auth/webhooks/twilio/status" if s.public_api_origin else None
    return sms.send_sms(to_e164=ch.target, body=messages.sms_text(ch.purpose, code, locale), status_callback=cb)


# Message copy lives in app/services/messages.py (codes in the body only, purpose-specific wording).
email_content = messages.email_content


# ------------------------------------------------------------------------------------------------ check
def check(db: Session, *, challenge_id: str, code: str, ip: str | None, expect_purpose: str | None = None) -> VerificationChallenge:
    try:
        cid = uuid.UUID(challenge_id)
    except (ValueError, TypeError):
        raise err(status.HTTP_400_BAD_REQUEST, "CODE_EXPIRED", "This code has expired. Request a new one.")
    iph = ratelimit.hash_id(ip or "unknown")
    ok, retry = ratelimit.hit(ratelimit.OTP_VERIFY_IP, iph)
    if not ok:
        security_event(db, "otp_verify_limited_ip", ip=ip)
        raise ratelimit.too_many(retry, "OTP_VERIFY_LIMITED")
    ch = db.get(VerificationChallenge, cid)
    now = utcnow()
    if ch is None or (expect_purpose and ch.purpose != expect_purpose):
        raise err(status.HTTP_400_BAD_REQUEST, "CODE_EXPIRED", "This code has expired. Request a new one.")
    ok, retry = ratelimit.hit(ratelimit.OTP_VERIFY_TARGET, ch.target_hash)
    if not ok:
        security_event(db, "otp_verify_limited_target", target=ch.target, ip=ip)
        raise ratelimit.too_many(retry, "OTP_VERIFY_LIMITED")
    if ch.consumed_at or ch.invalidated_at or ch.expires_at < now:
        raise err(status.HTTP_400_BAD_REQUEST, "CODE_EXPIRED", "This code has expired. Request a new one.")
    code = (code or "").strip()
    if not (len(code) == 6 and code.isdigit()) or not hmac.compare_digest(code_hash(ch.id, code), ch.code_hash):
        ch.attempt_count += 1
        left = ch.max_attempts - ch.attempt_count
        if left <= 0:
            ch.invalidated_at = now
            security_event(db, "otp_attempts_exhausted", target=ch.target, ip=ip, detail={"purpose": ch.purpose})
            db.flush()
            raise err(status.HTTP_400_BAD_REQUEST, "TOO_MANY_ATTEMPTS", "Too many incorrect codes. Request a new one.", attempts_left=0)
        db.flush()
        raise err(status.HTTP_400_BAD_REQUEST, "CODE_INVALID", "That code is not correct.", attempts_left=left)
    ch.consumed_at = now
    db.flush()
    return ch


def mint_proof(ch: VerificationChallenge) -> str:
    s = get_settings()
    now = utcnow()
    payload = {"typ": "verification", "ch": str(ch.id), "purpose": ch.purpose, "channel": ch.channel, "th": ch.target_hash,
               "iat": int(now.timestamp()), "exp": int((now + timedelta(seconds=s.otp_proof_ttl_seconds)).timestamp())}
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm)


def spend(db: Session, *, proof: str | None, purpose: str, target: str, mark_used: bool = True) -> VerificationChallenge:
    """Validate a proof against (purpose, target) and mark the challenge used. Raises a stable code on any mismatch."""
    s = get_settings()
    if not proof:
        raise err(status.HTTP_400_BAD_REQUEST, f"{'EMAIL' if PURPOSES[purpose] == 'EMAIL' else 'PHONE'}_NOT_VERIFIED", "Verify first.")
    try:
        data = jwt.decode(proof, s.jwt_secret, algorithms=[s.jwt_algorithm], leeway=JWT_LEEWAY_SECONDS)
    except jwt.PyJWTError:
        raise err(status.HTTP_400_BAD_REQUEST, "VERIFICATION_EXPIRED", "Your verification expired. Verify again.")
    if data.get("typ") != "verification" or data.get("purpose") != purpose or data.get("th") != target_hash(target):
        raise err(status.HTTP_400_BAD_REQUEST, "VERIFICATION_MISMATCH", "The verified value does not match. Verify again.")
    ch = db.get(VerificationChallenge, uuid.UUID(data["ch"]))
    if ch is None or ch.consumed_at is None or ch.used_at is not None or ch.target_hash != target_hash(target):
        raise err(status.HTTP_400_BAD_REQUEST, "VERIFICATION_EXPIRED", "Your verification expired. Verify again.")
    if mark_used:
        ch.used_at = utcnow()
    return ch


# ------------------------------------------------------------------------------------------------ dev + ops
def dev_peek(challenge_id: str) -> str | None:
    """Non-production only: the plaintext parked at issue time, or None."""
    if get_settings().is_production:
        return None
    try:
        return redis.Redis.from_url(get_settings().redis_url, decode_responses=True).get(f"{_DEV_KEY}{challenge_id}")
    except redis.RedisError:
        return None


def _apply_delivery(db: Session, ch: VerificationChallenge, new_status: str, error_code: str | None, *, source: str) -> None:
    before = ch.delivery_status
    # Never move backwards (a late `sent` after `undelivered`), and never resurrect a failed send.
    rank = {"QUEUED": 0, "SKIPPED": 0, "SENT": 1, "DELIVERED": 2, "UNDELIVERED": 3, "FAILED": 3}
    if rank.get(new_status, 0) < rank.get(before, 0):
        return
    ch.delivery_status = new_status
    if error_code:
        ch.delivery_error_code = str(error_code)[:32]
    ch.delivery_updated_at = utcnow()
    if new_status in _UNDELIVERED and before not in _UNDELIVERED:
        reason, _ = delivery_reason(ch.delivery_error_code)
        ref = reference_for(ch.id)
        _observe(ch, "undelivered", reason=reason, reference=ref)
        from app.services import monitoring

        monitoring.record("DELIVERY_FAILED", f"verification.{ch.channel.lower()}", f"{ch.provider} reported {new_status.lower()} for a {ch.purpose} code",
                          detail=_diagnostics(ch, reason=reason, reference=ref, stage=source), severity="warning")
    elif new_status != before:
        _observe(ch, f"status.{new_status.lower()}")


def record_delivery(db: Session, *, provider_message_id: str, provider_status: str, error_code: str | None) -> bool:
    ch = db.scalar(select(VerificationChallenge).where(VerificationChallenge.provider_message_id == provider_message_id))
    if ch is None:
        return False
    mapped = sms.TWILIO_STATUS_MAP.get(provider_status)
    if mapped:
        _apply_delivery(db, ch, mapped, error_code, source="callback")
    return True


def purge_expired(db: Session, *, older_than_hours: int = 24) -> int:
    cutoff = utcnow() - timedelta(hours=older_than_hours)
    rows = db.scalars(select(VerificationChallenge).where(VerificationChallenge.expires_at < cutoff)).all()
    for r in rows:
        db.delete(r)
    return len(rows)
