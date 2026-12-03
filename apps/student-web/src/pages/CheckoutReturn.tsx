/**
 * Where the student lands after the international-card **one-time** payment window.
 *
 *   /services/payment/return?order=…&attempt=…&result=success&paymentKey=…&orderId=…&amount=…
 *   /services/payment/return?order=…&attempt=…&result=fail&code=…&message=…
 *
 * **Coming back is not paying.** The window only authenticated the card. What the URL carries is handed to the server,
 * which checks the attempt is the caller's, still open, and that the amount is the order's own, and then confirms the
 * payment with the provider — once. Only its answer is shown.
 *
 * **Three honest outcomes.** Paid (the receipt: plan, amount, currency, method, date, order reference, one-time
 * purchase). Not paid (a calm title, one sentence, "Pay again" — the provider's own code is never shown; the server
 * maps it). Or *still checking* — a timeout or an unknown answer is never called a failure and never "not charged": the
 * page says it is checking, polls the server (which asks the provider), and offers no second payment meanwhile.
 *
 * **Safe to arrive twice.** A reload resends the same confirm, which the server turns into the same single payment;
 * React's double-invoked effects are guarded by a ref. Once answered, the address bar keeps only the order id.
 */
import { useApi } from '@hangyul/auth';
import { CircleAlert, Clock } from '@hangyul/icons';
import type { CheckoutStart, PaymentResult } from '@hangyul/types';
import { Button, ButtonLink, FullPageLoader } from '@hangyul/ui';
import { formatMoney } from '@hangyul/utils';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';

import { checkoutFailure, failureCode, failureKey, openOneTimeCheckout } from '../lib/billing';
import { useT } from '../lib/i18n';
import { Paid } from './PaymentReturn';

const WINDOW_CATEGORIES = new Set(['PAYMENT_CANCELLED', 'CARD_DECLINED', 'AUTH_FAILED', 'PROVIDER_UNAVAILABLE', 'PAYMENT_FAILED']);

/** Everything that changes the moment an order is paid. */
const INVALIDATE = ['services', 'dashboard', 'conversations', 'notifications', 'tasks', 'applications', 'plan', 'profile', 'payment-options'];
const POLL_MS = 3000;
const POLL_TRIES = 40;

type Phase =
  | { at: 'working' }
  | { at: 'checking'; orderId: string; late?: boolean }
  | { at: 'paid'; result: PaymentResult }
  | { at: 'failed'; orderId: string | null; code: string | null };

export default function CheckoutReturn() {
  const api = useApi();
  const qc = useQueryClient();
  const [sp] = useSearchParams();
  const ran = useRef(false);
  const polling = useRef(false);
  const [phase, setPhase] = useState<Phase>({ at: 'working' });

  const [params] = useState(() => ({
    order: sp.get('order'), attempt: sp.get('attempt'), result: sp.get('result'), outcome: sp.get('outcome'),
    paymentKey: sp.get('paymentKey'), orderId: sp.get('orderId'), amount: sp.get('amount'),
    code: sp.get('code'), message: sp.get('message'),
  }));

  useEffect(() => () => { polling.current = false; }, []);

  useEffect(() => {
    if (ran.current) return;
    ran.current = true;
    const { order, attempt, result, outcome, paymentKey, orderId, amount, code, message } = params;
    const settle = (orderRef: string, after: string) => window.history.replaceState(null, '', `/services/payment/return?order=${orderRef}${after}`);
    const paid = (r: PaymentResult) => {
      INVALIDATE.forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
      settle(r.order_id, '');
      setPhase({ at: 'paid', result: r });
    };
    /** Ask the server (which asks the provider) until the outcome is known. Never pay again meanwhile. */
    const check = async (id: string) => {
      setPhase({ at: 'checking', orderId: id });
      polling.current = true;
      for (let i = 0; i < POLL_TRIES && polling.current; i += 1) {
        try {
          const r = await api.me.order(id);
          if (r.status === 'PAID') { polling.current = false; paid(r); return; }
          if (r.payment_state !== 'CHARGING') { polling.current = false; setPhase({ at: 'failed', orderId: id, code: null }); return; }
        } catch { /* keep asking */ }
        await new Promise((res) => setTimeout(res, POLL_MS));
      }
      polling.current = false;
      setPhase({ at: 'checking', orderId: id, late: true });
    };

    if (attempt && result === 'success' && paymentKey && orderId && amount) {
      api.me.confirmCheckout(attempt, { payment_key: paymentKey, order_id: orderId, amount })
        .then((r) => {
          if (r.status === 'PAID') { paid(r); return; }
          settle(r.order_id, '');
          void check(r.order_id); // 202: the outcome is not known yet
        })
        .catch((e) => {
          const c = failureCode(e);
          if (order && (c === 'PAYMENT_IN_PROGRESS' || c === null)) { settle(order, ''); void check(order); return; }
          if (order) settle(order, `&outcome=${c ?? ''}`);
          setPhase({ at: 'failed', orderId: order, code: c });
        });
      return;
    }
    if (attempt && result === 'fail') {
      // The window was closed or failed. The raw code and message go to the server's log, not to this screen.
      api.me.failCheckout(attempt, { code: code?.slice(0, 64) ?? null, message: message?.slice(0, 500) ?? null })
        .then((r) => {
          if (r.order.status === 'PAID') { paid(r.order); return; }
          if (r.order.payment_state === 'CHARGING') { settle(r.order.order_id, ''); void check(r.order.order_id); return; }
          settle(r.order.order_id, `&outcome=${r.code}`);
          setPhase({ at: 'failed', orderId: r.order.order_id, code: r.code });
        })
        .catch(() => setPhase({ at: 'failed', orderId: order, code: null }));
      return;
    }
    // A reload after the answer, or a bookmarked link: show where the order stands now.
    if (order) {
      api.me.order(order)
        .then((r) => {
          if (r.status === 'PAID') paid(r);
          else if (r.payment_state === 'CHARGING') void check(order);
          else setPhase({ at: 'failed', orderId: order, code: outcome });
        })
        .catch(() => setPhase({ at: 'failed', orderId: null, code: null }));
      return;
    }
    setPhase({ at: 'failed', orderId: null, code: null });
  }, [api, params, qc]);

  if (phase.at === 'working') return <FullPageLoader />;
  if (phase.at === 'paid') return <Paid result={phase.result} />;
  if (phase.at === 'checking') return <Checking late={!!phase.late} />;
  return <NotPaid orderId={phase.orderId} code={phase.code} />;
}

/** The outcome is not known yet. Never "failed", never "not charged" — and no way to pay twice from here. */
function Checking({ late }: { late: boolean }) {
  const { t } = useT();
  return (
    <div className="st-page sv16-return" data-checking="" role="status" aria-live="polite">
      <div className="sv16-return__mark" aria-hidden><Clock /></div>
      <h1 className="hg-title-lg">{t('billing.checkout.checkingTitle')}</h1>
      <p className="sv16-return__lede">{t(late ? 'billing.checkout.checkingLater' : 'billing.checkout.checkingText')}</p>
      {late && <Link to="/services" className="hg-link hg-small">{t('billing.checkout.back')}</Link>}
    </div>
  );
}

/** Not paid: a calm title, one sentence, and "Pay again" — which opens a fresh window for the same order. */
function NotPaid({ orderId, code }: { orderId: string | null; code: string | null }) {
  const { t, locale } = useT();
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const order = useQuery({ queryKey: ['order', orderId], queryFn: () => api.me.order(orderId!), enabled: !!orderId });
  const copy = checkoutFailure(code);
  // The window's own categories read as written; another server refusal (a stale amount, a plan already active, a payment
  // under review) uses its existing sentence. With no code at all (the poll found the attempt settled) the general one.
  const reason = !code || WINDOW_CATEGORIES.has(code) ? copy.reason : failureKey(code);
  const review = code === 'PAYMENT_UNDER_REVIEW';
  const o = order.data;
  const payable = !review && !!o && o.status === 'PENDING' && o.payment_state !== 'CHARGING';

  const again = async () => {
    if (!o || busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.me.startCheckout(o.order_id, { amount_minor: o.amount_minor, currency: o.currency, one_time_confirmed: true, locale });
      if (!('attempt_id' in r)) { window.location.assign(`/services/payment/return?order=${o.order_id}`); return; }
      await openOneTimeCheckout(r as CheckoutStart);
    } catch (e) {
      setError(t(checkoutFailure(failureCode(e) === 'PROVIDER_TEMPORARY' ? 'PROVIDER_UNAVAILABLE' : null).reason));
      setBusy(false);
    }
  };

  return (
    <div className="st-page sv16-return" data-failed="">
      <div className="sv16-return__mark" aria-hidden><CircleAlert /></div>
      <h1 className="hg-title-lg">{t(copy.title)}</h1>
      <p className="sv16-return__lede">{t(reason)}</p>
      {payable ? (
        <>
          <p className="hg-small">{t('billing.consent', { service: o.product_name, amount: formatMoney(o.amount_minor, o.currency, locale, { minor: true, gap: true, symbolOnly: true }) })}</p>
          <Button variant="primary" size="lg" loading={busy} onClick={again} data-rail="CHECKOUT">{t('billing.checkout.retry')}</Button>
        </>
      ) : review ? (
        <ButtonLink as={Link} to="/services" variant="secondary" size="lg">{t('billing.checkout.back')}</ButtonLink>
      ) : (
        <ButtonLink as={Link} to="/services" variant="primary" size="lg">{t('billing.checkout.retry')}</ButtonLink>
      )}
      {error && <p className="hg-small" role="alert">{error}</p>}
      {/* Said only when the server's answer proves it: a refusal, a closed window, or an amount it would not confirm. */}
      {code && !review && <p className="hg-subtle hg-xs">{t('billing.checkout.notCharged')}</p>}
    </div>
  );
}
