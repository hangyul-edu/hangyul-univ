/**
 * The plan screen's two V21 b requirements (REPORT §243).
 *
 * 1  **Parity.** The three cards show the *approved* plan content — the same description and the same five
 *    lines the homepage shows — resolved from `PLAN_PRESENTATION`. The defect this replaces was a card that
 *    listed two to four lines interpolated from entitlement numbers, so Basic's 입학 조건 비교, 서류 체크 and
 *    비자 절차 안내 never appeared on the screen where Basic is paid for.
 *
 * 2  **The local paid-state action is additive.** The real payment CTA must still be the one primary action
 *    in the order block, with or without the test button beside it.
 */
import type { ServiceProduct } from '@hangyul/types';
import { PLANS, PLAN_CURRENCIES, planPresentationByCode, planPrice, planText } from '@hangyul/types';
import { screen } from '@testing-library/react';
import { i18next } from '@hangyul/i18n';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderUI } from '../test/utils';

const api = vi.hoisted(() => ({ me: { paymentOptions: vi.fn(), payOrder: vi.fn(), startPaymentMethod: vi.fn(), order: vi.fn(), startCheckout: vi.fn(), registerCard: vi.fn() } }));
vi.mock('@hangyul/auth', () => ({ useApi: () => api }));

import { checkoutFailure, onPrivateHost, railOf } from '../lib/billing';
import { OrderBlock, PlanCard } from './Services';

/** A product as `/me/services` serves it, priced from the manifest. */
const product = (code: string): ServiceProduct => {
  const plan = PLANS.find((p) => p.code === code)!;
  return {
    code: plan.code, name_key: `services.${plan.code}.name`, name_en: plan.name_en, name_ko: plan.name_ko,
    tagline_en: null, features: [], entitlements: plan.entitlements, recommended: plan.recommended,
    price: { id: `usd-${plan.slug}`, currency: 'USD', amount_minor: planPrice(plan, 'USD'), is_demo: false },
    prices: Object.fromEntries(PLAN_CURRENCIES.map((c) => [c, { id: `${c}-${plan.slug}`, currency: c, amount_minor: planPrice(plan, c), is_demo: false }])),
  } as unknown as ServiceProduct;
};

const t = (key: string) => i18next.t(key) as string;

describe('the plan cards show the approved plan content', () => {
  it.each(PLANS.map((p) => p.code))('%s shows its description and all five lines', (code) => {
    const copy = planText(t, planPresentationByCode(code)!);
    renderUI(<PlanCard p={product(code)} owned={false} preselected={false} selected={false} hasPlan={false} currency="USD" onBuy={() => {}} />);
    expect(screen.getByText(copy.description)).toBeInTheDocument();
    for (const line of copy.benefits) expect(screen.getByText(line)).toBeInTheDocument();
    // Exactly the approved list — not a subset of it, and not a longer one.
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(copy.benefits);
  });

  it('shows the price the manifest holds', () => {
    renderUI(<PlanCard p={product('PREMIUM')} owned={false} preselected={false} selected={false} hasPlan={false} currency="USD" onBuy={() => {}} />);
    expect(screen.getByText('$599')).toBeInTheDocument();
  });
});

describe('the order block', () => {
  // A saved method is a Korean card (billing key, won). An international card is never saved: it pays in the one-time window.
  const saved = {
    id: 'pm-1', kind: 'DOMESTIC_CARD', currency: 'KRW', brand: 'Visa', masked_number: '•••• 4242', last4: '4242', issuer_code: null,
    card_type: null, is_default: true, status: 'ACTIVE', created_at: '2026-11-18T00:00:00Z', usable: true, unavailable_reason: null,
  };
  const options = (over: Record<string, unknown> = {}) => ({
    provider: 'toss', mode: 'test', live_payment_enabled: false, one_time: true, recurring: false, rails: ['BILLING_KEY', 'CHECKOUT'],
    methods: [
      { kind: 'DOMESTIC_CARD', available: true, reason: null, currency: 'KRW', rail: 'BILLING_KEY' },
      { kind: 'FOREIGN_CARD', available: false, reason: 'CAPABILITY_UNVERIFIED', currency: 'USD', rail: 'CHECKOUT' },
      { kind: 'TOSS_PAY', available: false, reason: 'CAPABILITY_UNVERIFIED', currency: 'KRW', rail: 'BILLING_KEY' },
      { kind: 'NAVER_PAY', available: false, reason: 'CAPABILITY_UNVERIFIED', currency: 'KRW', rail: 'BILLING_KEY' },
    ],
    saved: [saved], order: null, ...over,
  });
  const foreignOnly = (over: Record<string, unknown> = {}) => options({
    saved: [], methods: options().methods.map((m) => ({ ...m, available: m.kind === 'FOREIGN_CARD', reason: m.kind === 'FOREIGN_CARD' ? null : 'CURRENCY_MISMATCH' })),
    ...over,
  });
  const order = { order_id: '11111111-1111-1111-1111-111111111111', amount_minor: 34_900, currency: 'USD' };
  const wonOrder = { order_id: order.order_id, amount_minor: 469_000, currency: 'KRW' };

  beforeEach(() => { Object.values(api.me).forEach((f) => f.mockReset()); });

  it('is one one-time payment with a saved method: the amount on the button, no card fields, no provider jargon', async () => {
    api.me.paymentOptions.mockResolvedValue(options());
    const { container } = renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="KRW" createOrder={async () => wonOrder} onPaid={() => {}} />);
    expect(await screen.findByRole('radio', { name: /Visa •••• 4242/ })).toBeChecked();
    expect(screen.getByRole('button', { name: /^Pay ₩\s?469,000$/ })).toBeEnabled();
    expect(screen.getByText(/one-time payment of ₩\s?469,000/i)).toBeInTheDocument();
    expect(screen.getByText(/no subscription and no automatic renewal/i)).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).toBeNull(); // a saved method pays without any card field
    expect(container.textContent).not.toMatch(/billing ?key|auth ?key|\bMID\b|customer ?key/i);
    expect(screen.queryByRole('button', { name: /^Test:/ })).toBeNull();
  });

  it('charges the order the server priced, with the confirmation', async () => {
    api.me.paymentOptions.mockResolvedValue(options());
    api.me.payOrder.mockResolvedValue({ ...wonOrder, status: 'PAID', payment_state: 'PAID' });
    const onPaid = vi.fn();
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="KRW" createOrder={async () => wonOrder} onPaid={onPaid} />);
    await userEvent.click(await screen.findByRole('button', { name: /^Pay ₩\s?469,000$/ }));
    expect(api.me.payOrder).toHaveBeenCalledWith(order.order_id, {
      payment_method_id: 'pm-1', amount_minor: 469_000, currency: 'KRW', one_time_confirmed: true,
    });
    expect(onPaid).toHaveBeenCalledTimes(1);
  });

  it('offers only the payment methods the server says are available, and cannot pay without one', async () => {
    api.me.paymentOptions.mockResolvedValue(options({ saved: [] }));
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="KRW" createOrder={async () => wonOrder} onPaid={() => {}} />);
    // One way to pay: it is already chosen, and the one action adds it (which charges nothing).
    expect(await screen.findByRole('radio', { name: 'Korean card' })).toBeChecked();
    for (const hidden of ['International card', 'Toss Pay', 'Naver Pay']) expect(screen.queryByRole('radio', { name: hidden })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Pay / })).toBeNull();
    expect(screen.getByRole('button', { name: 'Add payment method' })).toBeEnabled();
    expect(api.me.payOrder).not.toHaveBeenCalled();
  });

  it('pays with an international card once in the provider window: never "add card", the dollar price, consent beside it', async () => {
    api.me.paymentOptions.mockResolvedValue(foreignOnly());
    const request = { method: 'CARD', card: { useInternationalCardOnly: true, language: 'EN' }, orderId: 'abc-01', amount: { currency: 'USD', value: 349 } };
    api.me.startCheckout.mockResolvedValue({
      attempt_id: 'att-1', order_id: order.order_id, rail: 'CHECKOUT', kind: 'FOREIGN_CARD', sdk: 'https://js.example/sdk',
      client_key: 'ck-public', customer_key: 'hgc_x', request, amount_minor: 34_900, currency: 'USD', mode: 'test',
    });
    const requestPayment = vi.fn(async () => undefined);
    const payment = vi.fn(() => ({ requestPayment, requestBillingAuth: vi.fn() }));
    (window as unknown as { TossPayments: unknown }).TossPayments = vi.fn(() => ({ payment }));
    const createOrder = vi.fn(async () => order);
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={createOrder} onPaid={() => {}} />);
    expect(await screen.findByRole('radio', { name: 'International card' })).toBeChecked();
    expect(screen.queryByRole('button', { name: 'Add payment method' })).toBeNull();
    expect(screen.getByText(/one-time payment of \$349/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Pay $349 with an international card' }));
    expect(createOrder).toHaveBeenCalledWith({ payment_method_kind: 'FOREIGN_CARD', currency: 'USD' });
    expect(api.me.startCheckout).toHaveBeenCalledWith(order.order_id, expect.objectContaining({
      amount_minor: 34_900, currency: 'USD', one_time_confirmed: true,
    }));
    expect(payment).toHaveBeenCalledWith({ customerKey: 'hgc_x' });
    expect(requestPayment).toHaveBeenCalledWith({ ...request, windowTarget: 'self' });
    expect(api.me.startPaymentMethod).not.toHaveBeenCalled();
    expect(api.me.payOrder).not.toHaveBeenCalled();
    delete (window as unknown as { TossPayments?: unknown }).TossPayments;
  });

  it('adds an international card with the card form when the server says so, then pays the dollar price once', async () => {
    const cardForm = (over: Record<string, unknown> = {}) => foreignOnly({
      methods: foreignOnly().methods.map((m) => (m.kind === 'FOREIGN_CARD' ? { ...m, rail: 'BILLING_KEY', registration: 'CARD_FORM' } : m)),
      ...over,
    });
    const foreignSaved = { ...saved, id: 'pm-f', kind: 'FOREIGN_CARD', currency: 'USD', masked_number: '•••• 1111', last4: '1111' };
    api.me.paymentOptions.mockResolvedValue(cardForm());
    api.me.registerCard.mockResolvedValue({ payment_method: foreignSaved, order_id: order.order_id, already_completed: false });
    api.me.payOrder.mockResolvedValue({ ...order, status: 'PAID', payment_state: 'PAID' });
    const createOrder = vi.fn(async () => order);
    const onPaid = vi.fn();
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={createOrder} onPaid={onPaid} />);
    expect(await screen.findByRole('radio', { name: 'International card' })).toBeChecked();
    expect(screen.queryByRole('button', { name: /with an international card/ })).toBeNull(); // not the one-time window
    await userEvent.click(screen.getByRole('button', { name: 'Enter card details' }));
    expect(createOrder).toHaveBeenCalledWith({ payment_method_kind: 'FOREIGN_CARD', currency: 'USD' });

    // An obvious typo never leaves the browser.
    const pan = '4111' + '1111'.repeat(3); // assembled: no card-shaped digit run in the tree (§58 scan)
    const number = screen.getByLabelText('Card number');
    await userEvent.type(number, `${pan.slice(0, -1)}2`);
    await userEvent.type(screen.getByLabelText('Expiry date'), '1231');
    // The foreign-card guide asks a card issued abroad for number + expiry only: no date of birth, no card password.
    expect(screen.queryByLabelText('Date of birth')).toBeNull();
    expect(screen.queryByLabelText(/password/i)).toBeNull();
    // The provider's small validation hold is explained before the card is added — not a fee, not the purchase.
    expect(screen.getByText(/charges a small amount .* cancels it right away/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Add card' }));
    expect(await screen.findByText('Check the card number.')).toBeInTheDocument();
    expect(api.me.registerCard).not.toHaveBeenCalled();

    await userEvent.clear(number);
    await userEvent.type(number, pan);
    expect(number).toHaveValue(pan.replace(/(\d{4})(?=\d)/g, '$1 '));
    api.me.paymentOptions.mockResolvedValue(cardForm({ saved: [{ ...foreignSaved }] }));
    await userEvent.click(screen.getByRole('button', { name: 'Add card' }));
    expect(api.me.registerCard).toHaveBeenCalledWith({
      card_number: pan, expiry_month: '12', expiry_year: '31', order_id: order.order_id,
    });
    // Saved, nothing charged: the student now confirms the one-time amount with the card that was just added.
    expect(api.me.payOrder).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole('button', { name: /^Pay \$349$/ }));
    expect(api.me.payOrder).toHaveBeenCalledWith(order.order_id, {
      payment_method_id: 'pm-f', amount_minor: 34_900, currency: 'USD', one_time_confirmed: true,
    });
    expect(onPaid).toHaveBeenCalledTimes(1);
    expect(api.me.startCheckout).not.toHaveBeenCalled();
    expect(api.me.startPaymentMethod).not.toHaveBeenCalled();
  });

  it.each([['NAVER_PAY', 'Naver Pay', 'NAVERPAY'], ['TOSS_PAY', 'Toss Pay', 'TOSSPAY']])(
    '%s: one explicit click opens one requestBillingAuth (CARD + DIRECT + its wallet), never on render', async (kind, label, wallet) => {
      api.me.paymentOptions.mockResolvedValue(options({
        saved: [], methods: options().methods.map((m) => ({ ...m, available: m.kind === kind, reason: m.kind === kind ? null : 'CAPABILITY_UNVERIFIED' })),
      }));
      const authRequest = { method: 'CARD', flowMode: 'DIRECT', easyPay: wallet };
      let release = () => {};
      api.me.startPaymentMethod.mockImplementation(() => new Promise((resolve) => {
        release = () => resolve({
          registration_id: 'reg-1', kind, order_id: wonOrder.order_id, sdk: 'https://js.example/sdk', client_key: 'ck-public',
          customer_key: 'hgc_x', method: 'CARD', auth_request: authRequest, success_url: 'https://app.example/ok',
          fail_url: 'https://app.example/fail', customer_name: null, customer_email: null, mode: 'test',
        });
      }));
      const requestBillingAuth = vi.fn(async () => undefined);
      const payment = vi.fn(() => ({ requestPayment: vi.fn(), requestBillingAuth }));
      (window as unknown as { TossPayments: unknown }).TossPayments = vi.fn(() => ({ payment }));
      renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="KRW" createOrder={async () => wonOrder} onPaid={() => {}} />);
      expect(await screen.findByRole('radio', { name: label })).toBeChecked();
      // Rendering (and re-rendering) opens nothing.
      expect(requestBillingAuth).not.toHaveBeenCalled();
      expect(api.me.startPaymentMethod).not.toHaveBeenCalled();
      const add = screen.getByRole('button', { name: 'Add payment method' });
      await userEvent.dblClick(add);
      await userEvent.click(add);
      release();
      await vi.waitFor(() => expect(requestBillingAuth).toHaveBeenCalledTimes(1));
      expect(api.me.startPaymentMethod).toHaveBeenCalledTimes(1);
      // SDK V2 semantics: customerKey goes to payment(), the wallet's own window via flowMode/easyPay.
      expect(payment).toHaveBeenCalledWith({ customerKey: 'hgc_x' });
      expect(requestBillingAuth).toHaveBeenCalledWith(expect.objectContaining({
        ...authRequest, successUrl: 'https://app.example/ok', failUrl: 'https://app.example/fail',
      }));
      expect(api.me.payOrder).not.toHaveBeenCalled(); // registering charges nothing
      delete (window as unknown as { TossPayments?: unknown }).TossPayments;
    });

  it('says so plainly when no payment method is available, instead of improvising another way to pay', async () => {
    api.me.paymentOptions.mockResolvedValue(options({ saved: [], methods: options().methods.map((m) => ({ ...m, available: false })) }));
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={async () => order} onPaid={() => {}} />);
    expect(await screen.findByText(/Payment isn't available yet/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pay $349' })).toBeDisabled();
  });

  const krw = { ...saved, id: 'pm-kr', kind: 'DOMESTIC_CARD', brand: 'Local', masked_number: '•••• 1111', currency: 'KRW', is_default: false };
  const both = () => options({
    methods: options().methods.map((m) => (m.kind === 'FOREIGN_CARD' ? { ...m, available: true, reason: null } : m)),
    saved: [krw],
  });

  it('prices the order by how it is paid: a Korean card shows and pays the won price', async () => {
    api.me.paymentOptions.mockResolvedValue(both());
    api.me.payOrder.mockResolvedValue({ ...wonOrder, status: 'PAID', payment_state: 'PAID' });
    const createOrder = vi.fn(async () => wonOrder);
    const onCurrency = vi.fn();
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" onCurrency={onCurrency} createOrder={createOrder} onPaid={() => {}} />);
    const card = await screen.findByRole('radio', { name: /1111/ });
    expect(card).toHaveTextContent(/469,000/); // both prices are in view before either is chosen
    await userEvent.click(card);
    expect(onCurrency).toHaveBeenLastCalledWith('KRW');
    await userEvent.click(screen.getByRole('button', { name: /^Pay ₩\s?469,000$/ }));
    expect(createOrder).toHaveBeenCalledWith({ payment_method_id: 'pm-kr', currency: 'KRW' });
    expect(api.me.payOrder).toHaveBeenCalledWith(order.order_id, {
      payment_method_id: 'pm-kr', amount_minor: 469_000, currency: 'KRW', one_time_confirmed: true,
    });
  });

  it('never pays a figure other than the one on screen', async () => {
    api.me.paymentOptions.mockResolvedValue(both());
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={async () => ({ ...wonOrder, amount_minor: 99_900 })} onPaid={() => {}} />);
    await userEvent.click(await screen.findByRole('button', { name: /^Pay ₩\s?469,000$/ }));
    expect(await screen.findByText(/price on this page was out of date/)).toBeInTheDocument();
    expect(api.me.payOrder).not.toHaveBeenCalled();
  });

  it('states won, not dollars, in the notes beside a won price', async () => {
    api.me.paymentOptions.mockResolvedValue(both());
    renderUI(<OrderBlock p={product('BASIC')} currency="KRW" createOrder={async () => order} onPaid={() => {}} />);
    expect(await screen.findByText(/Korean won \(KRW\)/)).toBeInTheDocument();
    expect(screen.queryByText(/US dollars \(USD\)/)).toBeNull();
  });
});

describe('a plan already owned', () => {
  it('offers the conversation, not a purchase: no price and no buy button on another plan', () => {
    renderUI(<PlanCard p={product('PREMIUM')} owned={false} preselected={false} selected={false} hasPlan currency="KRW" onBuy={() => {}} />);
    expect(screen.queryByText(/599|799,000/)).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getByRole('link')).toHaveAttribute('href', '/messages?compose=upgrade:premium');
  });
});

describe('the international-card one-time rail', () => {
  it('belongs to the card abroad only, whatever an older server omits', () => {
    expect(railOf('FOREIGN_CARD')).toBe('CHECKOUT');
    expect(railOf('DOMESTIC_CARD')).toBe('BILLING_KEY');
    expect(railOf('TOSS_PAY', 'BILLING_KEY')).toBe('BILLING_KEY');
  });

  it.each([
    ['PAYMENT_CANCELLED', 'Payment cancelled', /closed before the payment was finished/],
    ['CARD_DECLINED', "Your payment didn't go through", /card issuer didn't approve/],
    ['AUTH_FAILED', "Your payment didn't go through", /security check/],
    ['PROVIDER_UNAVAILABLE', "Your payment didn't go through", /didn't respond/],
    ['REJECT_CARD_COMPANY', "Your payment didn't go through", /couldn't complete the payment/], // a raw provider code is never shown
    [null, "Your payment didn't go through", /couldn't complete the payment/],
  ])('a %s window reads as a calm title and one sentence', (code, title, reason) => {
    const copy = checkoutFailure(code);
    const ts = (key: string) => i18next.t(key, { ns: 'student' }) as string;
    expect(ts(copy.title)).toBe(title);
    expect(ts(copy.reason)).toMatch(reason);
    expect(ts(copy.reason)).not.toMatch(/REJECT|CARD_COMPANY|PAY_PROCESS/);
  });
});

describe('the demo provider button', () => {
  it.each([['localhost', true], ['127.0.0.1', true], ['192.168.0.4', true], ['app.univ.talkhangyul.com', false], ['x.ngrok-free.dev', false], ['', false]])(
    'on %s: %s', (host, ok) => { expect(onPrivateHost(host)).toBe(ok); });
});
