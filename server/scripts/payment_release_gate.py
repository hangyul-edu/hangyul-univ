"""PUBLIC LAUNCH gate for payments. Exits non-zero unless real charging is correctly switched on, on the architecture the
owner-supplied Toss guides in docs/ describe: every method — Korean card, international card, Toss Pay, Naver Pay — is a
billing key charged once per purchase; the international card is registered from Hangyul's card form on the USD
foreign-card MID (docs/해외카드_빌링 개발 가이드.pdf), Toss Pay / Naver Pay in their own window (`requestBillingAuth`,
CARD + DIRECT + TOSSPAY / NAVERPAY, API version 2024-06-01 — docs/토스페이_빌링.pdf, docs/네이버페이_빌링(카드_머니).pdf).

    HG_ENV=production .venv/bin/python scripts/payment_release_gate.py [--bundles ../apps/student-web/dist …]

Fails when:
  * the provider is not Toss, or HG_TOSS_ENV is not `live`;
  * any configured merchant carries a `test_` key or a non-live key; a 자동결제 merchant has a MID that is not the
    contracted one; the international one-time merchant reuses a 자동결제 MID;
  * an expected live 자동결제 MID is missing;
  * HG_LIVE_PAYMENT_ENABLED is off;
  * no payment method is VERIFIED (capability validation missing), or one that is VERIFIED is still unavailable;
  * the billing-key envelope key is missing;
  * a Toss secret-shaped string, or any configured secret/security key, appears in a browser bundle;
  * the server contains a key-in call, a card-data billing-key call (`/v1/billing/authorizations/card`) anywhere but the
    card-form merchant's client, or a `/v1/payments/confirm` call anywhere but the one-time rail's client;
  * the environment is not `production`, or a payment callback / public origin is not a public https origin
    (localhost, a private address and a developer tunnel are refused);
  * the web apps' `/api` rewrite points at a tunnel or a laptop (that is where the charge would be made);
  * the USD/KRW catalogue, the generated JSON and the KRW migration disagree, or a price is not a positive integer;
  * a merchant settles a currency the plans are not sold in (nothing could ever be bought with it);
  * the configuration departs from the guides' architecture (`billing.architecture_violations`): no foreign-card
    자동결제 merchant, a one-time window merchant still configured, an easy-pay registration that is not DIRECT + its own
    easyPay code, a merchant currency that is not its MID's contracted one;
  * a VERIFIED method has no complete evidence record in docs/payments/live-capabilities.json (registration, charge,
    order reference, entitlement, commit; for an easy pay also API version 2024-06-01), or a record names another MID,
    rail or currency;
  * a safety property of either rail is missing from the source or from the test suite (billing-key sealing, durable
    CHARGING before the call, idempotency keys, purchase serialisation, unknown-outcome lookup, entitlement only
    after DONE, international cards only in the window, return-URL amount check, refund, webhook). `--tests` also
    runs those tests.

It prints MIDs and reasons only — never a key.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SECRET_SHAPE = re.compile(r"\b(?:live|test)_g?sk_[A-Za-z0-9]{8,}")
FORBIDDEN_CALLS = ("/v1/payments/key-in", "requestPayment(")
#: The one place a one-time payment may be confirmed: the merchant client, behind the CHECKOUT-rail guard.
CONFIRM_CALL, CONFIRM_HOME = '"/v1/payments/confirm"', "services/billing.py"
#: The one place card data may be sent: the merchant client, behind the CARD_FORM-merchant guard.
CARD_CALL, CARD_HOME = '"/v1/billing/authorizations/card"', "services/billing.py"


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "docs/payments/live-capabilities.json"
TUNNEL_OR_LAPTOP = re.compile(r"ngrok|trycloudflare|localtunnel|loca\.lt|serveo|localhost|127\.0\.0\.1")

#: What must be true of the charge path, as source facts: (description, file, pattern).
RAIL_SOURCE = (
    ("billing keys are sealed (AES-256-GCM, bound to the owner)", "app/api/v1/billing.py", r"crypto\.seal\(issued\.billing_key, aad=str\(p\.id\)\)"),
    ("the envelope is AES-GCM", "app/core/crypto.py", r"AESGCM"),
    ("one student's purchases are serialised", "app/api/v1/billing.py", r"pg_advisory_xact_lock"),
    ("CHARGING is committed before the provider call", "app/api/v1/billing.py", r'"CHARGING", method\.id[\s\S]{0,1400}?db\.commit\(\)[\s\S]{0,900}?\.charge\('),
    ("every charge attempt carries an idempotency key", "app/api/v1/billing.py", r"idempotency_key=f\"hg-charge-\{order_id\}-\{attempt\}\""),
    ("every refund carries an idempotency key", "app/api/v1/billing.py", r'key = f"hg-refund-'),
    ("an unknown outcome is looked up before a new attempt", "app/api/v1/billing.py", r"def _resolve_open_attempts[\s\S]+?lookup_order\("),
    ("a provider payment must match amount, currency and order", "app/api/v1/billing.py", r"def _matches[\s\S]+?charge\.amount_minor == order\.amount_minor and charge\.currency == order\.currency"),
    ("the server resolves the price from the catalogue", "app/api/v1/student.py", r'plan\["prices"\]\.get\(currency\) != price\.amount_minor'),
    ("the checkout body cannot carry an amount", "app/api/v1/student.py", r'class CheckoutIn[\s\S]{0,400}?"extra": "forbid"'),
    ("the demo provider never answers a public host", "app/api/v1/student.py", r"demo_allowed\(request\.headers\)"),
    ("the webhook route exists and only prompts a lookup", "app/api/v1/billing.py", r'webhooks/toss"[\s\S]+?lookup_order'),
    ("Operations can refund", "app/api/v1/billing.py", r'ops_router\.post\("/orders/\{order_id\}/refund"\)'),
    # the international-card one-time window rail
    ("a confirm is sent only by the one-time merchant", "app/services/billing.py",
     r"def confirm\([\s\S]{0,1200}?if self\.merchant\.rail != RAIL_CHECKOUT"),
    ("the one-time window opens for international cards only", "app/services/billing.py", r'"useInternationalCardOnly": True'),
    ("the return URL's amount is compared with the order before confirming", "app/api/v1/billing.py",
     r"amount_matches\(body\.amount, order\.amount_minor, order\.currency\)"),
    ("CHARGING is committed before the confirm call", "app/api/v1/billing.py",
     r'pay\.status, pay\.provider_ref = "CHARGING"[\s\S]{0,1600}?db\.commit\(\)[\s\S]{0,700}?\.confirm\(\*\*args\)'),
    ("every confirm carries its attempt's idempotency key", "app/api/v1/billing.py", r'return f"hg-confirm-\{pay\.provider_order_id\}"'),
    # the international-card card form (billing-key rail)
    ("card data is sent only by the card-form merchant", "app/services/billing.py",
     r"def issue_with_card\([\s\S]{0,900}?if self\.merchant\.registration != REG_CARD_FORM"),
    ("the card request body is cleared after the call", "app/services/billing.py",
     r'"/v1/billing/authorizations/card"[\s\S]{0,200}?finally:\s+body\.clear\(\)'),
    ("the card form never echoes its input in a validation error", "app/api/v1/billing.py",
     r"def register_card\(payload: Any = Body"),
    ("failed card registrations are capped per student", "app/api/v1/billing.py", r"CARD_FORM_MAX_FAILURES_PER_HOUR"),
    # the owner-supplied guides (docs/*.pdf), clause by clause — docs/qa/payments/guide-compliance.md
    ("foreign card form takes card number + expiry only (해외카드 p.2)", "app/api/v1/billing.py",
     r'_CARD_FIELDS = frozenset\(\{"kind", "order_id", "card_number", "expiry_month", "expiry_year"\}\)'),
    ("the billing approval sends no currency: the MID decides it (해외카드 p.4)", "app/services/billing.py",
     r'def charge\((?:(?!body\["currency"\])[\s\S]){0,2400}?"/v1/billing/\{billing_key\}"'),
    ("Toss Pay registers with CARD + DIRECT + TOSSPAY (토스페이 p.1–2)", "app/services/billing.py",
     r'TOSS_PAY: \{"method": "CARD", "flowMode": "DIRECT", "easyPay": "TOSSPAY"\}'),
    ("Naver Pay registers with CARD + DIRECT + NAVERPAY (네이버페이 p.2–3)", "app/services/billing.py",
     r'NAVER_PAY: \{"method": "CARD", "flowMode": "DIRECT", "easyPay": "NAVERPAY"\}'),
    ("the success URL's customerKey is compared with the student's (both easy-pay guides §2)", "app/api/v1/billing.py",
     r"if body\.customer_key != ck:"),
    ("an issued Billing object is checked: customerKey, MID, easy-pay provider", "app/services/billing.py",
     r'def issued_problem[\s\S]+?NOT_MATCHES_CUSTOMER_KEY[\s\S]+?NOT_MATCHES_MID[\s\S]+?NOT_MATCHES_EASY_PAY'),
    ("an easy-pay Billing object needs no card (card: null)", "app/services/billing.py", r"card = body\.get\(\"card\"\) or \{\}"),
    ("easy-pay answers are held to API version 2024-06-01", "app/services/billing.py", r'EASY_PAY_API_VERSION = "2024-06-01"'),
    ("card- and money-funded easy-pay payments are both read (네이버페이 p.11)", "app/services/billing.py", r"def funding_of"),
    ("a provider payment must be this attempt's orderId on its MID", "app/api/v1/billing.py",
     r"charge\.provider_order_id == pay\.provider_order_id"),
)
RAIL_TESTS = {
    "tests/test_v33_billing.py": (
        "test_a_billing_key_is_sealed_at_rest_and_is_not_a_payment", "test_paying_charges_the_stored_amount_once_and_activates_once",
        "test_an_unknown_outcome_blocks_a_second_charge_until_it_is_known", "test_orders_and_methods_belong_to_one_student",
        "test_refunds_go_back_through_the_merchant_that_charged", "test_a_webhook_is_a_prompt_to_ask_toss_never_a_fact",
        "test_live_never_falls_back_to_test_and_live_keys_alone_do_not_charge"),
    "tests/test_v35_krw_prices.py": (
        "test_a_korean_card_buys_at_the_won_price_once", "test_the_browser_cannot_send_an_amount",
        "test_two_tabs_pressing_pay_together_charge_once", "test_two_open_orders_from_before_this_rule_are_still_one_charge",
        "test_a_purchase_keeps_the_currency_and_catalogue_it_was_sold_under",
        "test_a_public_visitor_of_a_development_server_cannot_get_a_plan_for_free"),
    "tests/test_v36_foreign_checkout.py": (
        "test_the_window_opens_for_international_cards_only_at_the_dollar_price",
        "test_a_confirmed_payment_activates_once_and_reads_as_one_time",
        "test_a_return_url_with_another_amount_confirms_nothing",
        "test_reload_double_click_and_replay_confirm_once",
        "test_a_confirm_timeout_is_reconciled_never_called_a_failure",
        "test_a_webhook_replay_only_prompts_a_lookup",
        "test_a_fail_return_shows_a_category_and_keeps_the_raw_code_internal",
        "test_the_foreign_rail_is_not_offered_live_until_verified"),
    "tests/test_v38_guide_compliance.py": (
        "test_foreign_card_registers_with_number_and_expiry_only",
        "test_foreign_card_refuses_korean_card_credentials",
        "test_billing_approval_sends_no_currency_and_whole_dollars",
        "test_usd_prices_are_never_sent_in_cents",
        "test_easy_pay_registration_is_direct_with_its_own_wallet",
        "test_easy_pay_billing_object_without_card_is_accepted",
        "test_a_billing_object_for_another_customer_mid_or_wallet_is_refused_and_revoked",
        "test_naver_pay_money_payment_with_null_card_pays_once",
        "test_a_payment_for_another_order_id_or_mid_is_not_accepted",
        "test_easy_pay_payment_in_another_api_version_is_reported",
        "test_merchant_routing_is_server_side_and_currency_checked",
        "test_the_release_gate_holds_the_guide_architecture"),
    "tests/test_v37_foreign_card_billing.py": (
        "test_an_international_card_is_registered_from_the_card_form_and_charged_once",
        "test_the_card_never_reaches_a_log_a_response_or_the_database",
        "test_invalid_card_details_are_refused_before_toss_without_echoing_them",
        "test_failed_card_registrations_are_capped",
        "test_the_card_form_is_offered_only_with_a_foreign_billing_merchant"),
}


def catalogue_problems() -> list[str]:
    out: list[str] = []
    data = json.loads((ROOT / "shared/plans.json").read_text())
    if sorted(data.get("currencies") or []) != ["KRW", "USD"] or data.get("default_currency") != "USD":
        out.append("shared/plans.json does not declare exactly the USD and KRW price lists (default USD).")
    migration = (ROOT / "server/alembic/versions/v35_krw_prices.py").read_text()
    for p in data["plans"]:
        prices = p.get("prices") or {}
        if sorted(prices) != ["KRW", "USD"] or not all(isinstance(v, int) and v > 0 for v in prices.values()):
            out.append(f"{p['code']}: a plan needs one positive whole price in USD and in KRW.")
            continue
        if prices["KRW"] % 1000:
            out.append(f"{p['code']}: the KRW price is not a fixed retail price.")
        if f'"{p["code"]}": {prices["KRW"]:_}' not in migration:
            out.append(f"{p['code']}: the KRW migration and the catalogue hold different prices.")
    if not (ROOT / f"shared/plan-catalog/{data['catalog']['previous']}.json").is_file():
        out.append("the previous catalogue is not frozen.")
    return out


def rail_problems(run_tests: bool) -> list[str]:
    server = ROOT / "server"
    out = [f"charge path: {what} — not found in {f}." for what, f, pattern in RAIL_SOURCE
           if not re.search(pattern, (server / f).read_text())]
    for f, names in RAIL_TESTS.items():
        text = (server / f).read_text() if (server / f).is_file() else ""
        out += [f"payment test missing: {f}::{n}" for n in names if f"def {n}(" not in text]
    if run_tests and not out:
        env = {**os.environ, "HG_ENV": "development"}
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:warnings", *RAIL_TESTS], cwd=server, env=env,
                           capture_output=True, text=True, check=False)
        if r.returncode:
            out.append("the payment test suite does not pass.")
    return out


#: The rail and registration each method has on the contracted architecture — never what this shell happens to configure.
GUIDE_RAILS = {"DOMESTIC_CARD": ("BILLING_KEY", "HOSTED"), "FOREIGN_CARD": ("BILLING_KEY", "CARD_FORM"),
               "TOSS_PAY": ("BILLING_KEY", "HOSTED"), "NAVER_PAY": ("BILLING_KEY", "HOSTED")}
EVIDENCE_FIELDS = ("environment", "registration_verified_on", "charge_verified_on", "charge_order_ref",
                   "entitlement_verified_on", "commit")


def evidence_problems(verified: list[str], billing, s=None) -> list[str]:
    path = EVIDENCE
    if not path.is_file():
        return ["docs/payments/live-capabilities.json (live capability records) is missing."]
    records = json.loads(path.read_text()).get("methods") or {}
    out = []
    for k in billing.METHOD_KINDS:
        rec = records.get(k) or {}
        rail, registration = GUIDE_RAILS[k]
        if rec.get("rail") != rail or rec.get("registration") != registration:
            out.append(f"{k}: the capability record is not for the guide's rail ({rail} / {registration}).")
        key = billing._KIND_MERCHANT[k][0]  # noqa: SLF001 - the contracted merchant, not this shell's fallback
        if rec.get("mid") != billing.EXPECTED_LIVE_MIDS.get(key):
            out.append(f"{k}: the capability record is not for the contracted MID.")
        if rec.get("currency") != billing.EXPECTED_CURRENCIES.get(key):
            out.append(f"{k}: the capability record is not in the MID's contracted currency.")
        if k in verified:
            missing = [f for f in EVIDENCE_FIELDS if not rec.get(f)]
            if rec.get("environment") not in (None, "live"):
                missing.append("environment=live")
            if k in billing.EASY_PAY_KINDS and rec.get("api_version") != billing.EASY_PAY_API_VERSION:
                missing.append(f"api_version={billing.EASY_PAY_API_VERSION}")
            if missing:
                out.append(f"{k} is VERIFIED without recorded live evidence ({', '.join(missing)}).")
    return out


def rewrite_problems() -> list[str]:
    out = []
    for f in sorted((ROOT / "apps").glob("*-web/vercel.json")):
        conf = json.loads(f.read_text())
        targets = [r.get("destination", "") for r in conf.get("rewrites", []) if r.get("source", "").startswith("/api")]
        targets += [r.get("dest", "") for r in conf.get("routes", []) if "/api" in r.get("src", "")]
        for target in targets:
            if TUNNEL_OR_LAPTOP.search(target):
                out.append(f"{f.relative_to(ROOT)}: /api is served by a tunnel or a laptop, not by the production API.")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundles", nargs="*", default=[], help="built web app directories to scan (dist/)")
    ap.add_argument("--tests", action="store_true", help="also run the payment test suite (needs the test database)")
    args = ap.parse_args()
    os.environ.setdefault("HG_ENV", "production")
    problems: list[str] = []
    try:
        from app.core.config import Settings
        from app.services import billing

        s = Settings()
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL  configuration could not be loaded: {type(exc).__name__}")
        return 1

    if s.payment_provider != "toss":
        problems.append(f"HG_PAYMENT_PROVIDER is '{s.payment_provider}', not toss.")
    if not s.is_production:
        problems.append(f"HG_ENV is '{s.env}', not production.")
    problems += billing.production_violations(s)
    problems += billing.architecture_violations(s)
    problems += catalogue_problems() + rail_problems(args.tests) + rewrite_problems()
    sold = set(json.loads((ROOT / "shared/plans.json").read_text())["currencies"])
    for m in billing.merchants(s):
        if m.configured and m.currency not in sold:
            problems.append(f"the {m.key} merchant settles {m.currency}, which no plan is sold in.")
    for key, mid in billing.EXPECTED_LIVE_MIDS.items():
        if billing.merchant(key, s).mid != mid:
            problems.append(f"expected live MID {mid} ({key}) is not configured.")
    if not s.live_payment_enabled:
        problems.append("HG_LIVE_PAYMENT_ENABLED is off: live payment is disabled.")
    verified = [k for k in billing.METHOD_KINDS if billing.capability(k, s) == "VERIFIED"]
    if not verified:
        problems.append("no payment method has HG_TOSS_CAPABILITY_* = VERIFIED: provider capability validation is missing.")
    problems += evidence_problems(verified, billing, s)
    if s.payment_provider == "toss":
        for k in verified:
            try:
                av = billing.availability(k, s=s)
            except Exception:  # noqa: BLE001 - reported below
                continue
            if not av.available:
                problems.append(f"{k} is VERIFIED but unavailable ({av.reason}).")

    secrets = [v for m in billing.merchants(s) for v in (m.secret_key, m.security_key) if v] + (
        [s.payment_token_encryption_key] if s.payment_token_encryption_key else [])
    for d in args.bundles:
        root = Path(d)
        if not root.is_dir():
            problems.append(f"bundle directory not found: {d}")
            continue
        for f in root.rglob("*"):
            if f.suffix not in (".js", ".mjs", ".html", ".css", ".map", ".json") or not f.is_file():
                continue
            text = f.read_text(errors="ignore")
            if SECRET_SHAPE.search(text):
                problems.append(f"a Toss secret-key-shaped string is in the browser bundle: {f}")
            if any(v in text for v in secrets):
                problems.append(f"a configured payment secret is in the browser bundle: {f}")

    app_dir = Path(__file__).resolve().parents[1] / "app"
    source = "\n".join(p.read_text() for p in app_dir.rglob("*.py"))
    for needle in FORBIDDEN_CALLS:
        if needle in source:
            problems.append(f"the server contains a forbidden payment call: {needle}")
    for f in app_dir.rglob("*.py"):
        if CONFIRM_CALL in f.read_text() and f.relative_to(app_dir).as_posix() != CONFIRM_HOME:
            problems.append(f"a one-time payment confirm outside the one-time rail's client: app/{f.relative_to(app_dir).as_posix()}")
        if CARD_CALL in f.read_text() and f.relative_to(app_dir).as_posix() != CARD_HOME:
            problems.append(f"a card-data billing-key call outside the card-form merchant's client: app/{f.relative_to(app_dir).as_posix()}")

    for k in billing.METHOD_KINDS:
        try:
            av = billing.availability(k, s=s)
        except Exception as exc:  # noqa: BLE001 - the rest of the configuration is not production-valid either
            print(f"  {k:<14} capability={billing.capability(k, s):<10} could not be evaluated ({type(exc).__name__})")
            problems.append(f"{k}: availability could not be evaluated ({type(exc).__name__}) — the server configuration is not production-valid.")
            continue
        print(f"  {k:<14} capability={billing.capability(k, s):<10} available={str(av.available):<5} {av.reason or ''}")
    if problems:
        print("\nPAYMENT RELEASE GATE: FAIL")
        for p in dict.fromkeys(problems):
            print(f"  - {p}")
        return 1
    print("\nPAYMENT RELEASE GATE: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
