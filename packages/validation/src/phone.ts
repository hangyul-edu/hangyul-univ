/**
 * International phone numbers, parsed per selected country with libphonenumber (the same numbering plans the server's
 * `phonenumbers` uses). One global regex cannot be right for 200 numbering plans: `010-1234-5678` is Korean,
 * `0912 345 678` Vietnamese, `(415) 555-0123` American. The server stays the authority (E.164, mobile-only); this
 * decides when "send code" may be offered and what the person is shown.
 */
import { AsYouType, parsePhoneNumberFromString, type CountryCode } from 'libphonenumber-js/min';

function parse(country: string, local: string) {
  const raw = local.trim();
  if (!raw) return undefined;
  // A number typed with its own `+` or `00` prefix carries its country; otherwise the selected country applies.
  const international = raw.startsWith('+') ? raw : raw.startsWith('00') ? `+${raw.slice(2)}` : null;
  return international ? parsePhoneNumberFromString(international) : parsePhoneNumberFromString(raw, country.toUpperCase() as CountryCode);
}

/** Structurally valid for the selected country (length and prefix per its numbering plan). */
export function isValidMobile(country: string, local: string): boolean {
  try {
    return !!parse(country, local)?.isValid();
  } catch {
    return false;
  }
}

/** E.164 (`+821012345678`) or null. */
export function toE164(country: string, local: string): string | null {
  try {
    const p = parse(country, local);
    return p?.isValid() ? p.number : null;
  } catch {
    return null;
  }
}

/** How the number reads in its own country while typing (`010-1234-5678`). Leaves input it cannot format alone. */
export function formatAsYouType(country: string, local: string): string {
  try {
    if (/[^\d\s()+-]/.test(local)) return local;
    return new AsYouType(country.toUpperCase() as CountryCode).input(local);
  } catch {
    return local;
  }
}

/** International display (`+82 10 1234 5678`) for a valid number, else null. */
export function formatInternational(country: string, local: string): string | null {
  try {
    const p = parse(country, local);
    return p?.isValid() ? p.formatInternational() : null;
  } catch {
    return null;
  }
}
