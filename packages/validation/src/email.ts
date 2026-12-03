/**
 * The one e-mail rule for every screen (web, native, login, sign-up, contact change), deliberately free of zod so the
 * login screen can import it without putting zod in every app's entry chunk. The server stays the authority.
 * local@domain.tld — no spaces, exactly one @, a dot in the domain, a top-level label of at least two characters.
 */
export const EMAIL_PATTERN = /^[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)*\.[^\s@.]{2,}$/;

export function isValidEmail(v: string): boolean {
  return EMAIL_PATTERN.test(v.trim());
}
