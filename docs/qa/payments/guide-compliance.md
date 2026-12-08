# Payment integration — compliance with the owner-supplied Toss guides

Audit of 2026-12-08. **Source of truth:** the three guides the owner placed in `docs/` (read in full, every page, on
2026-12-08). They take precedence over any older Hangyul conclusion, including the 2026-11/12 notes in
`docs/payments/BILLING.md` §6 that international cards "cannot" be billed.

| File | Pages | What it specifies |
|---|---|---|
| `docs/해외카드_빌링 개발 가이드.pdf` | 5 | Foreign-issued card billing: currency-specific MID, no billing window, merchant-built card form, `POST /v1/billing/authorizations/card`, then `POST /v1/billing/{billingKey}` in the MID's currency |
| `docs/네이버페이_빌링(카드_머니).pdf` | 15 | Naver Pay billing (card / money): API 2024-06-01, `requestBillingAuth` CARD + DIRECT + NAVERPAY, `authKey` → `/v1/billing/authorizations/issue`, Billing / Payment objects |
| `docs/토스페이_빌링.pdf` | 11 | Toss Pay billing: API 2024-06-01, `requestBillingAuth` DIRECT + TOSSPAY, `authKey` exchange, Payment object (card or 통장) |

The domestic (Korean) card is not covered by these guides; it stays on the hosted billing window it already used and is
checked here for regressions only.

Tests named below live in `server/tests/test_v38_guide_compliance.py` (new), `test_v37_foreign_card_billing.py`,
`test_v33_billing.py` and `apps/student-web/src/pages/services-plans.test.tsx`. `npm run release:payment-gate` checks each
"source fact" listed in `server/scripts/payment_release_gate.py` (`RAIL_SOURCE`) and that every named test exists.

No key, billing key, customerKey, card number or customer identity appears in this document.

## 1. Foreign card — `해외카드_빌링 개발 가이드.pdf`

| # | Page / section | Requirement | Code | Test | Before | After |
|---|---|---|---|---|---|---|
| F1 | p.1 개요 1 | "통화(KRW, USD등)별로 MID가 구분" — one MID per currency | `services/billing.py` `EXPECTED_LIVE_MIDS["foreign"]="bill_talkoab1"`, `EXPECTED_CURRENCIES["foreign"]="USD"`, `production_violations` | `test_merchant_routing_is_server_side_and_currency_checked` | PASS (MID) / no currency check | PASS |
| F2 | p.1 개요 2 | "빌링결제창 사용 불가 … 카드정보 수취하는 화면을 직접 구현" | `REG_CARD_FORM`, `ForeignCardForm.tsx`, `POST /me/payment-methods/cards` | `test_an_international_card_is_registered_from_the_card_form_and_charged_once` | PASS | PASS |
| F3 | p.1 / BILLING §1 | The international card has no one-time window rail in the contracted architecture | `architecture_violations` (gate) refuses a configured `HG_TOSS_FOREIGN_CHECKOUT_*`; evidence record must be `BILLING_KEY / CARD_FORM` | `test_the_release_gate_holds_the_guide_architecture`, `test_the_release_gate_refuses_the_retired_window_rail_for_international_cards` | **FAIL** — gate and evidence expected `CHECKOUT` | PASS |
| F4 | p.2 흐름 | Server issues the billing key and stores it; server requests approval | `register_card` → `BillingClient.issue_with_card` → `_store_issued` (sealed) → `pay_order` → `charge` | v37 suite | PASS | PASS |
| F5 | p.2 1단계 table | **해외발급 카드: 카드번호 + 유효기간** (birth date is the domestic row) | `CardInput(number, expiry_month, expiry_year)` only; `_CARD_FIELDS` refuses `birth_date` / `card_password`; form has no birth-date field | `test_foreign_card_registers_with_number_and_expiry_only`, `test_foreign_card_refuses_korean_card_credentials`, web: "no Date of birth / password field" | **FAIL** — form required date of birth and sent `customerIdentityNumber`; server accepted `cardPassword` | PASS |
| F6 | p.2 sample vs table | The curl sample carries `cardPassword` and `customerIdentityNumber`; the table and the p.3 parameter list do not | Resolved for the table + parameter list (priority: table → parameter definition → live MID). Only a live `bill_talkoab1` answer could prove otherwise; none exists yet | regression test above pins the 4-field body | open question | **RESOLVED (pending live confirmation)** |
| F7 | p.2 ⚠️ | Issuance makes a ~₩100 validation payment, cancelled at once (USD shop: ₩100 equivalent) | `billing.card.validationHold` (ko/en) shown in the form before submit | web test "charges a small amount … cancels it right away" | **FAIL** — not explained | PASS |
| F8 | p.2 요청 | `POST https://api.tosspayments.com/v1/billing/authorizations/card`, Basic auth with the secret, JSON | `issue_with_card` | `test_foreign_card_registers_with_number_and_expiry_only` (URL, method, headers) | PASS | PASS |
| F9 | p.3 customerKey | Random, non-guessable, 2–300 chars, `[A-Za-z0-9-_=.@]` | `new_customer_key()` = `hgc_` + 43 chars CSPRNG, one per user | v33 `test_registration_hands_the_browser_a_client_key_and_an_opaque_customer_key_only` | PASS | PASS |
| F10 | p.3 cardNumber | "최대 길이는 20자"; live needs the full valid number | server 13–19 digits + Luhn; form up to 19 | `test_foreign_card_refuses_korean_card_credentials` (13 and 19 digits accepted) | **FAIL** — 14–16 only | PASS |
| F11 | p.3 응답 | 200 → Billing object (`customerKey`, `billingKey`, `card`, `mId`) | `issued_problem`: customerKey must equal (missing = mismatch), `mId` must be the merchant's, card echo required; refusal revokes the key | `test_a_billing_object_for_another_customer_mid_or_wallet_is_refused_and_revoked` | **FAIL** — missing customerKey accepted, MID unchecked, no revoke | PASS |
| F12 | p.3 응답 | Store billingKey; keep masked card data only | AES-256-GCM `crypto.seal(…, aad=user id)`, `•••• last4`, brand, issuer code | v37 `test_the_card_never_reaches_a_log_a_response_or_the_database` | PASS | PASS |
| F13 | p.4 2단계 | **"통화(currency) 값은 별도로 입력하지 않으며 … MID에 계약된 통화로 자동 처리"** | `charge()` body = `customerKey, amount, orderId, orderName` (+ optional email/name); never `currency` | `test_billing_approval_sends_no_currency_and_whole_dollars` | **FAIL** — sent `currency: "USD"` | PASS |
| F14 | p.4 2단계 | "통화가 다른 경우에도 … 경고 없이 결제가 진행될 수 있으므로" — order currency must equal the MID's | `charge()` refuses `CURRENCY_MISMATCH` before any request; `availability(currency=…)`; production refuses a merchant currency ≠ contracted | `test_merchant_routing_is_server_side_and_currency_checked` | PASS (guard) | PASS |
| F15 | p.4–5 | Amount unit: sample `amount: 100` → `currency: USD, totalAmount: 100` (major unit) | `to_provider_amount(17900,"USD") == 179` (int); read back ×100 | `test_usd_prices_are_never_sent_in_cents` | partial — sent `179.0` (float) | PASS |
| F16 | p.5 | Verify `status`, `orderId`, `totalAmount`, `currency`, `mId` before activation | `_matches`: amount, currency, **orderId equal**, **mId equal** | `test_a_payment_for_another_order_id_or_mid_is_not_accepted` | **FAIL** — orderId could be missing; mId unchecked | PASS |
| F17 | p.5 `isPartialCancelable` | Partial refund only when allowed | Operations refund → Toss decides; MID currency used (no `currency` field) | v33 refund tests | PASS (cancel sent `currency` for USD — removed with F13) | PASS |

## 2. Naver Pay — `네이버페이_빌링(카드_머니).pdf`

| # | Page / section | Requirement | Code | Test | Before | After |
|---|---|---|---|---|---|---|
| N1 | p.1 | API version **2024-06-01** | The version is a per-merchant setting in Toss's developer centre (not a request header — docs.tosspayments.com/reference/versioning). `EASY_PAY_API_VERSION`; every easy-pay Payment answer's `version` is checked (`_note_api_version` → ops event); live evidence must record `api_version` | `test_easy_pay_payment_in_another_api_version_is_reported`, gate evidence test | **FAIL** — never checked | PASS (code) / merchant setting to confirm |
| N2 | p.1 MID별 노출 수단 | Card-only / money-only / combined decided by the MID; SDK call identical | No card/money parameter is sent; evidence field `mid_instruments` | — | PASS | PASS (MID type: owner/Toss to confirm) |
| N3 | p.2–3 SDK V2 | `TossPayments(ck).payment({customerKey}).requestBillingAuth({method:'CARD', successUrl, failUrl, flowMode:'DIRECT', easyPay:'NAVERPAY'})` | `_BILLING_AUTH[NAVER_PAY]`, `lib/billing.ts openPaymentMethodRegistration` (SDK `v2/standard`, which carries `payment()`) | `test_easy_pay_registration_is_direct_with_its_own_wallet`, web one-click test | PASS | PASS |
| N4 | p.3 successUrl/failUrl | Must include the origin | `HG_TOSS_RETURN_ORIGIN` + `/services/payment-methods/return?registration=…`; production requires public https | same | PASS | PASS |
| N5 | p.4 §2 | success: `customerKey` must equal the one passed; `authKey` one-time | `complete_registration`: student's customerKey compared; registration PENDING/expiry/ownership; reload returns the saved method, no second issuance | v33 `test_a_return_with_someone_elses_customer_key_issues_nothing`, `test_reloading_the_return_url_issues_one_key`, `test_a_registration_belongs_to_one_student` | PASS | PASS |
| N6 | p.4 fail | `?code&message` | `/registrations/{id}/fail` → category; raw code to audit only | v33 `test_the_student_closing_the_window_is_a_cancellation_not_an_error` | PASS | PASS |
| N7 | p.4–5 §3 | `POST /v1/billing/authorizations/issue {authKey, customerKey}` server-side | `BillingClient.issue` | `test_easy_pay_billing_object_without_card_is_accepted` | PASS | PASS |
| N8 | p.5–6 Billing 객체 | `method: 간편결제`, **`card: null` always**, `easyPay.provider` | `_issued` needs no card for easy pays; `issued_problem` requires provider = 네이버페이/NAVERPAY for Naver Pay | `test_easy_pay_billing_object_without_card_is_accepted`, `…refused_and_revoked` | partial — no card required ✓, provider unchecked | PASS |
| N9 | p.5 | "발급 응답만으로는 카드/머니를 구분할 수 없습니다. MID 설정으로 판단" | Nothing is inferred at issuance | — | PASS | PASS |
| N10 | p.6–7 §4 | `POST /v1/billing/{billingKey}` with `customerKey, amount, orderId (6–64, [A-Za-z0-9-_]), orderName (≤100)` | `charge()`; orderId `<order hex>-<attempt>` (35 chars); orderName ≤100 | `test_billing_approval_sends_no_currency_and_whole_dollars` | PASS | PASS |
| N11 | p.7–11 §5 | Card payment: `card` object, `easyPay.amount 0`; money: `card: null`, `easyPay.amount` = paid | `_charge` reads `totalAmount`/`currency` (both shapes); `funding_of` → `CARD`/`MONEY` stored as `hg_funding` | `test_naver_pay_money_payment_with_null_card_pays_once` | partial — parsed, funding not recorded | PASS |
| N12 | p.11–13 Payment 객체 | `status` DONE / ABORTED / EXPIRED …; `paymentKey` must be stored | `_settle_attempt`, `pay.provider_ref = paymentKey` | v33 suite | PASS | PASS |
| N13 | p.13 `isPartialCancelable` | false → full cancel only | Toss refuses a partial cancel; Operations sees the refusal | v33 `test_a_refused_refund_leaves_the_order_paid` | PASS | PASS |

## 3. Toss Pay — `토스페이_빌링.pdf`

| # | Page / section | Requirement | Code | Test | Before | After |
|---|---|---|---|---|---|---|
| T1 | p.1 | API version 2024-06-01 | as N1 | as N1 | **FAIL** | PASS (code) / merchant setting to confirm |
| T2 | p.1–2 | `requestBillingAuth` with `flowMode: 'DIRECT'`, `easyPay: 'TOSSPAY'` (V1 sample; V2 equivalent as N3) | `_BILLING_AUTH[TOSS_PAY]` | `test_easy_pay_registration_is_direct_with_its_own_wallet` | PASS | PASS |
| T3 | p.2 §2 | customerKey check; one-time authKey | as N5 | as N5 | PASS | PASS |
| T4 | p.2 §3 | `POST /v1/billing/authorizations/issue` | as N7 | as N7 | PASS | PASS |
| T5 | p.3 Billing 객체 | `card: null`, `easyPay.provider` 토스페이 | as N8 (provider must be 토스페이/TOSSPAY) | `…refused_and_revoked` (Naver Pay key on Toss Pay refused) | partial | PASS |
| T6 | p.3–4 §4 | `POST /v1/billing/{billingKey}`, `amount` integer, customerKey/orderId/orderName | as N10 (KRW integers) | as N10 | PASS | PASS |
| T7 | p.4–6 | Card-funded (`card` + `easyPay.amount 0`) or 통장 (`card: null`, `easyPay.amount`) | `funding_of` | `test_naver_pay_money_payment_with_null_card_pays_once` (Toss Pay 통장 case) | partial | PASS |

## 4. Cross-cutting (all rails)

| Rule | Code | Test | Result |
|---|---|---|---|
| One explicit click → one `requestBillingAuth`; never on render, effect or re-render | `PaymentCheckout.add` / `PaymentMethods.add` (busy guards), `lib/billing.openPaymentMethodRegistration` | web `%s: one explicit click opens one requestBillingAuth` (double-click + click → 1 call) | PASS |
| MID routing server-side only | `_KIND_MERCHANT`; `RegistrationIn` / `CheckoutIn` forbid extra fields | `test_merchant_routing_is_server_side_and_currency_checked`, `…registration_is_direct…` (`mid` in body → 422) | PASS |
| Server-authoritative prices (USD 179/349/599, KRW 239,000/469,000/799,000) | `shared/plans.json`, `/me/orders` | `test_usd_prices_are_never_sent_in_cents`, v35 suite | PASS |
| Billing key encrypted, never returned / logged | `crypto.seal`, `IssuedKey.__repr__`, log redaction | v33 `test_a_billing_key_is_sealed_at_rest_and_is_not_a_payment` | PASS |
| Exactly once: double click, two tabs, duplicate callback, duplicate `/pay`, timeout, restart, sweep | advisory lock, CHARGING before call, idempotency keys, `_resolve_open_attempts` | v33 / v35 suites | PASS |
| Unknown outcome → "결제 상태를 확인하고 있어요", no second charge | 202 `PAYMENT_PENDING_CONFIRMATION` | v33 `test_an_unknown_outcome_blocks_a_second_charge_until_it_is_known` | PASS |
| Provider error text never primary UI | categories → `billing.fail.*` | v33 `test_provider_refusals_become_sentences_a_student_can_act_on` | PASS |
| Registration ≠ payment in UI copy | `billing.card.secure` "Adding a card doesn't charge it", consent line on pay | web card-form test (`payOrder` not called on registration) | PASS |

## 5. Not provable from the repository

These need the production payment host and an owner-approved controlled transaction. Until then, every method's
`docs/payments/live-capabilities.json` record has empty evidence fields.

1. `bill_talkoab1` accepts card number + expiry only (F6) and settles USD (F1/F15): the first live registration and
   charge show this.
2. `bill_talkspm0` is set to API version 2024-06-01 in Toss's developer centre (N1/T1), and whether its Naver Pay is
   card-only, money-only or combined (N2).
3. A real registration, charge, entitlement and cancellation per method.
