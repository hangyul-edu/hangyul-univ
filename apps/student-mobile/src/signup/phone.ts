/**
 * Client-side E.164 preview (brief §6). Since 2026-12-03 this is the shared per-country parser in @hangyul/validation
 * (libphonenumber numbering plans) — the same rule the web sign-up uses; the server (`phonenumbers`) stays the authority.
 */
import { isValidMobile, toE164 } from '@hangyul/validation';

export function localDigits(local: string): string {
  return local.replace(/[^\d]/g, '');
}

export function toE164Preview(country: string, local: string): string | null {
  return toE164(country, local);
}

export function looksPlausible(country: string, local: string): boolean {
  return isValidMobile(country, local);
}
