"""PUBLIC LAUNCH gate for payments. Exits non-zero unless real billing-key charging is correctly switched on.

    HG_ENV=production .venv/bin/python scripts/payment_release_gate.py [--bundles ../apps/student-web/dist …]

Fails when:
  * the provider is not Toss, or HG_TOSS_ENV is not `live`;
  * any configured billing merchant carries a `test_` key, a non-live key, or a MID that is not the contracted one;
  * an expected live MID is missing;
  * HG_LIVE_PAYMENT_ENABLED is off;
  * no payment method is VERIFIED (capability validation missing), or one that is VERIFIED is still unavailable;
  * the billing-key envelope key is missing;
  * a Toss secret-shaped string, or any configured secret/security key, appears in a browser bundle;
  * the server still contains an ordinary-payment or raw-card call;
  * the environment is not `production`, or a payment callback / public origin is not a public https origin
    (localhost, a private address and a developer tunnel are refused);
  * the web apps' `/api` rewrite points at a tunnel or a laptop (that is where the charge would be made);
  * the USD/KRW catalogue, the generated JSON and the KRW migration disagree, or a price is not a positive integer;
  * a merchant settles a currency the plans are not sold in (nothing could ever be bought with it);
  * a VERIFIED method has no complete evidence record in docs/payments/live-capabilities.json, or a record names
    another MID or currency;
  * a safety property of the rail is missing from the source or from the test suite (billing-key sealing, durable
    CHARGING before the call, idempotency keys, purchase serialisation, unknown-outcome lookup, entitlement only
    after DONE, refund, webhook). `--tests` also runs those tests.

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
FORBIDDEN_CALLS = ('"/v1/payments/confirm"', "/v1/payments/key-in", "/v1/billing/authorizations/card", "requestPayment(")


ROOT = Path(__file__).resolve().parents[2]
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


def evidence_problems(verified: list[str], billing) -> list[str]:
    path = ROOT / "docs/payments/live-capabilities.json"
    if not path.is_file():
        return ["docs/payments/live-capabilities.json (live capability records) is missing."]
    records = json.loads(path.read_text()).get("methods") or {}
    out = []
    for k in billing.METHOD_KINDS:
        rec = records.get(k) or {}
        if rec.get("mid") != billing.EXPECTED_LIVE_MIDS[billing._KIND_MERCHANT[k][0]]:  # noqa: SLF001
            out.append(f"{k}: the capability record is not for the contracted MID.")
        missing = [f for f in ("registration_verified_on", "charge_verified_on", "charge_order_ref", "entitlement_verified_on") if not rec.get(f)]
        if k in verified and missing:
            out.append(f"{k} is VERIFIED without recorded live evidence ({', '.join(missing)}).")
    return out


def rewrite_problems() -> list[str]:
    out = []
    for f in sorted((ROOT / "apps").glob("*-web/vercel.json")):
        for r in json.loads(f.read_text()).get("rewrites", []):
            if r.get("source", "").startswith("/api") and TUNNEL_OR_LAPTOP.search(r.get("destination", "")):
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
    problems += evidence_problems(verified, billing)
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
            problems.append(f"the server contains a non-billing payment call: {needle}")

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
