/**
 * **Adding an international card** — Hangyul's own card form.
 *
 * Korean methods are added in the payment provider's hosted window. The provider's international-card automatic
 * payment has no such window, so the card is typed here and sent **once** to Hangyul's server, which relays it to the
 * provider for a billing key and keeps only the network and the last four digits. Adding a card charges nothing: the
 * student then confirms the one-time amount, exactly as with a Korean card.
 *
 * What this component holds to:
 *
 *   * the card lives in this component's state only — not in a query cache, a URL, storage or an analytics event — and
 *     is cleared once it has been registered, or when the provider refused that very field;
 *   * it asks for the card number and expiry date only — the foreign-card guide's requirement for a card issued
 *     abroad ("해외발급 카드: 카드번호 + 유효기간", docs/해외카드_빌링 개발 가이드.pdf p.2). A date of birth or card
 *     password is a Korean-card credential and is never asked for;
 *   * it says, before the card is added, that the provider places a small check on the card and cancels it at once
 *     (the guide's "100원 결제 … 결제 후 바로 취소", in the merchant's currency: US dollars) — so a pending line on a statement is not
 *     mistaken for the plan purchase or a fee;
 *   * the browser checks what it can (digits, Luhn, a future expiry) so an obvious typo never reaches the provider,
 *     and the server checks everything again;
 *   * an error names the field to fix — never repeats what was typed;
 *   * every field is a plain numeric text field formatted as it is typed.
 */
import { useApi } from '@hangyul/auth';
import { Lock } from '@hangyul/icons';
import type { StudentPaymentMethod } from '@hangyul/types';
import { Button, Callout, Field, Input } from '@hangyul/ui';
import { useId, useState, type FormEvent } from 'react';

import { failureCode, failureKey } from '../lib/billing';
import { useT } from '../lib/i18n';

type FieldName = 'card_number' | 'expiry';

const digits = (v: string) => v.replace(/\D/g, '');

/** The Luhn check every card network uses: catches a single mistyped digit before anything is sent. */
export function luhnValid(number: string): boolean {
  let sum = 0;
  let alt = false;
  for (let i = number.length - 1; i >= 0; i -= 1) {
    let d = number.charCodeAt(i) - 48;
    if (alt) { d *= 2; if (d > 9) d -= 9; }
    sum += d;
    alt = !alt;
  }
  return number.length > 0 && sum % 10 === 0;
}

/** The card network, from the leading digits — shown beside the number as it is typed. Nothing is decided by it. */
export function cardBrand(raw: string): string | null {
  const d = digits(raw);
  if (/^4/.test(d)) return 'Visa';
  if (/^(5[1-5]|2(2[2-9]|[3-6]\d|7[01]|720))/.test(d)) return 'Mastercard';
  if (/^3[47]/.test(d)) return 'Amex';
  if (/^35(2[89]|[3-8]\d)/.test(d)) return 'JCB';
  if (/^62/.test(d)) return 'UnionPay';
  if (/^(6011|65|64[4-9])/.test(d)) return 'Discover';
  if (/^3(0[0-5]|[68])/.test(d)) return 'Diners';
  return null;
}

/** Groups of four as the student types (up to 19 digits); American Express (15 digits) as 4-6-5. */
export function formatCardNumber(raw: string): string {
  const d = digits(raw).slice(0, 19);
  if (/^3[47]/.test(d)) return [d.slice(0, 4), d.slice(4, 10), d.slice(10, 15)].filter(Boolean).join(' ');
  return d.replace(/(\d{4})(?=\d)/g, '$1 ');
}

/** "0731" → "07 / 31" as the student types. */
export function formatExpiry(raw: string): string {
  const d = digits(raw).slice(0, 4);
  return d.length > 2 ? `${d.slice(0, 2)} / ${d.slice(2)}` : d;
}

/** Which fields are wrong, judged in the browser. Empty when the form may be sent. */
export function cardFormErrors(v: { number: string; expiry: string }, now = new Date()): FieldName[] {
  const out: FieldName[] = [];
  const n = digits(v.number);
  if (n.length < 13 || n.length > 19 || !luhnValid(n)) out.push('card_number');
  const e = digits(v.expiry);
  const month = Number(e.slice(0, 2));
  const year = 2000 + Number(e.slice(2, 4));
  if (e.length !== 4 || month < 1 || month > 12 || year * 12 + month < now.getFullYear() * 12 + now.getMonth() + 1) out.push('expiry');
  return out;
}

/** The server's card-form refusals, to the field they are about. */
const SERVER_FIELD: Record<string, FieldName> = {
  CARD_NUMBER_INVALID: 'card_number', CARD_EXPIRY_INVALID: 'expiry', EXPIRED_CARD: 'expiry',
};
const DETAIL_FIELD: Record<string, FieldName> = {
  card_number: 'card_number', expiry_month: 'expiry', expiry_year: 'expiry',
};

export function ForeignCardForm({ orderId, onRegistered, onCancel }: {
  /** The order being paid, when the card is added from checkout: the server moves it to "ready to pay". */
  orderId?: string | null;
  onRegistered: (m: StudentPaymentMethod | null) => void;
  onCancel?: () => void;
}) {
  const { t } = useT();
  const api = useApi();
  const uid = useId();
  const [number, setNumber] = useState('');
  const [expiry, setExpiry] = useState('');
  const [wrong, setWrong] = useState<FieldName[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const reset = () => { setNumber(''); setExpiry(''); };
  const fieldError = (f: FieldName) => (wrong.includes(f) ? t(`billing.card.invalid.${f}`) : undefined);
  const edit = (f: FieldName, set: (v: string) => void, v: string) => {
    set(v);
    setError(null);
    setWrong((w) => (w.includes(f) ? w.filter((x) => x !== f) : w));
  };
  const brand = cardBrand(number);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const bad = cardFormErrors({ number, expiry });
    setWrong(bad);
    setError(null);
    if (bad.length) {
      document.getElementById(`${uid}-${bad[0]}`)?.focus();
      return;
    }
    setBusy(true);
    const exp = digits(expiry);
    try {
      const r = await api.me.registerCard({
        card_number: digits(number), expiry_month: exp.slice(0, 2), expiry_year: exp.slice(2, 4), order_id: orderId ?? null,
      });
      reset();
      onRegistered(r.payment_method);
    } catch (err) {
      const code = failureCode(err);
      const detail = (err as { body?: { detail?: { field?: string } } })?.body?.detail;
      const field = (code && SERVER_FIELD[code]) || (detail?.field && DETAIL_FIELD[detail.field]) || null;
      if (field) {
        setWrong([field]);
        // The refused field is typed again rather than resubmitted as is; everything else stays.
        if (field === 'card_number') setNumber('');
        if (field === 'expiry') setExpiry('');
        document.getElementById(`${uid}-${field}`)?.focus();
      } else {
        setError(t(code === 'CARD_DETAILS_INVALID' ? 'billing.card.invalid.generic' : failureKey(code)));
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="pay__card" onSubmit={submit} noValidate aria-label={t('billing.card.title')} autoComplete="on">
      <Field label={t('billing.card.number')} htmlFor={`${uid}-card_number`} error={fieldError('card_number')}>
        <div className="pay__cardnum">
          <Input id={`${uid}-card_number`} name="cc-number" inputMode="numeric" autoComplete="cc-number" placeholder="0000 0000 0000 0000"
            value={number} invalid={wrong.includes('card_number')} disabled={busy} maxLength={23} spellCheck={false}
            onChange={(e) => edit('card_number', setNumber, formatCardNumber(e.target.value))} />
          {brand && <span className="pay__brand" aria-hidden>{brand}</span>}
        </div>
      </Field>
      <div className="pay__cardrow">
        <Field label={t('billing.card.expiry')} htmlFor={`${uid}-expiry`} error={fieldError('expiry')}>
          <Input id={`${uid}-expiry`} name="cc-exp" inputMode="numeric" autoComplete="cc-exp" placeholder={t('billing.card.expiryPlaceholder')}
            value={expiry} invalid={wrong.includes('expiry')} disabled={busy} maxLength={7}
            onChange={(e) => edit('expiry', setExpiry, formatExpiry(e.target.value))} />
        </Field>
      </div>
      <p className="hg-subtle hg-xs pay__cardhint">{t('billing.card.validationHold')}</p>
      {error && <Callout tone="danger">{error}</Callout>}
      <div className="pay__cardfoot">
        <p className="hg-subtle hg-xs pay__secure"><Lock aria-hidden />{t('billing.card.secure')}</p>
        <div className="pay__cardactions">
          {onCancel && <Button type="button" variant="ghost" onClick={() => { reset(); onCancel(); }} disabled={busy}>{t('common:actions.cancel')}</Button>}
          <Button type="submit" variant="primary" loading={busy} disabled={busy}>{t('billing.card.submit')}</Button>
        </div>
      </div>
    </form>
  );
}
