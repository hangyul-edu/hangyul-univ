# Payments — one-time purchases on a billing key (Korean methods in KRW, international card in USD)

> **Current state 2026-12-08 — the owner-supplied Toss guides in `docs/` are the source of truth.**
> `docs/해외카드_빌링 개발 가이드.pdf`, `docs/네이버페이_빌링(카드_머니).pdf` and `docs/토스페이_빌링.pdf` were read in full
> and the code compared clause by clause: [`docs/qa/payments/guide-compliance.md`](../qa/payments/guide-compliance.md).
> All four methods are one architecture: **a billing key charged once per purchase.** The international card is the
> foreign-card 자동결제 MID `bill_talkoab1` (USD) with Hangyul's own card form — **card number + expiry only** (the guide's
> requirement table; no date of birth, no card password) — and the billing approval sends **no `currency`** (the MID's
> contracted currency applies). Toss Pay / Naver Pay register with `requestBillingAuth` CARD + DIRECT + TOSSPAY / NAVERPAY on
> API version 2024-06-01. The earlier conclusion that "Toss billing takes domestic cards only, so international cards need
> the one-time window" is **superseded** by the contracted foreign-card guide; the window rail is retired (its code is
> dormant and the release gate refuses a configured `HG_TOSS_FOREIGN_CHECKOUT_*`). **No method is live verified.**
> Sections below that describe the window are kept as history and marked "(window, retired)".

Canonical description of how Hangyul Univ takes money. Supersedes `TOSS_FOREIGN_CARD_REVIEW.md` (a dated V17/V21
record of the retired one-time and key-in routes, kept for history only).

No key of any kind appears in this file, and none may be added.

## 1. Owner decisions

| | |
|---|---|
| Commercial model | **One-time purchases.** Plans and add-ons are bought once. No subscription, no renewal date, no scheduler — on either rail. |
| Rail: Korean card, Toss Pay, Naver Pay | **Billing key.** Register a payment method → Toss issues a billing key → the server charges that key **once** for the order amount → PAID → the entitlement switches on. |
| Rail: international card (2026-12-04, guide-aligned 2026-12-08) | **Billing key, registered with Hangyul's card form** (card number and expiry MM/YY only → server → `POST /v1/billing/authorizations/card` → sealed key; Toss charges the USD equivalent of ₩100 to validate the card and cancels it at once), then charged once like a Korean card, at the USD price, on `bill_talkoab1`. |
| Rail: international card (window deployment, 2026-12-03 — **retired 2026-12-08**) | **Toss-hosted one-time payment window, international cards only.** The order is priced in USD → the student confirms the one-time amount → Toss's 결제창 opens with `card.useInternationalCardOnly` → return URL → the server confirms the payment **once** (`POST /v1/payments/confirm`) for the order's amount → PAID → entitlement. This replaces the billing key for `FOREIGN_CARD` only, because Toss's automatic payment does not take foreign cards (§6). |
| Fallback | **None.** A method is never moved to the other rail at run time; a method whose merchant cannot do its rail is unavailable (a half-configured `HG_TOSS_FOREIGN_BILLING_*` makes international cards unavailable — it does not send them to the window). There is no key-in (`/v1/payments/key-in`); the only card form is the international card's registration form. |
| Prices | Two fixed lists: USD $179 / $349 / $599 (international card) and **KRW ₩239,000 / ₩469,000 / ₩799,000** (Korean methods, owner-approved 2026-11-29). No exchange rate. The method's merchant currency decides the list ([SERVICE_CATALOG.md](../SERVICE_CATALOG.md)); the currency is fixed when the order is created and never converted. |
| Upgrades | Still refused (`UPGRADE_POLICY_REQUIRED`) until the owner approves an upgrade pricing rule. |
| Refunds | Technically available (Toss cancel API against the payment's `paymentKey`, on the merchant that took it — either rail). **No refund schedule is approved**, so the amount is always entered by a person in Operations; students cannot name their own refund. |

A billing key is a payment-method token. It is charged only when its owner presses pay on a specific order. An
international card is never saved: each purchase is one window, one confirm.

## 2. Merchants

| Method (customer wording) | Kind | Rail | Merchant | Live MID | Settles |
|---|---|---|---|---|---|
| Korean card | `DOMESTIC_CARD` | BILLING_KEY | `domestic` | `bill_talko18s0` | `HG_TOSS_DOMESTIC_BILLING_CURRENCY` (default KRW) |
| International card | `FOREIGN_CARD` | BILLING_KEY (card form) | `foreign` | `bill_talkoab1` | `HG_TOSS_FOREIGN_BILLING_CURRENCY` (default USD) |
| International card (window deployment — retired) | `FOREIGN_CARD` | CHECKOUT | `foreign_checkout` | none: not part of the contracted architecture (`HG_TOSS_FOREIGN_CHECKOUT_MID`; must not be a `bill_*` 자동결제 MID) | `HG_TOSS_FOREIGN_CHECKOUT_CURRENCY` (default USD) |
| Toss Pay / Naver Pay | `TOSS_PAY` / `NAVER_PAY` | BILLING_KEY | `easypay` | `bill_talkspm0` | `HG_TOSS_EASYPAY_BILLING_CURRENCY` (default KRW) |

The card-form merchant is configured with `HG_TOSS_FOREIGN_BILLING_{MID,SECRET_KEY,SECURITY_KEY,CURRENCY}` (`CLIENT_KEY` is
optional: it is called server-to-server only and no browser receives anything of it). Whenever its MID or secret key is
set, `FOREIGN_CARD` belongs to it.

The window merchant is configured with `HG_TOSS_FOREIGN_CHECKOUT_{MID,CLIENT_KEY,SECRET_KEY,SECURITY_KEY,CURRENCY}`
(each secret may be a `…_FILE` mount, like every secret in `server/app/core/config.py`). Its keys are the 결제창 "API 개별
연동" pair (`test_ck`/`test_sk`, `live_ck`/`live_sk`); Toss: "주문서형, 결제창형 연동 시크릿 키(`test_gsk`, `live_gsk`)로는
[`GET /v1/payments/orders/{orderId}`를] 호출할 수 없습니다", and the reconciliation below needs that lookup. The former
`HG_TOSS_FOREIGN_BILLING_*` variables are read again since 2026-12-04 (card form, above).

One MID settles one currency (Toss: "하나의 MID는 하나의 통화만 가질 수 있어요"). An order is charged only on a
merchant whose currency equals the order's own. Nothing is converted, and no price is invented.

Registration calls (billing rail; Toss's published SDK types, `@tosspayments/tosspayments-sdk` ≥ 2.5.0, read 2026-11-29): a
card is `requestBillingAuth({ method: 'CARD' })`; Toss Pay and Naver Pay are `{ method: 'CARD', flowMode: 'DIRECT', easyPay:
'TOSSPAY' | 'NAVERPAY' }`. One-time window (international card): `TossPayments(clientKey).payment({ customerKey }).requestPayment({
method: 'CARD', amount: { currency: 'USD', value }, orderId, orderName, successUrl, failUrl, card: { useInternationalCardOnly: true,
flowMode: 'DEFAULT', useEscrow: false, useCardPoint: false, language } })`. The server builds these (`auth_request` /
`request`); the browser passes them through.

## 3. Flow and state machine

```
BILLING_KEY
POST /me/orders                               plan + payment method; server prices the order           PAYMENT_METHOD_REQUIRED | BILLING_KEY_READY
POST /me/payment-methods/registrations        returns SDK url + client key + opaque customerKey   BILLING_AUTH_PENDING
   browser → Toss hosted registration (requestBillingAuth) → /services/payment-methods/return?authKey&customerKey
POST …/registrations/{id}/complete            server: POST /v1/billing/authorizations/issue, seals the key   BILLING_KEY_READY
POST /me/orders/{id}/pay                      server: POST /v1/billing/{billingKey} once          CHARGING → PAID | FAILED

BILLING_KEY, international card (card form — no hosted window)
POST /me/orders  {payment_method_kind: FOREIGN_CARD}   server prices the order in USD          PAYMENT_METHOD_REQUIRED
POST /me/payment-methods/cards                {card_number, expiry_month, expiry_year, order_id}   (해외카드 가이드 p.2: 카드번호 + 유효기간)
                                              server: POST /v1/billing/authorizations/card once, seals the key   BILLING_KEY_READY
POST /me/orders/{id}/pay                      as above, on bill_talkoab1 in USD                    CHARGING → PAID | FAILED

CHECKOUT (international card)
POST /me/orders  {payment_method_kind: FOREIGN_CARD}   server prices the order in USD                  CHECKOUT_READY
POST /me/orders/{id}/checkout                 consent + echoed amount checked; opens attempt N     CHECKOUT_PENDING
   browser → Toss one-time window (requestPayment, international cards only)
           → /services/payment/return?order&attempt&result=success&paymentKey&orderId&amount
           → /services/payment/return?order&attempt&result=fail&code&message
POST /me/checkout/{attempt}/confirm           URL amount/orderId checked; server: POST /v1/payments/confirm once   CHARGING → PAID | FAILED
POST /me/checkout/{attempt}/fail              closes an unconfirmed attempt; customer-safe category back           CHECKOUT_READY
```

`Order.status` stays the coarse fact (PENDING / PAID / FAILED / CANCELLED / REFUNDED); `Order.payment_state` is
one of `PENDING, PAYMENT_METHOD_REQUIRED, BILLING_AUTH_PENDING, BILLING_KEY_READY, CHECKOUT_READY, CHECKOUT_PENDING,
CHARGING, PAID, FAILED, CANCELLED, REFUNDED, PARTIALLY_REFUNDED`. `CHARGING` is the *reconciling* state on both rails:
a charge or confirm was sent and its outcome is not known here. Each attempt is a `payments` row with its own
`provider_order_id` (`<order hex>-<attempt>`, unique by index), `rail` (`BILLING_KEY | CHECKOUT`) and `method_kind`
(migration `v36fcheckout01`); window attempts move `CHECKOUT → CHARGING → PAID | FAILED | REVIEW`, or `CANCELLED` when the
window was closed or another attempt paid the order first.

**Issuing a billing key never activates anything, and neither does a return from the window; only a payment Toss
reports as DONE for exactly the stored amount and currency does.**

Rules enforced in `server/app/api/v1/billing.py` (tests: `server/tests/test_v33_billing.py`, `test_v35_krw_prices.py`,
`test_v36_foreign_checkout.py`):

- **One open plan order per student.** The same choice again is the same order; a different choice cancels the earlier
  one; while one is CHARGING or under review nothing else can be ordered. A per-student advisory lock serialises order
  creation, payment, window start and confirm, and both `pay` and `confirm` refuse a plan order when a plan is already
  active — two tabs cannot pay twice.
- **Amount.** The server derives plan, price, currency and catalogue version. The browser echoes the amount it
  displayed (`pay`, `checkout`); a mismatch is refused (`AMOUNT_MISMATCH`) before the provider is asked. On the window
  rail the `amount` and `orderId` Toss appends to the success URL are compared with the order and the attempt; a
  mismatch confirms nothing (the window's authentication lapses at Toss, uncharged). The figure sent to Toss is always
  the order's, and the provider's answer must match its amount and currency again.
- **Consent.** `pay` and `checkout` require `one_time_confirmed`; the screen shows service, amount, currency, "one-time
  payment", the method and the refund-terms link next to the button ("해외카드로 결제" / "Pay with an international card"
  on the window rail — never "add card" wording for it).
- **Idempotency / exactly once.** Row lock on the order (and on the attempt); `CHARGING` committed *before* the network
  call; one provider order id per attempt and one `Idempotency-Key` per attempt (`hg-charge-<order>-<attempt>`,
  `hg-confirm-<provider order id>`); any attempt with an unknown outcome is settled by asking Toss before a new attempt
  is allowed. Double-click, reload of the return URL, a second tab's window, replayed requests, timeout, server restart
  and worker retry converge on one payment and one entitlement. A window attempt that comes back after another attempt
  paid the order is closed `SUPERSEDED` and never confirmed.
- **Mismatch.** A provider payment that is not the order's amount and currency activates nothing, is marked `REVIEW`, raises
  an ops event, and blocks any further charge for that student until a person has looked (`PAYMENT_UNDER_REVIEW`).
- **Unknown outcome.** A timeout, **any 5xx**, `DUPLICATED_ORDER_ID` / `ALREADY_PROCESSED_PAYMENT` /
  `IDEMPOTENT_REQUEST_PROCESSING` or an unfinished provider status (Toss: "5xx 응답으로 끝났더라도 요청이 처리됐을 수 있어요 …
  결제 조회 API로 status를 먼저 확인하세요") marks nothing: the order stays `CHARGING`, the client gets 202
  `PAYMENT_PENDING_CONFIRMATION` and says "결제 상태를 확인하고 있어요." / "We're checking your payment status.", and the
  next request, the receipt poll (`GET /me/orders/{id}`), `/me/services`, the webhook or the worker sweep (`reconcile_all`)
  asks Toss (`GET /v1/payments/orders/{orderId}`). On the window rail, a lookup that finds the payment still
  authenticated-but-unapproved (`IN_PROGRESS`) re-sends the confirm with the **same** idempotency key (one approval at most);
  past Toss's validity (35 min used here; Toss documents both "10분" for confirming and "30분" for EXPIRED) it is FAILED.
  The customer is told "not charged" only when the server holds a provider refusal, a closed window, or a confirm it never
  sent.
- **Failures shown to the customer** (window rail): `PAYMENT_CANCELLED`, `CARD_DECLINED`, `AUTH_FAILED`,
  `PROVIDER_UNAVAILABLE`, `PAYMENT_FAILED` — a calm title, one sentence, "다시 결제". Toss's code and message go to the
  audit log (`order.checkout_failed` / `order.charge_failed`: `provider_code`, `provider_message`), never to the browser.
- **Webhook** `POST /api/v1/payments/webhooks/toss`: deduplicated by body hash, signature checked when present
  (`tosspayments-webhook-signature`, any configured merchant's key), and used only as a prompt to query Toss with the
  merchant's secret key. An event for a payment this server never started is recorded as `UNKNOWN_PAYMENT` and raises an
  ops event. `BILLING_DELETED` closes the saved method.
- **Deleting a method** deletes the billing key at Toss (`DELETE /v1/billing/{billingKey}`) and then locally; a
  revoked row has no ciphertext and cannot be charged. Rows of kind `FOREIGN_CARD` from before the one-time rail are
  never chargeable, and a `FOREIGN_CARD` registration is refused (`CHECKOUT_ONLY`).
- **Refund** `POST /api/v1/agency/orders/{id}/refund` (Operations): Toss cancel against the payment key on the merchant
  that took it (either rail); full or partial; refund-derived idempotency key; a full refund ends the engagement.

## 4. Credentials

- `customerKey`: `hgc_` + 43 characters of CSPRNG output, one per user (`payment_customers`), derived from nothing. The
  window rail passes the same opaque key to `payment({ customerKey })`.
- Billing key: AES-256-GCM (`app/core/crypto.py`, `HG_PAYMENT_TOKEN_ENCRYPTION_KEY`), bound to the owning user id;
  never returned by any API, never logged. A keyed fingerprint allows matching without decryption. The window rail
  stores no credential (only Toss's `paymentKey`, as the refund reference), so it does not need the envelope key.
- Secret and security keys: server environment / secret store only. The **client** key reaches a browser only from
  the registration / checkout endpoints, for the one merchant being used.
- Card data: Korean methods and the window are typed on Toss's hosted pages and never reach Hangyul. The international
  card form (`apps/student-web/src/components/ForeignCardForm.tsx`) posts the card number and expiry — nothing else
  (해외카드 가이드 p.2 "해외발급 카드: 카드번호 + 유효기간") — to `POST /me/payment-methods/cards` over TLS. Before the
  card is added the form says Toss charges a small validation amount (the USD equivalent of ₩100) and cancels it at once. The server checks it by hand (not a pydantic model — FastAPI's
  422 would echo the input), relays it once (`BillingClient.issue_with_card`, the only place
  `/v1/billing/authorizations/card` appears; the request dict is cleared afterwards; `CardInput` redacts itself in
  `repr`), and keeps only Toss's network, issuer code and last four digits. The card is in no table, audit row,
  analytics event, log line or response (`tests/test_v37_foreign_card_billing.py`). A refusal names the field to fix,
  never its value. Five failed card registrations in an hour close the form for that student (card-testing bound), on
  top of the per-student/per-IP request limiter. No CVC, date of birth or card password is collected: a body
  carrying `birth_date` / `card_password` is refused (422), and the request to Toss holds `customerKey`, `cardNumber`,
  `cardExpirationYear`, `cardExpirationMonth` only (`test_v38_guide_compliance.py`). **PCI DSS:** card data now transits
  Hangyul's servers (not stored) — confirm the applicable SAQ with Toss / the acquirer.
- Logs: the redaction filter masks `Authorization`, Basic credentials, Toss key shapes, `authKey`, `billingKey`,
  `customerKey`, card-shaped numbers and the billing-key path segment; `httpx` request logging is raised to WARNING.

## 5. Modes and gates

| Setting | Meaning |
|---|---|
| `HG_TOSS_ENV=test\|live` | Never inferred. `test` requires `test_` keys, `live` requires `live_` keys; a mismatch makes the method unavailable (`MODE_MISMATCH`) — live never falls back to test. |
| `HG_LIVE_PAYMENT_ENABLED` | Master switch for charging real money. Live keys alone do not charge. |
| `HG_TOSS_CAPABILITY_<METHOD>` | `UNVERIFIED \| VERIFIED \| BLOCKED`. A live method is offered only when `VERIFIED` — `HG_TOSS_CAPABILITY_FOREIGN_CARD` gates the one-time window. |
| `HG_ENV=production` | Refuses to start with Toss unless env is live, every configured merchant has live keys and a security key, each 자동결제 merchant has its contracted MID, the window merchant's MID is not a 자동결제 MID, the envelope key exists (when a billing merchant is configured), and `HG_TOSS_RETURN_ORIGIN` / `HG_PUBLIC_API_ORIGIN` are public https origins (not localhost, not a tunnel). |
| Demo provider | Development only: refused in production **and** for any request naming a public host (a tunnelled development server cannot hand out plans for free). |

Tools:

- `npm run payments:probe` — per merchant, without charging: does the secret authenticate; for 자동결제 merchants, does
  the merchant accept a billing-key issuance request (a deliberately invalid `authKey`). The window merchant gets the
  authentication check only. Prints MIDs, HTTP statuses and Toss error codes only.
- `npm run release:payment-gate` — the public-launch gate. Fails on a test key in production config, live payment
  disabled, a missing expected 자동결제 MID, missing capability verification, a secret in a browser bundle, a raw-card
  call, a `/v1/payments/confirm` call anywhere but the window merchant's client, a non-production environment, a
  localhost/tunnel callback or `/api` rewrite, a USD/KRW catalogue that disagrees with the migration, a merchant currency
  no plan is sold in, a missing safety property of either rail or its tests, or a `VERIFIED` method without a complete
  record in [`live-capabilities.json`](live-capabilities.json). Since 2026-12-08 it also fails when the configuration departs
  from the guides (`billing.architecture_violations`: no foreign-card 자동결제 merchant, a window merchant still configured,
  an easy pay that is not DIRECT + its own easyPay code, a merchant currency ≠ its MID's), when a guide clause is missing
  from the source (`RAIL_SOURCE`), and when an evidence record is not `BILLING_KEY` on the contracted MID and currency or
  lacks environment / registration / charge / order / entitlement / commit (and `api_version` 2024-06-01 for an easy
  pay). `--tests` runs the payment suites.

**Setting a capability to VERIFIED** requires, on the production payment host, one controlled real transaction for
that method. That transaction is made by a Hangyul staff student account listed in `HG_TOSS_INTERNAL_TESTER_EMAILS`
(comma-separated): with live keys and `HG_LIVE_PAYMENT_ENABLED=true`, an `UNVERIFIED` method is offered to those
accounts only (customers still see `CAPABILITY_UNVERIFIED`; `BLOCKED` stays blocked for everyone). It is real money.
Remove the address once the method is `VERIFIED`. Billing key: registration → billing key issued → sealed credential stored → the smallest real catalogue
amount charged once → payment visible as LIVE in the Toss merchant console → order PAID → one entitlement → optional
refund. International card: the same, registered from the card form with a real non-Korean card on `bill_talkoab1`
(the ₩100-equivalent validation hold appears and is cancelled) and charged in USD. Toss Pay / Naver Pay: record the
Payment object's `version` (must be 2024-06-01) and whether it was card- or money-funded. Record the non-secret
evidence (date, MID, order reference, Toss status, commit) in §6 and `live-capabilities.json`.

## 6. Live capability results

**Status 2026-12-08: no live capability is verified.** The implementation matches the three owner-supplied guides
([guide-compliance.md](../qa/payments/guide-compliance.md)); what remains is a production payment host and one controlled
live transaction per method. Since 2026-12-30 the production `/api` reaches the AWS production host, with live payments
switched off (`HG_LIVE_PAYMENT_ENABLED=false`) until the owner approves them.

*History (2026-12-03):* no live capability is verified, and nothing is live. The international-card one-time rail is
**implemented and tested against a deterministic provider fake, but NOT LIVE VERIFIED**: no live or test key for a
window merchant exists on this machine, the owner has not yet supplied the window MID, and the merchant's capability
(international cards, USD settlement on the 결제창) could not be measured from here.

Earlier record (2026-11-29), still true: no live credential and no production payment host is reachable from the
release workspace; `npm run payments:probe` → every method `PROVIDER_NOT_TOSS`; `npm run release:payment-gate` → **FAIL**
for configuration facts only.

Toss documentation read 2026-11-29 (billing) and 2026-12-03 (one-time window), docs.tosspayments.com:

- (read 2026-12-04) `POST /v1/billing/authorizations/card` (카드 정보로 빌링키 발급): body `customerKey`, `cardNumber` (14–16),
  `cardExpirationYear`, `cardExpirationMonth`, `customerIdentityNumber` ("생년월일 6자리(`YYMMDD`) 혹은 사업자등록번호 10자리"),
  `cardPassword` ("카드 비밀번호 앞 두 자리"), optional `customerName` / `customerEmail`; "본인인증은 직접 구현해야 합니다." The
  reference marks `customerIdentityNumber` and `cardPassword` 필수 without a foreign-card exception; the card form sends
  the date of birth and omits the password (foreign cards have none). If the live merchant refuses that, the server
  answers `CARD_PASSWORD_INVALID` / `KEY_ISSUE_FAILED` and nothing is charged. Errors mapped to a field:
  `INVALID_CARD_NUMBER`, `INVALID_CARD_EXPIRATION`, `INVALID_CARD_IDENTITY`, `INVALID_BIRTH_DAY_FORMAT`,
  `INVALID_CARD_PASSWORD`. No billing-key lookup API exists, so an issuance that times out cannot be reconciled: it
  leaves at most an unused key at Toss and nothing charged.

- Foreign cards and billing: "현재 자동결제 결제수단은 국내에서 발급한 카드만 지원합니다. 해외카드, 해외결제는 지원하지 않습니다."
  — the reason for the one-time rail.
- `sdk/v2/js/payment` (결제창 구버전, `payment().requestPayment`): `card.useInternationalCardOnly` — "`true`로 설정하면
  해외카드 결제가 가능한 다국어 결제창이 열립니다"; `card.language` — "`KO`(한국어), `EN`(영어), `JA`(일본어), `ZH`(중국어) 중
  하나로 설정할 수 있어요", omitted → chosen from the payment currency; success URL gains `paymentKey`, `orderId`, `amount`;
  fail URL gains an error code and message. **The same page states "일반결제는 `KRW`만 지원합니다. 해외 간편결제(PayPal)는
  `USD`만 지원합니다."**
- `guides/v2/learn/foreign-payment`: "해외 카드의 다통화 결제(USD, JPY 등)는 별도 계약이 필요해요"; "하나의 MID는 하나의 통화만
  가질 수 있어요"; the USD MID supports overseas cards (USD) and PayPal; card-company review "계약 등록일로부터 영업일 10~14일".
  The guide describes the 주문서형/결제창형 (widget, `setAmount` + `variantKey`) integration; it does not mention
  `useInternationalCardOnly` or the 결제창(구버전) call this rail uses.
- `reference` (결제 승인): body `paymentKey`, `orderId`, `amount`; "결제 인증이 유효한 10분 안에 상점에서 결제 승인 API를 호출하지
  않으면 해당 결제는 만료됩니다"; statuses `READY, IN_PROGRESS, WAITING_FOR_DEPOSIT, DONE, CANCELED, PARTIAL_CANCELED, ABORTED,
  EXPIRED`; the confirm reference gives no rule for decimal (USD) amounts — this server sends dollars with two decimals
  (`179`, `349`, `599`), the unit `POST /v1/billing/{billingKey}` already uses for non-KRW merchants.
- `POST /v1/billing/{billingKey}` documents no `currency`: the MID's currency applies. "정기 구독형 서비스가 아니라면 정책적으로
  자동결제 사용이 제한되니 유의하세요." — the one-time model must be covered by the contract.

**Open question for Toss / the owner:** the SDK reference's "일반결제는 KRW만" and the foreign-payment guide's USD MID
for overseas cards disagree about whether a USD amount may be requested through the 결제창(구버전) `requestPayment` with
`useInternationalCardOnly`, or only through the widget (`gck`) products. Only the merchant contract and one live
transaction can settle it. The V17 sandbox run (`TOSS_FOREIGN_CARD_REVIEW.md` §3) failed on a KRW MID, which says nothing
about a USD MID.

| Method | Rail | Live MID | Code | Contract / capability | Live config | Registration | Real charge | Refund | Status |
|---|---|---|---|---|---|---|---|---|---|
| Korean card | BILLING_KEY | `bill_talko18s0` | done, KRW list | owner: screening complete; not confirmable here | not installed | no | no | no | **CODE READY — NOT LIVE** |
| International card | BILLING_KEY (card form) | `bill_talkoab1` | guide-aligned 2026-12-08 (number + expiry, no `currency` on the approval), USD list | owner: contract/review complete; the contracted foreign-card guide documents foreign-issued card billing on a USD MID | not visible from here | no | no | no | **CODE READY — NOT LIVE VERIFIED** |
| International card (window deployment) | CHECKOUT | — | dormant | retired 2026-12-08: not in the contracted architecture | — | — | — | — | **RETIRED** |
| Toss Pay | BILLING_KEY | `bill_talkspm0` | guide-aligned 2026-12-08 (DIRECT + TOSSPAY, Billing object `card: null`, provider/MID/customerKey checked, API version 2024-06-01 checked on answers) | owner: complete; API-version setting at Toss to confirm | not visible from here | no | no | no | **CODE READY — NOT LIVE VERIFIED** |
| Naver Pay | BILLING_KEY | `bill_talkspm0` | guide-aligned 2026-12-08 (DIRECT + NAVERPAY, card/money Payment objects read) | owner: complete; MID card/money type and API version to confirm | not visible from here | no | no | no | **CODE READY — NOT LIVE VERIFIED** |

## 7. What must happen before real customers are charged

1. Stand up the production payment backend (HTTPS, durable host, production PostgreSQL with backups, secret store,
   monitoring); run `npm run db:migrate` (head `v36fcheckout01`).
2. Install the three live 자동결제 merchant configurations (`HG_TOSS_DOMESTIC_BILLING_*`, `HG_TOSS_EASYPAY_BILLING_*`,
   `HG_TOSS_FOREIGN_BILLING_*`; no `HG_TOSS_FOREIGN_CHECKOUT_*`) and `HG_PAYMENT_TOKEN_ENCRYPTION_KEY` into that host's
   secret store. Register the webhook
   URL in each Toss merchant console.
3. `npm run payments:probe` → record results in §6.
4. Confirm the settlement currency of each MID (`bill_talkoab1` USD; the others KRW) and that `bill_talkspm0` is set to
   API version 2024-06-01 in Toss's developer centre (and whether its Naver Pay is card, money or both).
5. Ask Toss, per MID: is billing approved for one-time purchases (policy restricts billing to subscriptions)? Screening and
   The integration specs are now the guides in `docs/` (owner confirms contract/review complete, 2026-12-08).
6. Per method: the controlled live transaction in §5, then `HG_TOSS_CAPABILITY_<METHOD>=VERIFIED` and the evidence in
   `live-capabilities.json`.
7. `HG_LIVE_PAYMENT_ENABLED=true`, then `npm run release:payment-gate` must pass.
8. Owner/counsel: refund schedule; upgrade pricing rule.
