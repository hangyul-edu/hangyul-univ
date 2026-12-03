/**
 * Owner acceptance tests A–F (2026-12-03) on the real sign-up page against the real API (isolated e2e stack):
 *
 *   A  stale e-mail validation: invalid → red → corrected without submit → valid at once
 *   B  explicit e-mail send: arriving on the step sends 0; one press sends exactly 1
 *   C  explicit SMS send: verifying the e-mail sends 0 texts; one press sends exactly 1
 *   D  SMS provider refusal: a calm, persistent notice with the reason in customer words, the right recovery, no
 *      provider code or text, the number kept, no fake countdown, focus/keyboard intact, no overflow
 *   E  asynchronously undelivered: accepted first, then the status reports undelivered → the countdown is replaced
 *   F  country aliases: 한국 / 대한민국 / Korea / South Korea / Republic of Korea / KR / KOR → 대한민국 (KR)
 *
 * Provider failures are simulated at the HTTP boundary with `page.route` returning exactly what the API returns
 * (shape verified by server/tests/test_identity_delivery.py); real providers are never asked to fail.
 * `HG_VERIFY_UX_OUT=<dir>` saves screenshots of every state as evidence.
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { expect, test, type Page } from '@playwright/test';

import { API, URLS } from './helpers';

const OUT = process.env.HG_VERIFY_UX_OUT;
if (OUT) mkdirSync(OUT, { recursive: true });
const shot = async (page: Page, name: string) => { if (OUT) await page.screenshot({ path: join(OUT, `${name}.png`), fullPage: true }); };

/** Count real verification requests per channel. */
function counter(page: Page) {
  const sent = { EMAIL: 0, SMS: 0 };
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().includes('/auth/verification/send')) {
      const ch = (r.postDataJSON() as { channel: 'EMAIL' | 'SMS' }).channel;
      sent[ch]++;
    }
  });
  return sent;
}

async function fillAccount(page: Page, email: string, local = `0912${String(Date.now()).slice(-6)}`) {
  await page.goto(`${URLS.student}/register?lang=ko`);
  await page.fill('#full_name', 'Verification UX');
  await page.fill('#email', email);
  await page.locator('.hg-phone__country').click();
  await page.locator('.hg-phone__search input').fill('베트남');
  await page.locator('.hg-phone__opt').first().click();
  await page.fill('#phone_local', local);
  await page.locator('#nationality button.hg-sel[aria-haspopup=listbox]').click();
  await page.locator('[role=listbox]').locator('xpath=..').locator('input').fill('Viet Nam');
  await page.locator('[role=listbox] [role=option]').first().click();
  await page.fill('#password', 'e2e-password-123');
  await page.fill('#password_confirm', 'e2e-password-123');
  return local;
}

const code = async (page: Page, cid: string) => ((await (await page.request.get(`${API}/auth/verification/peek/${cid}`)).json()) as { code: string }).code;

async function noOverflow(page: Page) {
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
}

test.describe('owner acceptance — registration', () => {
  test('A: a corrected e-mail turns valid immediately, without another submit', async ({ page }) => {
    await page.goto(`${URLS.student}/register?lang=ko`);
    const email = page.locator('#email');
    await email.fill('abc');
    // no red while still typing the first attempt
    await expect(email).not.toHaveAttribute('aria-invalid', 'true');
    await email.blur();
    await expect(email).toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('#email-error')).toContainText('올바른 이메일 주소를 입력해 주세요');
    await shot(page, 'A1-invalid');
    await email.fill('abc@example.com');
    await expect(email).not.toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('#email-error')).toHaveCount(0);
    await expect(page.locator('#email-ok')).toContainText('사용할 수 있는 이메일 형식이에요');
    await shot(page, 'A2-corrected');
    // and back again: becoming invalid shows the error at once (no stale success)
    await email.fill('abc@');
    await expect(email).toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('#email-ok')).toHaveCount(0);
  });

  test('A: a message appearing on blur does not move the next control (no lost clicks)', async ({ page }) => {
    await page.goto(`${URLS.student}/register?lang=ko`);
    await page.locator('#nationality button.hg-sel').waitFor();
    await page.fill('#email', 'abc@example.com');
    const before = await page.locator('.hg-phone__country').boundingBox();
    await page.locator('.hg-phone__country').click(); // blurs the e-mail field mid-click
    await expect(page.locator('#email-ok')).toBeVisible();
    expect((await page.locator('.hg-phone__country').boundingBox())?.y).toBe(before?.y);
    await expect(page.locator('.hg-phone__search input')).toBeVisible();
  });

  test('A: password confirmation clears the moment it matches', async ({ page }) => {
    await page.goto(`${URLS.student}/register?lang=ko`);
    await page.fill('#password', 'correct horse battery');
    await page.fill('#password_confirm', 'correct horse batterx');
    await expect(page.locator('#password_confirm-error')).toBeVisible();
    await page.fill('#password_confirm', 'correct horse battery');
    await expect(page.locator('#password_confirm-error')).toHaveCount(0);
    await expect(page.locator('#password_confirm-ok')).toBeVisible();
  });

  test('A: submit focuses the first invalid field; a wrong number for the country is explained', async ({ page }) => {
    await page.goto(`${URLS.student}/register?lang=ko`);
    await page.fill('#full_name', 'X');
    await page.fill('#phone_local', '0912 345 678'); // Vietnamese shape, Korean country selected
    await page.locator('form button[type=submit]').click();
    await expect(page.locator('#email')).toBeFocused();
    await expect(page.locator('#phone_local-error')).toContainText('대한민국');
  });

  test('B + C: nothing is sent on arrival; each channel sends exactly once, on its own button', async ({ page }) => {
    const sent = counter(page);
    const email = `vux-${Date.now()}@example.com`;
    await fillAccount(page, email);
    await page.locator('form button[type=submit]').click();
    await expect(page.locator('.st-verify[data-channel=email]')).toBeVisible();
    await page.waitForTimeout(1500);
    expect(sent).toEqual({ EMAIL: 0, SMS: 0 });
    await shot(page, 'B1-email-step');
    const sendBtn = page.locator('.st-verify[data-channel=email] button.hg-btn--primary');
    const [res] = await Promise.all([page.waitForResponse((r) => r.url().includes('/verification/send')), sendBtn.dblclick()]);
    expect(sent).toEqual({ EMAIL: 1, SMS: 0 }); // a double click is one request
    const ch = (await res.json()) as { challenge_id: string };
    await expect(page.locator('.st-verify__timers')).toContainText('인증번호 유효시간 04:');
    await expect(page.locator('.st-verify__timers')).toContainText('재전송 00:');
    await shot(page, 'B2-email-sent');
    await page.fill('#otp-email', await code(page, ch.challenge_id));
    await page.locator('.st-verify[data-channel=email] .st-reg__otp button.hg-btn--primary').click();
    await expect(page.locator('.st-verify__done')).toContainText('이메일 인증이 완료됐어요');
    await expect(page.locator('.st-verify[data-channel=sms]')).toBeVisible();
    await page.waitForTimeout(1500);
    expect(sent).toEqual({ EMAIL: 1, SMS: 0 });
    await shot(page, 'C1-phone-step');
    await page.locator('.st-verify[data-channel=sms] button.hg-btn--primary').click();
    await expect.poll(() => sent.SMS).toBe(1);
    await expect(page.locator('.st-verify[data-channel=sms] .st-verify__status')).toContainText('인증문자를 전송했어요');
    await shot(page, 'C2-sms-sent');
    expect(sent).toEqual({ EMAIL: 1, SMS: 1 });
  });

  test('D: an SMS the provider refused is explained, recoverable, and keeps everything', async ({ page }) => {
    const sent = counter(page);
    const local = await fillAccount(page, `vux-d-${Date.now()}@example.com`);
    await page.locator('form button[type=submit]').click();
    const [res] = await Promise.all([page.waitForResponse((r) => r.url().includes('/verification/send')), page.locator('.st-verify[data-channel=email] button.hg-btn--primary').click()]);
    await page.fill('#otp-email', await code(page, ((await res.json()) as { challenge_id: string }).challenge_id));
    await page.locator('.st-verify[data-channel=email] .st-reg__otp button.hg-btn--primary').click();
    await expect(page.locator('.st-verify[data-channel=sms]')).toBeVisible();
    // Exactly the API's answer to a Twilio 21408 (destination blocked by messaging permissions).
    await page.route('**/auth/verification/send', (route) => route.fulfill({
      status: 502, contentType: 'application/json',
      body: JSON.stringify({ detail: { code: 'DELIVERY_FAILED', message: 'We could not send the verification text. Please try again.', channel: 'SMS', reason: 'REGION_UNSUPPORTED', retryable: false, support_reference: 'HG-8F2KQ7' } }),
    }));
    await page.locator('.st-verify[data-channel=sms] button.hg-btn--primary').click();
    const notice = page.locator('.st-verify[data-channel=sms] .hg-notice');
    await expect(notice).toBeVisible();
    await expect(notice).toHaveAttribute('role', 'alert');
    await expect(notice).toContainText('인증문자를 보내지 못했어요');
    await expect(notice).toContainText('이 번호로는 인증문자를 보낼 수 없어요');
    await expect(notice).toContainText('HG-8F2KQ7');
    await expect(notice).not.toContainText(/Twilio|21408|DELIVERY_FAILED|REGION_UNSUPPORTED|Bad Gateway/);
    // the right recovery: retrying the same number cannot help → "번호 수정", no countdown, no code box
    await expect(notice.getByRole('button', { name: '번호 수정' })).toBeVisible();
    await expect(page.locator('.st-verify__timers')).toHaveCount(0);
    await expect(page.locator('#otp-sms')).toHaveCount(0);
    await expect(page.locator('.st-verify__done')).toContainText('이메일 인증이 완료됐어요'); // progress kept
    await noOverflow(page);
    await shot(page, 'D1-sms-refused');
    // keyboard: the recovery action is reachable and lands on the number, which is still there
    await notice.getByRole('button', { name: '번호 수정' }).focus();
    await page.keyboard.press('Enter');
    await expect(page.locator('#phone_local')).toBeFocused();
    await expect(page.locator('#phone_local')).toHaveValue(local);
    await expect(page.locator('#email-ok')).toContainText('이메일 인증이 완료됐어요');
    await shot(page, 'D2-edit-number');
    expect(sent.EMAIL).toBe(1);
  });

  test('D (temporary): a provider outage offers "send again", not a dead end', async ({ page }) => {
    await fillAccount(page, `vux-d2-${Date.now()}@example.com`);
    await page.locator('form button[type=submit]').click();
    await page.route('**/auth/verification/send', (route) => route.fulfill({
      status: 502, contentType: 'application/json',
      body: JSON.stringify({ detail: { code: 'DELIVERY_FAILED', channel: 'EMAIL', reason: 'UNREACHABLE', retryable: true, retry_after: 30, support_reference: 'HG-23456A' } }),
    }));
    await page.locator('.st-verify[data-channel=email] button.hg-btn--primary').click();
    const notice = page.locator('.hg-notice');
    await expect(notice).toContainText('인증메일을 보내지 못했어요');
    await expect(notice.getByRole('button', { name: /재전송 00:|다시 보내기/ })).toBeVisible();
    await shot(page, 'D3-email-outage');
  });

  test('E: a text accepted first and reported undelivered later replaces the countdown', async ({ page }) => {
    await fillAccount(page, `vux-e-${Date.now()}@example.com`);
    await page.locator('form button[type=submit]').click();
    const [res] = await Promise.all([page.waitForResponse((r) => r.url().includes('/verification/send')), page.locator('.st-verify[data-channel=email] button.hg-btn--primary').click()]);
    await page.fill('#otp-email', await code(page, ((await res.json()) as { challenge_id: string }).challenge_id));
    await page.locator('.st-verify[data-channel=email] .st-reg__otp button.hg-btn--primary').click();
    // The real API accepts the text (console provider in the e2e stack: delivery "console" is not polled), so present
    // it as a provider-accepted send and let the status report what Twilio later said (30003, handset unreachable).
    await page.route('**/auth/verification/send', async (route) => {
      const r = await route.fetch();
      const body = { ...(await r.json()), delivery: 'sent', state: 'sent' };
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    });
    await page.route('**/auth/verification/*/status', async (route) => {
      const r = await route.fetch();
      const body = { ...(await r.json()), delivery: 'sent', state: 'failed', reason: 'RECIPIENT_UNREACHABLE', retryable: true, resend_in: 0, support_reference: 'HG-UNDLVR' };
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    });
    await page.locator('.st-verify[data-channel=sms] button.hg-btn--primary').click();
    await expect(page.locator('.st-verify__timers')).toBeVisible();
    await shot(page, 'E1-accepted');
    const notice = page.locator('.st-verify[data-channel=sms] .hg-notice');
    await expect(notice).toContainText('인증문자가 전달되지 않았어요', { timeout: 15_000 });
    await expect(notice).toContainText('휴대폰이 꺼져 있거나');
    await expect(page.locator('.st-verify__timers')).toHaveCount(0);
    await expect(notice.getByRole('button', { name: '다시 보내기' })).toBeEnabled();
    await noOverflow(page);
    await shot(page, 'E2-undelivered');
  });

  for (const q of ['한국', '대한민국', 'Korea', 'South Korea', 'Republic of Korea', 'KR', 'KOR']) {
    test(`F: nationality search "${q}" → 대한민국`, async ({ page }) => {
      await page.goto(`${URLS.student}/register?lang=ko`);
      await page.locator('#nationality button.hg-sel[aria-haspopup=listbox]').click();
      await page.locator('[role=listbox]').locator('xpath=..').locator('input').fill(q);
      const options = page.locator('[role=listbox] [role=option]');
      await expect(options.first()).toContainText('대한민국');
      await expect(options.filter({ hasText: '대한민국' })).toHaveCount(1);
    });
  }

  test('F: phone country search accepts 한국 and +82', async ({ page }) => {
    await page.goto(`${URLS.student}/register?lang=ko`);
    await page.locator('.hg-phone__country').click();
    await page.locator('.hg-phone__search input').fill('한국');
    await expect(page.locator('.hg-phone__opt').first()).toContainText('대한민국');
    await page.locator('.hg-phone__search input').fill('+82');
    await expect(page.locator('.hg-phone__opt').first()).toContainText('+82');
  });
});

test.describe('owner acceptance — mobile geometry', () => {
  test.use({ viewport: { width: 360, height: 740 } });
  test('the verification step and its failure notice fit a 360 px phone', async ({ page }) => {
    await fillAccount(page, `vux-m-${Date.now()}@example.com`);
    await shot(page, 'M1-account-360');
    await page.locator('form button[type=submit]').click();
    await expect(page.locator('.st-verify[data-channel=email]')).toBeVisible();
    await noOverflow(page);
    await shot(page, 'M2-email-360');
    await page.route('**/auth/verification/send', (route) => route.fulfill({
      status: 502, contentType: 'application/json',
      body: JSON.stringify({ detail: { code: 'DELIVERY_FAILED', channel: 'EMAIL', reason: 'RECIPIENT_INVALID', retryable: false, support_reference: 'HG-MOBILE' } }),
    }));
    await page.locator('.st-verify[data-channel=email] button.hg-btn--primary').click();
    await expect(page.locator('.hg-notice')).toBeVisible();
    await noOverflow(page);
    await shot(page, 'M3-failure-360');
  });
});
