"""Probe what each configured Toss billing merchant will actually do — without charging anything.

    HG_ENV=development .venv/bin/python scripts/toss_capability_probe.py            # prints a redacted table
    … --json docs/payments/capability-<date>.json                                   # also writes the evidence

For every merchant (domestic / easypay / foreign / foreign_checkout) this makes up to two calls with the merchant's own secret key
(the one-time foreign_checkout merchant gets only the first — it has no billing contract to probe):

  1. **authentication** — look up an order id that cannot exist. 404 NOT_FOUND_PAYMENT means the secret is
     accepted; 401 UNAUTHORIZED_KEY means it is not.
  2. **billing-key issuance contract** — `POST /v1/billing/authorizations/issue` with a deliberately invalid
     `authKey`. A merchant contracted for 자동결제 answers that the *auth key* is wrong; one that is not
     answers that the *product* is not available to it. No key is issued either way. The card-form `foreign`
     merchant is asked instead `POST /v1/billing/authorizations/card` for an all-zero card number (if Toss ever
     issued a key for it, the key is deleted at once).

What this can NOT establish, and what therefore still needs one controlled real transaction per method
(docs/payments/BILLING.md): that a real card registers, that the charge is approved, and in which currency
the MID settles. A capability is set to VERIFIED only after that, never from this probe alone.

Nothing secret is printed or written: MIDs, HTTP statuses and Toss's own error codes only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

os.environ.setdefault("HG_ENV", "development")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.services import billing  # noqa: E402
from app.services.payments import ProviderError  # noqa: E402

#: Toss's answers to a bogus auth key that mean "this merchant may issue billing keys; that key is just wrong".
CONTRACT_OK = {"INVALID_AUTH_KEY", "NOT_FOUND_AUTH_KEY", "EXPIRED_AUTH_KEY", "INVALID_AUTHORIZE_AUTH", "INVALID_REQUEST",
               "NOT_FOUND", "NOT_FOUND_PAYMENT_SESSION", "INVALID_BILL_KEY_REQUEST"}
#: …and to a card number that cannot exist, for the card-form (international card) merchant.
CARD_CONTRACT_OK = {"INVALID_CARD_NUMBER", "INVALID_CARD_EXPIRATION", "INVALID_REQUEST", "INVALID_BILL_KEY_REQUEST",
                    "NOT_REGISTERED_CARD_COMPANY", "INVALID_CARD_IDENTITY", "INVALID_BIRTH_DAY_FORMAT"}


def probe(m: billing.Merchant) -> dict:
    expected_mid = billing.EXPECTED_LIVE_MIDS.get(m.key)
    row: dict = {"merchant": m.key, "rail": m.rail, "registration": m.registration, "mid": m.mid,
                 "expected_mid": expected_mid, "mid_matches_contract": (m.mid == expected_mid) if expected_mid else None,
                 "configured": m.configured, "contract_currency_setting": m.currency,
                 "expected_currency": billing.EXPECTED_CURRENCIES.get(m.key),
                 "client_key_present": bool(m.client_key), "secret_key_present": bool(m.secret_key),
                 "security_key_present": bool(m.security_key),
                 "key_mode": "live" if m.is_live_keyed else "test" if m.is_test_keyed else "unknown"}
    if m.key == "easypay":
        # Easy-pay billing exists on API version 2024-06-01 only (both easy-pay guides, p.1). The version is set per
        # merchant in Toss's developer centre and is echoed only on a Payment object, so it is checked on the first real
        # charge (`version` is recorded with the live evidence), never inferred here.
        row["required_api_version"] = billing.EASY_PAY_API_VERSION
    if not m.configured:
        return row
    client = billing.BillingClient(m)
    try:
        status, code = client.probe_auth()
        row["auth"] = {"http_status": status, "code": code, "authenticated": status == 404}
    except ProviderError as exc:
        row["auth"] = {"http_status": None, "code": exc.code, "authenticated": False}
        return row
    if m.rail != billing.RAIL_BILLING_KEY:
        # A one-time window merchant cannot be probed further without a real window payment: whether it takes an
        # international card in USD is proven only by the controlled live transaction (docs/payments/BILLING.md).
        return row
    if m.registration == billing.REG_CARD_FORM:
        # The card-form merchant has no authKey to exchange: it is asked to issue a key for a card number that cannot
        # exist (all zeros). "That card is wrong" means the merchant may issue keys from card data.
        try:
            issued = client.issue_with_card(card=billing.CardInput(number="0" * 16, expiry_month="12", expiry_year="99"),
                                            customer_key=billing.new_customer_key())
            client.revoke(billing_key=issued.billing_key)  # never keep what a probe was given
            row["billing_issue"] = {"http_status": 200, "code": None, "verdict": "UNEXPECTED_SUCCESS (key revoked)"}
        except ProviderError as exc:
            verdict = "CONTRACT_ACCEPTS_BILLING" if exc.code in CARD_CONTRACT_OK else (
                "CONTRACT_REFUSES_BILLING" if exc.code in billing.CAPABILITY_CODES else "INCONCLUSIVE")
            row["billing_issue"] = {"http_status": getattr(exc, "http_status", None), "code": exc.code, "verdict": verdict}
        return row
    try:
        client.issue(auth_key="hg-capability-probe-not-a-real-auth-key", customer_key=billing.new_customer_key())
        row["billing_issue"] = {"http_status": 200, "code": None, "verdict": "UNEXPECTED_SUCCESS"}
    except ProviderError as exc:
        verdict = "CONTRACT_ACCEPTS_BILLING" if exc.code in CONTRACT_OK else (
            "CONTRACT_REFUSES_BILLING" if exc.code in billing.CAPABILITY_CODES else "INCONCLUSIVE")
        row["billing_issue"] = {"http_status": getattr(exc, "http_status", None), "code": exc.code, "verdict": verdict}
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="write the redacted evidence to this file")
    args = ap.parse_args()
    s = get_settings()
    rows = [probe(m) for m in billing.merchants(s)]
    kinds = {k: {"merchant": billing._merchant_key_for_kind(k, s), "rail": billing.rail_of(k, s),  # noqa: SLF001
                 "registration": billing.registration_of(k, s), "capability_setting": billing.capability(k, s), "available_now": billing.availability(k, s=s).available,
                 "reason": billing.availability(k, s=s).reason} for k in billing.METHOD_KINDS}
    out = {"probed_at": datetime.now(UTC).isoformat(timespec="seconds"), "hg_env": s.env, "provider": s.payment_provider,
           "toss_env": s.toss_env, "encryption_key_present": billing._envelope_key_valid(s),  # noqa: SLF001
           "live_payment_enabled": s.live_payment_enabled, "merchants": rows, "methods": kinds,
           "note": "Probe only: no billing key issued, no charge made. VERIFIED requires a real registration + charge per method."}
    text = json.dumps(out, indent=2, ensure_ascii=False)
    for m in billing.merchants(s):  # belt and braces: a secret must never reach stdout or the evidence file
        for secret in (m.secret_key, m.security_key, m.client_key):
            assert not secret or secret not in text
    print(text)
    if args.json:
        Path(args.json).write_text(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
