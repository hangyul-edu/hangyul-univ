/**
 * Field state for every structured form (web and native), framework-free.
 *
 * The owner-reported defect (2026-12-03): an invalid e-mail stayed red after it was corrected, until the next submit.
 * Root cause: errors were a *snapshot* written on submit. Here an error is never stored — it is computed from the
 * current value every render — so a corrected value can never carry an old error. What is stored is only *whether the
 * person has finished with the field* (touched on blur) and whether they tried to submit:
 *
 *   pristine   untouched, neutral (no red while someone is still typing their first attempt)
 *   editing    has a value, not yet blurred, not submitted — still neutral
 *   invalid    touched or submitted, and the current value fails
 *   valid      touched or submitted, and the current value passes (restrained positive feedback where useful)
 *   verified   a value proven by a code (e-mail, phone)
 *
 * A server error for a field is kept together with the value it was about and disappears the moment the value changes.
 */
import type { ZodType } from 'zod';

export type FieldStatus = 'pristine' | 'editing' | 'valid' | 'invalid' | 'verified';

export interface FieldFlags { touched: boolean; submitted: boolean; hasValue: boolean; verified?: boolean }

/** Whether an error (already computed from the current value) should be visible now. */
export function errorVisible(error: string | null | undefined, f: FieldFlags): boolean {
  return !!error && (f.touched || f.submitted);
}

export function fieldStatus(error: string | null | undefined, f: FieldFlags): FieldStatus {
  if (f.verified) return 'verified';
  if (f.touched || f.submitted) return error ? 'invalid' : f.hasValue ? 'valid' : 'pristine';
  return f.hasValue ? 'editing' : 'pristine';
}

/** First issue per top-level field from a zod schema, as message keys. Paths deeper than one level use the first key. */
export function zodFieldErrors<T>(schema: ZodType<T>, values: unknown): Partial<Record<string, string>> {
  const r = schema.safeParse(values);
  if (r.success) return {};
  const out: Partial<Record<string, string>> = {};
  for (const issue of r.error.issues) {
    const k = String(issue.path[0] ?? '');
    if (k && !out[k]) out[k] = issue.message;
  }
  return out;
}

/** A server-side field error tied to the value it was about; it no longer applies once the value differs. */
export interface ServerFieldError { value: string; message: string }
export function liveServerError(e: ServerFieldError | null | undefined, current: string): string | null {
  return e && e.value === current ? e.message : null;
}

/** The first field (in form order) that currently has a visible-on-submit error. */
export function firstInvalid(order: readonly string[], errors: Partial<Record<string, string | null | undefined>>): string | null {
  return order.find((k) => !!errors[k]) ?? null;
}
