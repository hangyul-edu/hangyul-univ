/**
 * Owner-reported defects (2026-12-03) as pure regressions: country search by human intent, live (never stale)
 * field validation, per-country phone validation, and customer-facing error normalisation.
 */
import { customerError, errorText, i18next, loadNamespaces } from '@hangyul/i18n';
import { buildCountryIndex, countryName, DIAL_CODES, normalizeSearch, searchCountries } from '@hangyul/utils';
import { errorVisible, fieldStatus, isValidEmail, isValidMobile, liveServerError, registerSchema, toE164, zodFieldErrors } from '@hangyul/validation';
import { afterEach, describe, expect, it } from 'vitest';

const codes = Object.keys(DIAL_CODES);
const index = (locale: string) => buildCountryIndex(codes, (c) => [countryName(c, locale), countryName(c, 'en'), countryName(c, 'ko')]);

describe('country search by human intent', () => {
  it.each(['한국', '대한민국', 'Korea', 'South Korea', 'Republic of Korea', 'KR', 'KOR', 'kor', 'korea, republic of'.slice(0, 5)])('"%s" finds KR first, once', (q) => {
    for (const loc of ['ko', 'en']) {
      const r = searchCountries(index(loc), q);
      expect(r[0]).toBe('KR');
      expect(r.filter((c) => c === 'KR')).toHaveLength(1);
    }
  });
  it.each([
    ['US', 'US'], ['USA', 'US'], ['United States', 'US'], ['America', 'US'], ['미국', 'US'],
    ['UK', 'GB'], ['United Kingdom', 'GB'], ['Britain', 'GB'], ['영국', 'GB'],
    ['Vietnam', 'VN'], ['Viet Nam', 'VN'], ['Việt Nam', 'VN'], ['viet-nam', 'VN'], ['베트남', 'VN'],
    ['Burma', 'MM'], ['Türkiye', 'TR'], ['Turkey', 'TR'], ['UAE', 'AE'], ['uzbek', 'UZ'],
  ])('"%s" → %s', (q, code) => {
    expect(searchCountries(index('ko'), q)[0]).toBe(code);
  });
  it('phone pickers also match calling codes; other pickers ignore bare numbers', () => {
    expect(searchCountries(index('ko'), '+82', { dial: true })[0]).toBe('KR');
    expect(searchCountries(index('ko'), '84', { dial: true })[0]).toBe('VN');
    expect(searchCountries(index('ko'), '+1', { dial: true })).toContain('US');
    expect(searchCountries(index('ko'), '+82')).toEqual([]);
  });
  it('normalises case, spacing, punctuation and accents but keeps Hangul', () => {
    expect(normalizeSearch(' Việt-Nam ')).toBe('vietnam');
    expect(normalizeSearch("Côte d'Ivoire")).toBe('cotedivoire');
    expect(normalizeSearch('대한 민국')).toBe('대한민국');
  });
});

describe('field validation is derived, never stale', () => {
  const base = { full_name: 'A', email: 'abc', phone_country: 'KR', phone_local: '010-1234-5678', password: 'correct horse', password_confirm: 'correct horse', nationality: 'KR' };
  it('invalid e-mail → error; corrected without submit → no error, valid', () => {
    const touched = { touched: true, submitted: false, hasValue: true };
    let e = zodFieldErrors(registerSchema, base).email;
    expect(errorVisible(e, touched)).toBe(true);
    expect(fieldStatus(e, touched)).toBe('invalid');
    e = zodFieldErrors(registerSchema, { ...base, email: 'abc@example.com' }).email;
    expect(e).toBeUndefined();
    expect(errorVisible(e, touched)).toBe(false);
    expect(fieldStatus(e, touched)).toBe('valid');
  });
  it('does not go red while the first attempt is still being typed', () => {
    const e = zodFieldErrors(registerSchema, base).email;
    expect(errorVisible(e, { touched: false, submitted: false, hasValue: true })).toBe(false);
    expect(fieldStatus(e, { touched: false, submitted: false, hasValue: true })).toBe('editing');
    expect(errorVisible(e, { touched: false, submitted: true, hasValue: true })).toBe(true);
  });
  it('password confirmation: mismatch is an error, matching clears it at once', () => {
    expect(zodFieldErrors(registerSchema, { ...base, password_confirm: 'correct hors' }).password_confirm).toBe('validation.passwordMismatch');
    expect(zodFieldErrors(registerSchema, base).password_confirm).toBeUndefined();
  });
  it('a server field error applies only to the value it was about', () => {
    const se = { value: 'abc@example.com', message: 'x' };
    expect(liveServerError(se, 'abc@example.com')).toBe('x');
    expect(liveServerError(se, 'abd@example.com')).toBeNull();
  });
  it('one e-mail rule', () => {
    expect(isValidEmail('abc')).toBe(false);
    expect(isValidEmail('abc@example.com')).toBe(true);
    expect(isValidEmail(' abc@example.com ')).toBe(true);
  });
});

describe('phone validation follows the selected country', () => {
  it.each([
    ['KR', '010-1234-5678', '+821012345678'], ['VN', '0912 345 678', '+84912345678'], ['US', '(415) 555-2671', '+14155552671'],
    ['NP', '98 4123 4567', '+9779841234567'], ['UZ', '90 123 45 67', '+998901234567'], ['VN', '+82 10 1234 5678', '+821012345678'],
  ])('%s %s → %s', (country, local, e164) => {
    expect(isValidMobile(country, local)).toBe(true);
    expect(toE164(country, local)).toBe(e164);
  });
  it('rejects numbers that are wrong for the selected country', () => {
    expect(isValidMobile('KR', '0912 345 678')).toBe(false);
    expect(isValidMobile('US', '010-1234')).toBe(false);
    expect(isValidMobile('KR', '')).toBe(false);
  });
});

describe('customer errors never show provider or transport text', () => {
  afterEach(async () => { await i18next.changeLanguage('en'); });
  const api = (status: number, detail: unknown, message = 'Bad Gateway') => Object.assign(new Error(message), { status, body: { detail } });

  it('a Twilio refusal is a delivery error with a reason and a reference, not Twilio text', async () => {
    await loadNamespaces(i18next, 'ko', ['common']);
    await i18next.changeLanguage('ko');
    const e = customerError(api(502, { code: 'DELIVERY_FAILED', channel: 'SMS', reason: 'REGION_UNSUPPORTED', retryable: false, support_reference: 'HG-8F2KQ7', message: 'We could not send the verification text.' }));
    expect(e).toMatchObject({ kind: 'delivery', reason: 'REGION_UNSUPPORTED', retryable: false, supportReference: 'HG-8F2KQ7' });
    expect(JSON.stringify(e)).not.toMatch(/Twilio|21408|Bad Gateway/);
  });
  it('a request that never reached Hangyul is a connection problem, not a provider failure', async () => {
    await loadNamespaces(i18next, 'ko', ['common']);
    await i18next.changeLanguage('ko');
    expect(customerError(new TypeError('Failed to fetch')).kind).toBe('network');
    expect(errorText(new TypeError('Failed to fetch'))).toBe(i18next.t('common:customerError.network.message'));
    expect(customerError(Object.assign(new Error('Service unreachable'), { status: 0, unreachable: true })).kind).toBe('network');
    expect(customerError(Object.assign(new Error('Request timed out after 20s'), { status: 408 })).kind).toBe('timeout');
  });
  it('rate limits carry the authoritative wait', async () => {
    await loadNamespaces(i18next, 'ko', ['common']);
    await i18next.changeLanguage('ko');
    const e = customerError(api(429, { code: 'OTP_SEND_LIMITED', retry_after: 38 }, 'Too Many Requests'));
    expect(e.kind).toBe('rate_limit');
    expect(e.message).toContain('00:38');
    expect(e.message).not.toContain('Too Many Requests');
  });
  it('a server error says so in the reader\'s language with its reference', async () => {
    await loadNamespaces(i18next, 'ko', ['common']);
    await i18next.changeLanguage('ko');
    const err = api(500, { code: 'SERVER_ERROR', message: 'Something went wrong on our side.', support_reference: 'HG-ABCD23' });
    expect(customerError(err)).toMatchObject({ kind: 'server', supportReference: 'HG-ABCD23' });
    expect(errorText(err)).toContain('HG-ABCD23');
    expect(errorText(err)).not.toContain('Something went wrong');
  });
  it('English readers do not get a bare status line for an object detail', async () => {
    await i18next.changeLanguage('en');
    expect(errorText(api(429, { code: 'X_LIMITED', retry_after: 5 }, 'Too Many Requests'))).not.toBe('Too Many Requests');
  });
});
