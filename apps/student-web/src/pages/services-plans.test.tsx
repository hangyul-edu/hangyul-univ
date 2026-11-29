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

const api = vi.hoisted(() => ({ me: { paymentOptions: vi.fn(), payOrder: vi.fn(), startPaymentMethod: vi.fn(), order: vi.fn() } }));
vi.mock('@hangyul/auth', () => ({ useApi: () => api }));

import { onPrivateHost } from '../lib/billing';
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
  const saved = {
    id: 'pm-1', kind: 'FOREIGN_CARD', brand: 'Visa', masked_number: '•••• 4242', last4: '4242', issuer_code: null, card_type: null,
    is_default: true, status: 'ACTIVE', created_at: '2026-11-18T00:00:00Z', usable: true, unavailable_reason: null,
  };
  const options = (over: Record<string, unknown> = {}) => ({
    provider: 'toss', mode: 'test', live_payment_enabled: false, one_time: true, recurring: false, rail: 'BILLING_KEY',
    methods: [
      { kind: 'DOMESTIC_CARD', available: false, reason: 'CAPABILITY_UNVERIFIED', currency: 'KRW' },
      { kind: 'FOREIGN_CARD', available: true, reason: null, currency: 'USD' },
      { kind: 'TOSS_PAY', available: false, reason: 'CAPABILITY_UNVERIFIED', currency: 'KRW' },
      { kind: 'NAVER_PAY', available: false, reason: 'CAPABILITY_UNVERIFIED', currency: 'KRW' },
    ],
    saved: [saved], order: null, ...over,
  });
  const order = { order_id: '11111111-1111-1111-1111-111111111111', amount_minor: 34_900, currency: 'USD' };

  beforeEach(() => { Object.values(api.me).forEach((f) => f.mockReset()); });

  it('is one one-time payment with a saved method: the amount on the button, no card fields, no provider jargon', async () => {
    api.me.paymentOptions.mockResolvedValue(options());
    const { container } = renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={async () => order} onPaid={() => {}} />);
    expect(await screen.findByRole('radio', { name: /Visa •••• 4242/ })).toBeChecked();
    expect(screen.getByRole('button', { name: 'Pay $349' })).toBeEnabled();
    expect(screen.getByText(/one-time payment of \$349/i)).toBeInTheDocument();
    expect(screen.getByText(/no subscription and no automatic renewal/i)).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).toBeNull(); // Hangyul has no card form
    expect(container.textContent).not.toMatch(/billing ?key|auth ?key|\bMID\b|customer ?key/i);
    expect(screen.queryByRole('button', { name: /^Test:/ })).toBeNull();
  });

  it('charges the order the server priced, with the confirmation', async () => {
    api.me.paymentOptions.mockResolvedValue(options());
    api.me.payOrder.mockResolvedValue({ ...order, status: 'PAID', payment_state: 'PAID' });
    const onPaid = vi.fn();
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={async () => order} onPaid={onPaid} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Pay $349' }));
    expect(api.me.payOrder).toHaveBeenCalledWith(order.order_id, {
      payment_method_id: 'pm-1', amount_minor: 34_900, currency: 'USD', one_time_confirmed: true,
    });
    expect(onPaid).toHaveBeenCalledTimes(1);
  });

  it('offers only the payment methods the server says are available, and cannot pay without one', async () => {
    api.me.paymentOptions.mockResolvedValue(options({ saved: [] }));
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={async () => order} onPaid={() => {}} />);
    // One way to pay: it is already chosen, and the one action adds it (which charges nothing).
    expect(await screen.findByRole('radio', { name: 'International card' })).toBeChecked();
    for (const hidden of ['Korean card', 'Toss Pay', 'Naver Pay']) expect(screen.queryByRole('radio', { name: hidden })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Pay / })).toBeNull();
    expect(screen.getByRole('button', { name: 'Add payment method' })).toBeEnabled();
    expect(api.me.payOrder).not.toHaveBeenCalled();
  });

  it('says so plainly when no payment method is available, instead of improvising another way to pay', async () => {
    api.me.paymentOptions.mockResolvedValue(options({ saved: [], methods: options().methods.map((m) => ({ ...m, available: false })) }));
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={async () => order} onPaid={() => {}} />);
    expect(await screen.findByText(/Payment isn't available yet/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pay $349' })).toBeDisabled();
  });

  const krw = { ...saved, id: 'pm-kr', kind: 'DOMESTIC_CARD', brand: 'Local', masked_number: '•••• 1111', currency: 'KRW', is_default: false };
  const both = () => options({
    methods: options().methods.map((m) => (m.kind === 'DOMESTIC_CARD' ? { ...m, available: true, reason: null } : m)),
    saved: [{ ...saved, currency: 'USD' }, krw],
  });

  it('prices the order by how it is paid: a Korean card shows and pays the won price', async () => {
    api.me.paymentOptions.mockResolvedValue(both());
    const wonOrder = { order_id: order.order_id, amount_minor: 469_000, currency: 'KRW' };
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
    renderUI(<OrderBlock p={product('ALL_IN_ONE')} currency="USD" createOrder={async () => ({ ...order, amount_minor: 99_900 })} onPaid={() => {}} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Pay $349' }));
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

describe('the demo provider button', () => {
  it.each([['localhost', true], ['127.0.0.1', true], ['192.168.0.4', true], ['app.univ.talkhangyul.com', false], ['x.ngrok-free.dev', false], ['', false]])(
    'on %s: %s', (host, ok) => { expect(onPrivateHost(host)).toBe(ok); });
});
