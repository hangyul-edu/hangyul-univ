/**
 * Opening Toss's hosted windows, and reading their answers. The only place in the student app that touches a
 * payment SDK. It opens exactly two things, one per rail, and decides nothing:
 *
 *   * `requestBillingAuth` — register a Korean card / Toss Pay / Naver Pay (the billing-key rail). Registering charges
 *     nothing; the student then confirms the one-time amount and the server charges the saved method once.
 *   * `requestPayment` — the **one-time** window for an international card (`card.useInternationalCardOnly`). It only
 *     authenticates the card: nothing is charged until the server confirms that payment once, after the return.
 *
 * Korean methods and the one-time window are typed into Toss's own pages. The one exception is the international card on
 * a deployment whose provider merchant has no hosted registration window (`registration: 'CARD_FORM'`): it is typed into
 * `components/ForeignCardForm.tsx` and sent once to Hangyul's server, never stored. Nothing is hard-coded: SDK URL, public client key, customer key, amount, order id and return URLs all come from the server, so
 * the server owns which merchant is in use and what is asked for.
 */
import type { CheckoutStart, PaymentMethodKind, PaymentRail, PaymentRegistration } from '@hangyul/types';

type BillingAuth = (args: Record<string, unknown>) => Promise<void>;
type RequestPayment = (args: Record<string, unknown>) => Promise<void>;
type TossPaymentsFn = (clientKey: string) => {
  payment: (o: { customerKey: string }) => { requestBillingAuth: BillingAuth; requestPayment: RequestPayment };
};

declare global {
  interface Window { TossPayments?: TossPaymentsFn }
}

const loading = new Map<string, Promise<void>>();

/** One `<script>` per URL, shared by every caller, and never re-added on a re-render. */
function loadSdk(src: string): Promise<void> {
  if (typeof window === 'undefined') return Promise.reject(new Error('no window'));
  if (window.TossPayments) return Promise.resolve();
  const existing = loading.get(src);
  if (existing) return existing;
  const p = new Promise<void>((resolve, reject) => {
    const el = document.createElement('script');
    el.src = src;
    el.async = true;
    el.onload = () => resolve();
    el.onerror = () => { loading.delete(src); reject(new Error('payment_sdk_unavailable')); };
    document.head.appendChild(el);
  });
  loading.set(src, p);
  return p;
}

/**
 * Leave for the registration window. Resolves only if it could not be opened — on success the browser
 * navigates to Toss and comes back at `success_url` (or `fail_url`).
 */
export async function openPaymentMethodRegistration(r: PaymentRegistration): Promise<void> {
  await loadSdk(r.sdk);
  const toss = window.TossPayments;
  if (!toss) throw new Error('payment_sdk_unavailable');
  await toss(r.client_key).payment({ customerKey: r.customer_key }).requestBillingAuth({
    // Card, or an easy pay's own window (`flowMode` + `easyPay`): the server says which, this passes it through.
    ...(r.auth_request ?? { method: r.method }),
    successUrl: r.success_url,
    failUrl: r.fail_url,
    // The current tab, on every device: an iframe cannot host an issuer's 3-D Secure page reliably, and the
    // return page is where the student confirms the one-time amount.
    windowTarget: 'self',
    ...(r.customer_name ? { customerName: r.customer_name } : {}),
    ...(r.customer_email ? { customerEmail: r.customer_email } : {}),
  });
}

/**
 * Leave for the international-card one-time window. Resolves only if it could not be opened — on success the browser
 * navigates to Toss and comes back at the server's `successUrl` (or `failUrl`). `request` is the server's, passed through.
 */
export async function openOneTimeCheckout(c: CheckoutStart): Promise<void> {
  await loadSdk(c.sdk);
  const toss = window.TossPayments;
  if (!toss) throw new Error('payment_sdk_unavailable');
  // The current tab: an iframe cannot host an issuer's 3-D Secure page reliably, and the return page settles the result.
  await toss(c.client_key).payment({ customerKey: c.customer_key }).requestPayment({ ...c.request, windowTarget: 'self' });
}

/** Which rail a kind of method pays on. The server says so; older servers did not, and only the card abroad is one-time. */
export function railOf(kind: PaymentMethodKind, stated?: PaymentRail | null): PaymentRail {
  return stated ?? (kind === 'FOREIGN_CARD' ? 'CHECKOUT' : 'BILLING_KEY');
}

/** The one-time window's outcome categories (mapped by the server; never the provider's own code). */
const CHECKOUT_FAILURES = new Set(['PAYMENT_CANCELLED', 'CARD_DECLINED', 'AUTH_FAILED', 'PROVIDER_UNAVAILABLE', 'PAYMENT_FAILED']);

/** A calm title and a one-sentence reason for a window that did not end in a payment (i18n keys). */
export function checkoutFailure(code: string | null | undefined): { title: string; reason: string } {
  const c = code && CHECKOUT_FAILURES.has(code) ? code : 'PAYMENT_FAILED';
  return {
    title: c === 'PAYMENT_CANCELLED' ? 'billing.checkout.title.PAYMENT_CANCELLED' : 'billing.checkout.title.default',
    reason: `billing.checkout.reason.${c}`,
  };
}

/**
 * Is this page served from a developer's own machine? The instant-approve demo provider is a development tool: on a
 * public address its button is never drawn, whatever the server says its provider is.
 */
export function onPrivateHost(hostname: string = typeof window === 'undefined' ? '' : window.location.hostname): boolean {
  const h = hostname.toLowerCase();
  return h === 'localhost' || h === '[::1]' || h.endsWith('.localhost') || h.endsWith('.local')
    || /^(127|10)\.\d+\.\d+\.\d+$/.test(h) || /^192\.168\.\d+\.\d+$/.test(h) || /^172\.(1[6-9]|2\d|3[01])\.\d+\.\d+$/.test(h);
}

/** The i18n key for each kind of payment method. Customer words only — never the provider's vocabulary. */
export const KIND_LABEL: Record<PaymentMethodKind, string> = {
  DOMESTIC_CARD: 'billing.kind.domesticCard',
  FOREIGN_CARD: 'billing.kind.internationalCard',
  TOSS_PAY: 'billing.kind.tossPay',
  NAVER_PAY: 'billing.kind.naverPay',
};

/**
 * The server's failure categories, as sentences a student can act on. The server never sends the
 * provider's own code or message to the browser; anything unrecognised gets one honest sentence.
 */
const FAILURES = new Set([
  'AUTH_CANCELLED', 'AUTH_FAILED', 'KEY_ISSUE_FAILED', 'METHOD_UNAVAILABLE', 'CARD_DECLINED', 'INSUFFICIENT_FUNDS',
  'EXPIRED_CARD', 'SUSPENDED_CARD', 'LIMIT_EXCEEDED', 'PROVIDER_TEMPORARY', 'DUPLICATE_REQUEST', 'CURRENCY_MISMATCH',
  'PAYMENT_IN_PROGRESS', 'PAYMENT_METHOD_REQUIRED', 'AMOUNT_MISMATCH', 'TOO_MANY_PAYMENT_ATTEMPTS', 'PAYMENT_UNAVAILABLE',
  'ORDER_NOT_PAYABLE', 'REGISTRATION_CLOSED', 'PAYMENT_UNDER_REVIEW', 'PLAN_ALREADY_ACTIVE',
  'CARD_NUMBER_INVALID', 'CARD_EXPIRY_INVALID', 'CARD_IDENTITY_INVALID', 'CARD_PASSWORD_INVALID',
]);

export function failureKey(code: string | null | undefined): string {
  return code && FAILURES.has(code) ? `billing.fail.${code}` : 'billing.fail.default';
}

type ApiError = Error & { status?: number; body?: { detail?: { code?: string } | string; code?: string } };

/** The failure category out of an API error, or `null` when it carried none (a transport failure). */
export function failureCode(e: unknown): string | null {
  const err = e as ApiError;
  if (err?.message === 'payment_sdk_unavailable') return 'PROVIDER_TEMPORARY';
  const detail = err?.body?.detail;
  return (typeof detail === 'object' && detail?.code) || err?.body?.code || null;
}

/** Toss's own codes for "the student closed the window" — a cancellation, not a failure. */
export const WINDOW_CLOSED = new Set(['PAY_PROCESS_CANCELED', 'USER_CANCEL', 'USER_CANCELED']);
