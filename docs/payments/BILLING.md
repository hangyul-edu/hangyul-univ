# Payments — billing-key rail

Canonical description of how Hangyul Univ takes money. Supersedes `TOSS_FOREIGN_CARD_REVIEW.md` (a dated V17/V21
record of the retired one-time and key-in routes, kept for history only).

No key of any kind appears in this file, and none may be added.

## 1. Owner decision

| | |
|---|---|
| Commercial model | **One-time purchases.** Plans and add-ons are bought once. No subscription, no renewal date, no scheduler. |
| Payment rail | **Billing key only.** Every real purchase is: register a payment method → Toss issues a billing key → the server charges that key **once** for the order amount → the order is PAID → the entitlement switches on. |
| Fallback | **None.** There is no `/v1/payments/confirm`, no 결제창 `requestPayment`, no raw-card key-in anywhere in the server or the apps. A method whose merchant cannot do billing is unavailable; it is never rerouted. |
| Prices | Two fixed lists: USD $179 / $349 / $599 (international) and **KRW ₩239,000 / ₩469,000 / ₩799,000** (domestic, owner-approved 2026-11-29). No exchange rate. The method's merchant currency decides the list ([SERVICE_CATALOG.md](../SERVICE_CATALOG.md)). |
| Upgrades | Still refused (`UPGRADE_POLICY_REQUIRED`) until the owner approves an upgrade pricing rule. |
| Refunds | Technically available (Toss cancel API against the billing charge's payment). **No refund schedule is approved**, so the amount is always entered by a person in Operations; students cannot name their own refund. |

A billing key is a payment-method token. It is charged only when its owner presses pay on a specific order.

## 2. Merchants

| Method (customer wording) | Kind | Merchant | Live MID | Settles |
|---|---|---|---|---|
| Korean card | `DOMESTIC_CARD` | domestic | `bill_talko18s0` | `HG_TOSS_DOMESTIC_BILLING_CURRENCY` (default KRW) |
| International card | `FOREIGN_CARD` | foreign | `bill_talkoab1` | `HG_TOSS_FOREIGN_BILLING_CURRENCY` (default USD) |
| Toss Pay / Naver Pay | `TOSS_PAY` / `NAVER_PAY` | easypay | `bill_talkspm0` | `HG_TOSS_EASYPAY_BILLING_CURRENCY` (default KRW) |

One MID settles one currency (Toss: "하나의 MID는 하나의 통화만 가질 수 있어요"). An order is charged only on a
merchant whose currency equals the order's own. Nothing is converted, and no price is invented.

Registration calls (Toss's published SDK types, `@tosspayments/tosspayments-sdk` ≥ 2.5.0, read 2026-11-29): a card is
`requestBillingAuth({ method: 'CARD' })`; Toss Pay and Naver Pay are `{ method: 'CARD', flowMode: 'DIRECT', easyPay:
'TOSSPAY' | 'NAVERPAY' }`. The server sends these (`auth_request`), the browser passes them through.

## 3. Flow and state machine

```
POST /me/orders                               plan + payment method; server prices the order           PAYMENT_METHOD_REQUIRED | BILLING_KEY_READY
POST /me/payment-methods/registrations        returns SDK url + client key + opaque customerKey   BILLING_AUTH_PENDING
   browser → Toss hosted registration (requestBillingAuth) → /services/payment-methods/return?authKey&customerKey
POST …/registrations/{id}/complete            server: POST /v1/billing/authorizations/issue, seals the key   BILLING_KEY_READY
POST /me/orders/{id}/pay                      server: POST /v1/billing/{billingKey} once          CHARGING → PAID | FAILED
```

`Order.status` stays the coarse fact (PENDING / PAID / FAILED / CANCELLED / REFUNDED); `Order.payment_state` is
one of `PENDING, PAYMENT_METHOD_REQUIRED, BILLING_AUTH_PENDING, BILLING_KEY_READY, CHARGING, PAID, FAILED,
CANCELLED, REFUNDED, PARTIALLY_REFUNDED`. **Issuing a billing key never activates anything; only a charge Toss
reports as DONE for exactly the stored amount and currency does.**

Rules enforced in `server/app/api/v1/billing.py` (tests: `server/tests/test_v33_billing.py`):

- **One open plan order per student.** The same choice again is the same order; a different choice cancels the earlier
  one; while one is CHARGING or under review nothing else can be ordered. A per-student advisory lock serialises order
  creation and payment, and `pay` refuses a plan order when a plan is already active — two tabs cannot pay twice.
- **Amount.** The server derives plan, price, currency and catalogue version. The browser echoes the amount it
  displayed; a mismatch is refused (`AMOUNT_MISMATCH`) before the provider is asked. The figure charged is always
  the order's.
- **Consent.** `pay` requires `one_time_confirmed`; the screen shows service, amount, currency, "one-time payment",
  the selected method and the refund-terms link next to the button.
- **Idempotency / exactly once.** Row lock on the order; `CHARGING` committed *before* the network call; one
  provider order id (`<order hex>-<attempt>`) and one `Idempotency-Key` (`hg-charge-<order>-<attempt>`) per attempt;
  any attempt with an unknown outcome is settled by asking Toss before a new attempt is allowed. Double-click,
  reload, retry, timeout and worker retry converge on one charge and one entitlement.
- **Mismatch.** A provider payment that is not the order's amount and currency activates nothing, is marked `REVIEW`, raises
  an ops event, and blocks any further charge for that student until a person has looked (`PAYMENT_UNDER_REVIEW`).
- **Unknown outcome.** A timeout, **any 5xx**, `DUPLICATED_ORDER_ID` / `ALREADY_PROCESSED_PAYMENT` or an unfinished provider
  status (Toss: "5xx 응답으로 끝났더라도 요청이 처리됐을 수 있어요 … 결제 조회 API로 status를 먼저 확인하세요") marks nothing: the order stays `CHARGING`, the client is told to wait (202), and
  the next request, the receipt poll (`GET /me/orders/{id}`), `/me/services`, the webhook or the worker sweep
  (`reconcile_all`) asks Toss.
- **Webhook** `POST /api/v1/payments/webhooks/toss`: deduplicated by body hash, signature checked when present
  (`tosspayments-webhook-signature`), and used only as a prompt to query Toss with the merchant's secret key. An
  event for a payment this server never started is recorded as `UNKNOWN_PAYMENT` and raises an ops event.
  `BILLING_DELETED` closes the saved method.
- **Deleting a method** deletes the billing key at Toss (`DELETE /v1/billing/{billingKey}`) and then locally; a
  revoked row has no ciphertext and cannot be charged.
- **Refund** `POST /api/v1/agency/orders/{id}/refund` (Operations): Toss cancel against the charge's payment key on
  the merchant that charged it; full or partial; refund-derived idempotency key; a full refund ends the engagement.

## 4. Credentials

- `customerKey`: `hgc_` + 43 characters of CSPRNG output, one per user (`payment_customers`), derived from nothing.
- Billing key: AES-256-GCM (`app/core/crypto.py`, `HG_PAYMENT_TOKEN_ENCRYPTION_KEY`), bound to the owning user id;
  never returned by any API, never logged. A keyed fingerprint allows matching without decryption.
- Secret and security keys: server environment / secret store only. The **client** key reaches a browser only from
  the registration endpoint, for the one merchant being registered with.
- Card data: never reaches Hangyul. There is no card form; registration happens on Toss's hosted page. Only the
  network, issuer code and last four digits echoed by Toss are stored.
- Logs: the redaction filter masks `Authorization`, Basic credentials, Toss key shapes, `authKey`, `billingKey`,
  `customerKey`, card-shaped numbers and the billing-key path segment; `httpx` request logging is raised to WARNING.

## 5. Modes and gates

| Setting | Meaning |
|---|---|
| `HG_TOSS_ENV=test\|live` | Never inferred. `test` requires `test_` keys, `live` requires `live_` keys; a mismatch makes the method unavailable (`MODE_MISMATCH`) — live never falls back to test. |
| `HG_LIVE_PAYMENT_ENABLED` | Master switch for charging real money. Live keys alone do not charge. |
| `HG_TOSS_CAPABILITY_<METHOD>` | `UNVERIFIED \| VERIFIED \| BLOCKED`. A live method is offered only when `VERIFIED`. |
| `HG_ENV=production` | Refuses to start with Toss unless env is live, every configured merchant has live keys, the contracted MID and a security key, the envelope key exists, and `HG_TOSS_RETURN_ORIGIN` / `HG_PUBLIC_API_ORIGIN` are public https origins (not localhost, not a tunnel). |
| Demo provider | Development only: refused in production **and** for any request naming a public host (a tunnelled development server cannot hand out plans for free). |

Tools:

- `npm run payments:probe` — per merchant, without charging: does the secret authenticate, and does the merchant
  accept a billing-key issuance request (a deliberately invalid `authKey`). Prints MIDs, HTTP statuses and Toss
  error codes only.
- `npm run release:payment-gate` — the public-launch gate. Fails on a test key in production config, live payment
  disabled, a missing expected live MID, missing capability verification, a secret in a browser bundle, or any
  non-billing payment call in the server; also (2026-11-29) a non-production environment, a localhost/tunnel callback or `/api` rewrite, a USD/KRW catalogue
  that disagrees with the migration, a merchant currency no plan is sold in, a missing safety property of the charge path or
  its test, or a `VERIFIED` method without a complete record in [`live-capabilities.json`](live-capabilities.json). `--tests` runs the payment suites.

**Setting a capability to VERIFIED** requires, on the production payment host, one controlled real transaction for
that method: registration → billing key issued → sealed credential stored → the smallest real catalogue amount
charged once → payment visible as LIVE in the Toss merchant console → order PAID → one entitlement → optional
refund. Record the non-secret evidence (date, MID, order reference, Toss status) in §6.

## 6. Live capability results

**Status 2026-11-29: no live capability is verified, and nothing is live.** The owner states that Toss's merchant
screening is complete. That could not be confirmed from the release workspace, because no live credential and no
production payment host is reachable from it:

- The production `/api` still answers from a server reporting `HG_ENV=development` behind an ngrok tunnel.
- No `HG_TOSS_*` value exists in the release environment, in `server/.env` (absent) or in any reachable secret store;
  `npm run payments:probe` → every method `PROVIDER_NOT_TOSS`. The non-charging probe needs the keys.
- `npm run release:payment-gate` → **FAIL**, for configuration facts only (provider, live keys, MIDs, envelope key, callback
  origins, tunnel rewrites, capabilities). Every catalogue, charge-path and test check passes.
- Tests: `test_v33_billing.py` + `test_v35_krw_prices.py` pass with the provider mocked.

Toss documentation, re-read 2026-11-29 (docs.tosspayments.com and the published SDK types):

- Foreign cards: "현재 자동결제 결제수단은 국내에서 발급한 카드만 지원합니다. 해외카드, 해외결제는 지원하지 않습니다." No route for foreign-card
  billing keys is documented. Only the actual merchant contract on `bill_talkoab1` can say otherwise; a live registration
  is the test.
- "네이버페이, 토스페이는 자동결제(빌링)를 지원해요. 단, 사용하려면 별도 심사가 필요해요." — the registration call is in the SDK types (§2);
  the shape of the issue/charge response for wallets is not documented.
- `POST /v1/billing/{billingKey}` documents no `currency`: the MID's currency applies.
- "정기 구독형 서비스가 아니라면 정책적으로 자동결제 사용이 제한되니 유의하세요." — the one-time model must be covered by the contract.
- Billing approvals send no completion webhook; `BILLING_DELETED` is the billing webhook.

| Method | Live MID | Code | Contract / capability | Live config | Registration | Real charge | Refund | Status |
|---|---|---|---|---|---|---|---|---|
| Korean card | `bill_talko18s0` | done, KRW list | owner: screening complete; not confirmable here | not installed | no | no | no | **CODE READY — NOT LIVE** |
| International card | `bill_talkoab1` | done, USD list | Toss documents no foreign-card billing; merchant contract unseen | not installed | no | no | no | **UNVERIFIED — provider limitation documented** |
| Toss Pay | `bill_talkspm0` | done, KRW list | supported after screening; owner: complete | not installed | no | no | no | **CODE READY — NOT LIVE** |
| Naver Pay | `bill_talkspm0` | done, KRW list | same | not installed | no | no | no | **CODE READY — NOT LIVE** |

## 7. What must happen before real customers are charged

1. Stand up the production payment backend (HTTPS, durable host, production PostgreSQL with backups, secret store,
   monitoring); run `npm run db:migrate` (head `v35krwprices01`).
2. Install the three live merchant configurations and `HG_PAYMENT_TOKEN_ENCRYPTION_KEY` into that host's secret
   store. Register the webhook URL in each Toss merchant console.
3. `npm run payments:probe` → record results in §6.
4. Run migration `v35krwprices01` (KRW prices) and confirm the settlement currency of each MID.
5. Ask Toss, per MID: is billing approved for one-time purchases (policy restricts billing to subscriptions)?
   Does `bill_talkoab1` have any billing route for overseas cards? Screening and the integration spec for Toss Pay /
   Naver Pay billing on `bill_talkspm0`.
6. Per method: the controlled live transaction in §5, then `HG_TOSS_CAPABILITY_<METHOD>=VERIFIED`.
7. `HG_LIVE_PAYMENT_ENABLED=true`, then `npm run release:payment-gate` must pass.
8. Owner/counsel: refund schedule; upgrade pricing rule.
