/**
 * **Paying for one thing, once.**
 *
 *   order summary → payment method (a saved one, or add one) → "Pay ₩469,000" → done
 *
 * **How you pay decides the price list.** A Korean card (or Korean easy pay) is charged the won price, an
 * international method the dollar price. Both are fixed prices the server holds; choosing a method changes the figure
 * in view, on the button and in the consent sentence together, before anything can be charged.
 *
 * **An international card is added with Hangyul's own card form** when the server says its registration is
 * `CARD_FORM` (the provider's international-card automatic payment has no hosted window): the card is sent once to the
 * server, saved as a method, and then paid like any other — at the dollar price, once, when the student confirms.
 * On a deployment without that merchant the server says the card's rail is `CHECKOUT` instead, and it pays once in the
 * provider's one-time window ("Pay with an international card", `pages/CheckoutReturn.tsx`), never saved.
 *
 * Korean methods are added on the payment provider's own secure page and come back; the method is then saved, and the
 * student confirms the one-time amount on the return screen (`pages/PaymentReturn.tsx`), which renders this same
 * component for the same order.
 *
 * What this component may and may not do:
 *
 *   * it shows the **server's** amount and echoes it back when paying — the server compares it with the
 *     order and refuses a mismatch; the figure charged is never taken from here;
 *   * it says **one-time payment** next to the button, with the service, the amount, the selected method and
 *     the refund terms in view, because pressing the button is the student's consent to that one charge;
 *   * it never shows a payment-provider term. "Payment method", "card", "one-time payment" — nothing else.
 *
 * Design Preview: no order is created, no provider page opens and no charge is made. The same screen is
 * shown from sample data and the outcome panels can be previewed locally.
 */
import { useApi } from '@hangyul/auth';
import { Check, CreditCard, Globe, Lock, Plus, Wallet } from '@hangyul/icons';
import { isPlanCurrency, type CheckoutStart, type PaymentMethodKind, type PaymentResult, type PlanCurrency, type StudentPaymentMethod } from '@hangyul/types';
import { Button, Callout, designPreviewVariant } from '@hangyul/ui';
import { formatMoney } from '@hangyul/utils';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';

import { failureCode, failureKey, KIND_LABEL, openOneTimeCheckout, openPaymentMethodRegistration, railOf } from '../lib/billing';
import { useT } from '../lib/i18n';
import { ForeignCardForm } from './ForeignCardForm';
import '../styles/payments.css';

const MARKETING_URL = (import.meta.env.VITE_MARKETING_URL as string | undefined) ?? (import.meta.env.DEV ? 'http://localhost:3100' : '');

export interface CheckoutOrder { order_id: string; amount_minor: number; currency: string }
/** How the student means to pay — what the server prices the order from. */
export interface CheckoutRail { payment_method_id?: string; payment_method_kind?: PaymentMethodKind; currency: string }
export type PlanPrices = Partial<Record<PlanCurrency, number>>;

const KIND_ICON: Record<PaymentMethodKind, ReactNode> = {
  DOMESTIC_CARD: <CreditCard aria-hidden />,
  FOREIGN_CARD: <Globe aria-hidden />,
  TOSS_PAY: <Wallet aria-hidden />,
  NAVER_PAY: <Wallet aria-hidden />,
};

/** "Visa •••• 4242", or the wallet's name. Built from what the provider reported — nothing inferred. */
export function methodLabel(m: StudentPaymentMethod, t: (k: string) => string): string {
  if (m.masked_number) return [m.brand, m.masked_number].filter(Boolean).join(' ');
  return m.brand ?? t(KIND_LABEL[m.kind]);
}

export function PaymentCheckout({ serviceName, amountMinor, currency, prices, onCurrency, order: initialOrder, createOrder, onPaid, heading, embedded }: {
  /** What is being bought, in the student's language. */
  serviceName: string;
  /** The server's price, for display before an order exists. */
  amountMinor: number;
  currency: string;
  /** A plan's price in each currency it is sold in. Given together with `createOrder`. */
  prices?: PlanPrices;
  /** The method in use pays in this currency: whatever else on the page states the price follows it. */
  onCurrency?: (c: PlanCurrency) => void;
  /** An order that already exists (an approved add-on, or the return from adding a method). */
  order?: CheckoutOrder | null;
  /** Creates the order when the student commits (plan purchase). The server prices it. */
  createOrder?: (rail: CheckoutRail) => Promise<CheckoutOrder>;
  onPaid: (r: PaymentResult) => void;
  heading?: ReactNode;
  /** Inside an order block that already states the service and the amount: no second heading or summary. */
  embedded?: boolean;
}) {
  const { t, locale } = useT();
  const api = useApi();
  const qc = useQueryClient();
  const uid = useId();
  const preview = designPreviewVariant() !== null;

  const [order, setOrder] = useState<CheckoutOrder | null>(initialOrder ?? null);
  const [methodId, setMethodId] = useState<string | null>(null);
  const [newKind, setNewKind] = useState<PaymentMethodKind | null>(null);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState<'pay' | 'add' | 'confirming' | null>(null);
  /** The order an international card is being typed in for (the card form is open). */
  const [cardFor, setCardFor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const polling = useRef(false);

  // A plan is priced by how it is paid, so before its order exists every method it can be paid with is a choice. An
  // order that came from outside (an add-on, the return from adding a method) has its amount already.
  const open = !initialOrder && !!prices && !!createOrder;
  const fixedId = open ? undefined : order?.order_id;
  const options = useQuery({
    queryKey: ['payment-options', fixedId ?? (open ? 'plan' : `cur:${currency}`)],
    queryFn: () => api.me.paymentOptions(open ? {} : { orderId: fixedId, currency }),
    staleTime: 30_000,
  });
  const currencyOf = (kind: PaymentMethodKind) => options.data?.methods.find((m) => m.kind === kind)?.currency ?? null;
  const payable = (c: string | null | undefined) => !open || (isPlanCurrency(c) && prices?.[c] !== undefined);
  const saved = (options.data?.saved ?? []).filter((m) => m.usable && payable(m.currency ?? currencyOf(m.kind)));
  const kinds = (options.data?.methods ?? []).filter((m) => m.available && payable(m.currency)).map((m) => m.kind);
  const canAdd = kinds.length > 0;
  // Nothing saved yet: the first thing to do is add a method, so the choices are simply open.
  const showAdd = canAdd && (adding || saved.length === 0);
  const pickedKind = showAdd ? (newKind && kinds.includes(newKind) ? newKind : saved.length === 0 && kinds.length === 1 ? kinds[0]! : null) : null;
  const chosen = pickedKind || (adding && saved.length === 0) ? null : saved.find((m) => m.id === methodId) ?? saved.find((m) => m.is_default) ?? saved[0] ?? null;
  // An international card is never saved: it pays once, in the provider's one-time window, at the dollar price.
  const oneTime = !!pickedKind && railOf(pickedKind, options.data?.methods.find((m) => m.kind === pickedKind)?.rail) === 'CHECKOUT';
  // The provider has no hosted registration window for this kind: the card is typed into Hangyul's form.
  const cardForm = !!pickedKind && !oneTime && options.data?.methods.find((m) => m.kind === pickedKind)?.registration === 'CARD_FORM';

  const railCurrency = pickedKind ? currencyOf(pickedKind) : chosen ? chosen.currency ?? currencyOf(chosen.kind) : null;
  const cur = open ? (isPlanCurrency(railCurrency) ? railCurrency : currency) : (order?.currency ?? currency);
  const amount = open ? (isPlanCurrency(cur) ? prices?.[cur] ?? amountMinor : amountMinor) : (order?.amount_minor ?? amountMinor);
  const price = (minor: number, c: string) => formatMoney(minor, c, locale, { minor: true, gap: true, symbolOnly: true });
  const money = price(amount, cur);
  /** The price beside a method — only where the methods on offer do not all cost the same currency. */
  const mixed = open && new Set([...kinds.map(currencyOf), ...saved.map((m) => m.currency ?? currencyOf(m.kind))]).size > 1;
  const priceOf = (c: string | null | undefined) => (mixed && isPlanCurrency(c) && prices?.[c] !== undefined ? price(prices[c]!, c) : null);

  useEffect(() => { if (open && isPlanCurrency(railCurrency)) onCurrency?.(railCurrency); }, [open, railCurrency, onCurrency]);

  useEffect(() => () => { polling.current = false; }, []);

  const ensureOrder = async (rail: CheckoutRail): Promise<CheckoutOrder> => {
    if (order && (!open || order.currency === rail.currency)) return order;
    if (!createOrder) throw new Error('no_order');
    const o = await createOrder(rail);
    setOrder(o);
    return o;
  };
  /** The order the server priced is the figure on screen, or nothing is paid. */
  const asShown = (o: CheckoutOrder) => o.amount_minor === amount && o.currency === cur;

  const fail = (e: unknown) => {
    const code = failureCode(e);
    setError(t(failureKey(code)));
    if (code === 'PAYMENT_METHOD_REQUIRED') setAdding(true);
    // Another tab finished or replaced this order: the next press starts from a fresh one.
    if (open && (code === 'ORDER_NOT_PAYABLE' || code === 'AMOUNT_MISMATCH')) setOrder(null);
    if (code === 'PLAN_ALREADY_ACTIVE') void qc.invalidateQueries({ queryKey: ['services'] });
    void options.refetch();
  };

  /** A charge whose outcome the server is still confirming: ask until it is known, never charge again. */
  const waitForOutcome = async (orderId: string) => {
    polling.current = true;
    setBusy('confirming');
    for (let i = 0; i < 30 && polling.current; i += 1) {
      await new Promise((r) => setTimeout(r, 3000));
      try {
        const r = await api.me.order(orderId);
        if (r.status === 'PAID') { polling.current = false; setBusy(null); onPaid(r); return; }
        if (r.payment_state !== 'CHARGING') { polling.current = false; setBusy(null); setError(t('billing.fail.default')); return; }
      } catch { /* keep asking */ }
    }
    polling.current = false;
    setBusy(null);
    setError(t('billing.confirmLater'));
  };

  const pay = async () => {
    if (busy || !chosen) return;
    if (preview) { setError(t('billing.previewOff')); return; }
    setBusy('pay');
    setError(null);
    let current = order;
    try {
      const o = await ensureOrder({ payment_method_id: chosen.id, currency: cur });
      current = o;
      if (!asShown(o)) { setOrder(null); setError(t(failureKey('AMOUNT_MISMATCH'))); return; }
      const r = await api.me.payOrder(o.order_id, {
        payment_method_id: chosen.id, amount_minor: o.amount_minor, currency: o.currency, one_time_confirmed: true,
      });
      if (r.status === 'PAID') { onPaid(r); return; }
      if (r.code === 'PAYMENT_PENDING_CONFIRMATION' || r.payment_state === 'CHARGING') { await waitForOutcome(o.order_id); return; }
      setError(t('billing.fail.default'));
    } catch (e) {
      if (failureCode(e) === 'PAYMENT_IN_PROGRESS' && current) { await waitForOutcome(current.order_id); return; }
      fail(e);
    } finally {
      setBusy((b) => (b === 'pay' ? null : b));
    }
  };

  const add = async () => {
    const kind = pickedKind;
    if (busy || !kind) return;
    if (preview) { setError(t('billing.previewOff')); return; }
    setBusy('add');
    setError(null);
    try {
      const o = await ensureOrder({ payment_method_kind: kind, currency: cur });
      if (!asShown(o)) { setOrder(null); setError(t(failureKey('AMOUNT_MISMATCH'))); setBusy(null); return; }
      if (cardForm) { setCardFor(o.order_id); setBusy(null); return; } // the card is typed here, not on a provider page
      const reg = await api.me.startPaymentMethod(kind, o.order_id);
      qc.removeQueries({ queryKey: ['payment-options'] });
      await openPaymentMethodRegistration(reg); // the browser leaves for the provider's secure page
    } catch (e) {
      fail(e);
      setBusy(null);
    }
  };

  /** The card form saved the card (nothing charged): it becomes the chosen method, and the student confirms the amount. */
  const cardSaved = async (m: StudentPaymentMethod | null) => {
    setCardFor(null);
    setAdding(false);
    setNewKind(null);
    if (m) setMethodId(m.id);
    await options.refetch();
  };

  /** International card: confirm the one-time amount here, then leave for the provider's window. Nothing is charged until
   *  the server confirms the payment after the return — once. */
  const payInWindow = async () => {
    const kind = pickedKind;
    if (busy || !kind) return;
    if (preview) { setError(t('billing.previewOff')); return; }
    setBusy('add');
    setError(null);
    let current = order;
    try {
      const o = await ensureOrder({ payment_method_kind: kind, currency: cur });
      current = o;
      if (!asShown(o)) { setOrder(null); setError(t(failureKey('AMOUNT_MISMATCH'))); setBusy(null); return; }
      const r = await api.me.startCheckout(o.order_id, { amount_minor: o.amount_minor, currency: o.currency, one_time_confirmed: true, locale });
      if (!('attempt_id' in r)) { setBusy(null); if (r.status === 'PAID') onPaid(r); return; } // another tab already paid it
      qc.removeQueries({ queryKey: ['payment-options'] });
      await openOneTimeCheckout(r as CheckoutStart); // the browser leaves for the provider's secure page
    } catch (e) {
      if (failureCode(e) === 'PAYMENT_IN_PROGRESS' && current) { await waitForOutcome(current.order_id); return; }
      fail(e);
      setBusy(null);
    }
  };

  return (
    <section className="pay" aria-labelledby={`${uid}-h`}>
      {embedded
        ? <h3 className="hg-sr-only" id={`${uid}-h`}>{t('billing.title')}</h3>
        : (
          <>
            <h2 className="hg-title-sm" id={`${uid}-h`}>{heading ?? t('billing.title')}</h2>
            <div className="pay__summary">
              <div>
                <p className="pay__service">{serviceName}</p>
                <p className="pay__once"><Check aria-hidden />{t('billing.oneTime')}</p>
              </div>
              <strong className="pay__amount hg-num">{money}</strong>
            </div>
          </>
        )}

      <div className="pay__methods" role="radiogroup" aria-labelledby={`${uid}-m`}>
        <h3 className="pay__label" id={`${uid}-m`}>{t('billing.method')}</h3>
        {options.isLoading && <div className="pay__skeleton" aria-hidden />}
        {saved.map((m) => {
          const on = chosen?.id === m.id;
          return (
            <button key={m.id} type="button" role="radio" aria-checked={on} className="pay__method" data-on={on || undefined}
              onClick={() => { setMethodId(m.id); setAdding(false); setNewKind(null); setError(null); }}>
              <span className="pay__radio" aria-hidden />
              <span className="pay__icon">{KIND_ICON[m.kind]}</span>
              <span className="pay__name">
                <span className="hg-num">{methodLabel(m, t)}</span>
                <span className="hg-subtle hg-xs">{t(KIND_LABEL[m.kind])}</span>
              </span>
              {m.is_default && !priceOf(m.currency ?? currencyOf(m.kind)) && <span className="pay__tag">{t('billing.default')}</span>}
              {priceOf(m.currency ?? currencyOf(m.kind)) && <span className="pay__price hg-num">{priceOf(m.currency ?? currencyOf(m.kind))}</span>}
            </button>
          );
        })}
        {canAdd && saved.length > 0 && !adding && (
          <button type="button" className="pay__addtoggle" onClick={() => setAdding(true)}>
            <Plus aria-hidden />{t('billing.addAnother')}
          </button>
        )}
        {showAdd && (
          <div className="pay__add">
            <p className="hg-small pay__addlede">{t(saved.length ? 'billing.addChoose' : 'billing.addFirst')}</p>
            <div className="pay__kinds">
              {kinds.map((k) => (
                <button key={k} type="button" role="radio" aria-checked={pickedKind === k} className="pay__method" data-on={pickedKind === k || undefined}
                  disabled={busy !== null || cardFor !== null} onClick={() => { setNewKind(k); setError(null); }}>
                  <span className="pay__radio" aria-hidden />
                  <span className="pay__icon">{KIND_ICON[k]}</span>
                  <span className="pay__name"><span>{t(KIND_LABEL[k])}</span></span>
                  {priceOf(currencyOf(k)) && <span className="pay__price hg-num">{priceOf(currencyOf(k))}</span>}
                </button>
              ))}
            </div>
            {cardFor
              ? <ForeignCardForm orderId={cardFor} onRegistered={cardSaved} onCancel={() => setCardFor(null)} />
              : <p className="hg-subtle hg-xs pay__secure"><Lock aria-hidden />{t(oneTime ? 'billing.checkout.methodNote' : cardForm ? 'billing.card.methodNote' : 'billing.secure')}</p>}
          </div>
        )}
        {!options.isLoading && !canAdd && saved.length === 0 && (
          <Callout tone="info">{t('billing.unavailable')}</Callout>
        )}
      </div>

      {error && <Callout tone="danger">{error}</Callout>}
      {busy === 'confirming' && <Callout tone="info">{t('billing.confirming')}</Callout>}

      {/* Two different presses, never one button that means both: adding a method charges nothing and says so; paying
          states what, how much, that it is charged once, and the terms, where the decision is made. */}
      {cardFor ? null : showAdd && !chosen && oneTime ? (
        // The one-time window: the same consent as paying a saved method — this press is the decision to pay once.
        <>
          <p className="pay__consent hg-small">
            {t('billing.consent', { service: serviceName, amount: money })}{' '}
            <a href={`${MARKETING_URL}/terms?lang=${locale}#refunds`} target="_blank" rel="noreferrer" className="hg-link">{t('billing.refundTerms')}</a>
          </p>
          <Button variant="primary" size="lg" className="pay__cta" loading={busy === 'add' || busy === 'confirming'} disabled={busy !== null}
            onClick={payInWindow} data-rail="CHECKOUT">
            {t('billing.checkout.payCta', { amount: money })}
          </Button>
        </>
      ) : showAdd && !chosen ? (
        <Button variant="primary" size="lg" className="pay__cta" loading={busy === 'add'} disabled={!pickedKind || busy !== null} onClick={add}>
          {t(cardForm ? 'billing.card.enter' : 'billing.manage.add')}
        </Button>
      ) : (
        <>
          <p className="pay__consent hg-small">
            {t('billing.consent', { service: serviceName, amount: money })}{' '}
            <a href={`${MARKETING_URL}/terms?lang=${locale}#refunds`} target="_blank" rel="noreferrer" className="hg-link">{t('billing.refundTerms')}</a>
          </p>
          <Button variant="primary" size="lg" className="pay__cta" loading={busy === 'pay' || busy === 'confirming'}
            disabled={!chosen || busy !== null} onClick={pay}>
            {t('billing.payCta', { amount: money })}
          </Button>
        </>
      )}
      {saved.length > 0 && chosen && <p className="hg-subtle hg-xs pay__after">{t('billing.afterPay')}</p>}
    </section>
  );
}
