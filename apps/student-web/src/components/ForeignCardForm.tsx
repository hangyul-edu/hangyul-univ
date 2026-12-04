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
 *   * the browser checks what it can (digits, Luhn, a future expiry, a real date of birth) so an obvious typo never
 *     reaches the provider, and the server checks everything again;
 *   * an error names the field to fix — never repeats what was typed;
 *   * every field is a plain numeric text field formatted as it is typed (no native date picker: its format follows the
 *     browser, not the page, and scrolling back decades for a birth year is a chore).
 */
import { useApi } from '@hangyul/auth';
import { Lock } from '@hangyul/icons';
import type { StudentPaymentMethod } from '@hangyul/types';
import { Button, Callout, Field, Input } from '@hangyul/ui';
import { useId, useState, type FormEvent } from 'react';

import { failureCode, failureKey } from '../lib/billing';
import { useT } from '../lib/i18n';

type FieldName = 'card_number' | 'expiry' | 'birth_date';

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

/** Sixteen digits as four groups of four as the student types; American Express (15 digits) as 4-6-5. */
export function formatCardNumber(raw: string): string {
  const d = digits(raw).slice(0, 16);
  if (/^3[47]/.test(d)) return [d.slice(0, 4), d.slice(4, 10), d.slice(10, 15)].filter(Boolean).join(' ');
  return d.replace(/(\d{4})(?=\d)/g, '$1 ');
}

/** "0731" → "07 / 31" as the student types. */
export function formatExpiry(raw: string): string {
  const d = digits(raw).slice(0, 4);
  return d.length > 2 ? `${d.slice(0, 2)} / ${d.slice(2)}` : d;
}

/** "19990401" → "1999 / 04 / 01" as the student types. */
export function formatBirthDate(raw: string): string {
  const d = digits(raw).slice(0, 8);
  return [d.slice(0, 4), d.slice(4, 6), d.slice(6, 8)].filter(Boolean).join(' / ');
}

/** "1999 / 04 / 01" → "1999-04-01", or null when it is not a real date in the past. */
export function birthDateIso(raw: string, now = new Date()): string | null {
  const d = digits(raw);
  if (d.length !== 8) return null;
  const [y, m, day] = [Number(d.slice(0, 4)), Number(d.slice(4, 6)), Number(d.slice(6, 8))];
  const date = new Date(Date.UTC(y, m - 1, day));
  if (y < 1900 || date.getUTCMonth() !== m - 1 || date.getUTCDate() !== day || date > now) return null;
  return `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}`;
}

/** Which fields are wrong, judged in the browser. Empty when the form may be sent. */
export function cardFormErrors(v: { number: string; expiry: string; birth: string }, now = new Date()): FieldName[] {
  const out: FieldName[] = [];
  const n = digits(v.number);
  if (n.length < 14 || n.length > 16 || !luhnValid(n)) out.push('card_number');
  const e = digits(v.expiry);
  const month = Number(e.slice(0, 2));
  const year = 2000 + Number(e.slice(2, 4));
  if (e.length !== 4 || month < 1 || month > 12 || year * 12 + month < now.getFullYear() * 12 + now.getMonth() + 1) out.push('expiry');
  if (!birthDateIso(v.birth, now)) out.push('birth_date');
  return out;
}

/** The server's card-form refusals, to the field they are about. */
const SERVER_FIELD: Record<string, FieldName> = {
  CARD_NUMBER_INVALID: 'card_number', CARD_EXPIRY_INVALID: 'expiry', EXPIRED_CARD: 'expiry',
  CARD_IDENTITY_INVALID: 'birth_date',
};
const DETAIL_FIELD: Record<string, FieldName> = {
  card_number: 'card_number', expiry_month: 'expiry', expiry_year: 'expiry', birth_date: 'birth_date',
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
  const [birth, setBirth] = useState('');
  const [wrong, setWrong] = useState<FieldName[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const reset = () => { setNumber(''); setExpiry(''); setBirth(''); };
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
    const bad = cardFormErrors({ number, expiry, birth });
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
        card_number: digits(number), expiry_month: exp.slice(0, 2), expiry_year: exp.slice(2, 4),
        birth_date: birthDateIso(birth) ?? '', order_id: orderId ?? null,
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
            value={number} invalid={wrong.includes('card_number')} disabled={busy} maxLength={19} spellCheck={false}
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
        <Field label={t('billing.card.birthDate')} htmlFor={`${uid}-birth_date`} error={fieldError('birth_date')}>
          <Input id={`${uid}-birth_date`} name="bday" inputMode="numeric" autoComplete="bday" placeholder={t('billing.card.birthDatePlaceholder')}
            value={birth} invalid={wrong.includes('birth_date')} disabled={busy} maxLength={14} aria-describedby={`${uid}-bh`}
            onChange={(e) => edit('birth_date', setBirth, formatBirthDate(e.target.value))} />
        </Field>
      </div>
      <p className="hg-subtle hg-xs pay__cardhint" id={`${uid}-bh`}>{t('billing.card.birthDateHint')}</p>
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
