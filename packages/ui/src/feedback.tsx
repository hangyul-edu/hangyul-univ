/**
 * Premium error experience (2026-12-03): the presentation half of `customerError()` in @hangyul/i18n.
 *
 *   Notice          the calm, persistent callout for an action-level or page-level failure: small icon, a title that
 *                   says what happened, one sentence on what to do, one obvious recovery action (+ an optional second),
 *                   an optional support reference. White surface, hairline tinted border, a thin semantic accent — never
 *                   a red slab, never a toast that disappears before it is read.
 *   FieldFeedback   the line under a field: the error while it applies, otherwise a restrained ✓ or the hint.
 *   useFormFields   the form-state half: errors derived from the current values (never stored, so never stale),
 *                   touched-on-blur, submit focusing the first invalid control.
 *   useNow          a 1 s clock for countdowns, paused when nothing counts down.
 */
import type { CustomerError } from '@hangyul/i18n';
import { useLocale } from '@hangyul/i18n';
import { AlertCircle, AlertTriangle, CheckCircle2, Info, WifiOff } from '@hangyul/icons';
import { cx } from '@hangyul/utils';
// Deep import: the field-state helpers only, so zod and the phone metadata stay out of chunks that do not need them.
import { errorVisible, fieldStatus, type FieldStatus } from '@hangyul/validation/src/fieldState';
import { forwardRef, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';

export interface NoticeAction { label: ReactNode; onClick: () => void; primary?: boolean; disabled?: boolean; loading?: boolean }

export const Notice = forwardRef<HTMLDivElement, {
  tone?: 'danger' | 'warning' | 'info' | 'success';
  title: ReactNode;
  children?: ReactNode;
  actions?: NoticeAction[];
  reference?: string | null;
  /** network failures get the offline glyph */
  offline?: boolean;
  /** assertive announcement (new error); polite for status changes */
  live?: 'assertive' | 'polite' | 'off';
  className?: string;
  id?: string;
}>(function Notice({ tone = 'danger', title, children, actions, reference, offline, live = 'assertive', className, id }, ref) {
  const { t } = useLocale('common');
  const Icon = offline ? WifiOff : tone === 'danger' ? AlertCircle : tone === 'warning' ? AlertTriangle : tone === 'success' ? CheckCircle2 : Info;
  return (
    <div ref={ref} id={id} tabIndex={-1} className={cx('hg-notice', `hg-tone-${tone}`, className)}
      role={live === 'assertive' ? 'alert' : live === 'polite' ? 'status' : undefined}>
      <Icon className="hg-notice__icon" aria-hidden />
      <div className="hg-notice__body">
        <p className="hg-notice__title">{title}</p>
        {children && <div className="hg-notice__text">{children}</div>}
        {(actions?.length || reference) ? (
          <div className="hg-notice__foot">
            {actions?.map((a, i) => (
              <button key={i} type="button" className={cx('hg-btn hg-btn--sm', a.primary !== false && i === 0 ? 'hg-notice__primary' : 'hg-btn--ghost')}
                onClick={a.onClick} disabled={a.disabled || a.loading} aria-busy={a.loading || undefined}>{a.label}</button>
            ))}
            {reference && <span className="hg-notice__ref">{t('customerError.reference', { ref: reference })}</span>}
          </div>
        ) : null}
      </div>
    </div>
  );
});

/** A `CustomerError` as a Notice. `message` overrides the generic sentence when the caller knows more (a delivery reason). */
export const ErrorNotice = forwardRef<HTMLDivElement, { error: CustomerError; title?: ReactNode; message?: ReactNode; actions?: NoticeAction[]; className?: string; id?: string }>(
  function ErrorNotice({ error, title, message, actions, className, id }, ref) {
    return (
      <Notice ref={ref} id={id} className={className} tone={error.severity === 'error' ? 'danger' : error.severity === 'warning' ? 'warning' : 'info'}
        offline={error.kind === 'network'} title={title ?? error.title} actions={actions} reference={error.kind === 'server' || error.kind === 'delivery' ? error.supportReference : undefined}>
        {message ?? error.message}
      </Notice>
    );
  },
);

/** Under a field: the error while it applies, else restrained success, else the hint — always in a reserved one-line slot. */
export function FieldFeedback({ id, error, success, hint }: { id: string; error?: ReactNode; success?: ReactNode; hint?: ReactNode }) {
  if (error) return <div className="hg-error hg-field-msg" id={`${id}-error`} role="alert">{error}</div>;
  if (success) return <div className="hg-field-ok hg-field-msg" id={`${id}-ok`}><CheckCircle2 aria-hidden size={14} />{success}</div>;
  if (hint) return <div className="hg-hint hg-field-msg" id={`${id}-hint`}>{hint}</div>;
  // An empty, reserved line: a message appearing on blur must never push the next control away from the pointer
  // (a click that starts as the e-mail field blurs would otherwise land on moved content and be lost).
  return <div className="hg-field-msg" aria-hidden="true" />;
}
/** The `aria-describedby` value matching what `FieldFeedback` renders. */
export function describedBy(id: string, s: { error?: unknown; success?: unknown; hint?: unknown }): string | undefined {
  return s.error ? `${id}-error` : s.success ? `${id}-ok` : s.hint ? `${id}-hint` : undefined;
}

/**
 * Form fields with derived validation. `validate(values)` returns message keys (or translated text) per field and is
 * called on every render — an error exists exactly as long as the current value is wrong.
 */
export function useFormFields<V extends Record<string, unknown>>(values: V, validate: (v: V) => Partial<Record<keyof V & string, string | null | undefined>>, order: (keyof V & string)[]) {
  const [touched, setTouched] = useState<Partial<Record<string, boolean>>>({});
  const [submitted, setSubmitted] = useState(false);
  const errors = useMemo(() => validate(values), [validate, values]);
  const flags = useCallback((k: keyof V & string, verified?: boolean) => {
    const v = values[k];
    return { touched: !!touched[k], submitted, hasValue: typeof v === 'string' ? v.trim().length > 0 : v != null && v !== false, verified };
  }, [touched, submitted, values]);
  const error = useCallback((k: keyof V & string): string | null => (errorVisible(errors[k], flags(k)) ? (errors[k] as string) : null), [errors, flags]);
  const status = useCallback((k: keyof V & string, verified?: boolean): FieldStatus => fieldStatus(errors[k], flags(k, verified)), [errors, flags]);
  const touch = useCallback((k: keyof V & string) => setTouched((t) => (t[k] ? t : { ...t, [k]: true })), []);
  /** Mark everything submitted; focus + scroll to the first invalid control. True when the form is valid. */
  const submit = useCallback((idFor: (k: keyof V & string) => string = (k) => k): boolean => {
    setSubmitted(true);
    const first = order.find((k) => !!errors[k]);
    if (!first) return true;
    requestAnimationFrame(() => {
      const el = document.getElementById(idFor(first)) as HTMLElement | null;
      el?.focus({ preventScroll: true });
      el?.scrollIntoView({ block: 'center', behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    });
    return false;
  }, [errors, order]);
  const reset = useCallback(() => { setTouched({}); setSubmitted(false); }, []);
  return { errors, error, status, touch, submit, reset, submitted, isValid: order.every((k) => !errors[k]) };
}

/**
 * Wall clock that ticks once a second while `active` (countdowns). When idle it does not tick, so idle forms do not
 * re-render — but every render still reads the real time: a frozen tick would make a state that arrives while idle
 * (e.g. "undelivered, you can send again now") compare against the past and leave its button disabled at "00:01".
 */
export function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active]);
  return active ? now : Date.now();
}
