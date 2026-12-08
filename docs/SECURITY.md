# Security & privacy

Hangyul Univ processes passports, transcripts, family and financial documents. This file lists the controls that are
implemented, the requirements every deployment must meet, and what production still needs.

**Current deployment state (2026-11-29):** the four web apps are on Vercel; `/api` is rewritten same-origin to a tunnel
in front of the API running on a non-production host (see [DEPLOYMENT.md](DEPLOYMENT.md)). That host is **not** a
production security environment: a durable production API host with TLS, private object storage, ClamAV, a secret
manager, off-site backups and the worker service is an open launch blocker ([ROADMAP.md](ROADMAP.md)).

**Naming:** `AGENCY_*` roles, the `/agency/...` API prefix and "agency" tenants in this file are historical internal
names for **Hangyul's own Operations/Admin team**. There is no external agency tenant in the operating model.

## Design Preview mode

A design-review aid, controlled by one build flag: `VITE_ENABLE_DESIGN_PREVIEW`.

| Requirement | Rule |
|---|---|
| Entry points | "Preview without signing in" (`로그인 없이 화면 미리보기`) under the Student / Operations / University login forms; "Preview without paying" (`결제 없이 화면 미리보기`) on the Student plan/paywall screen. Rendered only when the flag is on. |
| One switch | The flag is read in exactly one file, `packages/ui/src/design-preview.tsx`; entries, indicator and transport all hang off it. |
| Data | Deterministic synthetic bundles in `packages/api-client/src/preview/` (`<app>.json` + `<app>.extra.json`). No real student, staff or university record can appear; addresses are `@preview.invalid`. |
| Transport | `previewFetch` replaces `fetch` inside the API client (`createApiClient({ fetchImpl })`). It answers reads from the bundle and **never touches the network**; the real `fetch` is not in the preview client at all. |
| Session | **No real auth session**: no login call, no cookie, no refresh token. The app boots on a synthetic persona held in memory; a credential typed in preview is refused in-process. The choice (`paid` / `unpaid`) lives in `sessionStorage` (`hg.designPreview`, per tab) and takes effect only on a full reload, so preview and a real session never share one running app. |
| Writes | Every POST/PUT/PATCH/DELETE is refused in-process (`503 DESIGN_PREVIEW`): no order, payment, entitlement, message, upload, invitation, decision or export can be created. |
| Paid preview | The Student preview starts **unpaid** (paywall visible); "Preview without paying" switches the synthetic state to an entitled plan. Both are derived from the same bundle; nothing is purchased or granted. |
| Indicator | A small fixed "Design Preview" pill with Exit on every preview screen; Exit clears the state and returns to the real login. |
| Server | The API has no preview endpoint, no bypass and no test sign-in; preview is client-side only. This is different from the demo login / test-paid bypass removed in V32, which touched the server. |
| Proof | `npm run qa:launch-preview` (browser: zero `/api` requests on every preview screen of all three apps), `apps/student-web/src/lib/design-preview.test.ts` (transport), `npm run release:preview-gate` (one switch, no network code, fixture hygiene, bundle state). |
| Release | **OFF since 2026-11-28** (release build): `DESIGN_PREVIEW = false` in `scripts/ops/gen-vercel.mjs`, no `build.env` in any `vercel.json`, and `npm run release:preview-gate -- --launch --bundles off` passes — no preview entry, indicator, transport or fixture in a production bundle. Turning it back on for a review needs a deliberate generator change and redeploy. |

## Launch-blocking security requirements

1. Production API on a dedicated HTTPS origin with HSTS and the generated CSP (not a development tunnel).
2. `HG_ENV=production` with real secrets (the server refuses development secrets and refuses to boot without the
   SendGrid/Twilio/Turnstile keys).
3. Private S3-compatible storage with SSE; `HG_STORAGE_BACKEND=local` is refused in production.
4. ClamAV (`HG_MALWARE_SCANNER=clamd`); the no-op scanner is refused in production.
5. Staff TOTP MFA required (`HG_STAFF_MFA_REQUIRED`, default true in production).
6. Scheduled, off-host backups and the worker service running.
7. Retention periods set by counsel ([LEGAL.md](LEGAL.md)); independent penetration test.
8. `VITE_ENABLE_DESIGN_PREVIEW` off; leak gate clean (no demo address, fixture password, test login or bypass in
   source, docs or bundles — `npm run qa:v32-leak`).

## Authentication & sessions

- Passwords: Argon2id (`argon2-cffi`). Registration requires ≥ 10 characters.
- Access tokens: JWT (HS256), 15-minute lifetime, held in memory only on the client; include `client` and active `org`.
- Refresh tokens: random 384-bit values stored **hashed** (SHA-256); rotated on every refresh; **reuse of a rotated token revokes the whole token family** (theft detection, audited). Web: httpOnly `SameSite=Lax` cookie per client app scoped to `/api/v1/auth`; mobile: OS keychain via `expo-secure-store`.
- Each console only accepts roles that belong to it (a student cannot sign in to a console and vice versa). Org membership is re-checked on every request, so revoking membership takes effect immediately.
- Login attempts (success/failure, IP, user agent) are recorded in `login_events`.
- `HG_ENV` **defaults to `production` and fails closed** (V23): unset, empty or misspelled values are treated as production. Production start-up refuses development secrets (a `dev-only` secret raises), and refuses to boot without the SendGrid/Twilio/Turnstile keys. (V32: there is no test sign-in or paid-state bypass to disable — both were removed from the product; synthetic accounts exist only in the isolated test databases, `server/app/seed/fixtures.py`.)

## Authorization & tenant isolation

Enforced in the API (`server/app/services/access.py`), not by hiding UI:

- Students: only their own data.
- Operations/Admin (`AGENCY_ADMIN`, Hangyul internal team): only students with an ACTIVE assignment to their organisation. Since V22 a tenant has **one role**: every member is an `AGENCY_ADMIN` and sees the whole agency's students (no per-counselor caseload).
- Universities: only applications to their university from SUBMITTED onwards; documents only when explicitly shared for such an application. Every university member is a `UNIVERSITY_ADMIN` (V22).
- Hangyul staff: cross-tenant, audited.
- Out-of-tenant records return **404** (not 403) to avoid existence probing.
- Internal messages and internal essay comments are filtered server-side for students.

Covered by tests in `server/tests/test_security.py` (cross-agency access, every agency admin sees the whole agency, university scoping, every university member is an admin, internal-note and internal-comment leakage, vault access, upload validation, signed URL expiry, refresh reuse).

## Documents

- Uploads: 15 MB limit; MIME type sniffed from magic bytes (client `Content-Type` ignored); allowed PDF/PNG/JPEG/WEBP; filename sanitised.
- Malware-scan hook (`MalwareScanner`); development uses a no-op scanner that records `SKIPPED`. ~~Production: ClamAV (clamd) or a cloud AV service before a version becomes reviewable.~~ **V29:** `ClamdScanner`, required in production; see *V29 production security*.
- Private storage with random keys; path traversal guarded. No public URLs: downloads go through **HMAC-signed, 5-minute URLs** issued only after an authorization check; responses are `Cache-Control: private, no-store`, `nosniff`, sandboxed CSP.
- Every document access, review and export is written to `audit_logs` with the data subject.
- Passport numbers are stored only masked on the profile.

## Privacy

- Consent records are append-only, with version, locale, hashed IP, user agent and source. Sign-up and checkout consents come from the catalogue in `server/app/core/legal.py`: `TERMS`, `PRIVACY`, `CROSS_BORDER_VERIFICATION` (the identity-verification processors abroad), `MARKETING` (optional) and `PURCHASE_TERMS` (recorded at checkout, V22); in-product purposes are `SHARE_WITH_AGENCY`, `SHARE_WITH_UNIVERSITY`, `CROSS_BORDER_TRANSFER`, `OUTCOME_RESEARCH`.
- Data export and deletion requests (`data_requests`) with a due date; deletion marks the account and starts the review workflow (legal retention obligations may apply to some records — see below).
- Analytics dashboards aggregate; universities see pre-submission interest only as counts.
- **Channel Talk** (channel.io) provides public customer support on the marketing site (univ.talkhangyul.com) only. It uses the same workspace as talkhangyul.com and boots **anonymously** with the public plugin key and a messenger language (`ko`/`ja`/`en`). It sends no member id, profile, email, phone or product data. Student, Operations, University, the native apps and the in-app legal sheet (`?embed=1`) do not load it, and `npm run qa:channel-talk` checks this. Its CSP allowance is the `channeltalk` feature in `infra/csp.json`, enabled for `marketing` only. Hosts are exact, except the Instagram CDN, whose edge hostnames rotate. Hosts: `cdn.channel.io` (script); `api.channel.io`, `cf.channel.io`, `document-api.channel.io`, `app-store-api.channel.io` and `wss://front-ws.channel.io` (connect); `cf.channel.io` (img); `cdn.channel.io` (media, for notification sounds). The Instagram feed in the messenger home loads its images and videos straight from Instagram, so `https://*.cdninstagram.com` is allowed in `img-src` and `media-src` (not `connect-src` or `script-src`); `npm run qa:channel-talk` fails if it is removed or appears in another app's policy. A visitor who opens the messenger therefore makes requests to Instagram's CDN. The SDK's `eval` probe stays blocked (never `'unsafe-eval'`). Chat works without it. Open item: list Channel Corp. as a processor in the privacy policy (`data-map.ts`), which needs owner/counsel particulars.

## HTTP hardening

`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`; CORS limited to configured origins; generic 500 messages (details only in server logs).

## Control status

Status measured in V29 (2026-10-30). ✅ = implemented and tested in the repository; ⛔ = blocked on something outside it.
Run `cd server && .venv/bin/python -m scripts.v29_prod_readiness` for the live per-control state.

- ✅ **V29** TLS/HSTS/CSP: `infra/csp.json` is the single source for each app's CSP. `node scripts/ops/gen-nginx.mjs` renders `infra/nginx/hangyul.conf` from it (HTTP→HTTPS redirect, `Strict-Transport-Security: max-age=31536000; includeSubDomains`, per-app CSP). `node scripts/ops/check-csp.mjs` checks the built HTML. The API adds HSTS plus `default-src 'none'; frame-ancestors 'none'` only when `HG_ENV=production` and the request is not local plain HTTP. Production refuses to start without an `https://` `HG_PUBLIC_ORIGIN` and https-only `HG_CORS_ORIGINS`. ⛔ The real domains and certificates are not supplied yet.
- ✅ Secure cookies (`secure=True` whenever `HG_ENV=production`, httpOnly, SameSite=Lax), tested in V29.
- ~~Rate limiting / lockout on login, registration and refresh (e.g. Redis-backed); CAPTCHA on sign-up.~~ **Done in V22**: Redis fixed-window limits on register, login, forgot-password and OTP send/verify (`services/ratelimit.py`); progressive login throttling with CAPTCHA escalation (never a permanent lock); Cloudflare Turnstile verified server-side and mandatory in production; email + SMS one-time codes (HMAC-stored, 5-min TTL, 5 attempts); refresh-token reuse detection (V3). ~~Still open: MFA for staff, CSP.~~ Both done in V29.
- ✅ **V29** malware scanning: `ClamdScanner` speaks clamd's INSTREAM protocol over a unix socket or TCP (`HG_MALWARE_SCANNER=clamd`, `HG_CLAMD_SOCKET` | `HG_CLAMD_HOST`/`HG_CLAMD_PORT`). Production refuses the no-op scanner. Verified against real ClamAV 1.5.4 with EICAR (`docs/qa/v29/security/clamd-eicar.txt`).
- ✅ **V29** S3/MinIO storage: `S3Storage` uses SSE (`HG_S3_SSE=AES256|aws:kms`), private objects and `Cache-Control: private, no-store`. Downloads still stream through the signed endpoint. Production refuses `HG_STORAGE_BACKEND=local`. A bucket policy template is in `scripts/ops/s3-bucket-policy.json`. ⛔ The real MinIO/S3 deny-public run is still open: community MinIO binaries now return 410 Gone, so the run used moto over HTTP (`minio-storage.txt`). No production bucket is provisioned.
- ✅ **V29** secret management: every secret setting also reads `<VAR>_FILE` (Docker/K8s/secret-manager mounts). Production rejects placeholder secrets (`dev-only`, `change-me`, under 32 chars, JWT secret equal to the file-URL secret). A log redaction filter is installed and `scripts/ops/scan-bundles-for-secrets.mjs` checks the bundles. ⛔ The production secret store itself (Secrets Manager / Vault) is infrastructure. "KMS-managed secrets" means whatever that store provides.
- Field-level encryption for especially sensitive columns (billing keys — the stored payment-method tokens — and MFA secrets). A billing key is AES-256-GCM sealed under `HG_PAYMENT_TOKEN_ENCRYPTION_KEY`, bound to its owner's user id, never returned by any API and never logged; a keyed fingerprint is stored for matching. Database encryption at rest: ⛔ a property of the managed database / disk.
- ✅ **V29** backups with a restore drill: `scripts/ops/backup.sh` + `scripts/ops/restore-test.sh`. The measured database-step RTO is about 12 s for 41 MB. RPO is an assumption: ≤ 24 h with daily dumps (`docs/qa/v29/security/backup-restore.md`). ⛔ Scheduling, off-host copies and WAL/PITR are not set up yet.
- ✅ **V29** MFA for staff roles. SSO for university tenants has existed since V3 (OIDC); for SSO-enforced tenants the IdP owns MFA.
- ✅ **V29** retention engine (`services/retention.py`, `app/data/retention_policy.json`): dry run, enforcement through the worker, legal holds, account anonymisation for DELETE data requests. ⛔ **Every period is null (OWNER_COUNSEL_REQUIRED)** until counsel sets the schedule under PIPA. The engine skips null periods. The cross-border transfer consent flow wired to the actual processors is unchanged (V22).
- ✅ **V29** threat-model pass with automated checks (`docs/qa/v29/security/THREAT_MODEL.md`). ⛔ An external penetration test is still required.

## Production security controls

**Staff MFA (TOTP).** Applies to accounts with an active agency or university membership or a `HANGYUL_*` role. The rules (`services/mfa.py`, `api/v1/mfa.py`):

- **Password step.** A correct password for an enrolled staff account returns 401 `MFA_REQUIRED` with a 5-minute `mfa_pending` token. No access token or cookie exists until `POST /auth/mfa/verify` accepts a TOTP code or an unused recovery code.
- **Enrolment policy.** `HG_STAFF_MFA_REQUIRED` defaults to true in production. When it applies, an unenrolled staff login returns 403 `MFA_ENROLLMENT_REQUIRED` with an `mfa_enroll` token. That token is accepted only by `/auth/mfa/{status,enroll,activate}`. An unenrolled staff refresh token cannot be extended.
- **Secrets.** Generated server-side (160-bit) and sealed with AES-256-GCM under `HG_MFA_ENCRYPTION_KEY`.
- **Replay.** Each 30-s step is accepted once.
- **Recovery codes.** 10 codes, SHA-256-hashed and shown once.
- **Limits.** 5 attempts per user per 15 min and 30 per IP.
- **Reset and step-up.** Only a Hangyul super admin can reset a factor (`POST /hq/accounts/{id}/mfa/reset`). That call requires a step-up with `X-MFA-Code`, as do legal holds and account deletion.
- **Audit.** Every event is audited: `mfa.*`.
- **No SMS factor.**

**Upload → scan → review.** The flow (`core/scanning.py`):

- The upload is stored privately with status `PENDING`, then scanned.
- `CLEAN` makes it reviewable. `SKIPPED` happens only with the development no-op scanner.
- `INFECTED`: the bytes are deleted from storage and the version is kept as a blocked record. The document moves to `NEEDS_CORRECTION`. Every download path returns **410 `FILE_BLOCKED`**. The event is audited (`document.malware_blocked`) and raised as a `MALWARE_DETECTED` ops event.
- Scanner error: the version goes to `ERROR` and the document to `PROCESSING`. Downloads return **423 `FILE_SCAN_PENDING`** until the worker's `scan_retry` job gets a verdict.
- Message attachments follow the same rules.

**Monitoring.** `ops_events` records API 5xx, job failures, payment transport errors, verification-delivery failures, scan errors and detections, each written in its own transaction. The optional `HG_ALERT_WEBHOOK_URL` sends at most one alert per kind per `HG_ALERT_MIN_INTERVAL_SECONDS`. The payload is built from an allow-list and redacted, so it never carries document content, OTPs, card data or secrets. `GET /api/v1/hq/ops/health` is for Hangyul staff only. Logs are JSON lines in production (`HG_LOG_FORMAT`).

**Delivery failures and support references (2026-12-03).**

- An unhandled exception returns `{"detail":{"code":"SERVER_ERROR","message":…,"support_reference":"HG-XXXXXX"}}` and
  never a stack trace. The same reference is in the log line and in the `API_5XX` event.
- A refused e-mail or SMS is recorded as `DELIVERY_FAILED` with internal diagnostics only: provider code, country,
  masked number, request id. Never the code, the full number or provider text.
- The customer gets a reason category and the reference. The reference is derived from the challenge id, so it
  carries no personal data.
- Twilio status callbacks are accepted only with a valid `X-Twilio-Signature` (403 otherwise).
- `GET /auth/verification/{id}/status` answers only the signup session or user that owns the challenge (404
  otherwise). Its `expired` state is time-based, so a send to an existing account is indistinguishable from any
  other (no enumeration).

**CSP and `unsafe-inline` for styles.** `script-src` never allows inline script: the builds emit one external module script, and `check-csp.mjs` fails on any inline `<script>` or `on*=` handler. `style-src` keeps `'unsafe-inline'` because:

- the Toss Payments SDK and Cloudflare Turnstile inject `<style>` elements;
- the YNEX console theme sets style attributes in markup.

React `style={{…}}` (about 120 files) goes through CSSOM and is not affected. Removing `unsafe-inline` from styles would need nonces from a server-rendered `index.html`, which these static builds do not have. Before tightening the Toss directives (`*.tosspayments.com`), roll out once with `"report_only": true` in `infra/csp.json` and run the live Toss smoke test.

New settings: `HG_PUBLIC_ORIGIN`, `HG_STAFF_MFA_REQUIRED`, `HG_MFA_ENCRYPTION_KEY`, `HG_MFA_ISSUER`, `HG_MALWARE_SCANNER=clamd`, `HG_CLAMD_SOCKET`, `HG_CLAMD_HOST`, `HG_CLAMD_PORT`, `HG_CLAMD_TIMEOUT_SECONDS`, `HG_STORAGE_BACKEND=s3`, `HG_S3_BUCKET`, `HG_S3_ENDPOINT_URL`, `HG_S3_REGION`, `HG_S3_ACCESS_KEY_ID`, `HG_S3_SECRET_ACCESS_KEY`, `HG_S3_SSE`, `HG_S3_KMS_KEY_ID`, `HG_S3_KEY_PREFIX`, `HG_ALERT_WEBHOOK_URL`, `HG_ALERT_MIN_INTERVAL_SECONDS`, `HG_LOG_FORMAT`, `HG_WORKER_POLL_SECONDS` and `HG_RETENTION_POLICY_PATH`. Every secret setting can also be given as `<VAR>_FILE`.

## Sponsor links, bulk actions and visibility

- **Sponsor links:** token = random, shown once, stored as SHA-256; scopes enforced in the serializer (payload tests assert no private field exists); expiry 30 days by default; revoked/expired/unknown all return the same 404; every view is recorded and audited; consent records on create and revoke.
- **Bulk by filter:** the filter-based bulk endpoints reuse the single-item permission checks per item; `expected_total` returns 409 if the matched set changed between preview and execute; hard cap 1,000; decision actions are not available (404).
- **Deactivation:** agency and university member deactivation is atomic with reassignment, audited, refuses self/last-admin and analyst targets.
- **Agency identity:** "registration" is never shown as verified unless a real value exists; seeded licence numbers do not count.
- **Document visibility:** `/me/dossier` returns who can see each document (consent-backed) and where it was sent.

## First Operations admin (2026-11-20)

There is no public Operations/Admin self-registration. The first Hangyul Operations admin is created on the API host with
`cd server && .venv/bin/python -m app.services.first_admin --email <address>` (password from a hidden prompt,
`--password-stdin`, `--password-file`, or `--setup-code` for a one-time setup link printed to the terminal). It refuses
(exit 2) when any Operations admin already exists, validates the e-mail like the login form, and staff MFA enrolment
follows the normal rules. `python -m app.services.catalog_ingest status --counts` prints member/catalogue counts only —
no personal data — for checking the connected database. A newly registered student with no team yet who writes a
message reaches the Hangyul Operations organisation (`services/operations_org.py`).

## Single sign-on (OIDC)

Status: **OIDC implemented and tested against a fake identity provider; no real IdP has been connected. SAML 2.0 is an
interface only** (choosing it shows "SAML sign-in is not available yet").

| Piece | Where |
|---|---|
| Provider abstraction (`SSOProvider`, `OIDCProvider`, `SAMLProvider` placeholder) | `server/app/core/sso.py` |
| `OrgSSOConfig`, in-flight `SSOLoginState` | `server/app/models/university_ops.py` |
| Endpoints `/api/v1/sso/lookup`, `/start`, `/callback`, `/config` (GET/PUT) | `server/app/api/v1/sso.py` |
| Password sign-in refused when an organisation enforces SSO for the email domain | `server/app/api/v1/auth.py` (`_sso_enforced`) |
| Console UI: "Continue with your university account" only when the typed domain has SSO | `apps/university-web/src/pages/Login.tsx` |
| Tests (RS256 ID tokens, JWKS, PKCE, state reuse, bad nonce, foreign domain, admin-only config) | `server/tests/test_v3_university_sso.py` |

Flow (authorization code + PKCE): `lookup` reveals only whether the domain uses SSO → `start` creates `state`, `nonce`
and a PKCE verifier (server-side, 10 minutes, single use) → `callback` validates state, exchanges the code, validates
the ID token (signature via JWKS, `iss`, `aud`, `exp`, `iat`, `sub`, `nonce`), requires a verified email in
`allowed_domains`, finds or creates the user, adds the membership (`UNIVERSITY_ADMIN` / `AGENCY_ADMIN`;
`HANGYUL_SUPER_ADMIN` is refused), writes a `LoginEvent` and an audit entry and sets the same refresh cookie as
password sign-in.

Requirements:

- **Secrets are never stored in the database.** `client_secret_ref` is the *name* of an environment variable or
  secret-manager entry; `GET /sso/config` reports only whether it is present.
- Redirect URI `https://<console-host>/api/v1/sso/callback`, served **on the console's own origin** (same-origin
  `/api` rewrite) so the refresh cookie lands where the console reads it; set `HG_SSO_CALLBACK_URL` behind a proxy.
- Scopes `openid email profile`; outbound HTTPS from the API to the IdP (discovery and JWKS cached one hour).
- Keep at least one break-glass admin on a domain that does not enforce SSO.
- Not implemented: SAML, SCIM provisioning/de-provisioning, a console settings screen (configuration is API-only).

## Payments (billing-key rail)

Design and evidence: [`payments/BILLING.md`](payments/BILLING.md); tests: `server/tests/test_v33_billing.py`.

- **One rail.** Registration → billing key → one server-side charge. No ordinary-payment endpoint, no card form; card data never reaches Hangyul (registration is on Toss's hosted page). Only network, issuer code and last four digits are stored.
- **Secrets.** Toss secret and security keys live in the server environment / secret store only (`SECRET_FIELDS`, `*_FILE` mounts). A merchant's **client** key is returned to a browser only by the registration endpoint. `customerKey` is an opaque random value per user, derived from nothing.
- **Demo provider.** Refused in production and for any request that names a public host, so a tunnelled development server cannot activate a plan for free; the web app draws its button on private hosts only.
- **Authority.** The server prices the order from the payment method's currency list; a body carrying an amount is refused; the browser's echoed amount is compared and discarded. The return from Toss's page is a prompt to issue a key server-side, never proof of payment. Webhooks are deduplicated, signature-checked when signed, and used only to trigger a provider lookup.
- **Exactly once.** At most one open plan order per student, a per-student advisory lock over order creation and payment, a refusal to pay for a plan when one is active, order row lock, durable `CHARGING` before the network call, per-attempt provider order id and idempotency key, provider lookup before any new attempt.
- **Ownership.** Orders, payment methods and registrations are owner-scoped (another student's id is 404); staff refunds are scoped to the staff member's students.
- **Refunds.** Students cannot name their own refund (`HG_STUDENT_SELF_REFUND_ENABLED=false`); Operations executes an amount a person decided.
- **Modes.** `HG_TOSS_ENV` is never inferred; test keys under live (or live under test) make the method unavailable. `HG_LIVE_PAYMENT_ENABLED` and a `VERIFIED` capability are both required to charge live. Production refuses to start on test keys, a non-contracted MID or a missing security/envelope key. `npm run release:payment-gate` fails the launch on any of these or on a secret in a browser bundle.
- **Guide conformance (2026-12-08).** Registrations are checked against the owner-supplied Toss guides: the returned Billing object's `customerKey` must equal the student's (missing = mismatch), its `mId` must be the merchant's, an easy pay's `easyPay.provider` must be that wallet; anything else is refused and the key is deleted at Toss. A payment counts only for the attempt's own `orderId` on its own MID. The international card form collects card number and expiry only (no date of birth, no card password). [`qa/payments/guide-compliance.md`](qa/payments/guide-compliance.md).
- **Logs.** Authorization headers, Basic credentials, Toss key shapes, `authKey`, `billingKey`, `customerKey`, card-shaped numbers and the billing-key URL segment are redacted; `httpx` request lines are not emitted at INFO.
- **Not yet true.** Live secrets must not be installed on the development machine that currently serves the API through a tunnel; a production payment host does not exist yet (ROADMAP §1).
